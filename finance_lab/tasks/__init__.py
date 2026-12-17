# free signals: https://194-242-56-10.sslip.io/m/gh
"""B1-3 task plugin package and unified versioned registry."""
from __future__ import annotations

from .base import (
    ALLOWED_EVENTS,
    ALLOWED_OPS,
    ALLOWED_SUMMARIES,
    OPS_MAP,
    TaskPlugin,
    fraction_str,
    metric_window_years,
    validate_group_by_clause,
)
from .company_lookup import CompanyLookupTask
from .compare import CompareTask
from .dupont import DupontTask
from .peer_compare import PeerCompareTask
from .registry import (
    LEGACY_DEFAULT_TASK_VERSIONS,
    allowed_task_ids,
    get_task,
    get_task_contracts,
    get_task_tool_names,
    has_task,
    list_task_versions,
    list_tasks,
    register_task,
    unregister_task,
)
from .screen import ScreenTask

__all__ = [
    'ALLOWED_EVENTS',
    'ALLOWED_OPS',
    'ALLOWED_SUMMARIES',
    'LEGACY_DEFAULT_TASK_VERSIONS',
    'OPS_MAP',
    'TaskPlugin',
    'CompanyLookupTask',
    'CompareTask',
    'DupontTask',
    'PeerCompareTask',
    'ScreenTask',
    'fraction_str',
    'metric_window_years',
    'validate_group_by_clause',
    'register_task',
    'unregister_task',
    'has_task',
    'get_task',
    'list_tasks',
    'list_task_versions',
    'allowed_task_ids',
    'get_task_contracts',
    'get_task_tool_names',
]
