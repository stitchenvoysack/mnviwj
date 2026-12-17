# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.record_index import migrate
from finance_lab.storage import _connect
from finance_lab.research_store import verify_research_bundle


def test_transfer_refresh_followup_and_migrate(tmp_path, monkeypatch):
    db = tmp_path / 'records.duckdb'
    app = create_app(db)
    c = TestClient(app)
    q = '贵州茅台2024年毛利率是多少'
    p = c.post('/api/v1/parse', json=dict(question=q, sample='c15', mode='rule')).json()
    out = c.post('/api/v1/confirm', json={'sample':'c15', **{k:p[k] for k in (
        'candidate_digest','operation_id','expected_revision')}}).json()
    rid = out['execution']['e1']['result_id']
    for key in [p['question_id'], p['operation_id'], rid, out['study_id']]:
        assert c.get('/api/v1/records/'+key).json()['result_id'] == rid
    url = f'/api/v1/records/{rid}/research'
    stranger = TestClient(app)
    stranger.get('/api/v1/research-projects')
    assert stranger.post(url).status_code == 404
    with monkeypatch.context() as m:
        def fail(*args, **kwargs):
            raise AssertionError('不应重新计算快答')
        m.setattr('finance_lab.ops.engine._Runner.__init__', fail)
        r = c.post(url)
        assert r.status_code == 200, r.text
    rec = r.json()
    run = rec['run_id']
    assert rec['results'] and not rec['model_calls']
    assert c.get('/api/v1/research/'+run).json()['source_quick']['result_id'] == rid
    row = c.get('/api/v1/records/'+run).json()
    assert row['study_id'] == out['study_id'] and row['result_id'] == rid
    bundle = c.get(f'/api/v1/research/{run}/export.zip')
    assert bundle.status_code == 200, bundle.text[:150]
    path = tmp_path/'transfer.zip'
    path.write_bytes(bundle.content)
    verdict = verify_research_bundle(path)
    assert verdict['ok'], verdict
    nxt = c.post('/api/v1/research/start',json=dict(sample='c15',question='改看净利率',parent_run_id=run,engine='rule'))
    assert nxt.status_code == 200, nxt.text
    assert nxt.json()['parent_run_id'] == run
    assert c.delete('/api/v1/questions/'+row['question_id']).status_code == 200
    assert c.get('/api/v1/records/'+run).status_code == 404
    with _connect(db) as con:
        con.execute('DELETE FROM question_log WHERE result_id=?',[rid])
    a = migrate(db)
    b = migrate(db)
    assert a['before']+1 == a['after'] == b['after'] == b['before']
    assert a['unchanged'] == b['unchanged']
    assert c.get('/api/v1/records/'+rid).json()['study_id'] == out['study_id']
    assert c.get('/api/v1/records/'+run).status_code == 404


def test_transfer_all_templates_and_evidence(tmp_path):
    from tests.g3_baseline import C15_QUICK
    c = TestClient(create_app(tmp_path / 'all.duckdb'))
    for task, question in C15_QUICK:
        c.post('/api/v1/workspace/reset', json={'sample': 'c15'})
        p = c.post('/api/v1/parse', json=dict(question=question, sample='c15', mode='rule')).json()
        out = c.post('/api/v1/confirm', json={'sample': 'c15', **{k: p[k] for k in (
            'candidate_digest', 'operation_id', 'expected_revision')}}).json()
        rid = out['execution']['e1']['result_id']
        assert out['execution']['plan']['task'] == task
        r = c.post(f'/api/v1/records/{rid}/research')
        assert r.status_code == 200, r.text
        rec = r.json()
        base = '/api/v1/research/' + rec['run_id']
        evidence = c.get(base + '/evidence/' + rec['results'][-1]['result_id'])
        assert evidence.status_code == 200, evidence.text
        bundle = c.get(base + '/export.zip')
        assert bundle.status_code == 200, bundle.text[:100]
        path = tmp_path / (task + '.zip')
        path.write_bytes(bundle.content)
        verdict = verify_research_bundle(path)
        assert verdict['ok'], (task, verdict['mismatches'])
