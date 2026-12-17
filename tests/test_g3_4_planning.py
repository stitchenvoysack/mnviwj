# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G3-4 规划、审视与模型调用合并的回归用例。

- 快速回答的模型理解与深入研究经统一模型网关：计数、额度、失败记录。旧助手探索网关用例见提交 `69ab2ed` 的同名文件。
- 模型不可用时明确说明，规则只在用户选择离线后使用。
- 自动补充的步骤逐个校验；运行失败时撤下补充步骤并保留主结果。
- 追问只改用户明确提出的条件（含研究被拒绝后的追问）；季度问题不在快答里按年报回答；规则路径认得日韩简称与年份区间。
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from finance_lab.intent import interpret_question
from finance_lab.intent_model import ModelIntentBackend
from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError
from finance_lab.model_gateway import ModelGateway
from tests.test_g1_research import _CROSS, _SERIES_ONE_YEAR, FakeModel, _client, _confirm, _plan, _start


def _counting_client(responses: list[Any]) -> tuple[LLMClient, list[dict]]:
    sent: list[dict] = []

    def transport(_url, _headers, payload, _timeout):
        sent.append(payload)
        item = responses.pop(0) if responses else {'status': 'invalid'}
        if isinstance(item, Exception):
            raise item
        return {'choices': [{'message': {'content': json.dumps(item, ensure_ascii=False)}}]}

    return LLMClient(LLMConfig('mock', 'https://offline.invalid', 'k', 'mock-g34'), transport=transport), sent


# ---------------------------------------------------------------- 统一模型网关

def test_quick_model_parse_goes_through_gateway_with_ceiling():
    from tests.test_intent_contract import CONTEXTS
    client, sent = _counting_client([{'status': 'nonsense'}, {'status': 'nonsense'}, {'status': 'nonsense'}])
    backend = ModelIntentBackend(client)
    res = interpret_question('制造业里应收比营收涨得快，次年ROA更容易下降吗？', CONTEXTS['demo'], backend=backend)
    assert res['status'] != 'executable'
    # 首次理解 + 一次按校验意见重试，不超过上限；每次都留下网关记录
    assert len(sent) <= ModelIntentBackend.MAX_MODEL_CALLS
    calls = backend.record['model_calls']
    assert len(calls) == len(sent) and {c['role'] for c in calls} == {'intent'}
    assert backend.record['usage']['model_calls'] == len(sent)


def test_quick_model_parse_records_failure_and_does_not_fall_back_to_rules():
    from tests.test_intent_contract import CONTEXTS
    client, _ = _counting_client([LLMServiceError('timeout', '模型服务超时')])
    backend = ModelIntentBackend(client)
    res = interpret_question('制造业里应收比营收涨得快，次年ROA更容易下降吗？', CONTEXTS['demo'], backend=backend)
    assert res['status'] == 'backend_error' and res['plan'] is None
    assert 'rule_prefill' in res['fallback_options']  # 规则只作为用户可选的离线方式
    assert backend.record['usage']['failures'] == 1 and backend.record['model_calls'][0]['ok'] is False


def test_gateway_keeps_client_retries_only_when_asked():
    client, _ = _counting_client([])
    client.transport_retries = 2
    ModelGateway(client, {'budget': {'model_calls': 1}}, keep_client_retries=True)
    assert client.transport_retries == 2
    ModelGateway(client, {'budget': {'model_calls': 1}})
    assert client.transport_retries == 0  # 深入研究：重试必须经网关计数


# ---------------------------------------------------------------- 模型不可用：明确说明，离线由用户选择

def test_research_model_outage_is_explicit_and_offline_is_user_choice():
    fake = FakeModel(planner=[LLMServiceError('timeout', '模型服务超时')])
    c = _client(fake)
    q = '茅台的股东回报到底怎么样，值不值得关注'
    rec = _start(c, q)
    assert rec['status'] == 'failed' and rec['understanding']['model_error']
    assert '模型服务不可用' in rec['understanding']['reason'] and not rec['steps']
    # 用户选择离线：同一问题用内置规则
    off = _start(c, q, engine='rule')
    assert off['engine'] == 'rule' and not off.get('model_calls')
    assert off['status'] != 'failed' or 'model_error' not in (off['understanding'] or {})


# ---------------------------------------------------------------- 补充步骤逐个校验，失败保留主结果

def test_failed_added_step_is_dropped_and_main_result_kept():
    from finance_lab import research
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': '补同业参照', 'steps': [_CROSS]},
                               {'action': 'finish', 'reason': '够了'}])
    c = _client(fake)
    real = research.run_program

    def flaky(program, *a, **kw):  # 故障注入：同业截面运行时出错
        if any(s['op'] == 'cross_section' for s in program['steps']):
            raise RuntimeError('注入的运行错误')
        return real(program, *a, **kw)

    with patch.object(research, 'run_program', flaky):
        rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注', mode='auto')
    assert rec['status'] == 'done'
    assert rec['results'] and rec['results'][0]['result_id'] == 'R1' and rec['results'][0]['op'] == 'series'
    assert all(s['op'] != 'cross_section' for s in rec['steps'])
    assert any('运行失败' in u and '保留主结果' in u for u in rec['unfinished'])
    assert any(a['action'] == 'drop_failed_steps' for a in rec['actions'])
    assert all(int(g['step'][1:]) <= len(rec['steps']) for g in rec['guards'])


def test_failed_primary_step_is_still_a_failure():
    from finance_lab import research
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注')

    def broken(*_a, **_kw):
        raise RuntimeError('注入的运行错误')

    with patch.object(research, 'run_program', broken):
        r = c.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision']})
    assert r.status_code != 200 or r.json()['status'] in ('failed', 'error')


def test_model_budget_is_a_hard_ceiling():
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': '再补', 'steps': [_CROSS]}] * 10)
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注', mode='auto',
                 budget={'model_calls': 3, 'op_steps': 10, 'review_rounds': 5})
    assert rec['usage']['model_calls'] <= 3 and len(fake.payloads) <= 3


# ---------------------------------------------------------------- 季度问题、简称、区间

def test_quick_rejects_quarter_question_before_calling_model():
    from tests.test_intent_contract import CONTEXTS
    client, sent = _counting_client([])
    res = interpret_question('比亚迪2024年第二季度营收', CONTEXTS['demo'], backend=ModelIntentBackend(client),
                             annual_only=True)
    assert res['status'] == 'rejected' and res['rejection']['code'] == 'needs_research'
    assert '深入研究' in res['summary_zh'] and sent == []


def test_quarter_question_still_planned_in_research():
    c = _client()
    rec = _start(c, '比亚迪2024年第二季度营收', sample='cn_1858ffc4', engine='rule')
    assert rec['status'] == 'awaiting_confirmation'
    assert rec['pending']['steps'][0]['args'].get('period')


def test_annual_wording_not_mistaken_for_quarter():
    from finance_lab.intent import quarter_wording
    for q in ('比亚迪2024年营收', '近三年毛利率', '季节性不影响年报'):
        assert not quarter_wording(q)
    for q in ('2024年Q2营收', '第三季度', '单季毛利率', 'TTM 营收', '最近四个季度'):
        assert quarter_wording(q)


@pytest.mark.parametrize('q,codes', [
    ('丰田和通用汽车 2024 年的净利率', ['7203.JP', 'GM']),
    ('现代和丰田', ['005380.KR', '7203.JP']),
    ('Toyota 的营业收入', ['7203.JP']),
    ('现代化程度高的公司', []),
])
def test_rule_resolver_short_names(q, codes):
    from finance_lab.topics import resolve_companies
    from tests.test_g2_13_b7_review import _panel
    assert resolve_companies(q, _panel())['codes'] == codes


def test_known_company_outside_sample_is_reported():
    from finance_lab.topics import resolve_companies
    from tests.test_g2_13_b7_review import _panel
    assert resolve_companies('本田的净利率', _panel())['outside'] == '本田'


@pytest.mark.parametrize('q,years', [
    ('福特和通用汽车 2022–2024 年的净利率', [2022, 2023, 2024]),
    ('福特和通用汽车2022至2024年净利率', [2022, 2023, 2024]),
    ('福特和通用汽车 2022 和 2024 年的净利率', [2022, 2024]),
])
def test_year_range_wording(q, years):
    from finance_lab.topics import detect_topic
    from tests.test_g2_13_b7_review import _panel
    t = detect_topic(q, _panel(), 'general')
    assert t['status'] == 'plan' and t['plan']['steps'][0]['args']['years'] == years


# ---------------------------------------------------------------- 追问只改明确提出的条件（合成跨市场六轮）

def _chain(c, qs: list[str], sample: str = 'xm_test') -> list[dict]:
    out, parent = [], None
    for q in qs:
        r = c.post('/api/v1/research/start', json={'sample': sample, 'question': q, 'engine': 'rule', 'mode': 'auto',
                                                   **({'parent_run_id': parent} if parent else {})})
        assert r.status_code == 200, (q, r.text)
        rec = r.json()
        out.append(rec)
        parent = rec['run_id']
    return out


def _args(rec: dict) -> dict:
    return next(s['args'] for s in rec['steps'] if s['op'] in ('company_compare', 'series', 'cross_section'))


def test_six_rounds_change_only_what_was_asked(tmp_path):
    from tests.g3_baseline import environment, xm_patches
    with environment(extra_patches=xm_patches(tmp_path)) as env:
        r = _chain(env.client, ['丰田汽车、现代汽车和通用汽车 2022–2024 年的营业利润率怎么变的？', '换成净利率', '再加上福特',
                                '只看 2023 年以后', '截至 2024 年 6 月 30 日，当时能看到哪些数据？', '哪家营收最高？'])
    a = [_args(x) if x['steps'] else {} for x in r]
    assert a[0]['companies'] == ['7203.JP', '005380.KR', 'GM'] and a[0]['years'] == [2022, 2023, 2024]
    assert a[1]['metrics'] == ['net_margin'] and a[1]['companies'] == a[0]['companies'] and a[1]['years'] == a[0]['years']
    assert a[2]['companies'] == [*a[0]['companies'], 'F'] and a[2]['metrics'] == ['net_margin']
    assert a[3]['years'] == [2023, 2024] and a[3]['companies'] == a[2]['companies']
    peer = next(s['args'] for s in r[4]['steps'] if s['op'] == 'peer_set')
    assert sorted(peer['codes']) == sorted(a[2]['companies'])
    assert all(s['args'].get('as_of') == '2024-06-30' for s in r[4]['steps'] if s['op'] == 'cross_section')
    # 跨币种金额排名：拒绝而不是换算；状态与理由明确
    assert r[5]['status'] == 'rejected' and '币种' in r[5]['understanding']['reason']


def test_followup_after_rejection_changes_only_the_metric(tmp_path):
    from tests.g3_baseline import environment, xm_patches
    with environment(extra_patches=xm_patches(tmp_path)) as env:
        c = env.client
        rej = _chain(c, ['丰田汽车和通用汽车 2023 年的营业收入对比'])[0]
        assert rej['status'] == 'rejected'
        ok = c.post('/api/v1/research/start', json={'sample': 'xm_test', 'question': '改问净利率', 'engine': 'rule',
                                                    'mode': 'auto', 'parent_run_id': rej['run_id']}).json()
        again = c.post('/api/v1/research/start', json={'sample': 'xm_test', 'question': '那改成看营业收入', 'engine': 'rule',
                                                       'mode': 'auto', 'parent_run_id': rej['run_id']}).json()
    assert ok['status'] == 'done'
    assert _args(ok) == {'metrics': ['net_margin'], 'years': [2023], 'companies': ['7203.JP', 'GM']}
    assert ok['parent_run_id'] == rej['run_id']
    assert again['status'] == 'rejected'  # 仍不可比：照常拒绝


def test_confirmation_boundary_follow_up_waits_in_confirm_mode(tmp_path):
    from tests.g3_baseline import environment, xm_patches
    with environment(extra_patches=xm_patches(tmp_path)) as env:
        c = env.client
        first = c.post('/api/v1/research/start', json={'sample': 'xm_test', 'question': '丰田汽车和通用汽车 2023 年的营业收入对比',
                                                       'engine': 'rule', 'mode': 'confirm'}).json()
        nxt = c.post('/api/v1/research/start', json={'sample': 'xm_test', 'question': '改问净利率', 'engine': 'rule',
                                                     'mode': 'confirm', 'parent_run_id': first['run_id']}).json()
    assert first['status'] == 'rejected'
    assert nxt['status'] == 'awaiting_confirmation' and not nxt['results']
