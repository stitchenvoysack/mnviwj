# free signals: https://194-242-56-10.sslip.io/m/gh
"""问题超出当前数据集时，告诉用户该怎么办。

只做确定性的检查，不调用模型：
- 提到的公司不在当前数据集中：在其它数据集里找，给出“切换到该数据集并重新提问”；
- 提到的年份超出范围：给出“改成最近一年再问”；
- 提到的指标在当前数据集算不了（不适用于报表模板或缺少字段）：说明原因，列出能算的数据集。
指标可用性用 ``kernels.metric_admissible``，与快速回答、深入研究的校验同一套规则。
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

from . import semantics as _sem
from .company_resolver import extract_mentioned_metrics
from .dictionary import get_metric
from .kernels import metric_admissible
from .ops import Panel
from .samples import SAMPLES, active_samples, load_sample

_YEAR = re.compile(r'(?<!\d)((?:19|20)\d{2})(?!\d)')
_PAREN = re.compile(r'[（(]([^（）()]+)[）)]')
_LOCK = threading.Lock()
_INDEX: dict[str, tuple[float, dict[str, Any]]] = {}


def _sample_mtime(key: str) -> float:
    _, path, _ = SAMPLES[key]
    p = Path(path)
    return max(p.stat().st_mtime, p.with_suffix('.json').stat().st_mtime if p.with_suffix('.json').exists() else 0)


def _terms(name: str, aliases: list[str], ticker: str | None) -> list[tuple[str, bool]]:
    """匹配用的说法：(文本, 是否区分大小写的代码)。"""
    out: list[tuple[str, bool]] = []
    names = [name, *aliases]
    for n in list(names):
        names += _PAREN.findall(n)
        names.append(_PAREN.sub('', n))
    for n in names:
        n = (n or '').strip()
        if not n:
            continue
        cjk = any('一' <= ch <= '鿿' for ch in n)
        if (cjk and len(n) >= 2) or (not cjk and len(n) >= 4):
            out.append((n, False))
    if ticker and len(ticker) >= 3 and ticker.isalpha():
        out.append((ticker, True))
    return list(dict.fromkeys(out))


def sample_index(key: str) -> dict[str, Any]:
    """一个数据集的公司、年份、可用字段（按文件修改时间缓存）。"""
    mt = _sample_mtime(key)
    with _LOCK:
        hit = _INDEX.get(key)
        if hit and hit[0] == mt:
            return hit[1]
    blob, _, meta = load_sample(key)
    panel = Panel.from_blob(blob, meta)
    members = {str(m.get('code', '')).split('.')[0]: m for m in (meta or {}).get('members') or []}
    companies = []
    for c in panel.codes:
        y = max((y for y in panel.years if panel.has_year(c, y)), default=None)
        if y is None:
            continue
        m = members.get(c) or {}
        name = m.get('name') or panel.name(c, y)
        terms = _terms(name, [*(m.get('aliases') or []), panel.name(c, y)], m.get('ticker') or (c if c.isalpha() else None))
        if c.isdigit() and len(c) == 6:
            terms.append((c, True))
        companies.append({'code': c, 'name': name, 'terms': terms})
    industries: set[str] = set()
    try:
        import csv
        import io

        from .core import decode_csv_bytes
        for row in csv.DictReader(io.StringIO(decode_csv_bytes(blob))):
            v = (row.get('industry') or '').strip()
            if v:
                industries.add(v)
    except Exception:  # noqa: BLE001 —— 行业名只用于搜索
        pass
    idx = {'key': key, 'years': list(panel.years), 'companies': companies, 'industries': sorted(industries),
           'template': _sem.normalize_template((meta or {}).get('statement_template')),
           'has_data': {f: panel.field_has_data(f) for f in panel.fields} if hasattr(panel, 'fields') else None,
           'panel': panel}
    with _LOCK:
        _INDEX[key] = (mt, idx)
    return idx


def _find_companies(question: str, idx: dict[str, Any]) -> list[dict[str, Any]]:
    low = question.lower()
    found = []
    for c in idx['companies']:
        for t, exact in c['terms']:
            hit = re.search(rf'(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])', question) if exact else (t.lower() in low)
            if hit:
                found.append({**c, 'term': t})
                break
    return found


def _admissible(metric: str, idx: dict[str, Any]) -> dict[str, Any]:
    return metric_admissible(metric, idx['template'], has_data=idx['panel'].field_has_data)


def scope_advice(question: str, sample: str, *, titles: dict[str, str] | None = None) -> dict[str, Any]:
    """返回 ``{'issues': [...], 'actions': [...]}``；没有发现越界时两项都为空。"""
    titles = titles or {}
    q = (question or '').strip()
    out: dict[str, Any] = {'issues': [], 'actions': []}
    if not q or sample not in SAMPLES:
        return out
    cur = sample_index(sample)
    others = [k for k in active_samples() if k != sample]

    # 1. 公司：当前数据集中没有、其它数据集中有
    here = _find_companies(q, cur)
    here_terms = {c['term'].lower() for c in here}
    elsewhere: dict[str, dict[str, Any]] = {}
    for k in others:
        try:
            idx = sample_index(k)
        except Exception:  # noqa: BLE001 —— 个别数据集损坏不影响建议
            continue
        for c in _find_companies(q, idx):
            if c['term'].lower() in here_terms or any(c['term'].lower() in t for t in here_terms):
                continue
            e = elsewhere.setdefault(c['name'], {'name': c['name'], 'term': c['term'], 'samples': []})
            if k not in e['samples']:
                e['samples'].append(k)
    if elsewhere:
        names = '、'.join(e['name'] for e in elsewhere.values())
        out['issues'].append({'kind': 'company_elsewhere', 'message': f'当前数据集里没有 {names}。',
                              'companies': list(elsewhere.values())})
        seen = set()
        for e in elsewhere.values():
            for k in e['samples'][:2]:
                if k in seen:
                    continue
                seen.add(k)
                out['actions'].append({'type': 'switch_sample', 'sample': k, 'question': q,
                                       'label': f'切换到「{titles.get(k, k)}」',
                                       'reason': f'{e["name"]}在这个数据集里'})

    # 2. 年份
    years = sorted({int(y) for y in _YEAR.findall(q)})
    have = cur['years']
    bad_years = [y for y in years if y not in have]
    if bad_years and have:
        out['issues'].append({'kind': 'year_out_of_range', 'years': bad_years,
                              'message': f'当前数据集只有 {have[0]}–{have[-1]} 年的数据，没有 {"、".join(map(str, bad_years))} 年。'})
        latest = have[-1]
        if len(bad_years) == 1 and not elsewhere:
            fixed = re.sub(rf'(?<!\d){bad_years[0]}(?!\d)', str(latest), q)
            out['actions'].append({'type': 'ask', 'question': fixed, 'label': f'改成 {latest} 年再问'})

    # 3. 指标：在提到的公司都在的数据集里找能算的；找不到时建议改用可算的替代指标
    here_codes = {c['code'] for c in here}
    for mid in extract_mentioned_metrics(q, include_raw=False)[:4]:
        adm = _admissible(mid, cur)
        if adm['ok']:
            continue
        zh = get_metric(mid)['zh_name']
        where = []
        for k in others:
            try:
                idx = sample_index(k)
                if not _admissible(mid, idx)['ok']:
                    continue
                if here_codes and not {c['code'] for c in _find_companies(q, idx)} >= here_codes:
                    continue
                where.append(k)
            except Exception:  # noqa: BLE001
                continue
        alts = [a for a in adm.get('alternatives') or [] if _admissible(a, cur)['ok']]
        out['issues'].append({'kind': 'metric_unavailable', 'metric': mid, 'message': adm['message'] or f'当前数据集算不了{zh}',
                              'alternatives': [get_metric(a)['zh_name'] for a in alts], 'samples': where[:5]})
        if elsewhere:
            continue
        for k in where[:2]:
            out['actions'].append({'type': 'switch_sample', 'sample': k, 'question': q,
                                   'label': f'切换到「{titles.get(k, k)}」（能算{zh}）', 'reason': ''})
        spec = get_metric(mid)
        said = next((a for a in sorted([spec['zh_name'], *(spec.get('aliases') or [])], key=len, reverse=True)
                     if a and a.lower() in q.lower()), None)
        for a in alts[:2]:
            if said:
                fixed = re.sub(re.escape(said), get_metric(a)['zh_name'], q, count=1, flags=re.IGNORECASE)
                out['actions'].append({'type': 'ask', 'question': fixed, 'label': f'改看{get_metric(a)["zh_name"]}'})

    # 4. 当前数据集里有什么（方便改问法）
    if out['issues']:
        out['current'] = {'title': titles.get(sample, sample), 'years': [have[0], have[-1]] if have else [],
                          'companies': [c['name'] for c in cur['companies'][:8]],
                          'company_count': len(cur['companies'])}
        out['actions'].append({'type': 'import', 'label': '导入其它行业或公司的数据'})
    # 去重
    uniq, seen_keys = [], set()
    for a in out['actions']:
        key = (a['type'], a.get('sample'), a.get('question'))
        if key not in seen_keys:
            seen_keys.add(key)
            uniq.append(a)
    out['actions'] = uniq
    return out


# 常见的口语行业说法 → 数据集里的行业名片段
_INDUSTRY_SYNONYMS = {
    '白酒': ['酒'], '酒类': ['酒'], '啤酒': ['酒', '饮料'], '饮品': ['饮料'], '茶': ['精制茶'],
    '制药': ['医药'], '药企': ['医药'], '医药股': ['医药'], '药': ['医药'],
    '芯片': ['半导体'], '集成电路': ['半导体'],
    '车企': ['汽车'], '新能源车': ['汽车'], '电动车': ['汽车'],
    '银行股': ['银行'], '餐厅': ['餐饮'], '连锁餐饮': ['餐饮'], '电网': ['电力'], '公用事业': ['电力'],
}


def search(query: str, *, titles: dict[str, str] | None = None, limit: int = 12) -> dict[str, Any]:
    """按公司名、别名、代码或行业名找数据集，给“想研究强生，但不知道它在哪个行业”的用户用。

    返回 ``{'companies': [...], 'samples': [...]}``；公司按匹配程度排序（完全相同 > 开头相同 > 包含）。
    """
    titles = titles or {}
    q = (query or '').strip()
    if not q:
        return {'companies': [], 'samples': []}
    low = q.lower()
    hits: list[tuple[int, dict[str, Any]]] = []
    sample_hits: list[dict[str, Any]] = []
    for key in active_samples():
        try:
            idx = sample_index(key)
        except Exception:  # noqa: BLE001 —— 单个数据集读不了不影响搜索
            continue
        years = idx['years']
        for c in idx['companies']:
            texts = [c['name'], c['code'], *(t for t, _ in c['terms'])]
            best = None
            for t in texts:
                tl = (t or '').lower()
                if not tl:
                    continue
                rank = 0 if tl == low else 1 if tl.startswith(low) else 2 if low in tl else None
                if rank is not None and (best is None or rank < best):
                    best = rank
            if best is None:
                continue
            ticker = next((t for t, exact in c['terms'] if exact and not t.isdigit()), None)
            hits.append((best, {'code': c['code'], 'name': c['name'], 'ticker': ticker, 'sample': key,
                                'sample_title': titles.get(key, key), 'company_count': len(idx['companies']),
                                'years': [years[0], years[-1]] if years else []}))
        wanted = [low, *_INDUSTRY_SYNONYMS.get(low, [])]
        hay = [titles.get(key, key).lower(), *(i.lower() for i in idx.get('industries') or [])]
        if any(w in h for w in wanted for h in hay):
            sample_hits.append({'sample': key, 'title': titles.get(key, key), 'company_count': len(idx['companies'])})
    # 同样匹配时，单一市场的数据集排在跨市场组合（xm_）前面，再按公司多少（同业对比更有意义）
    hits.sort(key=lambda x: (x[0], x[1]['sample'].startswith('xm_'), -x[1]['company_count'], len(x[1]['name'])))
    samples = sorted(sample_hits, key=lambda x: (x['sample'].startswith('xm_'), -x['company_count']))
    return {'companies': [h for _, h in hits[:limit]], 'samples': samples[:6]}


def warm_all() -> None:
    """后台预热所有数据集的索引（启动时调用，失败忽略）。"""
    for key in active_samples():
        try:
            sample_index(key)
        except Exception:  # noqa: BLE001
            pass
