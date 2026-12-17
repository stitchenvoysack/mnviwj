# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G3-1：把操作结果中的每个数值登记成数值记录，并在执行时复核可比性。

先从 series、cross_section、company_compare、trend、diff_results 入手（其余操作在 G3-3 迁移时补上）。
登记只读取已经算好的输出，不改变任何值；输出新增 ``values``（逐值记录）与 ``comparability``（口径摘要），
二者都计入结果摘要，所以改币种、改口径后复算必然不一致。
"""
from __future__ import annotations

from .. import fin_values as FV
from ..dictionary import get_metric
from ..periods import parse_key

VALUE_OPS = frozenset({'series', 'cross_section', 'company_compare', 'trend', 'diff_results'})


def _fy(key: str, freq: str) -> tuple[int | None, int | None]:
    try:
        return parse_key(str(key), freq)
    except Exception:
        return None, None


def _from_point(panel, code: str, mid: str, unit: str, p: dict, basis: dict) -> dict:
    """点可以是年度旧结构 {'year','value','reason'}，也可以是期间结构 {'key','label',...}。"""
    if 'key' in p:
        key = str(p['key'])
        fy, q = p.get('fiscal_year'), p.get('quarter')
        if fy is None:
            fy, q = _fy(key, basis['frequency'])
    else:
        key, fy, q = str(p['year']), p['year'], None
    return FV.record(panel, code=code, mid=mid, unit=unit, value=p.get('value'), reason=p.get('reason'), key=key,
                     label=p.get('label') or f'{fy} 财年', fiscal_year=fy, quarter=q, start=p.get('start'),
                     end=p.get('end') or p.get('period_end'), filed=p.get('filed'), basis=basis,
                     evidence=p.get('evidence') or [])


def _series(panel, a: dict, out: dict) -> list[dict]:
    vals = []
    for m in out.get('metrics') or []:
        basis = FV.basis_of(a, m['metric_id'])
        vals += [_from_point(panel, out['company'], m['metric_id'], m['unit'], p, basis) for p in m['points']]
    return vals


def _trend(panel, a: dict, out: dict) -> list[dict]:
    basis = FV.basis_of(a, out['metric_id'])
    return [_from_point(panel, out['company'], out['metric_id'], out['unit'], p, basis) for p in out.get('points') or []]


def _cross_section(panel, a: dict, out: dict) -> list[dict]:
    mid, unit = out['metric_id'], out['unit']
    basis = FV.basis_of(a, mid)
    key = out.get('key') or (str(out['year']) if out.get('year') is not None else None)
    if key is None:  # 截止日前没有任何期间
        return []
    fy, q = _fy(key, basis['frequency'])
    common = {'key': key, 'label': out.get('label') or f'{fy} 财年', 'fiscal_year': fy, 'quarter': q}
    vals = [_from_point(panel, m['code'], mid, unit, {**common, **{k: v for k, v in m.items() if k != 'key'}}, basis)
            for m in out.get('members') or []]
    for code, why in sorted((out.get('excluded') or {}).items()):
        vals.append(_from_point(panel, code, mid, unit, {**common, 'value': None, 'reason': why}, basis))
    return vals


def _company_compare(panel, a: dict, out: dict) -> list[dict]:
    vals = []
    for m in out.get('metrics') or []:
        mid, unit = m['metric_id'], m['unit']
        basis = FV.basis_of(a, mid)
        for e in m.get('by_period') or m.get('by_year') or []:
            key = str(e.get('key', e.get('year')))
            fy, q = (e.get('fiscal_year'), e.get('quarter')) if 'key' in e else (e['year'], None)
            common = {'key': key, 'label': e.get('label') or f'{fy} 财年', 'fiscal_year': fy, 'quarter': q}
            for r in e.get('rows') or []:
                vals.append(_from_point(panel, r['code'], mid, unit, {**common, **{k: v for k, v in r.items() if k != 'key'}}, basis))
            for r in e.get('missing') or []:
                vals.append(_from_point(panel, r['code'], mid, unit, {**common, 'value': None, 'reason': r.get('reason')}, basis))
    return vals


_EXTRACT = {'series': _series, 'trend': _trend, 'cross_section': _cross_section, 'company_compare': _company_compare}


def _groups(values: list[dict], *by: str) -> dict[tuple, list[dict]]:
    out: dict[tuple, list[dict]] = {}
    for v in values:
        out.setdefault(tuple(v['period']['key'] if b == 'period' else v[b] for b in by), []).append(v)
    return out


def _standard_signal(values: list[dict], op: str):
    from .engine import _signal
    avail = [v for v in values if v.get('value') is not None and v.get('accounting_standard')]
    out = []
    if op in ('series', 'trend'):
        for (mid,), vs in _groups(avail, 'metric_id').items():
            stds = list(dict.fromkeys(v['accounting_standard'] for v in sorted(vs, key=lambda x: x['period']['key'])))
            if len(stds) > 1:
                out.append(_signal('standard_switch', f'{get_metric(mid)["zh_name"]}所取期间内会计准则有切换（{" → ".join(stds)}），'
                                                      '前后口径可能不一致', metric=mid))
    else:
        stds = sorted({v['accounting_standard'] for v in avail})
        if len(stds) > 1:
            out.append(_signal('mixed_standards', f'比较对象采用不同会计准则（{"、".join(stds)}），比率口径可能不完全一致'))
    return out


def attach(panel, step: dict, out: dict, sig: list, results: dict) -> tuple[dict, list]:
    """为一步结果补上数值记录与口径摘要；执行时发现不可比则拒绝（与校验共用同一判断）。"""
    from .engine import OpsValidationError
    op, a = step['op'], step['args']
    if op not in VALUE_OPS:
        return out, sig
    out = {k: v for k, v in out.items() if k not in ('values', 'comparability')}  # 复用旧结果时重新登记
    sig = [s for s in sig if s.get('code') not in ('standard_switch', 'mixed_standards')]
    if op == 'diff_results':
        b, t = results[a['base']['ref']]['output'], results[a['target']['ref']]['output']
        bv, tv = b.get('values') or [], t.get('values') or []
        tm = {v['metric_id'] for v in tv}
        for (mid,), vs in _groups([v for v in bv if v['metric_id'] in tm] + tv, 'metric_id').items():
            # 求差两侧逐指标核对：单位、口径（期间本身可以不同）、金额币种
            err = FV.comparability_error([{**v, 'basis': {**v['basis'], 'as_of': None}} for v in vs], 'diff')
            if err:
                raise OpsValidationError([{'step': step['id'], **err}])
        used = [v for v in bv if v['metric_id'] in tm] + tv
        return {**out, 'comparability': FV.summary(used)}, sig
    vals = _EXTRACT[op](panel, a, out)
    purpose = 'trend' if op in ('series', 'trend') else 'rank'
    keys = ('metric_id',) if purpose == 'trend' else ('metric_id', 'period')
    for _, vs in _groups(vals, *keys).items():
        err = FV.comparability_error(vs, purpose)
        if err:
            raise OpsValidationError([{'step': step['id'], **err}])
    sig = list(sig) + _standard_signal(vals, op)
    return {**out, 'values': vals, 'comparability': FV.summary(vals)}, sig


def values_index(results: list[dict]) -> dict[str, dict]:
    """结果清单中全部数值记录，按编号索引（表达层与证据引用用）。"""
    idx: dict[str, dict] = {}
    for r in results:
        for v in (r.get('output') or {}).get('values') or []:
            idx.setdefault(v['id'], {**v, 'result_id': r['result_id']})
    return idx

