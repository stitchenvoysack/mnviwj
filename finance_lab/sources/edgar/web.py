# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Web-facing helpers for EDGAR samples: catalog entries, example questions."""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
from typing import Any

from ...samples import SAMPLES, sample_metadata
from .build import sample_key
from .industry import SIC_INDUSTRIES, industry_label, statement_template


def is_edgar_sample(key: str) -> bool:
    """按需构建的样本（美股 EDGAR 行业或 A 股自选组合），示例问题按数据生成。"""
    return key.startswith(('us_sic', 'cn_', 'kr_', 'jp_', 'xm_'))


def catalog_entry(key: str) -> dict[str, str]:
    meta = sample_metadata(key)
    s = meta.get('exclusions_summary') or {}
    years = meta.get('report_periods') or []
    if key.startswith('cn_') and meta.get('csrc_code'):
        desc = (f"东方财富年报三大表，证监会行业 {meta['csrc_code']}，{s.get('member_count', '?')} 家公司"
                f"（候选 {s.get('listed_count', '?')} 只中按规则选出），金额单位元")
        market = 'cn'
    elif key.startswith('cn_'):
        desc = (f"东方财富年报三大表，{s.get('member_count', '?')} 家公司（输入 {s.get('listed_count', '?')} 个代码），金额单位元")
        market = 'cn'
    elif key.startswith('kr_'):
        desc = (f"OpenDART 事业报告合并报表，{s.get('member_count', '?')} 家公司"
                f"（KRX 业种 {s.get('listed_count', '?')} 家中按规则选出），金额单位韩元")
        market = 'kr'
    elif key.startswith('xm_'):
        cur = sorted(set((meta.get('company_currency') or {}).values()))
        desc = (f"跨市场组合，{s.get('member_count', '?')} 家公司，金额保留原币（{'、'.join(cur)}），"
                "不做汇率换算，跨币种只比较比率与增速")
        market = 'xm'
    elif key.startswith('jp_'):
        desc = (f"EDINET 有价证券报告书，{s.get('member_count', '?')} 家公司"
                f"（{s.get('listed_count', '?')} 家候选中按规则选出），金额单位日元")
        market = 'jp'
    else:
        desc = (f"SEC EDGAR 10-K 原始披露值，{s.get('member_count', '?')} 家公司"
                f"（{s.get('listed_count', '?')} 家申报者中按规则选出），金额单位美元")
        market = 'us'
    return {
        'key': key,
        'title': meta.get('title') or key,
        'description': desc,
        'market': market,
        'custom': key.startswith('cn_') and not meta.get('csrc_code'),
        'built_at': meta.get('selection_as_of') or '',
        'period_from': years[0] if years else '',
        'period_to': years[-1] if years else '',
    }


def _dec(s: str) -> Decimal | None:
    try:
        return Decimal(s) if s else None
    except InvalidOperation:
        return None


_EXAMPLES_CACHE: dict[str, tuple[tuple, list[dict[str, str]]]] = {}


def examples_for(key: str) -> list[dict[str, str]]:
    """示例问题（按文件签名缓存；样本重建后自动失效）。"""
    _, path, _ = SAMPLES[key]
    st, mt = path.stat(), path.with_suffix('.json').stat()
    sig = (st.st_mtime_ns, st.st_size, mt.st_mtime_ns, mt.st_size)
    hit = _EXAMPLES_CACHE.get(key)
    if hit and hit[0] == sig:
        return [dict(x) for x in hit[1]]
    out = _examples_for(key)
    _EXAMPLES_CACHE[key] = (sig, out)
    return [dict(x) for x in out]


def _examples_for(key: str) -> list[dict[str, str]]:
    """Example questions in phrasings the rule parser is verified to handle (see tests/test_g1_edgar.py)."""
    meta = sample_metadata(key)
    _, path, _ = SAMPLES[key]
    rows = list(csv.DictReader(path.open(encoding='utf-8')))
    if not rows:
        return []
    years = sorted({int(r['year']) for r in rows})
    y = years[-1]
    last = [r for r in rows if int(r['year']) == y]
    members = {m['code']: m for m in meta.get('members') or []}

    def short(code: str) -> str:
        m = members.get(code) or {}
        aliases = m.get('aliases') or []
        name = aliases[0] if aliases else code.removesuffix('.US')
        # 英文名后接年份时留空格，便于阅读（规则解析对空格不敏感）
        return f'{name} ' if name[-1:].isascii() else name

    def gm(r: dict) -> Decimal | None:
        rev, cost = _dec(r['revenue']), _dec(r['cost_of_revenue'])
        if rev and cost is not None and rev > 0:
            return 100 * (rev - cost) / rev
        return None

    by_rev = sorted(last, key=lambda r: _dec(r['revenue']) or Decimal(0), reverse=True)
    lead = by_rev[0]
    second = by_rev[1] if len(by_rev) > 1 else lead
    template = meta.get('statement_template') or 'general'
    out: list[dict[str, str]] = []
    if template == 'general':
        with_gm = [r for r in by_rev if gm(r) is not None]
        if with_gm:
            out.append({'task': 'peer_compare', 'question': f'{y}年{short(with_gm[0]["code"]).strip()}的毛利率在同业中处于什么分位'})
    out.append({'task': 'peer_compare', 'question': f'{y}年{short(second["code"]).strip()}的资产负债率在同业中排第几'})
    out.append({'task': 'company_lookup', 'question': f'{short(lead["code"])}{years[0]}到{y}年净利率和资产负债率'})
    if len(years) >= 2:
        out.append({'task': 'dupont', 'question': f'对{short(lead["code"]).strip()}做{y - 1}到{y}年杜邦分解'})
    if template == 'general':
        gms = sorted(g for g in (gm(r) for r in last) if g is not None)
        if gms:
            med = gms[len(gms) // 2]
            th = max(5, int(med // 5) * 5)
            out.append({'task': 'screen', 'question': f'筛选{y}年毛利率高于{th}%的公司'})
    if len(years) >= 3:
        if template == 'general':
            out.append({'task': 'compare', 'question': f'{years[-3]}年应收比营收增速快，次年ROA更容易下降吗'})
        else:
            # 银行、保险没有经营性应收账款（G1-B 适用性），改用营收增速分组
            out.append({'task': 'compare', 'question': f'{years[-3]}年营收增速高于10%的公司，次年ROA更容易下降吗'})
    return out


def industry_options() -> list[dict[str, Any]]:
    built = {k for k in SAMPLES if is_edgar_sample(k)}
    from ..storage_info import storage_report

    sizes = {it['key']: it for it in storage_report()['items']}
    return [
        {
            'sic': sic,
            'label': industry_label(sic),
            'zh': info['zh'],
            'template': statement_template(sic),
            'sample': sample_key(sic),
            'built': sample_key(sic) in built,
            'storage': sizes.get(sample_key(sic)),
        }
        for sic, info in SIC_INDUSTRIES.items()
    ]
