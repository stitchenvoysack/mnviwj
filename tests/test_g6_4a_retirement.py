import json

from fastapi.testclient import TestClient

from finance_lab import question_log
from finance_lab.api import create_app
from finance_lab.research_directory import ResearchDirectory
from finance_lab.research_migration import migrate_directory
from finance_lab.research_store import ResearchStore
from finance_lab.storage import _connect


def _record(run_id, status='done', request_id=None):
    return {'run_id': run_id, 'sample': 'c15', 'question': f'历史研究 {run_id}', 'status': status,
            'created_at': '2026-01-01T00:00:00', 'updated_at': '2026-01-01T00:00:00',
            'request_id': request_id, 'request_fingerprint': 'old-fingerprint' if request_id else None}


def test_request_link_backfill_runs_only_once(tmp_path):
    db = tmp_path / 'once.duckdb'
    store = ResearchStore(db)
    old = _record('RR_old', request_id='tok-old-request')
    with _connect(db) as con:
        con.execute('DELETE FROM research_store_migrations')
        con.execute('DELETE FROM research_request_links')
        con.execute('INSERT INTO research_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    [old['run_id'], 's', old['sample'], old['question'], old['status'], 0,
                     json.dumps(old), old['created_at'], old['updated_at']])
    store = ResearchStore(db)
    assert store.find_request('s', 'tok-old-request')['run_id'] == 'RR_old'
    with _connect(db) as con:
        con.execute("DELETE FROM research_request_links WHERE request_id = 'tok-old-request'")
    store = ResearchStore(db)
    assert store.find_request('s', 'tok-old-request') is None
    with _connect(db, read_only=True) as con:
        assert con.execute("SELECT count(*) FROM research_store_migrations WHERE name = 'request_links_v1'").fetchone()[0] == 1


def test_explicit_migration_covers_beyond_200_statuses_and_hidden(tmp_path):
    db = tmp_path / 'history.duckdb'
    store = ResearchStore(db)
    statuses = ('done', 'failed', 'awaiting_confirmation')
    for i in range(205):
        status = 'done' if i == 203 else statuses[i % 3]
        store.save('s', _record(f'RR_{i:03d}', status))
    with _connect(db) as con:
        con.execute(question_log.HIDDEN)
        con.executemany('INSERT INTO hidden_questions VALUES (?, ?)', [('s', 'RR_201'), ('s', 'RR_204')])

    first = migrate_directory(db)
    assert first['entries'] == 203 and first['added_projects'] == 203 and first['added_entries'] == 203
    directory = ResearchDirectory(db)
    assert directory.list('s', limit=300)['total'] == 203
    for run_id, status in [('RR_200', 'awaiting_confirmation'), ('RR_202', 'failed'), ('RR_203', 'done')]:
        entry = directory.find_by_reference('s', run_id=run_id)
        assert entry and directory.get('s', entry['project_id'])['selected_entry']['status'] == status
    assert directory.find_by_reference('s', run_id='RR_201') is None
    assert directory.find_by_reference('s', run_id='RR_204') is None
    second = migrate_directory(db)
    assert second['added_projects'] == 0 and second['added_entries'] == 0


def test_old_question_list_routes_are_retired_but_single_record_remains(tmp_path):
    client = TestClient(create_app(tmp_path / 'routes.duckdb'))
    assert client.get('/api/v1/records').status_code == 404
    assert client.get('/api/v1/questions').status_code == 404
    parsed = client.post('/api/v1/parse', json={
        'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'mode': 'rule'}).json()
    found = client.get('/api/v1/records/' + parsed['question_id'])
    assert found.status_code == 200 and found.json()['question_id'] == parsed['question_id']
    assert client.delete('/api/v1/questions/' + parsed['question_id']).status_code == 200
    assert client.get('/api/v1/records/' + parsed['question_id']).status_code == 404
