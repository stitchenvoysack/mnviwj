# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-6: actual API requests, preserved snapshots, cancellation between calls, raw evidence."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.ops.engine import _Runner
from finance_lab.research_store import verify_research_bundle
from tests.test_g1_research import FakeModel, _client, _plan, _SERIES_ONE_YEAR

ROOT = '/api/v1/research'
TOKEN = 'study-abcdef-12345'


def start(c, question, parent=None, **kw):
    response = c.post(ROOT + '/start', json={'sample': 'us_sic3711', 'question': question, 'engine': 'rule',
                                             'mode': 'auto', 'parent_run_id': parent, **kw})
    assert response.status_code == 200, response.text
    return response.json()


def check_zip(c, record):
    data = c.get(ROOT + '/' + record['run_id'] + '/export.zip')
    assert data.status_code == 200
    report = verify_research_bundle(data.content)
    assert report['ok'], report


def test_follow_chain_snapshot_and_evidence(tmp_path, monkeypatch):
    app = create_app(tmp_path / 'test.duckdb')
    with TestClient(app) as c, TestClient(app) as stranger:
        x = start(c, '特斯拉利润为什么下降')
        assert x['status'] == 'done'
        # No follow-up or evidence click may reopen the current directory.
        monkeypatch.setattr('finance_lab.api.load_sample', lambda *_: pytest.fail('read live sample'))
        y = start(c, '只看毛利率', x['run_id'])
        z = start(c, '跟同行比呢', y['run_id'])
        w = start(c, '换成2024年', z['run_id'], mode='confirm')
        assert w['status'] == 'awaiting_confirmation' and not w['results']
        w = c.post(f"{ROOT}/{w['run_id']}/confirm", json={'expected_revision': w['revision']}).json()
        assert y['steps'][0]['args']['metrics'] == ['gross_margin_pct']
        assert z['steps'][0]['args']['target'] == 'TSLA'
        assert w['steps'][0]['args']['year'] == 2024 and w['steps'][0]['op'] == 'cross_section'
        for old, new in [(x,y),(y,z),(z,w)]:
            assert new['parent_run_id'] == old['run_id']
            assert new['snapshot'] == x['snapshot'] and new['usage']['model_calls'] == 0
            check_zip(c, new)
        assert c.get(ROOT+'/'+x['run_id']).json() == x
        link = f"{ROOT}/{y['run_id']}/evidence/R1"
        proof = c.get(link).json()
        assert proof['snapshot'] == x['snapshot']['id']
        assert {a['field'] for a in proof['entries'][0]['inputs']} == {'revenue','cost_of_revenue'}
        assert c.get(link+'999').status_code == 404
        assert stranger.get(link).status_code in (401,403)
        assert stranger.post(ROOT+'/start', json={'sample':x['sample'],'parent_run_id':x['run_id'],'question':'只看毛利率'}).status_code == 403
        assert c.post(ROOT+'/start', json={'sample':'c15','parent_run_id':x['run_id'],'question':'只看毛利率'}).status_code == 409
        assert c.post(ROOT+'/start', json={'sample':x['sample'],'parent_run_id':x['run_id'],'question':'换成2099年'}).status_code == 400


def test_identical_operation_is_reused(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path / 'test.duckdb')) as c:
        a = start(c, '特斯拉利润为什么下降')
        b = start(c, '只看毛利率', a['run_id'])
        with monkeypatch.context() as m:
            m.setattr(_Runner, 'op_series', lambda *_: pytest.fail('重复计算'))
            child = start(c, '只看毛利率', b['run_id'])
        assert child['reused'][0]['parent_result_id'] == 'R1'
        assert b['results'][0]['digest'] == child['results'][0]['digest']
        check_zip(c, child)


def test_cancel_during_operation_and_replay(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    original = _Runner.op_series
    def block(self, args):
        entered.set()
        assert release.wait(12)
        return original(self,args)
    app = create_app(tmp_path/'test.duckdb')
    path = ROOT+'/progress/'+TOKEN
    with TestClient(app) as c, TestClient(app) as other, ThreadPoolExecutor(1) as pool:
        c.get(ROOT)
        other.get(ROOT)
        with monkeypatch.context() as m:
            m.setattr(_Runner, 'op_series', block)
            future = pool.submit(start,c,'特斯拉利润为什么下降',token=TOKEN)
            try:
                if not entered.wait(30):
                    pytest.fail(f'operation never started, worker finished={future.done()}')
                assert c.get(path).json()['total'] > 1
                assert other.post(path+'/cancel').status_code == 404
                assert c.post(path+'/cancel').json()['cancelling']
            finally:
                release.set()
            r = future.result()
        assert r['status']=='cancelled' and len(r['steps'])==len(r['results'])==1
        recovered = c.get(path)
        assert recovered.status_code == 200
        assert recovered.json()['status'] == 'cancelled' and recovered.json()['run_id'] == r['run_id']
        restored = c.get(ROOT + '/' + r['run_id']).json()
        assert restored == r
        check_zip(c, restored)
        branch = start(c, '只看毛利率', restored['run_id'])
        assert branch['status'] == 'done' and branch['snapshot'] == restored['snapshot']
        assert c.get(ROOT + '/' + r['run_id']).json() == restored
        check_zip(c, branch)


def test_cancel_model_stops_next_request():
    entered, release = Event(), Event()
    class Paused(FakeModel):
        def __call__(self, url, headers, payload, timeout):
            if '研究规划模块' in payload['messages'][0]['content']:
                entered.set()
                assert release.wait(12)
            return super().__call__(url,headers,payload,timeout)
    fake = Paused([_plan(_SERIES_ONE_YEAR)])
    with _client(fake) as c, ThreadPoolExecutor(1) as pool:
        future = pool.submit(start,c,'茅台的股东回报到底怎么样，值不值得关注',sample='c15',engine='auto',token=TOKEN)
        try:
            if not entered.wait(30):
                status = future.result()['status'] if future.done() else 'pending'
                pytest.fail(f'planner was not called, request status={status}')
            assert c.post(ROOT+'/progress/'+TOKEN+'/cancel').status_code == 200
        finally:
            release.set()
        rec = future.result()
        assert rec['status']=='cancelled' and rec['usage']['model_calls']==1
        assert len(fake.payloads)==1 and not rec['results']
