# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Versioned central task plugin registry for intent, execution, evidence, tools, report, and replay."""
from __future__ import annotations

from .base import TaskPlugin
from .company_lookup import CompanyLookupTask
from .compare import CompareTask
from .dupont import DupontTask
from .peer_compare import PeerCompareTask
from .screen import ScreenTask

_TASK_REGISTRY: dict[str, TaskPlugin] = {}
_TASK_VERSIONS: dict[tuple[str, str], TaskPlugin] = {}

LEGACY_DEFAULT_TASK_VERSIONS: dict[str, str] = {
    'compare': '0.1',
    'screen': '0.1',
}


def register_task(
    plugin: TaskPlugin,
    *,
    replace: bool = False,
    set_active: bool = True,
) -> TaskPlugin:
    tid = plugin.task_id.strip()
    ver = str(getattr(plugin, 'task_version', '') or '').strip()
    if not tid:
        raise ValueError('TaskPlugin.task_id 不能为空')
    if not ver:
        raise ValueError('TaskPlugin.task_version 不能为空')
    if set_active and tid in _TASK_REGISTRY and not replace:
        raise ValueError(f'任务插件已注册: {tid}')
    _TASK_VERSIONS[(tid, ver)] = plugin
    if set_active or tid not in _TASK_REGISTRY:
        _TASK_REGISTRY[tid] = plugin
    return plugin


def unregister_task(task_id: str, *, version: str | None = None) -> TaskPlugin | None:
    if version is not None:
        removed = _TASK_VERSIONS.pop((task_id, version), None)
        active = _TASK_REGISTRY.get(task_id)
        if active is not None and active is removed:
            _TASK_REGISTRY.pop(task_id, None)
            remaining = [p for (tid, _v), p in _TASK_VERSIONS.items() if tid == task_id]
            if remaining:
                _TASK_REGISTRY[task_id] = remaining[-1]
        return removed

    for key in [k for k in _TASK_VERSIONS if k[0] == task_id]:
        _TASK_VERSIONS.pop(key, None)
    return _TASK_REGISTRY.pop(task_id, None)


def has_task(task_id: str, *, version: str | None = None) -> bool:
    if version is None:
        return task_id in _TASK_REGISTRY
    active = _TASK_REGISTRY.get(task_id)
    if active is not None and active.task_version == version:
        return True
    return (task_id, version) in _TASK_VERSIONS


def get_task(task_id: str, *, version: str | None = None) -> TaskPlugin:
    if version is None:
        if task_id not in _TASK_REGISTRY:
            raise KeyError(f'未知任务类型: {task_id}')
        return _TASK_REGISTRY[task_id]

    active = _TASK_REGISTRY.get(task_id)
    if active is not None and active.task_version == version:
        return active
    if (task_id, version) in _TASK_VERSIONS:
        return _TASK_VERSIONS[(task_id, version)]
    raise KeyError(f'不支持或未注册的任务版本: {task_id}@{version}')


def list_tasks() -> list[TaskPlugin]:
    return [_TASK_REGISTRY[k] for k in _TASK_REGISTRY]


def list_task_versions(task_id: str) -> list[str]:
    vers = {ver for tid, ver in _TASK_VERSIONS if tid == task_id}
    active = _TASK_REGISTRY.get(task_id)
    if active is not None:
        vers.add(active.task_version)
    return sorted(vers)


def allowed_task_ids() -> tuple[str, ...]:
    return tuple(_TASK_REGISTRY.keys())


def get_task_contracts() -> dict[str, dict]:
    return {tid: plugin.input_contract() for tid, plugin in _TASK_REGISTRY.items()}


def get_task_tool_names() -> tuple[str, ...]:
    seen: list[str] = []
    for plugin in _TASK_REGISTRY.values():
        if plugin.tool_name not in seen:
            seen.append(plugin.tool_name)
    return tuple(seen)


# Register built-in tasks (new tasks add one line here)
register_task(CompareTask())
register_task(ScreenTask())
register_task(CompanyLookupTask())
register_task(PeerCompareTask())
register_task(DupontTask())
