# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G4-0：请求与任务计时、脱敏诊断日志。

- 默认关闭，``FINANCE_LAB_DIAG=1`` 开启；关闭时 span/event 直接返回，不读写文件。
- request_id 由 HTTP 入口生成，经 contextvars 传递；后台线程用 ``bind`` 显式关联
  job_id / study_id / run_id，把轮询、重试和后台工作串到同一条链。
- 计时用 time.perf_counter_ns()；事件时间用 UTC，便于跨进程对照。
- 事件只含白名单字段：阶段、耗时、错误类型、样本版本摘要、输入规模、缓存命中等。
  不记录密钥、凭证、完整问题、模型原文和财报行；诊断信息不参与内容哈希、证据或 ZIP。
- JSON Lines 写本机 ``data/diagnostics/g4.jsonl``，按大小轮转，可用
  ``FINANCE_LAB_DIAG_DIR`` 改目录。目录已在 .gitignore 的 data/ 内，不进仓库。
"""
from __future__ import annotations

import contextvars
import json
import logging
import logging.handlers
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar('g4_request_id', default=None)
_ids: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar('g4_ids', default={})

# 允许写入日志的事件字段；其余键一律丢弃，值只保留标量并截断长字符串。
_ALLOWED_FIELDS = {
    'ok', 'duration_ms', 'queue_ms',
    'stage', 'parent', 'sample', 'dataset_version', 'snapshot_digest', 'cache_hit', 'rows', 'companies',
    'years', 'periods', 'bytes', 'zip_bytes', 'status', 'status_code', 'error_type', 'error_code',
    'method', 'route', 'revision', 'results', 'steps', 'model_calls', 'prompt_tokens', 'completion_tokens',
    'tokens_known', 'role', 'strategy', 'samples_total', 'samples_done', 'samples_failed', 'cold',
    'job_id', 'study_id', 'run_id', 'request_id', 'operation', 'cached', 'hit', 'attempt', 'reason',
}
_MAX_STR = 120

_lock = threading.Lock()
_logger: logging.Logger | None = None
_logger_dir: Path | None = None


def enabled() -> bool:
    return os.getenv('FINANCE_LAB_DIAG', '').strip().lower() in ('1', 'true', 'yes', 'on')


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def _log_dir() -> Path:
    from .core import ROOT
    return Path(os.getenv('FINANCE_LAB_DIAG_DIR') or (ROOT / 'data' / 'diagnostics'))


def _get_logger() -> logging.Logger | None:
    global _logger, _logger_dir
    if not enabled():
        return None
    directory = _log_dir()
    with _lock:
        if _logger is not None and _logger_dir == directory:
            return _logger
        directory.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger('finance_lab.g4diag')
        logger.setLevel(logging.INFO)
        logger.propagate = False
        for h in list(logger.handlers):
            logger.removeHandler(h)
        handler = logging.handlers.RotatingFileHandler(
            directory / 'g4.jsonl', maxBytes=8 * 1024 * 1024, backupCount=4, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(message)s'))
        logger.addHandler(handler)
        _logger, _logger_dir = logger, directory
        return logger


def bind(*, request_id: str | None = None, job_id: str | None = None,
         study_id: str | None = None, run_id: str | None = None) -> dict[str, Any]:
    """绑定或覆盖当前上下文的关联编号，返回可在后台线程恢复的 token 字典。"""
    if request_id is not None:
        _request_id.set(request_id)
    ids = dict(_ids.get())
    for k, v in (('job_id', job_id), ('study_id', study_id), ('run_id', run_id)):
        if v is not None:
            ids[k] = v
    _ids.set(ids)
    return current_context()


def current_context() -> dict[str, Any]:
    """取出当前关联编号，供后台线程 ``bind(**ctx)`` 显式恢复。"""
    return {'request_id': _request_id.get(), **_ids.get()}


def _clean(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in fields.items():
        if k not in _ALLOWED_FIELDS or v is None:
            continue
        if isinstance(v, bool) or isinstance(v, int):
            out[k] = v
        elif isinstance(v, float):
            out[k] = round(v, 3)
        elif isinstance(v, str):
            out[k] = v[:_MAX_STR]
        elif isinstance(v, (list, tuple)):
            out[k] = len(v)  # 集合只记规模，不记内容
    return out


def event(name: str, **fields: Any) -> None:
    """写一条即时事件（成功/失败、缓存命中等）。诊断关闭时无操作。"""
    logger = _get_logger()
    if logger is None:
        return
    rec: dict[str, Any] = {'event': name, 'ts': datetime.now(timezone.utc).isoformat(timespec='milliseconds')}
    rid = _request_id.get()
    if rid:
        rec['request_id'] = rid
    rec.update(_ids.get())
    rec.update(_clean(fields))
    try:
        logger.info(json.dumps(rec, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001 - 诊断失败绝不影响业务
        pass


@contextmanager
def span(stage: str, *, parent: str | None = None, **fields: Any) -> Iterator[dict[str, Any]]:
    """计时一个阶段，正常或异常结束都写事件。诊断关闭时零文件开销。"""
    if not enabled():
        yield fields
        return
    started = time.perf_counter_ns()
    try:
        yield fields
    except Exception as exc:
        event(stage, parent=parent, duration_ms=(time.perf_counter_ns() - started) / 1e6,
              ok=False, status='error', error_type=type(exc).__name__, **fields)
        raise
    else:
        event(stage, parent=parent, duration_ms=(time.perf_counter_ns() - started) / 1e6,
              status='ok', **fields)


def span_duration(stage: str, started_ns: int, **fields: Any) -> None:
    """由调用方持有起点时使用（例如中间件要在响应后补状态码）。"""
    event(stage, duration_ms=(time.perf_counter_ns() - started_ns) / 1e6, **fields)
