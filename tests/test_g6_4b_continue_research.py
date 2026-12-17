from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.storage import _connect


def _agent_run_count(db):
    with _connect(db, read_only=True) as con:
        return con.execute('SELECT count(*) FROM agent_runs').fetchone()[0]


def test_continue_quick_uses_research_engine_without_legacy_agent_writes(tmp_path):
    db = tmp_path / 'continue.duckdb'
    client = TestClient(create_app(db))
    parsed = client.post('/api/v1/parse', json={
        'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'mode': 'rule'}).json()
    confirmed = client.post('/api/v1/confirm', json={'sample': 'c15', **{k: parsed[k] for k in (
        'candidate_digest', 'operation_id', 'expected_revision')}}).json()
    result_id = confirmed['execution']['e1']['result_id']
    before = _agent_run_count(db)
    converted = client.post(f'/api/v1/records/{result_id}/research', json={'entry_id': confirmed['entry_id']})
    assert converted.status_code == 200, converted.text
    record = converted.json()
    assert record['source_quick']['result_id'] == result_id
    assert len(record['results']) == 1 and record['usage']['model_calls'] == 0
    assert _agent_run_count(db) == before

    followup = client.post('/api/v1/research/start', json={
        'sample': 'c15', 'question': '换成2023年', 'parent_run_id': record['run_id'], 'project_id': record['project_id'],
        'parent_entry_id': record['entry_id'], 'engine': 'rule', 'mode': 'confirm', 'token': 'tok-g64b-continue'})
    assert followup.status_code == 200, followup.text
    pending = followup.json()
    assert pending['status'] == 'awaiting_confirmation' and pending['parent_run_id'] == record['run_id']
    assert pending['pending']['steps'] and pending['usage']['model_calls'] == 0
    done = client.post(f"/api/v1/research/{pending['run_id']}/confirm", json={
        'expected_revision': pending['revision'], 'token': 'tok-g64b-confirm'})
    assert done.status_code == 200 and done.json()['status'] == 'done'
    assert _agent_run_count(db) == before
