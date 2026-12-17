"""G4-1：任务持久化。导入与研究共用一张任务表，重启后能知道任务做到哪一步。

- 每条任务：编号、类型、关联编号（导入 job / 研究 run）、输入版本、最近完成步骤、
  状态、更新时刻与脱敏错误。不保存 API 密钥、完整问题或模型原文。
- 状态机：queued → running → done；取消先 cancelling，工作线程确认后 cancelled；
  failed 是执行失败，interrupted 是进程意外中断（重启时把遗留 queued/running/cancelling 标出）。
- 任务层与研究记录的状态语义分开：研究记录本身的状态不变，中断信息只在任务表。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .storage import _connect

_DDL = '''CREATE TABLE IF NOT EXISTS g4_tasks (
    task_id VARCHAR PRIMARY KEY,
    kind VARCHAR NOT NULL,
    ref_id VARCHAR,
    input_version VARCHAR,
    state VARCHAR NOT NULL,
    stage VARCHAR,
    done INTEGER,
    total INTEGER,
    error VARCHAR,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    finished_at VARCHAR
)'''

ACTIVE = ('queued', 'running', 'cancelling')


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def begin(db: Path | str, kind: str, task_id: str, *, ref_id: str | None = None,
          input_version: str | None = None) -> str:
    """登记任务并置为 running。同一编号重复 begin（如研究逐步确认）时复用记录并更新状态。"""
    now = _now()
    with _connect(db) as con:
        con.execute(_DDL)
        con.execute('UPDATE g4_tasks SET state=?, updated_at=? WHERE task_id=?', ['running', now, task_id])
        con.execute('INSERT INTO g4_tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                    'ON CONFLICT (task_id) DO NOTHING',
                    [task_id, kind, ref_id, input_version, 'running', '准备中', 0, 0, None, now, now, None])
    return task_id


def heartbeat(db: Path | str, task_id: str, *, stage: str, done: int = 0, total: int = 0) -> None:
    with _connect(db) as con:
        con.execute('UPDATE g4_tasks SET stage=?, done=?, total=?, updated_at=? WHERE task_id=? AND state IN (?, ?)',
                    [stage[:200], done, total, _now(), task_id, 'running', 'cancelling'])


def finish(db: Path | str, task_id: str, state: str, *, error: str | None = None) -> None:
    assert state in ('done', 'cancelled', 'failed'), state
    now = _now()
    with _connect(db) as con:
        con.execute('UPDATE g4_tasks SET state=?, error=?, updated_at=?, finished_at=? WHERE task_id=?',
                    [state, (error or '')[:500] or None, now, now, task_id])


def recover(db: Path | str) -> list[dict[str, Any]]:
    """进程启动时调用：把上次遗留的活动任务标为 interrupted，返回这些任务。"""
    with _connect(db) as con:
        con.execute(_DDL)
        now = _now()
        cur = con.execute(
            'UPDATE g4_tasks SET state=?, updated_at=?, finished_at=? WHERE state IN (?, ?, ?) RETURNING *',
            ['interrupted', now, now, *ACTIVE])
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def state(db: Path | str, task_id: str) -> str | None:
    try:
        with _connect(db, read_only=True) as con:
            row = con.execute('SELECT state FROM g4_tasks WHERE task_id=?', [task_id]).fetchone()
        return row[0] if row else None
    except Exception:  # noqa: BLE001 - 表不存在（旧库）时按无任务
        return None


def list_tasks(db: Path | str, *, limit: int = 20) -> list[dict[str, Any]]:
    try:
        with _connect(db, read_only=True) as con:
            cur = con.execute('SELECT * FROM g4_tasks ORDER BY updated_at DESC LIMIT ?', [limit])
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception:  # noqa: BLE001 - 表不存在（旧库）时按无任务
        return []


def as_json(tasks: list[dict[str, Any]]) -> str:
    return json.dumps(tasks, ensure_ascii=False, default=str)
