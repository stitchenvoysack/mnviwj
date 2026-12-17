"""G6：研究目录的薄索引。原始快答、研究和快照仍是唯一内容来源。"""
from __future__ import annotations

import json
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import question_log
from .storage import _connect

PROJECT_DDL = """
CREATE TABLE IF NOT EXISTS research_projects (
    project_id VARCHAR PRIMARY KEY,
    session_id VARCHAR NOT NULL,
    title VARCHAR NOT NULL,
    title_source VARCHAR NOT NULL,
    head_entry_id VARCHAR,
    sample VARCHAR,
    subtitle VARCHAR,
    status VARCHAR NOT NULL,
    archived_at VARCHAR,
    created_at VARCHAR NOT NULL,
    activity_at VARCHAR NOT NULL,
    revision INTEGER NOT NULL
)
"""
ENTRY_DDL = """
CREATE TABLE IF NOT EXISTS research_entries (
    entry_id VARCHAR PRIMARY KEY,
    project_id VARCHAR NOT NULL,
    parent_entry_id VARCHAR,
    source_entry_id VARCHAR,
    kind VARCHAR NOT NULL,
    question_id VARCHAR,
    study_id VARCHAR,
    result_id VARCHAR,
    run_id VARCHAR,
    request_id VARCHAR,
    question VARCHAR,
    summary VARCHAR,
    status VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    UNIQUE(project_id, request_id)
)
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:16]


class _OneTransaction:
    """让各写入步骤共用外层事务：内层的开始、提交和回滚不再生效，出错时由外层整体回滚。"""

    def __init__(self, con):
        self._con = con

    def execute(self, sql, *args):
        return None if sql in ('BEGIN', 'COMMIT', 'ROLLBACK') else self._con.execute(sql, *args)


class ResearchDirectory:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self._shared = None
        with self._open() as con:
            con.execute(PROJECT_DDL)
            con.execute(ENTRY_DDL)
            con.execute(question_log.HIDDEN)

    @contextmanager
    def _open(self, read_only: bool = False):
        if self._shared is not None:
            yield self._shared
            return
        with _connect(self.db_path, read_only=read_only) as con:
            yield con

    @contextmanager
    def one_connection(self):
        """批量写入共用一个连接和事务：全部成功或全部不写。大库每次开关约需几十毫秒，逐条开关很慢。

        期间持有该库的锁，只供单线程的迁移使用。
        """
        with _connect(self.db_path) as con:
            con.execute('BEGIN')
            self._shared = _OneTransaction(con)
            try:
                yield
                con.execute('COMMIT')
            except BaseException:
                con.execute('ROLLBACK')
                raise
            finally:
                self._shared = None

    @staticmethod
    def _visible_sql(project: str, entry: str) -> str:
        return f'''NOT EXISTS (SELECT 1 FROM hidden_questions h WHERE h.session_id = {project}.session_id AND (
            h.target = 'entry:' || {entry}.entry_id OR
            ({entry}.source_entry_id IS NULL AND (h.target = {entry}.run_id OR h.target = {entry}.result_id OR
             h.target = 'question:' || {entry}.question_id))))'''

    def _is_entry_visible(self, con, session_id: str, entry: dict) -> bool:
        target = 'entry:' + entry['entry_id']
        legacy = [target]
        if not entry.get('source_entry_id'):
            legacy.extend(x for x in (entry.get('run_id'), entry.get('result_id')) if x)
            if entry.get('question_id'):
                legacy.append('question:' + entry['question_id'])
        if not legacy:
            return True
        marks = {r[0] for r in con.execute('SELECT target FROM hidden_questions WHERE session_id = ? AND target IN '
                                           '(SELECT * FROM UNNEST(?))', [session_id, legacy]).fetchall()}
        return not marks

    def _visible_entries(self, con, session_id: str, project_id: str) -> list[dict]:
        rows = con.execute('SELECT * FROM research_entries WHERE project_id = ? ORDER BY created_at, entry_id', [project_id]).fetchall()
        return [entry for row in rows if self._is_entry_visible(con, session_id, entry := self._entry_dict(row))]

    @staticmethod
    def _resolve_visible_head(entries: list[dict]) -> dict | None:
        return next((entry for entry in reversed(entries)
                     if entry['status'] == 'done' and (entry.get('result_id') or entry.get('run_id'))), None)

    def _refresh_project_state(self, con, session_id: str, project_id: str) -> None:
        project = self._project(con, session_id, project_id)
        entries = self._visible_entries(con, session_id, project_id)
        head = self._resolve_visible_head(entries)
        latest = head or (entries[-1] if entries else None)
        title, subtitle = project['title'], ''
        if head:
            raw = None
            tables = {r[0] for r in con.execute('SHOW TABLES').fetchall()}
            if head.get('run_id'):
                if 'research_runs' in tables:
                    row = con.execute('SELECT record_json FROM research_runs WHERE run_id = ?', [head['run_id']]).fetchone()
                    raw = row[0] if row else None
            elif head.get('result_id') and 'study_operations' in tables:
                row = con.execute('SELECT execution_json FROM study_operations WHERE session_id = ? AND result_id = ?',
                                  [session_id, head['result_id']]).fetchone()
                raw = row[0] if row else None
            if raw:
                data = json.loads(raw)
                meta = research_index_metadata(data) if head.get('run_id') else quick_index_metadata(data)
                subtitle = meta['subtitle']
                if project['title_source'] == 'auto' and meta['title']:
                    title = meta['title'][:120]
        elif latest and project['title_source'] == 'auto':
            title = (latest.get('question') or '早期研究')[:120]
        state = (head and head['entry_id'], title, subtitle, latest['status'] if latest else project['status'],
                 latest['created_at'] if latest else project['activity_at'])
        before = (project['head_entry_id'], project['title'], project['subtitle'], project['status'], project['activity_at'])
        if state != before:
            con.execute('''UPDATE research_projects SET head_entry_id = ?, title = ?, subtitle = ?, status = ?, activity_at = ?,
                           revision = revision + 1 WHERE project_id = ?''', [*state, project_id])

    def refresh_visibility(self, session_id: str, project_ids: set[str] | None = None) -> None:
        with self._open() as con:
            con.execute('BEGIN')
            try:
                ids = [r[0] for r in con.execute('SELECT project_id FROM research_projects WHERE session_id = ?', [session_id]).fetchall()]
                for project_id in ids if project_ids is None else sorted(set(ids) & project_ids):
                    self._refresh_project_state(con, session_id, project_id)
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise

    def hide_question(self, session_id: str, question_id: str) -> bool:
        with self._open() as con:
            con.execute(question_log._DDL)
            con.execute('BEGIN')
            try:
                row = con.execute('SELECT run_id, result_id FROM question_log WHERE session_id = ? AND question_id = ?',
                                  [session_id, question_id]).fetchone()
                if not row:
                    con.execute('ROLLBACK')
                    return False
                rows = con.execute('''SELECT e.* FROM research_entries e JOIN research_projects p ON p.project_id = e.project_id
                                      WHERE p.session_id = ? AND e.source_entry_id IS NULL
                                      AND (e.question_id = ? OR e.run_id = ? OR e.result_id = ?)''',
                                   [session_id, question_id, row[0], row[1]]).fetchall()
                entries = [self._entry_dict(r) for r in rows]
                targets = {'entry:' + e['entry_id'] for e in entries}
                if row[0] or row[1]:
                    targets.add(row[0] or row[1])
                if not row[0] and not row[1]:
                    targets.add('question:' + question_id)
                for target in targets:
                    con.execute('INSERT OR IGNORE INTO hidden_questions VALUES (?, ?)', [session_id, target])
                con.execute('DELETE FROM question_log WHERE session_id = ? AND question_id = ?', [session_id, question_id])
                for project_id in {e['project_id'] for e in entries}:
                    self._refresh_project_state(con, session_id, project_id)
                con.execute('COMMIT')
                return True
            except Exception:
                con.execute('ROLLBACK')
                raise

    def is_target_hidden(self, session_id: str, target: str) -> bool:
        with self._open(read_only=True) as con:
            return bool(con.execute('SELECT 1 FROM hidden_questions WHERE session_id = ? AND target = ?',
                                    [session_id, target]).fetchone())

    def _project(self, con, session_id: str, project_id: str) -> dict:
        row = con.execute('SELECT * FROM research_projects WHERE project_id = ?', [project_id]).fetchone()
        if not row:
            raise KeyError('研究不存在')
        if row[1] != session_id:
            raise PermissionError('无权访问该研究')
        return self._project_dict(row)

    @staticmethod
    def _project_dict(row) -> dict:
        keys = ('project_id', 'session_id', 'title', 'title_source', 'head_entry_id', 'sample', 'subtitle', 'status',
                'archived_at', 'created_at', 'activity_at', 'revision')
        out = dict(zip(keys, row))
        out.pop('session_id')
        out['archived'] = out.pop('archived_at') is not None
        return out

    def create_project(self, session_id: str, *, title: str, sample: str | None, subtitle: str = '',
                       status: str = 'submitted') -> dict:
        now = _now()
        project_id = _id('RP_')
        with self._open() as con:
            con.execute('INSERT INTO research_projects VALUES (?, ?, ?, ?, NULL, ?, ?, ?, NULL, ?, ?, 0)',
                        [project_id, session_id, title[:120] or '新研究', 'auto', sample, subtitle, status, now, now])
        return self._project_read(session_id, project_id)

    def add_entry(self, session_id: str, project_id: str, *, kind: str, question: str = '', summary: str = '',
                  status: str = 'done', question_id: str | None = None, study_id: str | None = None,
                  result_id: str | None = None, run_id: str | None = None, request_id: str | None = None,
                  parent_entry_id: str | None = None, source_entry_id: str | None = None,
                  created_at: str | None = None, activity_at: str | None = None) -> dict:
        if request_id:
            with self._open(read_only=True) as check:
                existing = check.execute('SELECT entry_id FROM research_entries WHERE project_id = ? AND request_id = ?',
                                         [project_id, request_id]).fetchone()
            if existing:
                return {**self.get(session_id, project_id), 'entry_id': existing[0]}
        with self._open() as con:
            con.execute('BEGIN')
            try:
                project = self._project(con, session_id, project_id)
                if parent_entry_id:
                    parent = con.execute('SELECT parent_entry_id, project_id FROM research_entries WHERE entry_id = ?',
                                         [parent_entry_id]).fetchone()
                    if not parent or parent[1] != project_id:
                        raise ValueError('父成果必须属于同一研究')
                    seen = {parent_entry_id}
                    while parent and parent[0]:
                        next_id = parent[0]
                        if next_id in seen:
                            raise ValueError('研究历程不能形成环')
                        seen.add(next_id)
                        parent = con.execute('SELECT parent_entry_id, project_id FROM research_entries WHERE entry_id = ?',
                                             [next_id]).fetchone()
                entry_id = _id('RE_')
                created = created_at or _now()
                con.execute('INSERT INTO research_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                            [entry_id, project_id, parent_entry_id, source_entry_id, kind, question_id, study_id, result_id,
                             run_id, request_id, question[:2000], summary[:2000], status, created])
                is_result = status == 'done' and bool(result_id or run_id)
                head = entry_id if is_result else project['head_entry_id']
                activity = activity_at or (created if is_result or status in ('awaiting_confirmation', 'needs_clarification')
                                           else project['activity_at'])
                con.execute('UPDATE research_projects SET head_entry_id = ?, status = ?, activity_at = ? WHERE project_id = ?',
                            [head, status, activity, project_id])
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise
        return {**self.get(session_id, project_id), 'entry_id': entry_id}

    def record(self, session_id: str, *, kind: str, question: str, title: str, sample: str, status: str,
               project_id: str | None = None, subtitle: str = '', **refs) -> dict:
        """写入一个提问或成果；已有明确研究归属时复用，否则建立独立研究。"""
        if not project_id:
            found = self.find_by_reference(session_id, study_id=refs.get('study_id'), run_id=refs.get('run_id'))
            project_id = found['project_id'] if found else None
        if not project_id:
            project_id = self.create_project(session_id, title=title or question[:40], sample=sample,
                                             subtitle=subtitle, status=status)['project_id']
        elif title and status == 'done':  # 澄清选项、待确认的追问都不改写名称
            with self._open() as con:
                con.execute("""UPDATE research_projects SET title = ?, sample = ?, subtitle = ? WHERE project_id = ?
                               AND title_source = 'auto' AND head_entry_id IS NULL""",
                            [title[:120], sample, subtitle, project_id])
                if subtitle:  # 副标题始终描述最新成果的期间，名称不随追问变化
                    con.execute('UPDATE research_projects SET subtitle = ? WHERE project_id = ?', [subtitle, project_id])
        parent = refs.pop('parent_entry_id', None)
        if not parent:
            project = self._project_read(session_id, project_id)
            parent = project.get('head_entry_id')
        return self.add_entry(session_id, project_id, kind=kind, question=question, status=status,
                              parent_entry_id=parent, **refs)

    def _project_read(self, session_id: str, project_id: str) -> dict:
        with self._open(read_only=True) as con:
            return self._project(con, session_id, project_id)

    # 同一成果另存后有多条目录项：没有指明从哪项研究进入时，以原研究为准，不落到副本
    def find_by_reference(self, session_id: str, *, study_id: str | None = None, run_id: str | None = None,
                          result_id: str | None = None, question_id: str | None = None) -> dict | None:
        refs = [('study_id', study_id), ('run_id', run_id), ('result_id', result_id), ('question_id', question_id)]
        with self._open(read_only=True) as con:
            for field, value in refs:
                if not value:
                    continue
                if field in ('run_id', 'result_id') and self.is_target_hidden(session_id, value):
                    return None
                rows = con.execute(f'''SELECT e.* FROM research_entries e JOIN research_projects p ON p.project_id=e.project_id
                                       WHERE p.session_id=? AND e.{field}=?
                                       {"AND e.source_entry_id IS NULL" if field == 'question_id' else ''}
                                       ORDER BY e.source_entry_id IS NOT NULL, e.created_at DESC, e.entry_id DESC''',
                                   [session_id, value]).fetchall()
                for row in rows:
                    entry = self._entry_dict(row)
                    if self._is_entry_visible(con, session_id, entry):
                        return self._project(con, session_id, entry['project_id'])
        return None

    def find_entry(self, session_id: str, *, run_id: str | None = None, result_id: str | None = None,
                   study_id: str | None = None, question_id: str | None = None) -> dict | None:
        refs = [('run_id', run_id), ('result_id', result_id), ('study_id', study_id), ('question_id', question_id)]
        with self._open(read_only=True) as con:
            for field, value in refs:
                if not value:
                    continue
                if field in ('run_id', 'result_id') and self.is_target_hidden(session_id, value):
                    return None
                rows = con.execute(f'''SELECT e.* FROM research_entries e JOIN research_projects p ON p.project_id=e.project_id
                                      WHERE p.session_id=? AND e.{field}=?
                                      {"AND e.source_entry_id IS NULL" if field == 'question_id' else ''}
                                      ORDER BY e.source_entry_id IS NOT NULL, e.created_at DESC, e.entry_id DESC''',
                                  [session_id, value]).fetchall()
                for row in rows:
                    entry = self._entry_dict(row)
                    if field == 'study_id' and not entry.get('result_id'):
                        continue
                    if self._is_entry_visible(con, session_id, entry):
                        return entry
        return None

    def entry(self, session_id: str, entry_id: str) -> dict | None:
        with self._open(read_only=True) as con:
            row = con.execute('''SELECT e.* FROM research_entries e JOIN research_projects p ON p.project_id=e.project_id
                                 WHERE p.session_id=? AND e.entry_id=?''', [session_id, entry_id]).fetchone()
            if not row:
                return None
            entry = self._entry_dict(row)
            return entry if self._is_entry_visible(con, session_id, entry) else None

    @staticmethod
    def _entry_dict(row) -> dict:
        keys = ('entry_id', 'project_id', 'parent_entry_id', 'source_entry_id', 'kind', 'question_id', 'study_id',
                'result_id', 'run_id', 'request_id', 'question', 'summary', 'status', 'created_at')
        return dict(zip(keys, row))

    def list(self, session_id: str, *, query: str = '', archived: bool = False, limit: int = 30,
             offset: int = 0) -> dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        visible = self._visible_sql('research_projects', 'e')
        has_visible = f'''(EXISTS (SELECT 1 FROM research_entries e
                          WHERE e.project_id = research_projects.project_id AND {visible})
                          OR NOT EXISTS (SELECT 1 FROM research_entries e WHERE e.project_id = research_projects.project_id))'''
        where = ['session_id = ?', 'archived_at IS ' + ('NOT ' if archived else '') + 'NULL', has_visible]
        values: list[Any] = [session_id]
        if query.strip():
            where.append(f'''(title ILIKE ? OR subtitle ILIKE ? OR EXISTS
                (SELECT 1 FROM research_entries e WHERE e.project_id=research_projects.project_id AND {visible}
                 AND (e.question ILIKE ? OR e.result_id ILIKE ? OR e.run_id ILIKE ?)))''')
            term = '%' + query.strip() + '%'
            values += [term] * 5
        with self._open(read_only=True) as con:
            total = con.execute(f'SELECT count(*) FROM research_projects WHERE {" AND ".join(where)}', values).fetchone()[0]
            counts = con.execute(f'''SELECT count(*), count(archived_at) FROM research_projects
                                     WHERE session_id = ? AND {has_visible}''', [session_id]).fetchone()
            rows = con.execute(f'''SELECT * FROM research_projects WHERE {" AND ".join(where)}
                                   ORDER BY activity_at DESC, project_id DESC LIMIT ? OFFSET ?''',
                               [*values, limit, offset]).fetchall()
            items = []
            for row in rows:
                item = self._project_dict(row)
                entries = self._visible_entries(con, session_id, item['project_id'])
                head = self._resolve_visible_head(entries)
                latest = head or (entries[-1] if entries else None)
                if latest and item['head_entry_id'] != (head and head['entry_id']):
                    item['head_entry_id'] = head and head['entry_id']
                    item['status'] = latest['status']
                    item['activity_at'] = latest['created_at']
                    item['subtitle'] = ''
                    if item['title_source'] == 'auto':
                        item['title'] = (latest.get('question') or '早期研究')[:120]
                item['head'] = ({k: head.get(k) for k in ('kind', 'result_id', 'run_id', 'study_id')} if head else None)
                items.append(item)
        return {'items': items, 'total': total, 'limit': limit, 'offset': offset,
                # 不受搜索和归档筛选影响：判断是否首次使用、归档入口是否有内容
                'all_total': counts[0], 'archived_total': counts[1]}

    def projects_with_runs(self, session_id: str, run_ids: set[str]) -> set[str]:
        """一次解析当前会话中这些运行所属的项目。"""
        if not run_ids:
            return set()
        with self._open(read_only=True) as con:
            rows = con.execute('''SELECT DISTINCT e.project_id FROM research_entries e
                                  JOIN research_projects p ON p.project_id = e.project_id
                                  WHERE p.session_id = ? AND e.run_id IN (SELECT * FROM UNNEST(?))''',
                               [session_id, list(run_ids)]).fetchall()
        return {row[0] for row in rows}

    def get(self, session_id: str, project_id: str, *, entry_id: str | None = None,
            history_limit: int = 50, history_offset: int = 0) -> dict:
        with self._open(read_only=True) as con:
            project = self._project(con, session_id, project_id)
            thin = self._visible_entries(con, session_id, project_id)
            raw_total = con.execute('SELECT count(*) FROM research_entries WHERE project_id = ?', [project_id]).fetchone()[0]
            if not thin and raw_total:
                raise KeyError('研究不存在或已隐藏')
            head = self._resolve_visible_head(thin)
            latest = head or (thin[-1] if thin else None)
            if latest and project['head_entry_id'] != (head and head['entry_id']):
                project['head_entry_id'] = head and head['entry_id']
                project['status'] = latest['status']
                project['activity_at'] = latest['created_at']
                project['subtitle'] = ''
                if project['title_source'] == 'auto':
                    project['title'] = (latest.get('question') or '早期研究')[:120]
            target = None
            if entry_id:
                target = next((e for e in thin if e['entry_id'] == entry_id), None)
                if not target:
                    raise KeyError('成果不属于该研究或已隐藏')
            else:
                target = head or latest
            rows = sorted(thin, key=lambda e: (e['created_at'], e['entry_id']), reverse=True)
            rows = rows[history_offset:history_offset + history_limit]
        outcomes, attempts = fold_history(thin, project['head_entry_id'])
        return {'project': project, 'entries': rows,
                'history_total': len(thin), 'history_limit': history_limit, 'history_offset': history_offset,
                'selected_entry_id': target['entry_id'] if target else None, 'selected_entry': target,
                'outcomes': outcomes, 'attempts': attempts}

    def rename(self, session_id: str, project_id: str, title: str, *, expected_revision: int) -> dict:
        if not title.strip():
            raise ValueError('研究名称不能为空')
        with self._open() as con:
            project = self._project(con, session_id, project_id)
            if project['revision'] != expected_revision:
                raise ValueError('研究目录已更新，请刷新后重试')
            con.execute("UPDATE research_projects SET title=?, title_source='user', revision=revision+1 WHERE project_id=?",
                        [title.strip()[:120], project_id])
        return self.get(session_id, project_id)

    def archive(self, session_id: str, project_id: str, archived: bool, *, expected_revision: int) -> dict:
        with self._open() as con:
            project = self._project(con, session_id, project_id)
            if project['revision'] != expected_revision:
                raise ValueError('研究目录已更新，请刷新后重试')
            con.execute('UPDATE research_projects SET archived_at=?, revision=revision+1 WHERE project_id=?',
                        [_now() if archived else None, project_id])
        return self.get(session_id, project_id)

    def update_run_status(self, session_id: str, run_id: str, status: str, *, title: str = '',
                          subtitle: str = '') -> dict | None:
        entry = self.find_entry(session_id, run_id=run_id)
        if not entry:
            return None
        with self._open() as con:
            con.execute('BEGIN')
            con.execute('UPDATE research_entries SET status=? WHERE entry_id=?', [status, entry['entry_id']])
            project = self._project(con, session_id, entry['project_id'])
            head_id = project['head_entry_id']
            newer = False
            if head_id and head_id != entry['entry_id']:
                head_at = con.execute('SELECT created_at FROM research_entries WHERE entry_id=?', [head_id]).fetchone()
                newer = bool(head_at and entry['created_at'] > head_at[0])
            # 追问在当前成果之后提出：完成后成为最新；更早提出、迟到完成的不回退
            is_current = not head_id or head_id == entry['entry_id'] or newer
            head = entry['entry_id'] if status == 'done' and is_current else head_id
            if status == 'done' and is_current:
                if title and not head_id and project['title_source'] == 'auto':
                    con.execute('UPDATE research_projects SET title=? WHERE project_id=?', [title[:120], project['project_id']])
                if subtitle:
                    con.execute('UPDATE research_projects SET subtitle=? WHERE project_id=?', [subtitle, project['project_id']])
            con.execute('UPDATE research_projects SET status=?, head_entry_id=?, activity_at=? WHERE project_id=?',
                        [status if is_current else project['status'], head,
                         _now() if is_current and status == 'done' else project['activity_at'], project['project_id']])
            con.execute('COMMIT')
        return self.get(session_id, entry['project_id'])

    def save_as(self, session_id: str, entry_id: str) -> dict:
        entry = self.entry(session_id, entry_id)
        if not entry:
            raise KeyError('成果不存在或已隐藏')
        project = self._project_read(session_id, entry['project_id'])
        created = self.create_project(session_id, title=project['title'] + ' · 副本', sample=project['sample'],
                                      subtitle=project['subtitle'] or '', status=entry['status'])
        with self._open() as con:  # 副本名称已确定，不再按成果重算
            con.execute("UPDATE research_projects SET title_source='user' WHERE project_id=?", [created['project_id']])
        return self.add_entry(session_id, created['project_id'], kind=entry['kind'], question=entry['question'] or '',
                              summary=entry['summary'] or '', status=entry['status'], question_id=None,
                              study_id=entry.get('study_id'), result_id=entry.get('result_id'), run_id=entry.get('run_id'),
                              request_id='save-as:' + entry_id, source_entry_id=entry_id)


    def refresh_auto_titles(self, session_id: str, limit: int = 100) -> int:
        """旧目录沿用提问原文作标题：按最新成果补一次短标题和期间。只改索引，不碰原记录和用户自定义名称。"""
        with self._open(read_only=True) as con:
            tables = {r[0] for r in con.execute('SHOW TABLES').fetchall()}
            rows = con.execute('''SELECT p.project_id, e.result_id, e.run_id FROM research_projects p
                                  JOIN research_entries e ON e.entry_id = p.head_entry_id
                                  WHERE p.session_id=? AND p.title_source='auto' AND coalesce(p.subtitle, '')=''
                                  ORDER BY p.activity_at DESC LIMIT ?''', [session_id, limit]).fetchall()
            found = []
            for project_id, result_id, run_id in rows:
                raw = None
                if run_id and 'research_runs' in tables:
                    raw = con.execute('SELECT record_json FROM research_runs WHERE run_id=?', [run_id]).fetchone()
                elif result_id and 'study_operations' in tables:
                    raw = con.execute('SELECT execution_json FROM study_operations WHERE session_id=? AND result_id=?',
                                      [session_id, result_id]).fetchone()
                if not raw or not raw[0]:
                    continue
                data = json.loads(raw[0])
                meta = research_index_metadata(data) if run_id else quick_index_metadata(data)
                if meta['subtitle']:
                    found.append((meta['title'][:120], meta['subtitle'], project_id))
        if found:
            with self._open() as con:
                for row in found:
                    con.execute("""UPDATE research_projects SET title=?, subtitle=? WHERE project_id=?
                                   AND title_source='auto' AND coalesce(subtitle, '')=''""", list(row))
        return len(found)


def fold_history(entries: list[dict], head_entry_id: str | None) -> tuple[list[dict], list[dict]]:
    """把提问、待确认、澄清、重试折成有效成果。entries 按时间先后；返回均为新到旧。"""
    by_id = {e['entry_id']: e for e in entries}
    is_outcome = lambda e: e['status'] == 'done' and bool(e['result_id'] or e['run_id'])  # noqa: E731
    settled = {e['question_id'] for e in entries if is_outcome(e) and e['question_id']}
    outcomes, attempts = [], []
    for e in entries:
        if is_outcome(e):
            parent = by_id.get(e['parent_entry_id'])
            seen = set()
            while parent and not is_outcome(parent) and parent['entry_id'] not in seen:
                seen.add(parent['entry_id'])
                parent = by_id.get(parent['parent_entry_id'])
            outcomes.append({
                'entry_id': e['entry_id'], 'kind': e['kind'], 'created_at': e['created_at'], 'question': e['question'],
                'label': _outcome_label(e, by_id, first=not outcomes),
                'parent_entry_id': parent['entry_id'] if parent and is_outcome(parent) else None,
                'latest': e['entry_id'] == head_entry_id})
        elif not (e['question_id'] and e['question_id'] in settled):
            attempts.append({k: e[k] for k in ('entry_id', 'kind', 'created_at', 'question', 'status')})
    return outcomes[::-1], attempts[::-1]


def _outcome_label(entry: dict, by_id: dict, *, first: bool) -> str:
    """历次结果的行名：写这一步改了什么；沿用用户自己的说法，不推断。"""
    if entry['kind'] == 'update':
        return '更新数据'
    if first:
        return '首次提问'
    text = ' '.join((entry['question'] or '').split())
    if entry['kind'] == 'research':
        followup = ' '.join((entry['summary'] or '').split())
        if followup and followup not in ('深入研究', '首次深入研究', '更新数据版本'):
            text = followup
        else:
            return '深入研究'
    return text[:40] or '追问'


def _short_name(name: Any) -> str:
    text = str(name or '')
    return re.sub(r'（[^（）]*）', '', text).strip() or text


def _company_label(names: list) -> str:
    """一两家写全，更多写成“甲等 N 家”。"""
    names = [_short_name(n) for n in names]
    return f'{names[0]}等 {len(names)} 家' if len(names) > 2 else '与'.join(names)


def _metric_label(metric_id: str) -> str:
    from .dictionary import get_metric
    try:
        name = get_metric(metric_id)['zh_name']
    except KeyError:
        return '其他指标'
    return re.sub(r'（[^（）]*）$', '', name.replace('销售净利率', '净利率').replace('净资产收益率（ROE）', 'ROE'))


# 指标很多时按提问的主题命名；只有研究确实用到了这一类指标才采用
_THEMES = (
    (r'负债|借款|债务|偿债', '负债结构', ('liabilit', 'debt', 'borrowing')),
    (r'成本费用|费用结构', '成本费用结构', ('expense', 'cost_of')),
    (r'现金|收回来', '现金流质量', ('cash', 'ocf')),
    (r'利润质量', '利润质量', ('cash', 'ocf', 'accrual')),
    (r'杜邦', '杜邦分解', ('roe', 'margin', 'equity_multiplier')),
    (r'盈利|赚钱|利润率', '盈利能力', ('margin', 'roe', 'roa', 'profit')),
    (r'财务状况|衰落', '财务状况', ('',)),
    (r'增长|成长|变牛|变好|变差', '增长与盈利', ('growth', 'revenue', 'profit')),
    (r'资产', '资产结构', ('assets',)),
    (r'利润', '利润变化', ('profit', 'margin')),
)


def _theme(metric_ids: list[str], question: str) -> str:
    if len(metric_ids) > 2:
        for pattern, label, keys in _THEMES:
            if re.search(pattern, question) and any(k in m for m in metric_ids for k in keys):
                return label
    labels = list(dict.fromkeys(_metric_label(m) for m in metric_ids))
    if len(labels) > 2:
        return f'{labels[0]}等 {len(labels)} 项'
    return '与'.join(labels)


def _span(years: list) -> str:
    ys = sorted({int(y) for y in years if str(y or '').isdigit()})
    if not ys:
        return ''
    return str(ys[0]) if len(ys) == 1 else f'{ys[0]}–{ys[-1]}'


def quick_index_metadata(execution: dict) -> dict[str, str]:
    """快答的目录名称：公司、指标、操作全部取自已核验的方案与结果。"""
    plan = execution.get('plan') or {}
    result = execution.get('result') or {}
    task = plan.get('task')
    names = {r.get('code'): _short_name(r.get('name')) for r in result.get('records') or [] if r.get('name')}
    group = (result.get('groups') or [{}])[0] or {}
    code = plan.get('company_code')
    name = _short_name(group.get('target_name')) or names.get(code) or str(code or '')
    years = plan.get('years') or [plan.get('year')]
    title = ''
    if task == 'peer_compare':
        title = f"{name} · {_metric_label(plan.get('metric'))}排名"
    elif task == 'company_lookup':
        codes = plan.get('company_codes') or []
        if len(codes) > 1:
            name = _company_label([names.get(c) or c for c in codes])
        title = f"{name} · {_theme(list(plan.get('metrics') or []), '')}"
    elif task == 'dupont':
        title = f'{name} · 杜邦分解'
        years = [plan.get('base_year') or int(plan.get('year') or 1) - 1, plan.get('year')]
    elif task == 'screen':
        metrics = list(dict.fromkeys(c.get('metric') for c in plan.get('conditions') or [] if c.get('metric')))
        title = f'{_theme(metrics, "")}筛选'
    elif task == 'compare':
        title = (f"{_metric_label((plan.get('group_by') or {}).get('metric'))}分组 · "
                 f"{_metric_label((plan.get('outcome') or {}).get('metric'))}")
    return {'title': title, 'subtitle': _span(years)}


def research_index_metadata(record: dict) -> dict[str, str]:
    """从已确认方案生成目录标题与期间副标题，不调用模型，也不读取其他快照。"""
    steps = record.get('steps') or []
    results = record.get('results') or []
    args = (steps[0].get('args') or {}) if steps else {}
    name = ''
    for r in results:  # 第一步可能只是覆盖检查，取最先给出公司名的结果
        out = r.get('output') or {}
        name = out.get('name') or ''
        if not name and out.get('companies'):
            name = _company_label([x.get('name') or x.get('code') for x in out['companies']])
        if not name and out.get('members') and len(results) == 1:
            name = out['members'][0].get('name') or out['members'][0].get('code') or ''
        if name:
            break
    name = name or args.get('company') or args.get('target') or ''
    metric_ids = []
    for step in steps:
        a = step.get('args') or {}
        for mid in ([a.get('metric')] if a.get('metric') else []) + list(a.get('metrics') or []):
            if mid and mid not in metric_ids:
                metric_ids.append(mid)
    name = _short_name(name)
    theme = _theme(metric_ids, record.get('question') or '')
    if not theme or theme == '其他指标':
        theme = '财务研究'
    if len(metric_ids) == 1 and steps and steps[0].get('op') == 'cross_section':
        theme += '排名'
    title = f'{name} · {theme}' if name else (record.get('question') or '')[:40]
    years = [p.get('year') or p.get('fiscal_year') for r in results for m in (r.get('output') or {}).get('metrics') or []
             for p in m.get('points') or []]
    if not any(years):
        years = [y for st in steps for y in [(st.get('args') or {}).get('year'), *((st.get('args') or {}).get('years') or [])]]
    return {'title': title or '新研究', 'subtitle': _span(years)}
