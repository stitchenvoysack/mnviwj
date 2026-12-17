"""等价性核对工具：为一个样本批量生成 5 类任务方案，分别走任务路径与操作路径并逐项比对。"""
from __future__ import annotations

from typing import Any, Iterator

from .. import semantics as _sem
from ..dictionary import INDICATOR_DICTIONARY
from .compile import check_equivalence, compile_task_plan
from .engine import OpsValidationError, run_program
from .panel import Panel

_GROUP_METRICS = ('ar_minus_revenue_growth_pp', 'revenue_growth_pct', 'net_margin', 'roa')
_OUTCOMES = (
    ({'metric': 'roa', 'horizon': 1, 'event': 'decrease'}, 'event_rate'),
    ({'metric': 'net_margin', 'horizon': 1, 'event': 'increase'}, 'event_rate'),
    ({'metric': 'roa', 'horizon': 1, 'event': 'change_magnitude'}, 'mean_diff'),
)


def generate_plans(panel: Panel, sample: str, template: str = 'general', *, max_targets: int = 3) -> Iterator[dict[str, Any]]:
    years = panel.years
    y = years[-1]
    derived = [m for m, s in INDICATOR_DICTIONARY.items()
               if s.get('kind') != 'raw' and m != 'dupont_roe' and _sem.applicability(m, template)['ok']]
    raw = [m for m, s in INDICATOR_DICTIONARY.items() if s.get('kind') == 'raw' and m in panel.fields
           and _sem.applicability(m, template)['ok']]
    for ind in panel.industries(y):
        members = panel.members(y, ind)
        if not members:
            continue
        targets = members[:: max(1, len(members) // max_targets)][:max_targets]
        for t in targets:
            for m in derived + raw[:4]:
                for order in ('desc', 'asc'):
                    yield {'task': 'peer_compare', 'sample': sample, 'year': y, 'industry': ind,
                           'company_code': t, 'metric': m, 'order': order}
            allm = derived + raw
            company_years = sorted(panel.year_map(t)) or years  # G5-2：案例年份取该公司实际有数据的年份，缺年问题由专门用例覆盖
            for i in range(0, len(allm), 6):
                yield {'task': 'company_lookup', 'sample': sample, 'year': y, 'industry': ind,
                       'company_code': t, 'metrics': allm[i:i + 6], 'years': company_years}
        for c in members:
            if len(years) >= 2:
                yield {'task': 'dupont', 'sample': sample, 'year': y, 'base_year': years[-2], 'industry': ind,
                       'company_code': c, 'chain_order': ['net_profit_margin_parent', 'asset_turnover', 'equity_multiplier']}
        # 筛选：以中位数附近为门槛，组合 1–2 个条件，含排序与前 N 名
        def med(metric: str) -> float | None:
            vals = sorted(v for v in (panel.metric(c, metric, y)[0] for c in members) if v is not None)
            return float(round(vals[len(vals) // 2], 1)) if vals else None
        pairs = [('net_margin', 'debt_to_assets'), ('roa', 'revenue_growth_pct'), ('gross_margin_pct', 'roe')]
        for a, b in pairs:
            if not (_sem.applicability(a, template)['ok'] and _sem.applicability(b, template)['ok']):
                continue
            ma, mb = med(a), med(b)
            if ma is None or mb is None:
                continue
            yield {'task': 'screen', 'sample': sample, 'year': y, 'industry': ind,
                   'conditions': [{'metric': a, 'op': 'gt', 'threshold': ma}]}
            yield {'task': 'screen', 'sample': sample, 'year': y, 'industry': ind,
                   'conditions': [{'metric': a, 'op': 'ge', 'threshold': ma}, {'metric': b, 'op': 'lt', 'threshold': mb}],
                   'sort_by': {'metric': b, 'order': 'asc'}, 'top_n': 3}
            yield {'task': 'screen', 'sample': sample, 'year': y, 'industry': ind,
                   'group_by': {'metric': a, 'op': 'gt', 'threshold_pp': ma}}
        for by in years[1:-1]:
            for gm in _GROUP_METRICS:
                if not _sem.applicability(gm, template)['ok']:
                    continue
                for oc, summary in _OUTCOMES:
                    plan = {'task': 'compare', 'sample': sample, 'year': by, 'industry': ind,
                            'group_by': {'metric': gm, 'op': 'gt', 'threshold_pp': 0}, 'outcome': dict(oc), 'summary': summary}
                    if summary == 'mean_diff':
                        plan.update({'permutation_seed': 42, 'n_permutations': 500})
                    yield plan


def run_equivalence(blob: bytes, sample: str, template: str = 'general', *, legacy_execute: Any,
                    limit: int | None = None) -> dict[str, Any]:
    panel = Panel.from_blob(blob)
    checked, failures, skipped, rejected_v4 = 0, [], 0, 0
    by_task: dict[str, int] = {}
    for plan in generate_plans(panel, sample, template):
        if limit is not None and checked >= limit:
            break
        try:
            task_res = legacy_execute(plan, blob=blob, db_path=None, snapshot_id=None, session_id=None, exclude_set=set())
        except ValueError:
            skipped += 1
            continue
        program = compile_task_plan(plan)
        # G2-7：v4 会拒绝缺数据的方案（与快速回答的校验一致，另有测试核对）；计算等价按 v3 比对，v4 的计算与 v3 相同
        try:
            run_program(program, panel, template=template)
        except OpsValidationError:
            rejected_v4 += 1
        ops_res = run_program(program, panel, template=template, version='g1c-ops-v3')
        diff = check_equivalence(plan, task_res, ops_res)
        checked += 1
        by_task[plan['task']] = by_task.get(plan['task'], 0) + 1
        if diff:
            failures.append({'plan': plan, 'diff': diff[:5]})
    return {'checked': checked, 'skipped': skipped, 'rejected_v4': rejected_v4, 'by_task': by_task, 'failures': failures}
