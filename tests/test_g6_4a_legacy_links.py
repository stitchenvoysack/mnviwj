# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from fastapi.testclient import TestClient

from finance_lab import question_log
from finance_lab.api import create_app
from finance_lab.research_directory import ResearchDirectory
from finance_lab.research_migration import migrate_directory
from finance_lab.research_store import ResearchStore
from finance_lab.storage import _connect


def _client(db, session='s'):
    client = TestClient(create_app(db))
    client.cookies.set('fl_session_id', session)
    return client


def test_legacy_run_link_uses_directory_without_creating_question_log(tmp_path):
    db = tmp_path / 'legacy.duckdb'
    store = ResearchStore(db)
    record = {'run_id': 'RR_legacy', 'sample': 'c15', 'question': '无日志历史研究', 'status': 'done',
              'created_at': '2026-01-01T00:00:00', 'updated_at': '2026-01-01T00:00:00', 'steps': [], 'results': []}
    store.save('s', record)
    migrate_directory(db)
    with _connect(db) as con:
        con.execute(question_log._DDL)
    client = _client(db)
    before = question_log.list_questions(db, 's')
    resolved = client.get('/api/v1/records/RR_legacy')
    assert resolved.status_code == 200, resolved.text
    body = resolved.json()
    assert body['run_id'] == 'RR_legacy' and body['question'] == '无日志历史研究'
    assert body['project_id'] and body['entry_id']
    assert client.get('/api/v1/research-projects/' + body['project_id'], params={'entry_id': body['entry_id']}).status_code == 200
    assert question_log.list_questions(db, 's') == before == []
    assert _client(db, 'other').get('/api/v1/records/RR_legacy').status_code == 404


def test_study_link_selects_latest_visible_result_and_hidden_exact_id_never_falls_back(tmp_path):
    db = tmp_path / 'study.duckdb'
    directory = ResearchDirectory(db)
    project = directory.create_project('s', title='历史快答', sample='c15')
    entries = []
    for i in (1, 2):
        entries.append(directory.add_entry('s', project['project_id'], kind='quick', question=f'成果 {i}', status='done',
                                           study_id='ST_legacy', result_id=f'RS_{i}', request_id=f'result:RS_{i}',
                                           created_at=f'2026-01-0{i}T00:00:00')['entry_id'])
    client = _client(db)
    latest = client.get('/api/v1/records/ST_legacy').json()
    assert latest['result_id'] == 'RS_2' and latest['entry_id'] == entries[1]
    with _connect(db) as con:
        con.execute(question_log.HIDDEN)
        con.execute("INSERT INTO hidden_questions VALUES ('s', 'RS_2')")
    directory.refresh_visibility('s')
    assert client.get('/api/v1/records/RS_2').status_code == 404
    fallback = client.get('/api/v1/records/ST_legacy').json()
    assert fallback['result_id'] == 'RS_1' and fallback['entry_id'] == entries[0]
    assert client.get('/api/v1/records/RS_1').status_code == 200
    assert _client(db, 'other').get('/api/v1/records/ST_legacy').status_code == 404


def test_operation_and_question_links_still_use_original_index(tmp_path):
    client = _client(tmp_path / 'original.duckdb')
    parsed = client.post('/api/v1/parse', json={
        'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'mode': 'rule'}).json()
    for key in (parsed['question_id'], parsed['operation_id']):
        resolved = client.get('/api/v1/records/' + key)
        assert resolved.status_code == 200 and resolved.json()['question_id'] == parsed['question_id']
