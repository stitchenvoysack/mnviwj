# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B4-R3：走势、公司比较、同业位置和区间变化按期间参数计算。

年度水平值（且没有截止日）换回原有的按年份参数，交给原操作计算，结果与旧计划完全相同，只多记一份期间说明；
季度、年度变化率等都走统一期间取值（period_values.py）。输出里每个期间都带 key（2025Q2）和 label
（2025 财年第二季度），下游文字、图表与核对都用 label，不再拼“某某年”。
"""
from __future__ import annotations

from fractions import Fraction
from typing import Any

from ..dictionary import canonical_metric_id, get_metric
from ..periods import normalize_period, normalize_transform, parse_key
from ..period_values import PeriodEngine, describe_period, metric_kind, point_dict
from .. import kernels as K
from .. import semantics as _sem


def _norm(a: dict, mids: list[str]) -> tuple[dict, dict]:
    freq = a['period']['frequency']
    period = normalize_period(a['period'], kinds={metric_kind(m, freq) for m in mids})
    transform = normalize_transform(a.get('transform'), period=period, unit=get_metric(mids[0])['unit'])
    return period, transform


def _legacy(period: dict, transform: dict) -> bool:
    return period['frequency'] == 'annual' and transform['type'] == 'level' and not period.get('as_of')


def _engine(r, period: dict, transform: dict, mid: str) -> PeriodEngine:
    from .engine import OPS_VERSION
    return PeriodEngine(r.panel, period, transform, mid, use_available_at=r.version == OPS_VERSION)


def _years(r, period: dict, codes: list[str], mid: str) -> list[int]:
    eng = _engine(r, period, {'type': 'level'}, mid)
    return [int(k) for k in eng.keys(codes)]


def _signals(r, zh: str, pts: list[dict], mid: str) -> list[dict]:
    from .engine import HIGH_MISSING_SHARE, _signal
    avail = [p for p in pts if p['value'] is not None]
    sig = []
    if not avail:
        sig.append(_signal('target_missing', f'{zh}在所选期间都无法计算', metric=mid))
    elif len(avail) == 1 and len(pts) > 1:
        sig.append(_signal('single_point', f'{zh}只有 1 个可用期间，无法判断趋势', metric=mid))
    if avail and len(pts) - len(avail) and Fraction(len(pts) - len(avail), len(pts)) > HIGH_MISSING_SHARE:
        sig.append(_signal('high_missing', f'{zh}缺失 {len(pts) - len(avail)}/{len(pts)} 期', metric=mid))
    return sig


def _no_period(r, eng, period: dict, transform: dict, mid: str, a: dict, *, basis: str) -> tuple[dict, list]:
    from .engine import _signal
    why = (f'截至 {period["as_of"]} ' if period.get('as_of') else '') + '所选范围内还没有已披露的期间'
    out = {'metric_id': mid, 'zh_name': eng.zh, 'base_zh': get_metric(mid)['zh_name'], 'unit': eng.unit,
           'year': None, 'key': None, 'label': None, 'period': describe_period(period, transform), 'basis': basis,
           'order': a.get('order') or _sem.default_rank_order(mid), 'order_default': 'order' not in a,
           'n': 0, 'excluded': {}, 'members': [], 'no_period': why}
    if a.get('target'):
        out['target'] = {'code': a['target'], 'name': r.nm(a['target']), 'available': False, 'reason': why}
    return out, [_signal('insufficient_periods', why)]


def series(r, a: dict) -> tuple[dict, list]:
    from .engine import num
    code = a['company']
    mids = [canonical_metric_id(m) for m in a['metrics']]
    period, transform = _norm(a, mids)
    if _legacy(period, transform):
        out, sig = r.op_series({'company': code, 'metrics': mids, 'years': _years(r, period, [code], mids[0])})
        return {**out, 'period': describe_period(period, transform, 'annual')}, sig
    metrics_out, sig, keys = [], [], None
    for mid in mids:
        eng = _engine(r, period, transform, mid)
        keys = keys or eng.keys([code])
        pts = [point_dict(eng, k, *eng.value(code, k), num) for k in keys]
        metrics_out.append({'metric_id': mid, 'zh_name': eng.zh, 'base_zh': get_metric(mid)['zh_name'], 'unit': eng.unit,
                            'points': pts, 'available_n': sum(p['value'] is not None for p in pts)})
        sig += _signals(r, f'{r.nm(code)}的{eng.zh}', pts, mid)
    return {'company': code, 'name': r.nm(code), 'period': describe_period(period, transform), 'keys': keys,
            'metrics': metrics_out}, sig


def company_compare(r, a: dict) -> tuple[dict, list]:
    from .engine import _signal, num
    from ..tasks.ranking import rank_metric_items
    codes = list(a['companies'])
    mids = [canonical_metric_id(m) for m in a['metrics']]
    period, transform = _norm(a, mids)
    if _legacy(period, transform):
        out, sig = r.op_company_compare({'companies': codes, 'metrics': mids,
                                         'years': _years(r, period, codes, mids[0])})
        return {**out, 'period': describe_period(period, transform, 'annual')}, sig
    sig: list[dict] = []
    metrics_out, keys = [], None
    for mid in mids:
        eng = _engine(r, period, transform, mid)
        keys = keys or eng.keys(codes)
        order = _sem.default_rank_order(mid)
        by_period, missing = [], []
        for k in keys:
            items, miss, detail = [], [], {}
            for c in codes:
                v, base = eng.value(c, k)
                p = point_dict(eng, k, v, base, num)
                if v.value is None:
                    miss.append({'code': c, 'name': r.nm(c), 'reason': v.reason})
                    missing.append(f'{r.nm(c)} {eng.label(k)}')
                else:
                    items.append({'code': c, 'name': r.nm(c), 'value_frac': v.value})
                    detail[c] = {x: p[x] for x in ('start', 'end', 'filed', 'method', 'evidence', 'base') if x in p}
            ranked = rank_metric_items(items, order=order)
            y, q = parse_key(k, eng.freq)
            entry: dict[str, Any] = {
                'key': k, 'label': eng.label(k), 'fiscal_year': y, **({'quarter': q} if q else {}),
                'n': len(ranked), 'missing': miss,
                'rows': [{'code': x['code'], 'name': x['name'], 'value': num(x['value_frac']), 'rank': x['rank'],
                          'tie_count': x['tie_count'], **detail[x['code']]} for x in ranked]}
            if len(ranked) >= 2:
                by_val = sorted(ranked, key=lambda x: (-x['value_frac'], codes.index(x['code'])))
                hi, lo = by_val[0], by_val[-1]
                entry['highest'] = {'code': hi['code'], 'name': hi['name'], 'value': num(hi['value_frac'])}
                entry['lowest'] = {'code': lo['code'], 'name': lo['name'], 'value': num(lo['value_frac'])}
                entry['spread'] = num(hi['value_frac'] - lo['value_frac'])
                entry['all_equal'] = hi['value_frac'] == lo['value_frac']
            by_period.append(entry)
        metrics_out.append({'metric_id': mid, 'zh_name': eng.zh, 'base_zh': get_metric(mid)['zh_name'], 'unit': eng.unit,
                            'order': order, 'direction': _sem.direction_of(mid), 'by_period': by_period})
        if missing:
            sig.append(_signal('target_missing', f'{eng.zh}无法计算：{"、".join(missing[:6])}'
                                                 + ('等' if len(missing) > 6 else ''), metric=mid))
    return {'companies': [{'code': c, 'name': r.nm(c)} for c in codes], 'period': describe_period(period, transform),
            'keys': keys, 'metrics': metrics_out}, sig


def cross_section(r, a: dict) -> tuple[dict, list]:
    from .engine import HIGH_MISSING_SHARE, OUTLIER_PCT, SMALL_SAMPLE_N, _signal, num
    mid = canonical_metric_id(a['metric'])
    period, transform = _norm(a, [mid])
    eng = _engine(r, period, transform, mid)
    target = a.get('target')
    year_hint = max(r.panel.years)
    if period['range']['type'] != 'latest':
        year_hint = parse_key((period['range'].get('periods') or [period['range'].get('start')])[0], eng.freq)[0]
    if _legacy(period, transform):
        legacy = {k: v for k, v in a.items() if k not in ('period', 'transform')}
        codes0, basis0 = r.peer_codes(a.get('peers'), year_hint)
        keys0 = eng.keys(sorted(set(codes0 + ([target] if target else []))))
        if not keys0:
            return _no_period(r, eng, period, transform, mid, a, basis=basis0)
        key = keys0[-1]
        out, sig = r.op_cross_section({**legacy, 'year': int(key)})
        return {**out, 'period': describe_period(period, transform, 'annual'), 'key': key, 'label': eng.label(key)}, sig
    codes, basis = r.peer_codes(a.get('peers'), year_hint if year_hint in r.panel.years else max(r.panel.years))
    if target and target not in codes:
        codes = sorted(codes + [target])
    keys = eng.keys(codes)
    if not keys:  # B7 审阅 07：截止日前还没有任何已披露的期间
        return _no_period(r, eng, period, transform, mid, a, basis=basis)
    key = keys[-1] if period['range']['type'] == 'latest' else keys[0]
    vals = {c: eng.value(c, key) for c in codes}
    excluded: dict[str, str] = {}
    order = a.get('order') or _sem.default_rank_order(mid)
    cs = K.cross_section([(c, r.nm(c)) for c in codes], lambda c, m, y: (vals[c][0].value, vals[c][0].reason), mid,
                         parse_key(key, eng.freq)[0], order, excluded=excluded)
    ranked = cs['ranked']
    out: dict[str, Any] = {
        'metric_id': mid, 'zh_name': eng.zh, 'base_zh': get_metric(mid)['zh_name'], 'unit': eng.unit,
        'year': parse_key(key, eng.freq)[0], 'key': key, 'label': eng.label(key),
        'period': describe_period(period, transform), 'basis': basis, 'order': order, 'order_default': 'order' not in a,
        'n': len(ranked), 'excluded': excluded,
        'members': [{'code': x['code'], 'name': x['name'], 'value': num(x['value_frac']), 'rank': x['rank'],
                     'tie_count': x['tie_count'], 'percentile': num(x['percentile_frac']),
                     **{k: v for k, v in point_dict(eng, key, *vals[x['code']], num).items()
                        if k in ('start', 'end', 'filed', 'method', 'evidence', 'base')}} for x in ranked],
    }
    sig = []
    q = cs['quantiles']
    if ranked:
        out['stats'] = {k: num(v) for k, v in q.items()}
    if len(ranked) < SMALL_SAMPLE_N:
        sig.append(_signal('small_sample', f'有效样本只有 {len(ranked)} 家', n=len(ranked)))
    total = len(ranked) + len(excluded)
    if total and Fraction(len(excluded), total) > HIGH_MISSING_SHARE:
        sig.append(_signal('high_missing', f'{len(excluded)}/{total} 家无法计算该指标'))
    if target:
        hit = next((x for x in ranked if x['code'] == target), None)
        if hit is None:
            out['target'] = {'code': target, 'name': r.nm(target), 'available': False, 'reason': excluded.get(target)}
            sig.append(_signal('target_missing', f'{r.nm(target)}的{eng.zh}无法计算：{excluded.get(target)}'))
        else:
            out['target'] = {'code': target, 'name': hit['name'], 'available': True, 'value': num(hit['value_frac']),
                             'rank': hit['rank'], 'tie_count': hit['tie_count'], 'percentile': num(hit['percentile_frac']),
                             'diff_vs_median': num(hit['value_frac'] - q['median'])}
            pct = hit['percentile_frac']
            if len(ranked) >= SMALL_SAMPLE_N and (pct <= OUTLIER_PCT or pct >= 100 - OUTLIER_PCT):
                sig.append(_signal('outlier_target', f'{hit["name"]}处于同业{"最高" if pct >= 50 else "最低"}一端'))
    return out, sig


def trend(r, a: dict) -> tuple[dict, list]:
    from .engine import _signal, num
    code, mid = a['company'], canonical_metric_id(a['metric'])
    period, transform = _norm(a, [mid])
    eng = _engine(r, period, transform, mid)
    if _legacy(period, transform):
        ys = _years(r, period, [code], mid)
        if len(ys) >= 2:
            out, sig = r.op_trend({'company': code, 'metric': mid, 'start_year': ys[0], 'end_year': ys[-1]})
            return {**out, 'period': describe_period(period, transform, 'annual')}, sig
    keys = eng.keys([code])
    raw = [(k, *eng.value(code, k)) for k in keys]
    pts = [point_dict(eng, k, v, b, num) for k, v, b in raw]
    if len(keys) < 2:  # B7 审阅 07：截止日后可用期间不足两期，不判断趋势、不给变化
        why = (f'截至 {period["as_of"]} ' if period.get('as_of') else '') + (
            f'只有 {eng.label(keys[0])} 一个期间' if keys else '还没有已披露的期间')
        out = {'company': code, 'name': r.nm(code), 'metric_id': mid, 'zh_name': eng.zh,
               'base_zh': get_metric(mid)['zh_name'], 'unit': eng.unit, 'period': describe_period(period, transform),
               'keys': keys, 'points': pts, 'start': pts[0]['value'] if pts else None,
               'end': pts[-1]['value'] if pts else None, 'change': None, 'change_rate_pct': None,
               'directions': [], 'consecutive_increase': False, 'consecutive_decrease': False,
               'pattern': '期数不足', 'insufficient_periods': why,
               **({'start_key': keys[0], 'end_key': keys[0], 'start_label': eng.label(keys[0]),
                   'end_label': eng.label(keys[0])} if keys else {})}
        return out, [_signal('insufficient_periods', f'{why}，至少两期才能判断变化和趋势')]
    v0, v1 = raw[0][1].value, raw[-1][1].value
    out: dict[str, Any] = {'company': code, 'name': r.nm(code), 'metric_id': mid, 'zh_name': eng.zh,
                           'base_zh': get_metric(mid)['zh_name'], 'unit': eng.unit,
                           'period': describe_period(period, transform), 'keys': keys,
                           'start_key': keys[0], 'end_key': keys[-1], 'start_label': eng.label(keys[0]),
                           'end_label': eng.label(keys[-1]), 'start': num(v0), 'end': num(v1), 'points': pts}
    sig = []
    if v0 is None or v1 is None:
        sig.append(_signal('high_missing', f'{eng.label(keys[0] if v0 is None else keys[-1])}无法计算，区间变化不可得'))
        return out, sig
    out['change'] = num(v1 - v0)
    is_pct = eng.unit in ('%', 'percentage_point')
    out['change_unit'] = '个百分点' if is_pct else eng.unit
    if not is_pct:
        if v0 > 0:
            out['change_rate_pct'] = num(100 * (v1 - v0) / v0)
        else:
            sig.append(_signal('sign_change', '期初值非正，变化率没有意义'))
    avail = [(k, v.value) for k, v, _ in raw if v.value is not None]
    steps = ['increase' if vb > va else 'decrease' if vb < va else 'flat' for (_, va), (_, vb) in zip(avail, avail[1:])]
    out['directions'] = steps
    full = len(avail) == len(raw)
    out['consecutive_increase'] = bool(steps) and full and all(s == 'increase' for s in steps)
    out['consecutive_decrease'] = bool(steps) and full and all(s == 'decrease' for s in steps)
    out['pattern'] = ('持续上升' if out['consecutive_increase'] else '持续下降' if out['consecutive_decrease']
                      else '有升有降' if len(set(steps) - {'flat'}) > 1 else '基本单向但有持平或缺期')
    if len(avail) < len(raw):
        sig.append(_signal('high_missing', f'区间内 {len(raw) - len(avail)} 期无法计算'))
    return out, sig


def _walk_evidence(o, acc: list) -> None:
    if isinstance(o, dict):
        for e in o.get('evidence') or []:
            if isinstance(e, dict) and e.get('updated_after_as_of'):
                acc.append(e['updated_after_as_of'])
        for k, v in o.items():
            if k != 'evidence':
                _walk_evidence(v, acc)
    elif isinstance(o, list):
        for v in o:
            _walk_evidence(v, acc)


def annotate_versions(out: dict, sig: list) -> tuple[dict, list]:
    """B6-2：带截止日的查询里，若有输入在截止日之后被来源更新过，写明取的是来源当前版本。"""
    acc: list[str] = []
    if ((out.get('period') or {}).get('as_of')):
        _walk_evidence(out, acc)
    if acc:
        out['version_note'] = (f'有 {len(acc)} 个输入值在截止日之后被来源更新过（最晚 {max(acc)}），这里取来源当前版本；'
                               '截止日当时公布的原值未能核实。')
    return out, sig
