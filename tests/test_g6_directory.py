from __future__ import annotations

import json
from pathlib import Path
from datetime import datetime, timedelta

import pytest

from finance_lab import question_log as log
from finance_lab.research_directory import ResearchDirectory
from finance_lab.research_migration import migrate_directory, migration_preview
from finance_lab.research_store import ResearchStore
from finance_lab.storage import _connect


def test_directory_rename_archive_save_as_and_permissions(tmp_path):
    directory = ResearchDirectory(tmp_path / 'directory.duckdb')
    project = directory.create_project('s', title='公司 X · 毛利率', sample='c15', status='awaiting_confirmation')
    assert project['head_entry_id'] is None
    activity = project['activity_at']
    directory.add_entry('s', project['project_id'], kind='quick', question='2024 年毛利率', status='done',
                        result_id='RS_1', study_id='ST_1', request_id='request-1')
    changed = directory.get('s', project['project_id'])
    assert changed['project']['head_entry_id'] and changed['project']['status'] == 'done'
    activity = changed['project']['activity_at']
    renamed = directory.rename('s', project['project_id'], '自定义研究', expected_revision=0)
    assert renamed['project']['title'] == '自定义研究' and renamed['project']['activity_at'] == activity
    archived = directory.archive('s', project['project_id'], True, expected_revision=1)
    assert archived['project']['archived'] and archived['project']['activity_at'] == activity
    assert directory.list('s')['total'] == 0 and directory.list('s', archived=True)['total'] == 1
    restored = directory.archive('s', project['project_id'], False, expected_revision=2)
    assert not restored['project']['archived']
    assert directory.list('s', query='毛利率')['total'] == 1
    assert directory.list('s', query='自定义研究')['total'] == 1
    with pytest.raises(PermissionError):
        directory.get('other', project['project_id'])

    entry = directory.get('s', project['project_id'])['entries'][0]
    copied = directory.save_as('s', entry['entry_id'])
    assert copied['project']['project_id'] != project['project_id']
    assert copied['project']['head_entry_id'] != project['head_entry_id']
    assert copied['entries'][0]['result_id'] == 'RS_1' and copied['entries'][0]['source_entry_id'] == entry['entry_id']
    assert directory.get('s', project['project_id'])['project']['title'] == '自定义研究'


def test_directory_pagination_and_opening_do_not_change_activity(tmp_path):
    directory = ResearchDirectory(tmp_path / 'directory.duckdb')
    for i in range(55):
        directory.create_project('s', title=f'研究 {i:02d}', sample='c15')
    first = directory.list('s', limit=30)
    second = directory.list('s', limit=30, offset=30)
    assert first['total'] == second['total'] == 55 and len(first['items']) == 30 and len(second['items']) == 25
    assert not {x['project_id'] for x in first['items']} & {x['project_id'] for x in second['items']}
    item = first['items'][0]
    before = directory.list('s')['items']
    directory.get('s', item['project_id'])
    assert directory.list('s')['items'] == before


def _quick(db, session, study, result, question, created, *, hide=False):
    qid = log.submit(db, session, mode='quick', question=question, sample='c15', study_id=study, result_id=result)
    log.update(db, qid, status='done')
    with _connect(db) as con:
        con.execute('UPDATE question_log SET created_at=?, updated_at=? WHERE question_id=?', [created, created, qid])
    if hide:
        log.delete(db, session, qid)


def _research(store, session, run, *, parent=None, update=None, source=None, created):
    record = {'run_id': run, 'sample': 'c15', 'question': '毛利率研究', 'status': 'done', 'revision': 0,
              'created_at': created, 'updated_at': created, 'dataset': 'x', 'steps': [], 'results': [],
              'parent_run_id': parent, 'update_of': update, 'source_quick': source}
    if update:
        record['update_of'] = {**update, 'revision': 0, 'snapshot_id': 'target-' + run, 'plan_digest': 'plan'}
    if source:
        record['source_quick'] = source
    store.save(session, record)


def test_migration_groups_full_workflow_without_hidden_or_cross_session_leaks(tmp_path):
    db = tmp_path / 'history.duckdb'
    for i in range(9):
        _quick(db, 's', 'ST_chain', f'RS_{i}', '公司 X 毛利率' if i == 0 else f'追问 {i}', f'2026-01-01T00:{i:02d}:00')
    store = ResearchStore(db)
    _research(store, 's', 'RR_convert', source={'study_id': 'ST_chain', 'result_id': 'RS_8'}, created='2026-02-01T00:00:00')
    _research(store, 's', 'RR_update1', update={'run_id': 'RR_convert'}, created='2026-03-01T00:00:00')
    _research(store, 's', 'RR_update2', update={'run_id': 'RR_update1'}, created='2026-04-01T00:00:00')
    _quick(db, 's', 'ST_same1', 'RS_same1', '独立同题', '2026-05-01T00:00:00')
    _quick(db, 's', 'ST_same2', 'RS_same2', '独立同题', '2026-05-02T00:00:00')
    _quick(db, 's', 'ST_hidden', 'RS_hidden', '隐藏问题', '2026-05-03T00:00:00', hide=True)
    _quick(db, 'other', 'ST_other', 'RS_other', '其他会话', '2026-05-04T00:00:00')
    attempt = log.submit(db, 's', mode='quick', question='没有成果的失败尝试', sample='c15')
    log.update(db, attempt, status='failed')

    preview = migration_preview(db)
    assert preview['projects'] == 5 and preview['entries'] == 16 and preview['hidden_skipped'] == 1
    first = migrate_directory(db)
    assert first['added_projects'] == 5 and first['added_entries'] == 16
    directory = ResearchDirectory(db)
    projects = directory.list('s', limit=10)['items']
    assert len(projects) == 4
    chain = directory.find_by_reference('s', study_id='ST_chain')
    detail = directory.get('s', chain['project_id'])
    assert detail['history_total'] == 12
    assert detail['project']['head_entry_id']
    head = next(e for e in detail['entries'] if e['entry_id'] == detail['project']['head_entry_id'])
    assert head['run_id'] == 'RR_update2'
    assert directory.list('s', query='独立同题')['total'] == 2
    assert directory.list('s', query='隐藏问题')['total'] == 0
    assert directory.list('other')['total'] == 1
    assert directory.find_by_reference('other', study_id='ST_chain') is None
    original_digests = _original_digests(db)
    second = migrate_directory(db)
    assert second['added_projects'] == 0 and second['added_entries'] == 0
    assert _original_digests(db) == original_digests


def test_directory_api_tracks_quick_conversion_and_save_as(tmp_path):
    from fastapi.testclient import TestClient
    from finance_lab.api import create_app

    client = TestClient(create_app(tmp_path / 'api.duckdb'))
    parsed = client.post('/api/v1/parse', json={
        'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'mode': 'rule'}).json()
    listed = client.get('/api/v1/research-projects').json()
    assert listed['total'] == 1
    project_id = listed['items'][0]['project_id']
    confirmed = client.post('/api/v1/confirm', json={'sample': 'c15', **{k: parsed[k] for k in (
        'candidate_digest', 'operation_id', 'expected_revision')}})
    assert confirmed.status_code == 200, confirmed.text
    result_id = confirmed.json()['execution']['e1']['result_id']
    listed = client.get('/api/v1/research-projects').json()
    assert listed['total'] == 1 and listed['items'][0]['head']['result_id'] == result_id
    converted = client.post(f'/api/v1/records/{result_id}/research')
    assert converted.status_code == 200, converted.text
    detail = client.get(f'/api/v1/research-projects/{project_id}').json()
    assert detail['history_total'] == 3
    head = next(e for e in detail['entries'] if e['entry_id'] == detail['project']['head_entry_id'])
    assert head['run_id'] == converted.json()['run_id']
    assert client.post(f"/api/v1/research/{converted.json()['run_id']}/update", json={'expected_revision': 0}).status_code == 200
    assert client.get(f'/api/v1/research-projects/{project_id}').json()['history_total'] == 3

    renamed = client.patch(f'/api/v1/research-projects/{project_id}', json={'title': '茅台盈利能力', 'expected_revision': 0})
    assert renamed.status_code == 200 and renamed.json()['project']['title'] == '茅台盈利能力'
    current = client.get(f'/api/v1/research-projects/{project_id}').json()
    copied = client.post(f'/api/v1/research-projects/{project_id}/save-as', json={'entry_id': current['selected_entry_id']})
    assert copied.status_code == 200, copied.text
    assert copied.json()['project']['project_id'] != project_id
    assert client.get('/api/v1/research-projects').json()['total'] == 2
    other = TestClient(create_app(tmp_path / 'api.duckdb'))
    other.get('/api/v1/research-projects')
    assert other.get('/api/v1/research-projects').json()['total'] == 0
    assert other.get(f'/api/v1/research-projects/{project_id}').status_code in (403, 404)


def test_late_completion_cannot_move_current_head_back(tmp_path):
    directory = ResearchDirectory(tmp_path / 'late.duckdb')
    project = directory.create_project('s', title='研究', sample='c15')
    directory.add_entry('s', project['project_id'], kind='research', run_id='RR_old', request_id='old',
                        status='awaiting_confirmation', created_at='2026-01-01T00:00:00')
    directory.add_entry('s', project['project_id'], kind='research', run_id='RR_new', request_id='new',
                        status='done', created_at='2026-01-02T00:00:00')
    current = directory.get('s', project['project_id'])
    activity = current['project']['activity_at']
    directory.update_run_status('s', 'RR_old', 'done')
    after = directory.get('s', project['project_id'])
    assert after['project']['head_entry_id'] == current['project']['head_entry_id']
    assert after['project']['activity_at'] == activity
    assert after['entries'][0]['run_id'] == 'RR_new'


def test_migration_220_entries_cross_page_parents_and_independent_duplicates(tmp_path):
    db = tmp_path / 'large.duckdb'
    base = datetime(2026, 1, 1)
    for study in range(12):
        for step in range(10):
            n = study * 10 + step
            _quick(db, 's', f'ST_{study}', f'RS_{study}_{step}', '独立同题' if study else '公司 X 毛利率',
                   (base + timedelta(minutes=n)).isoformat())
    store = ResearchStore(db)
    for i in range(100):
        run = f'RR_{i}'
        _research(store, 's', run, parent=f'RR_{i-1}' if i else None,
                  update={'run_id': f'RR_{i-1}'} if i in (1, 2) else None,
                  source={'study_id': 'ST_0', 'result_id': 'RS_0_9'} if i == 0 else None,
                  created=(datetime(2026, 3, 1) + timedelta(minutes=i)).isoformat())
    preview = migration_preview(db)
    assert preview['projects'] == 12 and preview['entries'] == 220 and preview['issues'] == []
    first = migrate_directory(db)
    assert first['added_projects'] == 12 and first['added_entries'] == 220
    directory = ResearchDirectory(db)
    assert directory.list('s', query='独立同题')['total'] == 11
    chain = directory.find_by_reference('s', run_id='RR_99')
    page1 = directory.get('s', chain['project_id'], history_limit=50)
    page2 = directory.get('s', chain['project_id'], history_limit=50, history_offset=50)
    page3 = directory.get('s', chain['project_id'], history_limit=50, history_offset=100)
    assert page1['history_total'] == 110 and len(page1['entries']) == len(page2['entries']) == 50 and len(page3['entries']) == 10
    assert not {x['entry_id'] for x in page1['entries']} & {x['entry_id'] for x in page2['entries']}
    assert not {x['entry_id'] for x in page1['entries'] + page2['entries']} & {x['entry_id'] for x in page3['entries']}
    assert any(x['parent_entry_id'] for x in page2['entries'] + page3['entries'])
    head = next(x for x in page1['entries'] if x['entry_id'] == page1['project']['head_entry_id'])
    assert head['run_id'] == 'RR_99'
    second = migrate_directory(db)
    assert second['added_projects'] == 0 and second['added_entries'] == 0


def _original_digests(db):
    import hashlib
    out = {}
    with _connect(db, read_only=True) as con:
        for table, column in (('question_log', 'question_id'), ('research_runs', 'run_id')):
            rows = con.execute(f'SELECT * FROM {table} ORDER BY {column}').fetchall()
            out[table] = hashlib.sha256(json.dumps(rows, default=str, sort_keys=True).encode()).hexdigest()
    return out
