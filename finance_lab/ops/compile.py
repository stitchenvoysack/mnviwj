"""现有 5 类任务 → 操作组合，并核对两者结果逐项相等。

任务层的执行路径与证据、复算包格式保持不变（旧复算包按原版本验证）；
这里把每个已确认的任务方案改写成等价的操作程序，供研究循环复用，
并用 ``check_equivalence`` 证明两条路径在精确分数上完全一致。
"""
from __future__ import annotations

from fractions import Fraction
from typing import Any

from ..dictionary import canonical_metric_id


def _lookup_codes(plan: dict) -> list[str]:
    raw = plan.get('company_codes')
    if isinstance(raw, list) and raw:
        return list(dict.fromkeys(str(c).strip() for c in raw if str(c).strip()))
    return [str(plan['company_code']).strip()]


def compile_task_plan(plan: dict) -> dict:
    task = plan['task']
    year = int(plan['year'])
    industry = plan.get('industry')
    if task == 'company_lookup':
        years = list(plan.get('years') or [year])
        metrics = [canonical_metric_id(m) for m in plan['metrics']]
        codes = _lookup_codes(plan)
        if len(codes) > 1:
            # G2-12：多家公司 = 每家一个 series 步骤（与任务结果逐家比对）
            return {'steps': [{'id': f'R{i + 1}', 'op': 'series', 'args': {'company': c, 'metrics': metrics, 'years': years}}
                              for i, c in enumerate(codes)]}
        steps = [{'id': 'R1', 'op': 'series', 'args': {
            'company': plan['company_code'], 'metrics': metrics, 'years': years}}]
        out = plan.get('outcome')
        if out:
            steps.append({'id': 'R2', 'op': 'series', 'args': {
                'company': plan['company_code'], 'metrics': [canonical_metric_id(out['metric'])],
                'years': [year, year + int(out['horizon'])] if int(out['horizon']) else [year]}})
        return {'steps': steps}
    if task == 'peer_compare':
        return {'steps': [
            {'id': 'R1', 'op': 'peer_set', 'args': {'year': year, 'industry': industry}},
            {'id': 'R2', 'op': 'cross_section', 'args': {
                'metric': canonical_metric_id(plan['metric']), 'year': year, 'peers': {'ref': 'R1'},
                'target': plan['company_code'], 'order': plan.get('order') or 'desc'}},
        ]}
    if task == 'screen':
        if plan.get('conditions'):
            conds = [{'metric': canonical_metric_id(c['metric']), 'op': c['op'],
                      'threshold': c['threshold'] if 'threshold' in c else c['threshold_pp']} for c in plan['conditions']]
        else:
            gb = plan['group_by']
            conds = [{'metric': canonical_metric_id(gb['metric']), 'op': gb['op'], 'threshold': gb['threshold_pp']}]
        args: dict[str, Any] = {'year': year, 'conditions': conds, 'peers': {'ref': 'R1'}}
        if plan.get('sort_by'):
            args['sort_by'] = {'metric': canonical_metric_id(plan['sort_by']['metric']), 'order': plan['sort_by'].get('order') or 'desc'}
        if plan.get('top_n') is not None:
            args['top_n'] = int(plan['top_n'])
        return {'steps': [{'id': 'R1', 'op': 'peer_set', 'args': {'year': year, 'industry': industry}},
                          {'id': 'R2', 'op': 'screen', 'args': args}]}
    if task == 'dupont':
        args = {'company': plan['company_code'], 'kind': 'dupont', 'year': year,
                'base_year': int(plan.get('base_year') or year - 1)}
        if plan.get('chain_order'):
            args['chain_order'] = list(plan['chain_order'])
        return {'steps': [{'id': 'R1', 'op': 'decompose', 'args': args}]}
    if task == 'compare':
        gb, oc = plan['group_by'], plan['outcome']
        args = {'year': year, 'peers': {'ref': 'R1'},
                'group_by': {'metric': canonical_metric_id(gb['metric']), 'op': gb['op'], 'threshold': gb['threshold_pp']},
                'outcome': {'metric': canonical_metric_id(oc['metric']), 'horizon': int(oc['horizon']), 'event': oc['event']},
                'summary': plan.get('summary') or 'event_rate'}
        for k in ('permutation_seed', 'n_permutations'):
            if plan.get(k) is not None:
                args[k] = int(plan[k])
        return {'steps': [{'id': 'R1', 'op': 'peer_set', 'args': {'year': year, 'industry': industry}},
                          {'id': 'R2', 'op': 'group_compare', 'args': args}]}
    raise ValueError(f'未知任务 {task}')


def _f(x: Any) -> Fraction | None:
    if x is None:
        return None
    if isinstance(x, dict):
        x = x.get('fraction')
        if x is None:
            return None
    return Fraction(str(x))


def _excl(task_result: dict) -> set[str]:
    return {c for c, r in (task_result.get('excluded') or {}).items() if not str(r).startswith('基准年行业为')}


def check_equivalence(plan: dict, task_result: dict, ops_result: dict) -> list[str]:
    """逐项比对任务结果与操作程序结果；返回不一致说明（空表示等价）。"""
    task = plan['task']
    res = {r['result_id']: r['output'] for r in ops_result['results']}
    bad: list[str] = []

    def eq(label: str, a: Any, b: Any) -> None:
        if a != b:
            bad.append(f'{label}：任务 {a!r} ≠ 操作 {b!r}')

    if task == 'company_lookup':
        by_company = {o.get('company'): o for o in res.values() if isinstance(o, dict) and 'metrics' in o}
        eq('公司', [r['code'] for r in task_result['records']],
           [c for c in _lookup_codes(plan) if c in {r['code'] for r in task_result['records']}])
        for rec in task_result['records']:
            out = by_company.get(rec['code']) if len(task_result['records']) > 1 else res['R1']
            if out is None:
                bad.append(f'{rec["code"]}：操作程序中没有该公司的取值')
                continue
            ser = {m['metric_id']: {p['year']: p for p in m['points']} for m in out['metrics']}
            pre = f'{rec["code"]} ' if len(task_result['records']) > 1 else ''
            for mid, m in rec['metrics'].items():
                for p in m['series']:
                    op_p = ser[canonical_metric_id(mid)][p['year']]
                    eq(f'{pre}{mid}@{p["year"]}', _f(p.get('value_fraction')) if p.get('available') else None, _f(op_p['value']))
                    if p.get('delta_from_prev_fraction') is not None:
                        eq(f'{pre}{mid}@{p["year"]} 变化', _f(p['delta_from_prev_fraction']), _f(op_p.get('delta_from_prev')))
        return bad
    if task == 'peer_compare':
        g = task_result['groups'][0]
        cs = res['R2']
        eq('有效样本数', g['n'], cs['n'])
        eq('排除名单', _excl(task_result), set(cs['excluded']))
        tgt = cs.get('target') or {}
        eq('目标可得', bool(g.get('target_available')), bool(tgt.get('available')))
        if g.get('target_available'):
            eq('目标值', _f(g['target_fraction']), _f(tgt['value']))
            eq('排名', g['rank'], tgt['rank'])
            eq('并列数', g['tie_count'], tgt['tie_count'])
            eq('分位', _f(g['percentile_fraction']), _f(tgt['percentile']))
            eq('与中位数差', _f(g['diff_vs_median_fraction']), _f(tgt['diff_vs_median']))
        for k in ('q1', 'median', 'q3'):
            if g.get(f'{k}_fraction') is not None:
                eq(k, _f(g[f'{k}_fraction']), _f(cs['stats'][k]))
        ranks_t = {r['code']: (r.get('rank'), _f(r.get('metric_fraction'))) for r in task_result['records']}
        ranks_o = {m['code']: (m['rank'], _f(m['value'])) for m in cs['members']}
        eq('成员排名', ranks_t, ranks_o)
        return bad
    if task == 'screen':
        sc = res['R2']
        eq('排除名单', _excl(task_result), set(sc['excluded']))
        matched_t = [r['code'] for r in task_result['records'] if r.get('matched')]
        if plan.get('conditions'):
            eq('入选名单（按顺序）', matched_t, [m['code'] for m in sc['matched']])
        else:
            # 旧版单条件筛选不排序，只比对名单
            eq('入选名单', sorted(matched_t), sorted(m['code'] for m in sc['matched']))
        if plan.get('conditions'):
            g = task_result['groups'][0]
            eq('漏斗', [(f['input_count'], f['passed_count'], f['filtered_out_codes']) for f in g['funnel']],
               [(f['input_count'], f['passed_count'], f['filtered_out_codes']) for f in sc['funnel']])
            eq('名次', [r['rank'] for r in task_result['records'] if r.get('matched')], [m['rank'] for m in sc['matched']])
            eq('并列扩展', g.get('cutoff_tie_extended'), sc['cutoff_tie_extended'])
        else:
            eq('入选数', task_result['groups'][0]['n'], sc['matched_n'])
        return bad
    if task == 'dupont':
        g = task_result['groups'][0]
        dc = res['R1']
        eq('可计算', bool(g.get('available')), bool(dc.get('available')))
        if g.get('available'):
            for k in ('roe_base_fraction', 'roe_curr_fraction', 'delta_roe_fraction', 'contributions_fraction',
                      'reverse_contributions_fraction'):
                eq(k, g.get(k), dc.get(k))
        return bad
    if task == 'compare':
        gc = res['R2']
        tg = task_result['groups']
        eq('排除名单', _excl(task_result), set(gc['excluded']))
        for i in (0, 1):
            eq(f'组{i + 1} 样本', tg[i]['n'], gc['groups'][i]['n'])
            eq(f'组{i + 1} 事件数', tg[i]['event_count'], gc['groups'][i]['event_count'])
            if tg[i].get('mean_change') is not None:
                eq(f'组{i + 1} 平均变化', round(tg[i]['mean_change'], 12),
                   round(float(_f(gc['groups'][i]['mean_change'])), 12))
        st = task_result.get('stat_test') or {}
        eq('p 值', st.get('p_value_fraction'), gc['test'].get('p_value_fraction'))
        obs_t = {r['code'] for r in task_result['records'] if r['observed'] is True}
        eq('组 1 成员', obs_t, set(gc['groups'][0]['codes']))
        return bad
    return [f'未知任务 {task}']
