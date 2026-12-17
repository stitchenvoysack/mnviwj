# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Step-to-step comparison for the web workspace.

When a follow-up step changes one parameter (year, company, threshold, ...), the web page
shows what changed between the parent result and the new result. All differences are
computed here from the exact fractions stored in the two read-only results, and every
comparison carries both result IDs so it can be traced back to the evidence.

Display-only: nothing is written to the study, results or result IDs.
"""
from __future__ import annotations

from contextvars import ContextVar
from fractions import Fraction
from typing import Any

from .dictionary import canonical_metric_id, get_metric
from .tasks import get_task

# v1：F1 首版。v2（G1）：金额差值按亿/万加币种显示；币种随样本（美股为美元）。
# 复算按导出包记录的版本重新生成，旧包仍可通过核验。
COMPARE_VERSION = 'f1-step-compare-v2'
SUPPORTED_VERSIONS = ('f1-step-compare-v1', 'f1-step-compare-v2')
_VERSION: ContextVar[str] = ContextVar('step_compare_version', default=COMPARE_VERSION)
_EPS = Fraction(1, 200)  # |delta| below 0.005 reads as "基本不变"


def _frac(v: Any) -> Fraction | None:
    if v is None:
        return None
    try:
        return Fraction(str(v))
    except (ValueError, ZeroDivisionError):
        return None


def _fs(fr: Fraction | None) -> str | None:
    return None if fr is None else f'{fr.numerator}/{fr.denominator}'


def _num(fr: Fraction | None, digits: int = 2) -> str:
    return '—' if fr is None else f'{float(fr):,.{digits}f}'


_DUPONT_FACTORS = {
    'net_profit_margin_parent': {'zh_name': '归母净利率', 'unit': '%'},
    'asset_turnover': {'zh_name': '总资产周转率', 'unit': '次'},
    'equity_multiplier': {'zh_name': '权益乘数', 'unit': 'ratio'},
}


def _metric(mid: str | None) -> dict:
    if str(mid) in _DUPONT_FACTORS:
        return _DUPONT_FACTORS[str(mid)]
    try:
        return get_metric(canonical_metric_id(str(mid)))
    except KeyError:
        return {'zh_name': str(mid), 'unit': ''}


def _signed(fr: Fraction | None) -> str:
    if fr is None:
        return '—'
    v = float(fr)
    return f"{'+' if v >= 0 else '−'}{abs(v):,.2f}"


# 金额币种：指标字典的“元”表示金额；美股样本（sample 以 us_ 开头）为美元。
# 只由方案里的样本键决定，接口、报告和离线复算得到的文字一致。
_CURRENCY: ContextVar[str] = ContextVar('step_compare_currency', default='元')


def currency_for_plan(plan: dict | None) -> str:
    s = str((plan or {}).get('sample') or '')
    return {'us_': '美元', 'jp_': '日元', 'kr_': '韩元', 'uk_': '英镑'}.get(s[:3], '元')


def _with_unit(fr: Fraction | None, unit: str) -> str:
    if fr is None:
        return '—'
    if unit == '%':
        return f'{_num(fr)}%'
    if unit in ('元', '万元'):
        cur = _CURRENCY.get()
        yuan = fr * (10000 if unit == '万元' else 1)
        if abs(yuan) >= 10**8:
            return f'{_num(yuan / 10**8)} 亿{cur}'
        return f'{_num(yuan / 10**4)} 万{cur}'
    if unit == '次':
        return _num(fr, 3)
    return _num(fr)


def _delta_words(delta: Fraction | None, unit: str) -> str:
    """'下降约 1.69 个百分点' / '基本不变'."""
    if delta is None:
        return '无法比较'
    if abs(delta) < _EPS:
        return '基本不变'
    word = '上升' if delta > 0 else '下降'
    mag = abs(delta)
    if unit in ('%', 'percentage_point'):
        return f'{word}约 {_num(mag)} 个百分点'
    return f'{word}约 {_with_unit(mag, unit)}'


def _item(label: str, unit: str, base: Fraction | None, target: Fraction | None, *, kind: str = 'number', delta: bool = True) -> dict:
    d = (target - base) if (delta and base is not None and target is not None) else None
    return {
        'label': label,
        'unit': unit,
        'kind': kind,
        'base': None if base is None else float(base),
        'base_fraction': _fs(base),
        'target': None if target is None else float(target),
        'target_fraction': _fs(target),
        'delta': None if d is None else float(d),
        'delta_fraction': _fs(d),
    }


def _changed(diff: list[dict]) -> set[str]:
    return {str(d.get('field')) for d in diff or []}


def _side_label(plan: dict, fields: set[str], names: dict[str, str]) -> str:
    parts: list[str] = []
    if 'base_year' in fields or ('year' in fields and plan.get('task') == 'dupont'):
        parts.append(f"{plan.get('base_year', int(plan['year']) - 1)}→{plan['year']}年")
    elif 'year' in fields:
        parts.append(f"{plan['year']}年")
    if 'company_code' in fields:
        parts.append(names.get(str(plan.get('company_code')), str(plan.get('company_code'))))
    if 'metric' in fields:
        parts.append(_metric(plan.get('metric'))['zh_name'])
    if 'outcome.metric' in fields:
        parts.append(_metric((plan.get('outcome') or {}).get('metric'))['zh_name'])
    if 'group_by.metric' in fields:
        parts.append(_metric((plan.get('group_by') or {}).get('metric'))['zh_name'])
    if 'group_by.threshold_pp' in fields:
        parts.append(f"门槛 {plan['group_by']['threshold_pp']} 个百分点")
    if 'group_by.op' in fields:
        op_map = {'gt': '>', 'ge': '≥', 'lt': '<', 'le': '≤'}
        op = (plan.get('group_by') or {}).get('op')
        parts.append(f"条件 {op_map.get(op, op)}")
    if 'outcome.event' in fields or 'summary' in fields:
        if plan.get('summary') == 'mean_diff':
            parts.append('平均变化')
        else:
            ev = (plan.get('outcome') or {}).get('event')
            ev_map = {'decrease': '下降比例', 'increase': '上升比例', 'change_magnitude': '平均变化'}
            parts.append(ev_map.get(ev, str(ev or '')))
    if 'order' in fields:
        parts.append('升序' if plan.get('order') == 'asc' else '降序')
    if 'top_n' in fields:
        parts.append(f"前 {plan['top_n']} 名" if plan.get('top_n') else '全部命中')
    if 'chain_order' in fields:
        parts.append('逆序' if (plan.get('chain_order') or [''])[0] == 'equity_multiplier' else '正序')
    return ' · '.join(p for p in parts if p) or '本步'


def _names(*results: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for res in results:
        for r in res.get('records') or []:
            if r.get('code') and r.get('name'):
                out[str(r['code'])] = str(r['name'])
        for g in res.get('groups') or []:
            if g.get('company_code') and g.get('target_name'):
                out[str(g['company_code'])] = str(g['target_name'])
    return out


# ---------------------------------------------------------------- per task

def _peer(b: dict, t: dict, fields: set[str], labels: tuple[str, str]) -> tuple[list[dict], str] | None:
    gb, gt = (b['result'].get('groups') or [{}])[0], (t['result'].get('groups') or [{}])[0]
    if not gb.get('target_available') or not gt.get('target_available'):
        return None
    same_metric = canonical_metric_id(str(b['plan'].get('metric'))) == canonical_metric_id(str(t['plan'].get('metric')))
    unit = gt.get('unit') or _metric(t['plan'].get('metric')).get('unit') or ''
    items: list[dict] = []
    if same_metric:
        name = gt.get('zh_name') or _metric(t['plan'].get('metric'))['zh_name']
        items.append(_item(name, unit, _frac(gb.get('target_fraction')), _frac(gt.get('target_fraction'))))
        items.append(_item('行业中位数', unit, _frac(gb.get('median_fraction')), _frac(gt.get('median_fraction'))))
    items.append(_item('行业排名', 'rank', Fraction(int(gb['rank'])), Fraction(int(gt['rank'])), kind='rank'))
    items[-1]['base_total'] = gb.get('n')
    items[-1]['target_total'] = gt.get('n')
    items.append(_item('百分位', '', _frac(gb.get('percentile_fraction')), _frac(gt.get('percentile_fraction'))))

    tname, bname = gt.get('target_name'), gb.get('target_name')
    mname = gt.get('zh_name') or ''
    rank_b, rank_t = int(gb['rank']), int(gt['rank'])
    rank_txt = (
        f"行业排名保持第 {rank_t} 位（共 {gt.get('n')} 家）"
        if rank_b == rank_t
        else f"行业排名从第 {rank_b} 位变为第 {rank_t} 位（共 {gt.get('n')} 家）"
    )
    if 'company_code' in fields and same_metric:
        d = _frac(gt.get('target_fraction')) - _frac(gb.get('target_fraction'))
        rel = '高' if d > 0 else '低'
        txt = (
            f"{tname}的{mname}为 {_with_unit(_frac(gt.get('target_fraction')), unit)}，比{bname}{rel}约 "
            f"{_num(abs(d))}{' 个百分点' if unit == '%' else ''}；{tname}排第 {rank_t} 位，{bname}排第 {rank_b} 位。"
        )
    elif same_metric:
        tv = _frac(gt.get('target_fraction'))
        bv = _frac(gb.get('target_fraction'))
        med = _delta_words(_frac(gt.get('median_fraction')) - _frac(gb.get('median_fraction')), unit)
        txt = (
            f"{tname}的{mname}从{labels[0]}的 {_with_unit(bv, unit)} 变为{labels[1]}的 {_with_unit(tv, unit)}，"
            f"{_delta_words(tv - bv, unit)}，{rank_txt}；同期行业中位数{med}。"
        )
    else:
        txt = f"{tname}按{labels[0]}排第 {rank_b} 位，按{labels[1]}排第 {rank_t} 位（共 {gt.get('n')} 家）。不同指标的数值不能直接相减，只比较排名。"
    return items, txt


def _compare(b: dict, t: dict, fields: set[str], labels: tuple[str, str]) -> tuple[list[dict], str] | None:
    task = get_task('compare')
    sb = task.compute_exact_stats(b['result'], b['plan'])
    st = task.compute_exact_stats(t['result'], t['plan'])
    ob, cb, ot, ct = sb['observed'], sb['control'], st['observed'], st['control']
    b_is_mean = (b['plan'].get('summary') or 'event_rate') == 'mean_diff'
    t_is_mean = (t['plan'].get('summary') or 'event_rate') == 'mean_diff'
    is_mean = t_is_mean
    db, dt = sb.get('exact_diff_pp'), st.get('exact_diff_pp')
    items = [
        _item('观察组公司数', 'count', Fraction(ob['n']), Fraction(ot['n']), kind='count'),
        _item('对照组公司数', 'count', Fraction(cb['n']), Fraction(ct['n']), kind='count'),
    ]

    obs_b = {str(r['code']): bool(r.get('observed')) for r in b['result'].get('records') or []}
    moved = [
        r.get('name') or r['code']
        for r in t['result'].get('records') or []
        if str(r['code']) in obs_b and obs_b[str(r['code'])] != bool(r.get('observed'))
    ]

    if b_is_mean != t_is_mean:
        def _mode_desc(plan: dict, stats_obj: dict, is_m: bool) -> str:
            d_val = stats_obj.get('exact_diff_pp')
            d_str = f"{_signed(d_val)} 个百分点" if d_val is not None else '不可估计'
            if is_m:
                return f"按平均变化衡量，组间差为 {d_str}"
            ev = (plan.get('outcome') or {}).get('event')
            ev_zh = '上升' if ev == 'increase' else '下降'
            return f"按次年{ev_zh}比例衡量，组间差为 {d_str}"

        parts = [
            f"统计口径由{labels[0]}切换为{labels[1]}（{_mode_desc(b['plan'], sb, b_is_mean)}；{_mode_desc(t['plan'], st, t_is_mean)}）",
            '两项指标含义不同，不能直接相减或据此判定方向反转',
        ]
        if moved:
            shown = '、'.join(moved[:6]) + ('等' if len(moved) > 6 else '')
            parts.append(f"{len(moved)} 家公司换组（{shown}）")
        else:
            parts.append('两组成员不变')
        return items, '，'.join(parts) + '。'

    if is_mean:
        items.append(_item('观察组平均变化', 'percentage_point', ob.get('mean_change'), ot.get('mean_change')))
        items.append(_item('对照组平均变化', 'percentage_point', cb.get('mean_change'), ct.get('mean_change')))
    else:
        pct = lambda r: None if r is None else 100 * r  # noqa: E731
        items.append(_item('观察组发生比例', '%', pct(ob.get('rate')), pct(ot.get('rate'))))
        items.append(_item('对照组发生比例', '%', pct(cb.get('rate')), pct(ct.get('rate'))))
    items.append(_item('组间差', 'percentage_point', db, dt))
    if 'outcome.metric' in fields and 'year' not in fields and 'group_by.threshold_pp' not in fields:
        ev = (t['plan'].get('outcome') or {}).get('event')
        ev_zh = '平均变化之差' if is_mean else f"次年{'上升' if ev == 'increase' else '下降'}比例之差"
        parts = []
        if db is not None and dt is not None:
            parts.append(
                f"观察组（{ot['n']} 家）与对照组（{ct['n']} 家）的{ev_zh}，"
                f"按{labels[0]}衡量为 {_signed(db)} 个百分点，按{labels[1]}衡量为 {_signed(dt)} 个百分点"
            )
            if db * dt < 0:
                parts.append('方向相反')
        else:
            parts.append(f"按{labels[0]}与按{labels[1]}分别衡量两组差异")
        if moved:
            shown = '、'.join(moved[:6]) + ('等' if len(moved) > 6 else '')
            parts.append(f"{len(moved)} 家公司换组（{shown}）")
        else:
            parts.append('两组成员不变')
        return items, '，'.join(parts) + '。'

    parts = [f"从{labels[0]}换到{labels[1]}后，观察组由 {ob['n']} 家变为 {ot['n']} 家"]
    if db is not None and dt is not None:
        parts.append(f"组间差由 {_signed(db)} 变为 {_signed(dt)} 个百分点")
        if db * dt < 0:
            parts.append('方向发生反转')
    if moved:
        shown = '、'.join(moved[:6]) + ('等' if len(moved) > 6 else '')
        parts.append(f"{len(moved)} 家公司换组（{shown}）")
    else:
        parts.append('没有公司换组')
    return items, '，'.join(parts) + '。'


def _screen(b: dict, t: dict, fields: set[str], labels: tuple[str, str]) -> tuple[list[dict], str] | None:
    mb = {str(r['code']): r.get('name') for r in b['result'].get('records') or [] if r.get('matched')}
    mt = {str(r['code']): r.get('name') for r in t['result'].get('records') or [] if r.get('matched')}
    added = [mt[c] or c for c in sorted(set(mt) - set(mb))]
    removed = [mb[c] or c for c in sorted(set(mb) - set(mt))]
    items = [_item('命中公司数', 'count', Fraction(len(mb)), Fraction(len(mt)), kind='count')]
    txt = f"从{labels[0]}换到{labels[1]}，命中公司由 {len(mb)} 家变为 {len(mt)} 家"
    txt += f"；新增 {'、'.join(added)}" if added else ''
    txt += f"；移出 {'、'.join(removed)}" if removed else ''
    if not added and not removed:
        txt += '，名单完全相同'
    return items, txt + '。'


def _dupont(b: dict, t: dict, fields: set[str], labels: tuple[str, str]) -> tuple[list[dict], str] | None:
    rb, rt = (b['result'].get('records') or [{}])[0], (t['result'].get('records') or [{}])[0]
    if not (b['result'].get('groups') or [{}])[0].get('available') or not (t['result'].get('groups') or [{}])[0].get('available'):
        return None
    items = [
        _item('起始年 ROE', '%', _frac(rb.get('roe_base_fraction')), _frac(rt.get('roe_base_fraction'))),
        _item('目标年 ROE', '%', _frac(rb.get('roe_curr_fraction')), _frac(rt.get('roe_curr_fraction'))),
        _item('ROE 变化', 'percentage_point', _frac(rb.get('delta_roe_fraction')), _frac(rt.get('delta_roe_fraction'))),
    ]
    for f in rt.get('chain_order') or []:
        items.append(
            _item(
                f"{_metric(f)['zh_name']}贡献",
                'percentage_point',
                _frac((rb.get('contributions_fraction') or {}).get(f)),
                _frac((rt.get('contributions_fraction') or {}).get(f)),
            )
        )
    dom_b = '、'.join(_metric(f)['zh_name'] for f in rb.get('dominant_factors') or [])
    dom_t = '、'.join(_metric(f)['zh_name'] for f in rt.get('dominant_factors') or [])
    db, dt = _frac(rb.get('delta_roe_fraction')), _frac(rt.get('delta_roe_fraction'))
    txt = f"{labels[0]}的 ROE 变化为 {_signed(db)} 个百分点，主要来自{dom_b}；{labels[1]}为 {_signed(dt)} 个百分点，主要来自{dom_t}"
    txt += '，主导因子一致。' if dom_b == dom_t else '，主导因子不同。'
    return items, txt


def _lookup(b: dict, t: dict, fields: set[str], labels: tuple[str, str]) -> tuple[list[dict], str] | None:
    if 'company_code' not in fields:
        return None  # same company: the two steps read the same numbers
    mb = ((b['result'].get('records') or [{}])[0].get('metrics')) or {}
    mt = ((t['result'].get('records') or [{}])[0].get('metrics')) or {}
    items: list[dict] = []
    for mid, m in mt.items():
        if mid not in mb:
            continue
        sb = {p['year']: p for p in mb[mid].get('series') or [] if p.get('available')}
        for p in m.get('series') or []:
            if p.get('available') and p['year'] in sb:
                it = _item(f"{m.get('zh_name')}（{p['year']}）", m.get('unit') or '', _frac(sb[p['year']].get('value_fraction')), _frac(p.get('value_fraction')))
                it['note'] = 'cross_company'
                items.append(it)
    if not items:
        return None
    last = items[-1]
    d_val = _frac(last.get('delta_fraction'))
    if d_val is not None and abs(d_val) < _EPS:
        txt = f"同口径下，{labels[1]}与{labels[0]}逐年对比如下；最近一年 {last['label']} 两者基本持平。"
    else:
        rel = '高' if (last['delta'] or 0) > 0 else '低'
        if _VERSION.get() == 'f1-step-compare-v1':
            mag = f"{abs(last['delta'] or 0):,.2f}{' 个百分点' if last['unit'] == '%' else ''}"
        elif last['unit'] == '%':
            mag = f"{_num(abs(d_val))} 个百分点" if d_val is not None else '—'
        else:
            mag = _with_unit(abs(d_val) if d_val is not None else None, last['unit'])
        txt = f"同口径下，{labels[1]}与{labels[0]}逐年对比如下；最近一年 {last['label']} {labels[1]}比{labels[0]}{rel}约 {mag}。"
    return items, txt


_HANDLERS = {
    'peer_compare': _peer,
    'compare': _compare,
    'screen': _screen,
    'dupont': _dupont,
    'company_lookup': _lookup,
}


def compare_steps(parent: dict, child: dict, *, version: str | None = None) -> dict | None:
    """Compare a follow-up execution with its parent. Returns None if not comparable.

    ``version`` reproduces an older comparison format during offline replay.
    """
    version = version if version in SUPPORTED_VERSIONS else COMPARE_VERSION
    task = (child.get('plan') or {}).get('task')
    if task != (parent.get('plan') or {}).get('task') or task not in _HANDLERS:
        return None
    fields = _changed(child.get('diff') or [])
    if not fields:
        return None
    base, target = parent, child
    # Year changes read chronologically (earlier → later), whatever order the user asked in.
    if 'year' in fields and 'company_code' not in fields:
        if int(child['plan']['year']) < int(parent['plan']['year']):
            base, target = child, parent
    token = _CURRENCY.set('元' if version == 'f1-step-compare-v1' else currency_for_plan(child.get('plan')))
    vtoken = _VERSION.set(version)
    try:
        return _compare_steps_inner(parent, child, task, fields, base, target)
    finally:
        _VERSION.reset(vtoken)
        _CURRENCY.reset(token)


def _compare_steps_inner(parent: dict, child: dict, task: str, fields: set[str], base: dict, target: dict) -> dict | None:
    names = _names(parent['result'] or {}, child['result'] or {})
    labels = (_side_label(base['plan'], fields, names), _side_label(target['plan'], fields, names))
    if labels[0] == labels[1] or '本步' in labels:
        return None
    try:
        out = _HANDLERS[task](base, target, fields, labels)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    if not out:
        return None
    items, summary = out
    return {
        'version': _VERSION.get(),
        'task': task,
        'changed_fields': sorted(fields),
        'base_label': labels[0],
        'target_label': labels[1],
        'base_result_id': (base.get('e1') or {}).get('result_id'),
        'target_result_id': (target.get('e1') or {}).get('result_id'),
        'snapshot_id': child.get('snapshot_id'),
        'summary_zh': summary,
        'items': items,
        'method': '两步结果中存储的精确分数直接相减，仅在展示时四舍五入',
    }
