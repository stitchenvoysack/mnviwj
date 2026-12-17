# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G6 历史关系迁移：只读扫描原表，事务写入薄索引，不改原始内容。"""
from __future__ import annotations

import json
import os
import shutil
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from .research_directory import ResearchDirectory
from .storage import _SCHEMA_MIGRATIONS_DDL, _connect, _get_db_lock


def _at(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or '')


def _title(question: str) -> str:
    text = ' '.join((question or '').split())
    return text[:36] + ('…' if len(text) > 36 else '') if text else '早期研究'


class _Groups:
    def __init__(self):
        self.parent = {}
        self.entries = defaultdict(list)
        self.issues = []

    def add(self, node, entry):
        self.parent.setdefault(node, node)
        self.entries[node].append(entry)

    def find(self, node):
        while self.parent.get(node, node) != node:
            self.parent[node] = self.parent.get(self.parent[node], self.parent[node])
            node = self.parent[node]
        return node

    def union(self, a, b):
        if a not in self.parent or b not in self.parent:
            return
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra

    def groups(self):
        out = defaultdict(list)
        for node, entries in self.entries.items():
            out[self.find(node)].extend(entries)
        return list(out.values())


def _scan(db_path: Path | str) -> tuple[list[dict], dict]:
    groups = _Groups()
    hidden_skipped = 0
    with _connect(db_path, read_only=True) as con:
        tables = {r[0] for r in con.execute('SHOW TABLES').fetchall()}
        hidden = set()
        if 'hidden_questions' in tables:
            hidden = set(con.execute('SELECT session_id,target FROM hidden_questions').fetchall())
        hidden_skipped = len(hidden)
        question_rows = []
        if 'question_log' in tables:
            question_rows = con.execute('''SELECT session_id,question_id,created_at,mode,sample,question,status,study_id,result_id,run_id,operation_id
                                           FROM question_log''').fetchall()
        questions = []
        by_result, by_operation = {}, {}
        for row in question_rows:
            session, qid, created, mode, sample, question, status, study, result, run, operation = row
            item = {'session': session, 'question_id': qid, 'created_at': _at(created), 'kind': 'research' if run else 'quick',
                    'sample': sample, 'question': question, 'status': status, 'study_id': study, 'result_id': result,
                    'run_id': run, 'operation_id': operation}
            questions.append(item)
            if result:
                by_result[(session, result)] = item
            if operation:
                by_operation[(session, operation)] = item
        if 'study_operations' in tables and 'studies' in tables:
            rows = con.execute('''SELECT o.session_id,o.study_id,o.result_id,o.operation_id,o.created_at,s.question
                                  FROM study_operations o JOIN studies s ON s.study_id=o.study_id AND s.session_id=o.session_id''').fetchall()
            for session, study, result, operation, created, study_question in rows:
                if not result:
                    continue
                question = by_result.get((session, result)) or by_operation.get((session, operation))
                sample = (question or {}).get('sample')
                text = (question or {}).get('question') or study_question
                status = (question or {}).get('status') or 'done'
                groups.add(('quick', session, study), {
                    'kind': 'quick', 'session': session, 'study_id': study, 'result_id': result,
                    'question_id': (question or {}).get('question_id'), 'request_id': 'result:' + result,
                    'question': text, 'status': status, 'created_at': _at(created), 'sample': sample})
        for item in questions:
            session = item['session']
            target = item.get('run_id') or item.get('result_id')
            if target and (session, target) in hidden:
                continue
            if item.get('run_id'):
                continue
            if item.get('study_id'):
                node = ('quick', session, item['study_id'])
                groups.add(node, {**item, 'request_id': 'question:' + item['question_id']})
            elif not item.get('result_id'):
                groups.add(('attempt', session, item['question_id']), item)

        research = []
        if 'research_runs' in tables:
            rows = con.execute('SELECT session_id,record_json FROM research_runs').fetchall()
            for session, raw in rows:
                record = json.loads(raw)
                if (session, record['run_id']) in hidden:
                    continue
                status = 'done' if record.get('status') in ('done', 'budget_exhausted') else record.get('status', 'submitted')
                update = bool(record.get('update_of'))
                entry = {'kind': 'update' if update else 'research', 'session': session, 'run_id': record['run_id'],
                         'question_id': None, 'request_id': 'run:' + record['run_id'], 'question': record.get('question'),
                         'summary': record.get('followup') or ('更新数据版本' if update else '首次深入研究'),
                         'status': status, 'created_at': _at(record.get('created_at')), 'sample': record.get('sample'),
                         'record': record}
                node = ('research', session, record['run_id'])
                groups.add(node, entry)
                research.append((node, record))
        for node, record in research:
            session = record['session_id'] if 'session_id' in record else node[1]
            for other, label in ((record.get('parent_run_id'), 'parent'), ((record.get('update_of') or {}).get('run_id'), 'update')):
                if not other:
                    continue
                target = ('research', session, other)
                if target not in groups.parent:
                    groups.issues.append({'kind': 'missing_' + label, 'run_id': record['run_id']})
                    continue
                groups.union(node, target)
            source = (record.get('source_quick') or {}).get('study_id')
            if source:
                target = ('quick', session, source)
                if target in groups.parent:
                    groups.union(node, target)
    projects = []
    for entries in groups.groups():
        unique = {}
        for entry in entries:
            key = ('run:' + entry['run_id'] if entry.get('run_id') else
                   'result:' + entry['result_id'] if entry.get('result_id') else
                   entry.get('request_id') or 'question:' + str(entry.get('question_id')))
            unique.setdefault(key, entry)
        entries = sorted(unique.values(), key=lambda e: (e.get('created_at') or '', e.get('request_id') or ''))
        visible = [e for e in entries if not ((e['session'], e.get('run_id') or e.get('result_id')) in hidden)]
        if not visible:
            continue
        entries = visible
        first = visible[0]
        latest = visible[-1]
        head = next((e for e in reversed(visible) if e['status'] == 'done' and (e.get('run_id') or e.get('result_id'))), None)
        projects.append({'session': first['session'], 'title': _title(first.get('question') or ''),
                         'sample': first.get('sample'), 'status': latest['status'], 'entries': entries,
                         'head_request': head and head.get('request_id')})
    summary = {'projects': len(projects), 'entries': sum(len(p['entries']) for p in projects),
               'sessions': len({p['session'] for p in projects}), 'hidden_skipped': hidden_skipped,
               'issues': groups.issues}
    return projects, summary


def migration_preview(db_path: Path | str) -> dict:
    _, summary = _scan(db_path)
    return summary


def migrate_directory(db_path: Path | str) -> dict:
    projects, preview = _scan(db_path)
    directory = ResearchDirectory(db_path)
    with directory.one_connection():
        return _write_directory(directory, projects, preview)


def _write_directory(directory: ResearchDirectory, projects: list[dict], preview: dict) -> dict:
    added_projects = added_entries = 0
    touched: dict[str, set[str]] = defaultdict(set)
    for group in projects:
        session = group['session']
        existing = None
        for entry in group['entries']:
            existing = directory.find_by_reference(session, study_id=entry.get('study_id'), run_id=entry.get('run_id'),
                                                   result_id=entry.get('result_id'), question_id=entry.get('question_id'))
            if existing:
                break
        if existing:
            project_id = existing['project_id']
        else:
            created = directory.create_project(session, title=group['title'], sample=group.get('sample'),
                                               status=group['status'])
            project_id = created['project_id']
            added_projects += 1
        entry_ids = {}
        for entry in group['entries']:
            request_id = entry.get('request_id') or 'question:' + str(entry.get('question_id'))
            before = directory.get(session, project_id)['history_total']
            parent = None
            record = entry.get('record') or {}
            parent_run = record.get('parent_run_id') or (record.get('update_of') or {}).get('run_id')
            if parent_run:
                parent_item = directory.find_entry(session, run_id=parent_run)
                if parent_item and parent_item['project_id'] == project_id:
                    parent = parent_item['entry_id']
            elif entry.get('kind') == 'research' and record.get('source_quick'):
                parent_item = directory.find_entry(session, study_id=record['source_quick'].get('study_id'))
                if parent_item and parent_item['project_id'] == project_id:
                    parent = parent_item['entry_id']
            directory.add_entry(session, project_id, kind=entry['kind'], question=entry.get('question') or '',
                                summary=entry.get('summary') or '', status=entry['status'], question_id=entry.get('question_id'),
                                study_id=entry.get('study_id'), result_id=entry.get('result_id'), run_id=entry.get('run_id'),
                                request_id=request_id, parent_entry_id=parent, created_at=entry.get('created_at') or None,
                                activity_at=entry.get('created_at') or None)
            if directory.get(session, project_id)['history_total'] > before:
                added_entries += 1
                touched[session].add(project_id)
            if entry.get('request_id'):
                entry_ids[entry['request_id']] = request_id
    for session, ids in touched.items():  # 原来就完整的研究不刷新，名称和时间保持不变
        directory.refresh_visibility(session, ids)
    return {**preview, 'added_projects': added_projects, 'added_entries': int(added_entries)}


BACKFILL = 'research_directory_backfill_v1'


def _has_missing(db_path: Path, projects: list[dict]) -> bool:
    with _connect(db_path, read_only=True) as con:
        if 'research_entries' not in {r[0] for r in con.execute('SHOW TABLES').fetchall()}:
            return bool(projects)
        known = {x for row in con.execute('SELECT run_id, result_id, question_id FROM research_entries').fetchall() for x in row if x}
    return any(not known & {e.get('run_id'), e.get('result_id'), e.get('question_id')}
               for p in projects for e in p['entries'])


def backfill_directory_once(db_path: Path | str) -> dict | None:
    """服务启动时调用：把目录功能出现之前的研究补进目录，每个库只做一次。

    有内容要补时先备份。原记录不改；中途失败则全部不写，下次启动重试。
    """
    path = Path(db_path)
    if not path.is_file():
        return None
    with _get_db_lock(path):
        with _connect(path) as con:
            con.execute(_SCHEMA_MIGRATIONS_DDL)
            if con.execute('SELECT 1 FROM schema_migrations WHERE name = ?', [BACKFILL]).fetchone():
                return None
            con.execute('CHECKPOINT')
        projects, _ = _scan(path)
        result = {'added_projects': 0, 'added_entries': 0}
        if _has_missing(path, projects):
            backup = path.with_name(path.name + '.pre_directory_v1.bak')
            if not backup.exists():
                partial = backup.with_name(backup.name + '.tmp')
                shutil.copy2(path, partial)
                os.replace(partial, backup)
            done = migrate_directory(path)
            result = {k: done[k] for k in result}
        with _connect(path) as con:
            con.execute('INSERT INTO schema_migrations (name) VALUES (?)', [BACKFILL])
    return result


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='G6 研究目录迁移：默认只读预览，--apply 才写入薄索引')
    parser.add_argument('database')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    result = migrate_directory(args.database) if args.apply else migration_preview(args.database)
    print(json.dumps(result, ensure_ascii=False, indent=2))
