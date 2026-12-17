# free signals: https://194-242-56-10.sslip.io/m/gh
"""G1-D 研究循环与 G1-F 问题理解：规则通道、模型规划/审视（假模型服务）、硬约束、兜底与导出复算。"""
from __future__ import annotations

import io
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.dictionary import INDICATOR_DICTIONARY
from finance_lab.intent import interpret_question
from finance_lab.llm_client import LLMConfig, LLMServiceError
from finance_lab.replay import verify_bundle
from finance_lab.research import rule_confidence
from finance_lab.research_store import verify_research_bundle

C15 = '酒、饮料和精制茶制造业'


class FakeModel:
    """按角色依次返回预设 JSON；记录每次收到的请求体。"""

    def __init__(self, planner: list[Any], reviewer: list[Any] | None = None):
        self.planner = list(planner)
        self.reviewer = list(reviewer or [])
        self.payloads: list[tuple[str, dict]] = []

    def __call__(self, url: str, headers: dict, payload: dict, timeout: float) -> dict:
        system = payload['messages'][0]['content']
        body = json.loads(payload['messages'][1]['content'])
        if '研究规划模块' in system:
            role = 'planner'
        elif '研究审视模块' in system:
            role = 'reviewer'
        else:  # 连接测试
            return {'choices': [{'message': {'content': '{"ok": true}'}}]}
        self.payloads.append((role, body))
        queue = self.planner if role == 'planner' else self.reviewer
        item = queue.pop(0) if queue else {'action': 'finish', 'reason': '足够了'}
        if isinstance(item, Exception):
            raise item
        return {'choices': [{'message': {'content': json.dumps(item, ensure_ascii=False)}}]}


def _client(fake: FakeModel | None = None) -> TestClient:
    tmp = Path(tempfile.mkdtemp())
    app = create_app(tmp / 'r.duckdb', llm_transport_factory=(lambda cfg: fake) if fake else None)
    c = TestClient(app)
    if fake is not None:
        # 会话级自定义模型配置（连接测试也走假服务）
        with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
            r = c.put('/api/v1/model-config', json={'source': 'custom', 'base_url': 'https://example.invalid/v1', 'api_key': 'k', 'model': 'fake'})
        assert r.status_code == 200, r.text
        fake.payloads.clear()
    return c


def _start(c: TestClient, q: str, **kw: Any) -> dict:
    r = c.post('/api/v1/research/start', json={'sample': kw.pop('sample', 'c15'), 'question': q, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def _confirm(c: TestClient, rec: dict) -> dict:
    r = c.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision']})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------- 规则通道 ----------------

def test_rule_single_year_question_gets_references_and_replays(tmp_path: Path) -> None:
    c = _client()
    rec = _start(c, '贵州茅台2024年毛利率', engine='rule')
    assert rec['status'] == 'awaiting_confirmation' and rec['engine'] == 'rule'
    assert rec['understanding']['source'] == 'rule_fast_path' and rec['understanding']['rule_confidence'] == 'high'
    steps = rec['pending']['steps']
    assert [s['op'] for s in steps] == ['series', 'series', 'cross_section']
    assert all(s['reason'] for s in steps)
    assert rec['results'] == []  # 确认前不计算
    done = _confirm(c, rec)
    assert done['status'] == 'done'
    assert [r['result_id'] for r in done['results']] == ['R1', 'R2', 'R3']
    sp = next(l for l in done['limitations'] if l['code'] == 'single_point')
    assert sp['addressed'] is True and sp['addressed_by'] == 'R2'
    assert [a['action'] for a in done['actions']] == ['plan', 'confirm', 'finish', 'conclude']
    # 重复确认被拒（版本号已变化）
    assert c.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision']}).status_code == 409
    # 导出并离线复算
    z = c.get(f"/api/v1/research/{rec['run_id']}/export.zip").content
    (tmp_path / 'b.zip').write_bytes(z)
    v = verify_bundle(tmp_path / 'b.zip')
    assert v['ok'] is True and v['results_checked'] == 3
    # 篡改一个数值
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(z)) as zin, zipfile.ZipFile(buf, 'w') as zout:
        for n in zin.namelist():
            data = zin.read(n)
            if n == 'research.json':
                obj = json.loads(data)
                obj['results'][2]['output']['target']['rank'] = 99
                data = json.dumps(obj, ensure_ascii=False).encode()
            zout.writestr(n, data)
    bad = verify_research_bundle(buf.getvalue())
    assert bad['ok'] is False and {m.get('field') for m in bad['mismatches']} >= {'sha256'}


def test_rule_auto_mode_dupont_runs_to_done() -> None:
    c = _client()
    rec = _start(c, '对贵州茅台做2023到2024年杜邦分解', engine='rule', mode='auto')
    assert rec['status'] == 'done'
    assert [r['op'] for r in rec['results']] == ['decompose', 'series', 'decompose']
    assert 'authorize_budget' in [a['action'] for a in rec['actions']]
    assert any('ROE' in line for line in rec['results'][0]['summary'])


@pytest.mark.parametrize(
    ('question', 'status'),
    [
        ('贵州茅台明年股价会涨多少', 'rejected'),
        ('帮我写一首诗', 'needs_model'),
    ],
)
def test_rule_engine_boundaries(question: str, status: str) -> None:
    c = _client()
    rec = _start(c, question, engine='rule')
    assert rec['status'] == status
    assert rec['understanding'].get('reason')
    assert rec['steps'] == [] and rec['results'] == []


def test_rule_confidence_levels() -> None:
    assert rule_confidence({'status': 'executable', 'explanation': {'defaults_used': []}}) == 'high'
    assert rule_confidence({'status': 'executable', 'explanation': {'defaults_used': ['x']}}) == 'medium'
    assert rule_confidence({'status': 'executable_with_defaults'}) == 'medium'
    assert rule_confidence({'status': 'clarify'}) == 'low'


# ---------------- 模型规划与审视 ----------------

_SERIES_ONE_YEAR = {'op': 'series', 'args': {'company': '600519', 'metrics': ['roe'], 'years': [2024]}, 'reason': '看茅台当年 ROE', 'sub_question': 'Q1'}
_CROSS = {'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'target': '600519'}, 'reason': '补同业位置', 'sub_question': 'Q2'}


def _plan(*steps: dict) -> dict:
    return {'status': 'plan', 'intent': '看茅台的股东回报水平', 'sub_questions': [{'id': 'Q1', 'text': '当年水平'}, {'id': 'Q2', 'text': '同业位置'}],
            'steps': list(steps)}


def test_model_plan_review_confirm_and_guard() -> None:
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': 'R1 只有一个时间点，补同业参照', 'steps': [_CROSS]},
                               {'action': 'finish', 'reason': 'R1、R2 已能回答'}])
    c = _client(fake)
    q = '茅台的股东回报到底怎么样，值不值得关注'  # 规则通道不能高置信处理 → 交给模型
    rec = _start(c, q)
    assert rec['engine'] == 'model' and rec['understanding']['source'] == 'model'
    assert rec['status'] == 'awaiting_confirmation' and rec['pending']['kind'] == 'plan'
    planner_body = fake.payloads[0][1]
    assert planner_body['context']['statement_template'] == 'general'
    assert any(m['metric_id'] == 'roe' and m['direction'] == 'higher_better' for m in planner_body['metrics'])
    assert 'cross_section' in planner_body['op_catalog']
    # 确认计划 → 执行 R1 → 模型审视提出追加 → 默认模式下需再次确认
    rec = _confirm(c, rec)
    assert rec['status'] == 'awaiting_confirmation' and rec['pending']['kind'] == 'review'
    assert [r['result_id'] for r in rec['results']] == ['R1']
    review_body = fake.payloads[1][1]
    assert review_body['results'][0]['signals'] == ['single_point']
    assert review_body['next_result_id'] == 'R2'
    rec = _confirm(c, rec)
    assert rec['status'] == 'done'
    ops = [(s['op'], s['actor']) for s in rec['steps']]
    # R2 为模型追加；结束时程序兜底补上往年数据（guard）
    assert ops[:2] == [('series', 'model'), ('cross_section', 'model')]
    assert ('series', 'guard') in ops
    assert rec['guards'] and rec['usage']['model_calls'] == 4  # 规划 1 + 审视 2 + 撰写结论 1（G2-02 起统一计入）
    assert [c['role'] for c in rec['model_calls']] == ['planner', 'reviewer', 'reviewer', 'writer']
    acts = [(a['actor'], a['action']) for a in rec['actions']]
    assert ('model', 'propose_steps') in acts and ('guard', 'add_reference') in acts and ('model', 'finish') in acts
    assert all(a.get('reason') for a in rec['actions'])
    lim = next(l for l in rec['limitations'] if l['code'] == 'single_point')
    assert lim['addressed'] is True


def test_model_auto_mode_budget_exhausted_has_partial_results() -> None:
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': '补同业', 'steps': [_CROSS]}] * 5)
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注', mode='auto', budget={'model_calls': 2, 'op_steps': 10, 'review_rounds': 3})
    assert rec['status'] == 'budget_exhausted'
    assert rec['usage']['model_calls'] == 2
    assert rec['results'] and rec['unfinished']
    assert any('预算' in u for u in rec['unfinished'])


def test_model_plan_invalid_then_retry_with_feedback() -> None:
    bad = _plan({'op': 'series', 'args': {'company': '600519', 'metrics': ['赚钱能力'], 'years': [2024]}, 'reason': 'x'})
    fake = FakeModel(planner=[bad, _plan(_SERIES_ONE_YEAR, _CROSS)])
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注')
    assert rec['status'] == 'awaiting_confirmation'
    assert len([p for p in fake.payloads if p[0] == 'planner']) == 2
    fb = fake.payloads[1][1]['validation_feedback']
    assert any('不是已登记的指标' in x for x in fb)


def test_model_steps_without_reason_or_illegal_are_rejected() -> None:
    no_reason = {'op': 'series', 'args': {'company': '600519', 'metrics': ['roe'], 'years': [2024]}}
    fake = FakeModel(planner=[_plan(no_reason, _CROSS)],
                     reviewer=[{'action': 'add_steps', 'reason': '前视', 'steps': [
                         {'op': 'derive', 'reason': '用下一年收入分组', 'args': {
                             'name': 'x', 'year': 2023, 'role': 'group',
                             'expr': {'op': 'lag', 'k': -1, 'arg': {'op': 'field', 'field': 'revenue'}}}}]}])
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注', mode='auto')
    assert rec['understanding']['model_notes'] and '没有写理由' in rec['understanding']['model_notes'][0]
    assert [s['op'] for s in rec['steps']][0] == 'cross_section'
    assert rec['status'] == 'done'
    rej = next(a for a in rec['actions'] if a['actor'] == 'model' and a['action'] == 'add_steps')
    assert any('未通过校验' in n for n in rej['notes'])
    assert all(s['op'] != 'derive' for s in rec['steps'])


def test_duplicate_steps_not_rerun() -> None:
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR, _CROSS)],
                     reviewer=[{'action': 'add_steps', 'reason': '再看一次', 'steps': [_CROSS]}])
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注', mode='auto')
    assert rec['status'] == 'done'
    assert sum(1 for s in rec['steps'] if s['op'] == 'cross_section') == 1
    act = next(a for a in rec['actions'] if a['actor'] == 'model' and a['action'] == 'add_steps')
    assert any('不重复执行' in n for n in act['notes'])


def test_model_outage_keeps_question_and_does_not_switch_to_rules() -> None:
    """B4-R4：配置了模型但调用失败时保留问题、提示重试，不静默改用规则执行。"""
    fake = FakeModel(planner=[LLMServiceError('timeout', '模型服务超时')])
    c = _client(fake)
    rec = _start(c, '筛选2024年毛利率高于60%的公司')
    assert rec['status'] == 'failed' and not rec['pending']
    assert rec['understanding']['source'] == 'model' and '重试' in rec['understanding']['reason']


def test_configured_model_plans_even_clear_questions() -> None:
    """B4-R4：配置了模型时，问法明确的问题也交给模型理解；规则结果只作为提示。"""
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR, _CROSS)])
    c = _client(fake)
    rec = _start(c, '贵州茅台2024年毛利率')
    assert rec['understanding']['source'] == 'model' and len(fake.payloads) >= 1
    assert fake.payloads[0][1]['rule_hint']['summary']


def test_model_reject_and_clarify() -> None:
    fake = FakeModel(planner=[{'status': 'reject', 'reject_reason': '涉及投资建议'}])
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注')
    assert rec['status'] == 'rejected' and rec['understanding']['reason'] == '涉及投资建议'
    fake2 = FakeModel(planner=[{'status': 'clarify', 'clarification': {'question': '指哪一年？', 'options': ['2023', '2024']}}])
    c2 = _client(fake2)
    rec2 = _start(c2, '茅台的股东回报到底怎么样，值不值得关注')
    assert rec2['status'] == 'needs_clarification' and rec2['understanding']['clarification']['options'] == ['2023', '2024']


def test_research_isolated_by_session() -> None:
    c = _client()
    rec = _start(c, '贵州茅台2024年毛利率', engine='rule')
    other = TestClient(c.app)
    assert other.get(f"/api/v1/research/{rec['run_id']}").status_code in (401, 403)


# ---------------- G1-F：美元金额门槛（G1-L1） ----------------

def _usd_ctx(unit: str) -> dict:
    return {
        'sample': 'us_x', 'years': [2023, 2024], 'adjacent_years': [], 'unit': unit,
        'industries_by_year': {2023: ['美股·测试'], 2024: ['美股·测试']},
        'available_fields': sorted(f for f, s in INDICATOR_DICTIONARY.items() if s.get('kind') == 'raw'),
        'companies': [{'code': 'TSLA', 'name': '特斯拉（Tesla）', 'industry': '美股·测试', 'years': [2023, 2024]}],
    }


def test_usd_money_thresholds() -> None:
    ok = interpret_question('筛选2024年营收超过100亿美元的公司', _usd_ctx('USD'))
    assert ok['status'].startswith('executable')
    cond = ok['plan']['conditions'][0]
    assert cond['metric'] == 'revenue' and cond['threshold'] == 10**10
    assert '亿美元' in ok['summary_zh']
    bare = interpret_question('筛选2024年营收超过500亿的公司', _usd_ctx('USD'))
    assert bare['plan']['conditions'][0]['threshold'] == 5 * 10**10
    rmb = interpret_question('筛选2024年营收超过100亿元的公司', _usd_ctx('USD'))
    assert rmb['status'] == 'clarify' and '美元' in rmb['summary_zh']
    cny = interpret_question('筛选2024年营收超过100亿美元的公司', _usd_ctx('元'))
    assert cny['status'] == 'clarify'


# ---------------- 实测后补充的约束 ----------------

def test_ref_strings_normalized_and_bad_step_dropped_individually() -> None:
    peer = {'op': 'peer_set', 'args': {'year': 2024}, 'reason': '同业名单'}
    fake = FakeModel(planner=[_plan(peer, _SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': '补同业与一个错误步骤', 'steps': [
                         {'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'peers': 'R1', 'target': '600519'}, 'reason': '同业位置'},
                         {'op': 'series', 'args': {'company': 'NOPE', 'metrics': ['roe'], 'years': [2024]}, 'reason': '错误公司'}]},
                               {'action': 'finish', 'reason': '够了'}])
    c = _client(fake)
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注', mode='auto')
    cs = next(s for s in rec['steps'] if s['op'] == 'cross_section' and s['actor'] == 'model')
    assert cs['args']['peers'] == {'ref': 'R1'}
    act = next(a for a in rec['actions'] if a['action'] == 'add_steps')
    assert any('已规范为引用' in n for n in act['notes'])
    assert any('未通过校验' in n and '不在当前数据集' in n for n in act['notes'])
    assert all(s['args'].get('company') != 'NOPE' for s in rec['steps'])


def test_planner_context_reports_real_data_and_first_year() -> None:
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    c = _client(fake)
    _start(c, '茅台的股东回报到底怎么样，值不值得关注')
    body = fake.payloads[0][1]
    by = {m['metric_id']: m for m in body['metrics']}
    assert by['roe']['first_computable_year'] == 2022  # c15 首年 2021，ROE 需要上一年权益
    assert by['gross_margin_pct']['first_computable_year'] == 2021
    assert by['sga_ratio_pct']['applicable'] is False  # A 股样本没有 SG&A 数据


def test_zero_point_series_is_target_missing_not_single_point() -> None:
    from finance_lab.ops import Panel, run_program
    from finance_lab.samples import load_sample

    panel = Panel.from_blob(load_sample('c15')[0])
    prog = {'steps': [{'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['roe'], 'years': [2021]}}]}
    r = run_program(prog, panel, version='g1c-ops-v3')
    assert [s['code'] for s in r['results'][0]['signals']] == ['target_missing']
    # G2-7 v4：所选年份都缺往年数据（ROE 要用平均权益），与快速回答一致，直接拒绝并说明原因
    from finance_lab.ops import OpsValidationError, validate_program

    errs = validate_program(prog, panel)
    assert [e['code'] for e in errs] == ['missing_data'] and '往年数据' in errs[0]['message']
    with pytest.raises(OpsValidationError):
        run_program(prog, panel)


@pytest.mark.parametrize('sample', ['c15', 'annual', 'us_sic3711'])
def test_single_year_rule_questions_get_reference_rate(sample: str) -> None:
    """单年问题自动补参照的比例（规则通道，按样本生成问题；demo 的公司名为单字，规则无法识别，不纳入）。"""
    from finance_lab.samples import SAMPLES, load_sample
    from finance_lab.ops import Panel

    if sample not in SAMPLES:
        pytest.skip('样本未构建')

    panel = Panel.from_blob(load_sample(sample)[0])
    c = _client()
    cat = c.get('/api/v1/catalog', params={'sample': sample}).json()
    names = [x['name'] for x in cat['companies']][:3]
    y = panel.years[-1]
    questions = [f'{n}{y}年{m}' for n in names for m in ('毛利率', '净利率', '资产负债率')] + \
                [f'{y}年{n}的销售净利率在同业中排第几' for n in names]
    hit = total = 0
    for q in questions:
        rec = _start(c, q, sample=sample, engine='rule', mode='auto')
        if rec['status'] != 'done':
            continue
        total += 1
        multi_year = any(r['op'] == 'series' and any(m['available_n'] >= 2 for m in r['output']['metrics']) for r in rec['results'])
        peer = any(r['op'] == 'cross_section' for r in rec['results'])
        hit += multi_year or peer
    assert total >= len(questions) // 2
    assert hit / total >= 0.9, (hit, total)
