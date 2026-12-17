# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-9：统一提问记录与超出范围建议。"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finance_lab import question_log
from finance_lab.api import create_app
from finance_lab.scope_advice import scope_advice


# ---------------- question_log 模块 ----------------

def test_submit_update_list_roundtrip(tmp_path: Path) -> None:
    db = tmp_path / 'q.duckdb'
    qid = question_log.submit(db, 'S1', mode='quick', question='  茅台2024年ROA ', engine='rule', sample='c15')
    rows = question_log.list_questions(db, 'S1')
    assert [r['status'] for r in rows] == ['submitted']
    assert rows[0]['question'] == '茅台2024年ROA'
    assert 'session_id' not in rows[0]
    question_log.update(db, qid, status='awaiting_confirmation', operation_id='OP1')
    assert question_log.find(db, 'S1', operation_id='OP1') == qid
    question_log.update(db, qid, status='done', study_id='ST1', result_id='R1')
    r = question_log.list_questions(db, 'S1')[0]
    assert (r['status'], r['study_id'], r['result_id'], r['operation_id']) == ('done', 'ST1', 'R1', 'OP1')
    assert r['updated_at'] >= r['created_at']


def test_sessions_are_isolated_and_delete(tmp_path: Path) -> None:
    db = tmp_path / 'q.duckdb'
    a = question_log.submit(db, 'A', mode='quick', question='x')
    question_log.submit(db, 'B', mode='research', question='y')
    assert [r['question'] for r in question_log.list_questions(db, 'A')] == ['x']
    assert question_log.find(db, 'B', operation_id='nope') is None
    assert not question_log.delete(db, 'B', a)          # 别的会话删不掉
    assert question_log.delete(db, 'A', a)
    assert question_log.list_questions(db, 'A') == []


def test_update_rejects_unknown_status(tmp_path: Path) -> None:
    db = tmp_path / 'q.duckdb'
    qid = question_log.submit(db, 'S', mode='quick', question='x')
    with pytest.raises(ValueError):
        question_log.update(db, qid, status='weird')
    question_log.update(db, None, status='done')  # 没有记录编号时静默跳过


@pytest.mark.parametrize('cand,expect', [
    ({'status': 'executable'}, 'awaiting_confirmation'),
    ({'status': 'executable_with_defaults'}, 'awaiting_confirmation'),
    ({'status': 'clarify', 'clarification': {'question': '选哪个？'}}, 'needs_clarification'),
    ({'status': 'missing_data', 'missing': {'reason': '缺字段'}}, 'out_of_scope'),
    ({'status': 'rejected'}, 'out_of_scope'),
    ({'status': 'backend_error', 'error': 'boom'}, 'failed'),
])
def test_quick_status_mapping(cand: dict, expect: str) -> None:
    assert question_log.quick_parse_status({'candidate': cand})[0] == expect


@pytest.mark.parametrize('status,expect', [
    ('done', 'done'), ('budget_exhausted', 'done'), ('rejected', 'out_of_scope'), ('missing_data', 'out_of_scope'),
    ('failed', 'failed'), ('cancelled', 'cancelled'), ('needs_model', 'needs_model'),
    ('awaiting_confirmation', 'awaiting_confirmation'), ('needs_clarification', 'needs_clarification'),
])
def test_research_status_mapping(status: str, expect: str) -> None:
    assert question_log.research_status({'status': status, 'understanding': {'reason': 'r'}})[0] == expect


# ---------------- scope_advice ----------------

def test_advice_company_year_and_metric() -> None:
    a = scope_advice('请对比 Monster Beverage 2025 年的毛利率和同行中位数', 'annual', titles={'us_sic2086': '软饮料'})
    kinds = {i['kind'] for i in a['issues']}
    assert kinds == {'company_elsewhere', 'year_out_of_range', 'metric_unavailable'}
    switch = [x for x in a['actions'] if x['type'] == 'switch_sample']
    assert switch and switch[0]['sample'] == 'us_sic2086' and '软饮料' in switch[0]['label']
    assert a['actions'][-1]['type'] == 'import'


def test_advice_year_only_offers_rewrite() -> None:
    a = scope_advice('2015年Monster Beverage的毛利率在同业中排第几', 'us_sic2086')
    assert [i['kind'] for i in a['issues']] == ['year_out_of_range']
    ask = [x for x in a['actions'] if x['type'] == 'ask']
    assert ask and ask[0]['question'].startswith('2025年Monster')


def test_advice_not_applicable_metric_on_bank() -> None:
    a = scope_advice('摩根大通2024年EBITDA利润率', 'us_sic6021')
    assert [i['kind'] for i in a['issues']] == ['metric_unavailable']
    assert any(x['type'] == 'ask' for x in a['actions'])


def test_advice_silent_when_question_fits() -> None:
    a = scope_advice('贵州茅台2024年ROA', 'annual')
    assert a['issues'] == [] and a['actions'] == []


def test_advice_unknown_sample_is_safe() -> None:
    assert scope_advice('x', 'no_such_sample')['issues'] == []


# ---------------- API ----------------

@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / 'api.duckdb'))


def test_api_logs_quick_flow(client: TestClient) -> None:
    p = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的毛利率在同行业中排第几', 'mode': 'rule'}).json()
    assert p['question_id'].startswith('Q_') and p['scope_advice'] is None
    row = client.get('/api/v1/records/' + p['question_id']).json()
    assert row['status'] == 'awaiting_confirmation' and row['sample'] == 'c15'
    client.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': p['candidate_digest'],
                                         'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']})
    row = client.get('/api/v1/records/' + p['question_id']).json()
    assert row['status'] == 'done' and row['study_id'] and row['result_id']


def test_api_out_of_scope_parse_gets_advice(client: TestClient) -> None:
    p = client.post('/api/v1/parse', json={'sample': 'annual', 'question': 'Monster Beverage 2025年的毛利率是多少', 'mode': 'rule'}).json()
    assert p['scope_advice']['issues']
    row = client.get('/api/v1/records/' + p['question_id']).json()
    assert row['status'] == 'out_of_scope' and 'Monster' in row['detail']


def test_api_research_logged_and_updated(client: TestClient) -> None:
    resp = client.post('/api/v1/research/start', json={'sample': 'c15', 'question': '贵州茅台2024年ROE上升靠什么',
                                                       'engine': 'rule', 'mode': 'confirm'})
    r = resp.json()
    assert r['status'] == 'awaiting_confirmation' and resp.headers['X-Question-Id'].startswith('Q_')
    assert 'scope_advice' not in r and 'question_id' not in r   # 与 GET /research/{id} 形状一致
    client.post(f"/api/v1/research/{r['run_id']}/confirm", json={'expected_revision': r['revision']})
    row = client.get('/api/v1/records/' + r['run_id']).json()
    assert (row['mode'], row['status'], row['run_id']) == ('research', 'done', r['run_id'])


def test_api_research_out_of_scope_carries_advice(client: TestClient) -> None:
    r = client.post('/api/v1/research/start', json={'sample': 'annual', 'question': '请分析 Monster Beverage 2025 年的毛利率',
                                                    'engine': 'rule', 'mode': 'auto'}).json()
    assert r['scope_advice']['issues']
    assert client.get('/api/v1/records/' + r['run_id']).json()['status'] == 'out_of_scope'


def test_api_delete_and_scope_endpoint(client: TestClient) -> None:
    parsed = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '贵州茅台2024年ROA', 'mode': 'rule'}).json()
    qid = parsed['question_id']
    assert client.delete(f'/api/v1/questions/{qid}').status_code == 200
    assert client.delete(f'/api/v1/questions/{qid}').status_code == 404
    adv = client.post('/api/v1/scope-advice', json={'sample': 'c15', 'question': '特斯拉2024年毛利率'}).json()
    assert any(a.get('sample') == 'us_sic3711' for a in adv['actions'])


def test_api_confirm_all_switches_to_auto(client: TestClient) -> None:
    r = client.post('/api/v1/research/start', json={'sample': 'c15', 'question': '贵州茅台2024年ROE上升靠什么',
                                                    'engine': 'rule', 'mode': 'confirm'}).json()
    out = client.post(f"/api/v1/research/{r['run_id']}/confirm", json={'expected_revision': r['revision'], 'auto': True}).json()
    assert out['mode'] == 'auto' and out['status'] == 'done'
    assert any(a['action'] == 'authorize_budget' for a in out['actions'])
    assert client.get(f"/api/v1/research/{r['run_id']}").json() == out


# ---------------- 按公司或行业找数据集 ----------------

def test_search_company_by_name_ticker_and_code() -> None:
    from finance_lab.scope_advice import search
    assert search('特斯拉')['companies'][0]['sample'] == 'us_sic3711'
    assert search('TSLA')['companies'][0]['name'].startswith('特斯拉')
    hits = search('茅台')['companies']
    # B7-2 起另有 2016–2025 的 C15 行业样本（公司更多，排在前面），原 C15 仍能搜到
    assert hits[0]['sample'] == 'cn_csrc_c15_beverages' and 'c15' in {h['sample'] for h in hits}
    assert not {h['sample'] for h in hits} & {'annual', 'demo'}  # 退役样本不参与搜索
    assert search('600519')['companies'][0]['name'] == '贵州茅台'


def test_search_industry_with_synonyms() -> None:
    from finance_lab.scope_advice import search
    assert 'c15' in [x['sample'] for x in search('白酒')['samples']]
    chips = [x['sample'] for x in search('芯片')['samples']]  # B7-2/B7-3 起 A 股、韩国也有半导体样本
    assert chips[0] == 'us_sic3674' and set(chips) >= {'us_sic3674', 'cn_csrc_c39_semis'}
    from finance_lab.samples import SAMPLES  # 韩国样本只在本机构建，干净克隆里没有
    assert ('kr_ksic_semis' in chips) == ('kr_ksic_semis' in SAMPLES)
    assert search('')['companies'] == [] and search('完全不存在的公司xyz')['companies'] == []


def test_api_search(client: TestClient) -> None:
    r = client.get('/api/v1/search', params={'q': '特斯拉'}).json()
    assert r['companies'][0]['sample'] == 'us_sic3711' and '汽车' in r['companies'][0]['sample_title']
