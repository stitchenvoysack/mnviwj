# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""旧任务执行器：从原始输入独立计算五类任务，不经过操作程序。

G3-7 起，已登记样本的新计算（快答确认、稳健性检查、继续探索）都由 ``ops.confirmed`` 执行。这里只服务三种情况：
1. 没有登记样本原文的历史快照，例如旧页面上传的 CSV，或样本文件已更新的旧快照；
2. 与操作程序的等价核对（``ops.golden``、``ops.equivalence``）。
历史 CSV 复算由 ``TaskPlugin.recompute_from_csv`` 直接调用共享读取与指标原语，不再依赖本模块的内部函数。
不要在这里增加新任务或新口径。
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from ..dataset_reader import load_year_rows
from ..metrics_engine import compute_metric
from ..storage import RULE_VERSION
from ..tasks import get_task


def load_panel_from_blob(
    blob: bytes,
    year: int,
    industry: str,
    years_needed: list[int],
    *,
    pre_excluded: dict[str, str] | None = None,
    metadata: dict | None = None,
) -> tuple[str, list[tuple[str, str, dict[int, dict[str, Fraction | None]]]]]:
    return load_year_rows(blob, year, industry, years_needed, pre_excluded=pre_excluded, metadata=metadata)


def execute_extended_dsl(
    plan: dict,
    *,
    blob: bytes | None,
    db_path: Path | str | None,
    snapshot_id: str | None,
    session_id: str | None,
    exclude_set: set[str],
    metadata: dict | None = None,
) -> dict:
    task = plan['task']
    plugin = get_task(task)
    year = plan['year']
    industry = plan['industry']
    years_needed = sorted(plugin.required_years(plan))

    excluded: dict[str, str] = {}
    if db_path is not None and snapshot_id is not None:
        from ..query import _load_panel_from_snapshot
        dataset_sha256, selected = _load_panel_from_snapshot(
            db_path, snapshot_id, year, industry, years_needed, session_id, pre_excluded=excluded
        )
    elif blob is not None:
        dataset_sha256, selected = load_panel_from_blob(
            blob, year, industry, years_needed, pre_excluded=excluded, metadata=metadata
        )
    else:
        raise ValueError('缺少数据源：需提供 blob 或 db_path+snapshot_id')

    if not selected:
        raise ValueError('基准年或行业无数据')

    return plugin.execute(
        plan,
        selected=selected,
        dataset_sha256=dataset_sha256,
        exclude_set=exclude_set,
        excluded=excluded,
        compute_metric=compute_metric,
        rule_version=RULE_VERSION,
    )
