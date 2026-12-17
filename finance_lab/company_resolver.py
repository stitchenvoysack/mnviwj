# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Programmatic company mention resolver and metric extractor for Q3a & M2."""
from __future__ import annotations

import re
from typing import Any

from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id
from .sources.edgar.names import US_ZH_ALIASES, aliases_for

_GENERIC_INDUSTRY_AND_UI_STOPWORDS = frozenset(
    {
        '制造', '制造业', '白酒', '白酒样本', '啤酒', '其他酒类', '软饮料', '饮料', '精制茶',
        '酒饮料和精制茶制造业', '酒、饮料和精制茶制造业', '食品', '行业', '同行业', '全行业',
        '样本', '公司', '企业', '上市公司', '财报', '财务', '资产', '负债', '利润', '现金流',
        '年报', '公开年报', '指标', '营收', '收入', '净利润', '营业收入', '应收账款', '存货',
    }
)

_COMPANY_SUFFIXES = (
    '股份有限公司',
    '有限责任公司',
    '有限公司',
    '控股集团',
    '实业集团',
    '股份有限公司',
    '股份',
    '集团',
    '控股',
    '实业',
)

# Canonical short aliases & common shorthands mapped to stock codes (for C15 & known samples).
KNOWN_COMPANY_ALIASES: dict[str, tuple[str, ...]] = {
    '600519': ('贵州茅台', '茅台'),
    '600809': ('山西汾酒', '汾酒'),
    '600600': ('青岛啤酒', '青啤'),
    '000858': ('五粮液',),
    '000568': ('泸州老窖', '老窖'),
    '002304': ('洋河股份', '洋河'),
    '000596': ('古井贡酒', '古井贡'),
    '603369': ('今世缘',),
    '600702': ('舍得酒业', '舍得'),
    '000799': ('酒鬼酒',),
    '600779': ('水井坊',),
    '603589': ('口子窖',),
    '603198': ('迎驾贡酒', '迎驾'),
    '603919': ('金徽酒', '金徽'),
    '600197': ('伊力特',),
    '600559': ('老白干酒', '老白干'),
    '002461': ('珠江啤酒', '珠啤'),
    '000729': ('燕京啤酒', '燕京'),
    '600132': ('重庆啤酒', '重啤'),
    '600573': ('惠泉啤酒', '惠泉'),
    '000929': ('兰州黄河',),
    '000869': ('张裕A', '张裕'),
    '002568': ('百润股份', '百润'),
    '600059': ('古越龙山',),
    '600616': ('金枫酒业', '金枫'),
    '601579': ('会稽山',),
    '603779': ('威龙股份', '威龙'),
    '603711': ('香飘飘',),
    '000848': ('承德露露', '露露'),
    '600300': ('维维股份', '维维'),
    '600737': ('中粮糖业',),
    '002515': ('金字火腿',),
    '600199': ('金种子酒', '金种子'),
    '000995': ('皇台酒业', '皇台'),
    '002646': ('天佑德酒', '天佑德'),
    '600238': ('椰岛',),
}



def _market_aliases() -> dict[str, tuple[str, ...]]:
    """G3-4：日韩公司的中文名与简称（组内维护的 samples/names/{jp,kr}.json），规则路径与模型路径同样认得“丰田”“现代”。

    键换成样本里的代码：日本 5 位 EDINET 代码 72030 → 7203.JP，韩国 6 位 → 005380.KR。"""
    global _MARKET_ALIASES
    if _MARKET_ALIASES is None:
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / 'samples' / 'names'
        out: dict[str, tuple[str, ...]] = {}
        for market, conv in (('jp', lambda k: f'{k[:4]}.JP'), ('kr', lambda k: f'{k}.KR')):
            p = root / f'{market}.json'
            try:
                companies = json.loads(p.read_text(encoding='utf-8')).get('companies', {}) if p.is_file() else {}
            except (OSError, ValueError):
                companies = {}
            for key, entry in companies.items():
                terms = [entry.get('zh'), *(entry.get('aliases') or [])]
                out[conv(str(key))] = tuple(t for t in terms if isinstance(t, str) and t.strip())
        _MARKET_ALIASES = out
    return _MARKET_ALIASES


_MARKET_ALIASES: dict[str, tuple[str, ...]] | None = None
_COMMON_WORD_GUARDS: dict[str, tuple[str, ...]] = {
    '现代': ('现代化', '现代性', '现代企业', '现代服务', '现代农业', '现代物流'),
    '日产': ('日产量', '日产能'),
}


def _strip_suffix_stems(name: str) -> list[str]:
    stems: list[str] = []
    cur = name.strip()
    if cur:
        stems.append(cur)
    changed = True
    while changed:
        changed = False
        for suf in _COMPANY_SUFFIXES:
            if cur.endswith(suf) and len(cur) - len(suf) >= 2:
                cur = cur[: -len(suf)]
                stems.append(cur)
                changed = True
                break
    return stems


_STEP3_EXCLUDED_PREFIXES = frozenset(
    {
        '本', '该', '这', '这些', '那', '哪些', '哪家', '哪几家', '有哪些', '哪个',
        '全部', '所有', '其他', '某些', '部分', '一些', '一家', '几家', '各', '什么',
        '样本', '两组', '对比', '比较', '行业', '同行业', '全行业', '上市', '非金融', '目标',
    }
)


def _is_ticker(code: str) -> bool:
    """US ticker codes are letters (optionally with '-'), A-share codes are digits."""
    return bool(re.fullmatch(r'[A-Z][A-Z\-]{0,5}', code or ''))


def _with_lists(res: dict[str, Any], *, companies: list[dict] | None = None,
                ambiguous_terms: list[str] | None = None) -> dict[str, Any]:
    """G2-12：在原有 status 之外给出统一的多公司结果。

    - ``companies``：问句中提到的、各自唯一确定的公司（按出现顺序）。单家时为 [该公司]。
    - ``ambiguous_terms``：对应多家公司的名称（真歧义）。
    - ``multiple``：提到了 2 家及以上、且没有歧义名称。此时 status 仍为 'ambiguous'（兼容旧调用方），
      调用方据此走多公司对比，而不是追问“选哪一家”。
    """
    if companies is None:
        companies = [res['company']] if res.get('status') == 'resolved' and res.get('company') else []
    res['companies'] = companies
    res['ambiguous_terms'] = ambiguous_terms or []
    res['multiple'] = len(companies) >= 2 and not res['ambiguous_terms']
    return res


def resolve_company_mentions(text: str, companies: list[dict] | None) -> dict[str, Any]:
    """Deterministically resolve stock code / full name / unique short name against snapshot companies."""
    comp_list = [dict(c) for c in (companies or []) if isinstance(c, dict) and c.get('code')]
    norm_lower = (text or '').strip().lower()
    if not norm_lower:
        return _with_lists({'status': 'none', 'company': None, 'candidates': [], 'matched_term': None})

    by_code: dict[str, dict] = {str(c['code']).strip(): c for c in comp_list}

    # 1. Exact stock code matches (avoid matching 4-digit years; snapshot codes are 3 or 6 chars).
    #    US tickers: one- or two-letter tickers (F, C, GM) must appear in upper case in the original text.
    code_hits: list[tuple[str, str]] = []
    raw_text = text or ''
    for code in sorted(by_code):
        if _is_ticker(code) and len(code) <= 2:
            hit = re.search(rf'(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])', raw_text)
        else:
            hit = re.search(rf'(?<![\da-z]){re.escape(code.lower())}(?![\da-z])', norm_lower)
        if hit:
            code_hits.append((code, code))

    if len(code_hits) == 1:
        hit_code, term = code_hits[0]
        return _with_lists({'status': 'resolved', 'company': by_code[hit_code], 'candidates': [by_code[hit_code]], 'matched_term': term})
    if len(code_hits) > 1:
        # 直接写出的多个代码互不歧义：是“提到了多家公司”，不是“一个名称匹配多家”
        cands = [by_code[c] for c, _ in code_hits]
        return _with_lists({'status': 'ambiguous', 'company': None, 'candidates': cands,
                            'matched_term': ','.join(c for c, _ in code_hits)}, companies=cands)

    # 2. Build term -> set[code] index scoped to current snapshot's companies.
    term_to_codes: dict[str, set[str]] = {}
    for code, comp in by_code.items():
        name = str(comp.get('name') or '').strip()
        cand_terms: list[str] = []
        if name:
            cand_terms.extend(_strip_suffix_stems(name))
            # “福特汽车（Ford Motor）”：中文名与英文名分别可识别
            m_paren = re.match(r'^(.+?)（(.+)）$', name)
            if m_paren:
                cand_terms.extend([m_paren.group(1), m_paren.group(2)])
        cand_terms.extend(KNOWN_COMPANY_ALIASES.get(code, ()))
        if code.endswith(('.JP', '.KR')):
            cand_terms.extend(_market_aliases().get(code, ()))
        if _is_ticker(code):
            en = re.match(r'^.+?（(.+)）$', name)
            cand_terms.extend(aliases_for(code, en.group(1) if en else name))
        for term in cand_terms:
            t_low = term.strip().lower()
            if len(t_low) < 2 or t_low in _GENERIC_INDUSTRY_AND_UI_STOPWORDS:
                continue
            term_to_codes.setdefault(t_low, set()).add(code)

    # Sort terms longest-first so "贵州茅台" suppresses sub-token "茅台" on the same span.
    matches: list[tuple[int, int, str, set[str]]] = []
    occupied: list[tuple[int, int]] = []
    for term_low in sorted(term_to_codes, key=lambda s: (-len(s), s)):
        for m in re.finditer(re.escape(term_low), norm_lower):
            s_idx, e_idx = m.span()
            if any(not (e_idx <= os or s_idx >= oe) for os, oe in occupied):
                continue
            # Guard: do not match full industry label substring like "制造业" as "制造".
            surrounding = norm_lower[s_idx : min(len(norm_lower), e_idx + 1)]
            if term_low == '制造' and surrounding.startswith('制造业'):
                continue
            # 日韩简称与常用词重合：“现代化”“日产量”不是公司
            if any(norm_lower.startswith(w, s_idx) for w in _COMMON_WORD_GUARDS.get(term_low, ())):
                continue
            occupied.append((s_idx, e_idx))
            matches.append((s_idx, e_idx, term_low, term_to_codes[term_low]))

    matched_codes: list[str] = []
    matched_terms: list[str] = []
    for _, _, term_low, codes in sorted(matches):
        matched_terms.append(term_low)
        for c in sorted(codes):
            if c not in matched_codes:
                matched_codes.append(c)

    if len(matched_codes) == 1:
        c = by_code[matched_codes[0]]
        return _with_lists({'status': 'resolved', 'company': c, 'candidates': [c], 'matched_term': matched_terms[0]})
    if len(matched_codes) > 1:
        cands = [by_code[c] for c in matched_codes]
        # 区分两种情况：每个提到的名称都只对应一家（= 提到了多家公司），或某个名称对应多家（= 真歧义）
        amb_terms = sorted({term_low for _, _, term_low, codes in matches if len(codes) > 1})
        distinct: list[dict] = []
        if not amb_terms:
            for _, _, _term, codes in sorted(matches):
                code = next(iter(codes))
                if all(d['code'] != code for d in distinct):
                    distinct.append(by_code[code])
        return _with_lists({'status': 'ambiguous', 'company': None, 'candidates': cands, 'matched_term': '、'.join(matched_terms)},
                           companies=distinct, ambiguous_terms=amb_terms)

    # 3. Check explicit ambiguous pattern in snapshot (e.g. "<partial_stem>公司/企业" matching >=2 companies).
    amb_hits: set[str] = set()
    amb_term = None
    for m in re.finditer(r'([\u4e00-\u9fff]{2,4}?)(?:公司|企业)', text or ''):
        stem = m.group(1).strip()
        if not stem or stem in _STEP3_EXCLUDED_PREFIXES or stem.endswith(('的', '和', '与', '或', '中', '里')):
            continue
        hits = {c for c, comp in by_code.items() if stem in str(comp.get('name') or '')}
        if len(hits) >= 2:
            amb_hits |= hits
            amb_term = stem
            break
    if len(amb_hits) >= 2:
        cands = [by_code[c] for c in sorted(amb_hits)]
        return _with_lists({'status': 'ambiguous', 'company': None, 'candidates': cands, 'matched_term': amb_term},
                           companies=[], ambiguous_terms=[amb_term] if amb_term else [])

    # 4. Check known companies outside the active snapshot (prevents silently rewriting single-company queries!).
    for us_code, us_aliases in US_ZH_ALIASES.items():
        if us_code in by_code:
            continue
        for alias in us_aliases:
            if len(alias) >= 2 and not alias.isascii() and alias in (text or ''):
                return _with_lists({'status': 'not_in_snapshot', 'company': None, 'candidates': [], 'matched_term': alias, 'target_code': us_code})
    # 日韩公司只用中文正式名判断（“现代”“日产”等简称是常用词，不据此判定为样本外公司）
    for mk_code, mk_terms in _market_aliases().items():
        if mk_code in by_code or not mk_terms:
            continue
        zh = mk_terms[0]
        if len(zh) >= 2 and not zh.isascii() and zh in (text or ''):
            return _with_lists({'status': 'not_in_snapshot', 'company': None, 'candidates': [], 'matched_term': zh, 'target_code': mk_code})
    for known_code, aliases in KNOWN_COMPANY_ALIASES.items():
        if known_code in by_code:
            continue
        if re.search(rf'(?<![\da-z]){re.escape(known_code)}(?![\da-z])', norm_lower):
            return _with_lists({'status': 'not_in_snapshot', 'company': None, 'candidates': [], 'matched_term': aliases[0], 'target_code': known_code})
        for alias in aliases:
            if len(alias) >= 2 and alias.lower() in norm_lower:
                return _with_lists({'status': 'not_in_snapshot', 'company': None, 'candidates': [], 'matched_term': alias, 'target_code': known_code})

    return _with_lists({'status': 'none', 'company': None, 'candidates': [], 'matched_term': None})


_EXTRA_COMPARE_METRIC_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r'应收.{0,6}(?:比|较|减|超过|高于|快于).{0,6}营收.{0,8}(?:多涨|多长|高|快|增速差|差)'), 'ar_minus_revenue_growth_pp'),
    (re.compile(r'连续三年.*?(?:营收|营业收入).*?增长'), 'revenue_3y_consecutive_growth'),
    (re.compile(r'经营(?:性|活动)?现金流\s*(?:/|除以|占|比)\s*(?:营业收入|营收)'), 'operating_cash_flow_to_revenue_pct'),
)


def extract_mentioned_metrics(text: str, *, include_raw: bool = True) -> list[str]:
    """Extract canonical metric_ids mentioned in text, longest-alias-first without span overlaps."""
    return list(dict.fromkeys(mid for _, _, mid in metric_spans(text, include_raw=include_raw)))


def metric_spans(text: str, *, include_raw: bool = True) -> list[tuple[int, int, str]]:
    """文中各指标的位置 ``(start, end, metric_id)``，按出现先后；位置以去掉首尾空白后的文本为准。"""
    norm = (text or '').strip()
    if not norm:
        return []
    low = norm.lower()

    candidates: list[tuple[str, str]] = []
    for mid, spec in INDICATOR_DICTIONARY.items():
        if not include_raw and spec.get('kind') == 'raw':
            continue
        names = [spec['zh_name'], *(spec.get('aliases') or []), mid]
        for alias in names:
            al = str(alias).strip()
            if not al:
                continue
            candidates.append((al.lower(), canonical_metric_id(mid)))

    # G1-B 口语说法（如“回款”“利润含金量”）与正式别名一起按长度竞争
    from .semantics import COLLOQUIAL_METRIC_PHRASES

    for phrase, mid in COLLOQUIAL_METRIC_PHRASES.items():
        if include_raw or INDICATOR_DICTIONARY[mid].get('kind') != 'raw':
            candidates.append((phrase.lower(), canonical_metric_id(mid)))

    # Longest phrase first; prefer derived metrics over raw fields on equal length.
    candidates.sort(
        key=lambda item: (
            -len(item[0]),
            1 if INDICATOR_DICTIONARY[item[1]].get('kind') == 'raw' else 0,
            item[1],
        )
    )

    occupied: list[tuple[int, int]] = []
    hits: list[tuple[int, int, str]] = []

    for pat, metric_id in _EXTRA_COMPARE_METRIC_PATTERNS:
        for m in pat.finditer(low):
            s_idx, e_idx = m.span()
            if any(not (e_idx <= os or s_idx >= oe) for os, oe in occupied):
                continue
            occupied.append((s_idx, e_idx))
            hits.append((s_idx, e_idx, metric_id))

    for alias_low, metric_id in candidates:
        if len(alias_low) <= 1:
            continue
        is_ascii = alias_low.isascii() and bool(re.search(r'[a-z0-9]', alias_low))
        pat_str = rf'(?<![a-z0-9_]){re.escape(alias_low)}(?![a-z0-9_])' if is_ascii else re.escape(alias_low)
        for m in re.finditer(pat_str, low):
            s_idx, e_idx = m.span()
            if any(not (e_idx <= os or s_idx >= oe) for os, oe in occupied):
                continue
            occupied.append((s_idx, e_idx))
            hits.append((s_idx, e_idx, metric_id))

    return sorted(hits, key=lambda x: x[0])
