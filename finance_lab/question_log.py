"""统一提问记录：快速回答与深入研究的每个问题，提交即记录，处理结束后更新状态。

状态（status）：
- submitted              已提交，正在处理
- awaiting_confirmation  已给出计算方案或研究计划，等用户确认
- needs_clarification    需要用户补充或选择
- needs_model            内置规则没能理解，需要配置模型
- out_of_scope           超出当前数据集或能力范围
- done                   已得到结果
- failed                 处理出错
- cancelled              用户停止
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .storage import _connect

STATUSES = ('submitted', 'awaiting_confirmation', 'needs_clarification', 'needs_model', 'out_of_scope',
            'done', 'failed', 'cancelled')

_DDL = '''CREATE TABLE IF NOT EXISTS question_log (
    question_id VARCHAR PRIMARY KEY,
    session_id VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    mode VARCHAR NOT NULL,
    engine VARCHAR,
    sample VARCHAR,
    question VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    detail VARCHAR,
    study_id VARCHAR,
    result_id VARCHAR,
    run_id VARCHAR,
    operation_id VARCHAR
)'''
HIDDEN = '''CREATE TABLE IF NOT EXISTS hidden_questions (
    session_id VARCHAR, target VARCHAR, PRIMARY KEY(session_id, target))'''
_COLS = ('question_id', 'session_id', 'created_at', 'updated_at', 'mode', 'engine', 'sample', 'question', 'status',
         'detail', 'study_id', 'result_id', 'run_id', 'operation_id')
_LINKS = ('study_id', 'result_id', 'run_id', 'operation_id')


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def submit(db_path: Path | str, session_id: str, *, mode: str, question: str, engine: str | None = None,
           sample: str | None = None, **links: str | None) -> str:
    qid = f'Q_{uuid.uuid4().hex[:12]}'
    now = _now()
    with _connect(db_path) as con:
        con.execute(_DDL)
        con.execute(f'INSERT INTO question_log ({", ".join(_COLS)}) VALUES ({", ".join("?" * len(_COLS))})',
                    [qid, session_id, now, now, mode, engine, sample, (question or '').strip()[:2000], 'submitted', None,
                     *(links.get(k) for k in _LINKS)])
    return qid


def update(db_path: Path | str, question_id: str | None, *, status: str, detail: str | None = None,
           **links: str | None) -> None:
    if not question_id:
        return
    if status not in STATUSES:
        raise ValueError(f'未知状态 {status}')
    sets = ['status = ?', 'detail = ?', 'updated_at = ?']
    vals: list[Any] = [status, (detail or None) and str(detail)[:500], _now()]
    for k in _LINKS:
        if links.get(k):
            sets.append(f'{k} = ?')
            vals.append(links[k])
    with _connect(db_path) as con:
        con.execute(_DDL)
        con.execute(f'UPDATE question_log SET {", ".join(sets)} WHERE question_id = ?', [*vals, question_id])


def find(db_path: Path | str, session_id: str, **link: str) -> str | None:
    """按关联编号（如 run_id、operation_id）找最近一条记录。"""
    (k, v), = link.items()
    if k not in _LINKS or not v:
        return None
    with _connect(db_path) as con:
        con.execute(_DDL)
        row = con.execute(f'SELECT question_id FROM question_log WHERE session_id = ? AND {k} = ? '
                          'ORDER BY created_at DESC LIMIT 1', [session_id, v]).fetchone()
    return row[0] if row else None


def list_questions(db_path: Path | str, session_id: str, *, status: str | None = None, sample: str | None = None,
                   limit: int = 200, key: str | None = None) -> list[dict[str, Any]]:
    where, vals = ['session_id = ?'], [session_id]
    if key:
        where.append('(? IN (question_id, run_id, result_id, study_id, operation_id))')
        vals.append(key)
    if status:
        where.append('status = ?')
        vals.append(status)
    if sample:
        where.append('sample = ?')
        vals.append(sample)
    with _connect(db_path) as con:
        con.execute(_DDL)
        # 转入深入研究的记录也保留来源编号，按结果号查找时优先返回原快答。
        order = '(run_id IS NULL) DESC, (result_id IS NOT NULL) DESC,' if key else ''
        rows = con.execute(f'SELECT {", ".join(_COLS)} FROM question_log WHERE {" AND ".join(where)} '
                           f'ORDER BY {order} created_at DESC, question_id DESC LIMIT ?',
                           [*vals, max(1, min(int(limit), 1000))]).fetchall()
    out = []
    for r in rows:
        d = dict(zip(_COLS, r))
        d.pop('session_id')
        for k in ('created_at', 'updated_at'):
            d[k] = d[k].isoformat() + 'Z' if d[k] else None
        out.append(d)
    return out


def delete(db_path: Path | str, session_id: str, question_id: str) -> bool:
    with _connect(db_path) as con:
        con.execute(_DDL)
        con.execute(HIDDEN)
        con.execute('BEGIN')
        con.execute("""INSERT OR IGNORE INTO hidden_questions
                     SELECT session_id, coalesce(run_id,result_id) FROM question_log
                     WHERE session_id=? AND question_id=? AND coalesce(run_id,result_id) IS NOT NULL""",
                    [session_id, question_id])
        n = con.execute('DELETE FROM question_log WHERE session_id = ? AND question_id = ? RETURNING question_id',
                        [session_id, question_id]).fetchone()
        con.execute('COMMIT')
    return bool(n)


# ---------------- 各条路径的状态映射 ----------------

def quick_parse_status(parsed: dict) -> tuple[str, str | None]:
    """快速回答解析结果 → (状态, 说明)。"""
    cand = (parsed or {}).get('candidate') or {}
    st = cand.get('status')
    miss = cand.get('missing') or {}
    reason = miss.get('reason') or cand.get('error') or (cand.get('clarification') or {}).get('question')
    if st in ('executable', 'executable_with_defaults'):
        return 'awaiting_confirmation', cand.get('summary_zh')
    if st in ('clarify', 'needs_clarification'):
        return 'needs_clarification', reason
    if st in ('missing_data', 'rejected', 'out_of_scope', 'unsupported'):
        return 'out_of_scope', reason
    if st == 'needs_model':
        return 'needs_model', reason
    return 'failed', reason or (f'未能理解（{st}）' if st else '未能理解')


_RESEARCH = {
    'awaiting_confirmation': 'awaiting_confirmation', 'needs_clarification': 'needs_clarification',
    'needs_model': 'needs_model', 'done': 'done', 'budget_exhausted': 'done', 'missing_data': 'out_of_scope',
    'rejected': 'out_of_scope', 'failed': 'failed', 'cancelled': 'cancelled',
}


def research_status(rec: dict) -> tuple[str, str | None]:
    st = (rec or {}).get('status')
    u = (rec or {}).get('understanding') or {}
    status = _RESEARCH.get(st, 'submitted')
    if st == 'budget_exhausted':
        return status, '预算用尽，给出部分结果'
    if status == 'done':
        return status, None
    return status, u.get('reason')
