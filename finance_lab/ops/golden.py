# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-7：两条执行路径的结果摘要（金标准）。

对每个样本，按 ``equivalence.generate_plans`` 生成五类任务方案，外加移除公司、目标缺失等边界方案，
分别记录：
- 任务路径（快速回答）完整结果的摘要；
- 操作路径（深入研究）每个结果的摘要。
统一执行内核前后两组摘要必须逐项相同，用来证明重构没有改变任何一条路径的输出。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterator

from .compile import compile_task_plan
from .engine import run_program
from .equivalence import generate_plans
from .panel import Panel

GOLDEN_VERSION = 'g2-7-golden-v1'


def _h(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:20]


def edge_plans(panel: Panel, sample: str) -> Iterator[tuple[dict[str, Any], list[str]]]:
    """边界方案：移除部分公司、移除目标公司、目标不在样本中。返回 (方案, 移除名单)。"""
    y = panel.years[-1]
    for ind in panel.industries(y):
        mem = panel.members(y, ind)
        if len(mem) < 4:
            continue
        t, drop = mem[0], mem[1:3]
        yield {'task': 'peer_compare', 'sample': sample, 'year': y, 'industry': ind, 'company_code': t,
               'metric': 'net_margin', 'order': 'desc'}, drop
        yield {'task': 'peer_compare', 'sample': sample, 'year': y, 'industry': ind, 'company_code': t,
               'metric': 'net_margin', 'order': 'asc'}, [t]
        yield {'task': 'screen', 'sample': sample, 'year': y, 'industry': ind,
               'conditions': [{'metric': 'net_margin', 'op': 'gt', 'threshold': 0}],
               'sort_by': {'metric': 'net_margin', 'order': 'desc'}, 'top_n': 2}, drop
        yield {'task': 'screen', 'sample': sample, 'year': y, 'industry': ind,
               'group_by': {'metric': 'net_margin', 'op': 'gt', 'threshold_pp': 0}}, drop
        yield {'task': 'dupont', 'sample': sample, 'year': y, 'base_year': y - 1, 'industry': ind, 'company_code': t}, [t]
        yield {'task': 'dupont', 'sample': sample, 'year': y, 'base_year': y - 1, 'industry': ind, 'company_code': '999999'}, []
        if len(panel.years) >= 3:
            by = panel.years[-2]
            yield {'task': 'compare', 'sample': sample, 'year': by, 'industry': ind,
                   'group_by': {'metric': 'net_margin', 'op': 'gt', 'threshold_pp': 0},
                   'outcome': {'metric': 'net_margin', 'horizon': 1, 'event': 'increase'}, 'summary': 'event_rate'}, drop
        yield {'task': 'company_lookup', 'sample': sample, 'year': y, 'industry': ind, 'company_code': t,
               'metrics': ['net_margin', 'roe'], 'years': sorted(panel.year_map(t)) or panel.years}, drop
        break


def golden_digests(blob: bytes, sample: str, template: str = 'general', *, legacy_execute: Any) -> dict[str, Any]:
    panel = Panel.from_blob(blob)
    out: dict[str, Any] = {'version': GOLDEN_VERSION, 'dataset': panel.dataset_sha256, 'plans': {}}
    cases = [(p, []) for p in generate_plans(panel, sample, template)] + list(edge_plans(panel, sample))
    for plan, drop in cases:
        key = _h({'plan': plan, 'drop': drop})
        entry: dict[str, Any] = {'task': plan['task']}
        try:
            res = legacy_execute(plan, blob=blob, db_path=None, snapshot_id=None, session_id=None, exclude_set=set(drop))
            entry['task_result'] = _h(res)
        except ValueError as exc:
            entry['task_error'] = str(exc)
        if not drop:
            try:
                # 金标准冻结于 v3；v4 只多了数据校验，计算相同（另有测试核对）
                ops = run_program(compile_task_plan(plan), panel, template=template, version='g1c-ops-v3')
                entry['ops_results'] = [r['digest'] for r in ops['results']]
            except Exception as exc:  # noqa: BLE001 —— 记录错误类型以便对照
                entry['ops_error'] = type(exc).__name__
        out['plans'][key] = entry
    return out
