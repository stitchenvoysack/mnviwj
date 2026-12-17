# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.storage import _connect


def test_completed_request_can_be_recovered_by_token_without_replay(tmp_path):
    app = create_app(tmp_path / 'recovery.duckdb')
    client = TestClient(app)
    token = 'tok-g63-recovery'
    started = client.post('/api/v1/research/start', json={
        'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'engine': 'rule', 'mode': 'auto', 'token': token})
    assert started.status_code == 200, started.text
    record = started.json()
    status = client.get(f'/api/v1/research/progress/{token}')
    assert status.status_code == 200
    assert status.json()['run_id'] == record['run_id'] and status.json()['status'] == 'done'
    other = TestClient(app)
    other.get('/api/v1/research-projects')
    assert other.get(f'/api/v1/research/progress/{token}').status_code == 404


def test_unknown_request_never_creates_or_replays_research(tmp_path):
    client = TestClient(create_app(tmp_path / 'unknown.duckdb'))
    client.get('/api/v1/research-projects')
    assert client.get('/api/v1/research/progress/tok-unknown').status_code == 404
    assert client.get('/api/v1/research-projects').json()['total'] == 0


def _start_body(token='tok-g63-idempotent'):
    return {'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'engine': 'rule',
            'mode': 'confirm', 'token': token}


def test_repeated_start_returns_existing_record_and_conflicting_params_fail(tmp_path):
    client = TestClient(create_app(tmp_path / 'idempotent.duckdb'))
    body = _start_body()
    first = client.post('/api/v1/research/start', json=body)
    second = client.post('/api/v1/research/start', json=body)
    assert first.status_code == second.status_code == 200
    assert first.json()['run_id'] == second.json()['run_id']
    conflict = client.post('/api/v1/research/start', json={**body, 'question': '2023年贵州茅台的毛利率是多少'})
    assert conflict.status_code == 409
    assert len(client.get('/api/v1/research').json()['runs']) == 1


def test_concurrent_starts_share_one_persistent_request(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from finance_lab.research_store import ResearchStore

    app = create_app(tmp_path / 'concurrent.duckdb')
    token = 'tok-g63-concurrent'
    barrier = threading.Barrier(4)
    original = ResearchStore.find_request

    def synchronized_find(self, session_id, request_id):
        found = original(self, session_id, request_id)
        if request_id == token:
            barrier.wait(timeout=15)
        return found

    monkeypatch.setattr(ResearchStore, 'find_request', synchronized_find)
    with TestClient(app) as client, ThreadPoolExecutor(4) as pool:
        client.get('/api/v1/research')
        responses = list(pool.map(lambda _: client.post('/api/v1/research/start', json=_start_body(token)), range(4)))
        assert [r.status_code for r in responses] == [200] * 4
        assert len({r.json()['run_id'] for r in responses}) == 1
        assert len(client.get('/api/v1/research').json()['runs']) == 1
    with _connect(tmp_path / 'concurrent.duckdb', read_only=True) as con:
        for table in ('research_runs', 'research_projects', 'research_entries', 'question_log'):
            assert con.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 1, table
        assert con.execute('SELECT status FROM question_log').fetchone()[0] == 'awaiting_confirmation'
