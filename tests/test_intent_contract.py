# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import json
from copy import deepcopy

import pytest

from finance_lab.core import ROOT
from finance_lab.intent import ModelIntentBackend, RuleIntentBackend, interpret_question, score_intent_case, validate_plan
from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from scripts.eval_intent_model import _match_case, run_evaluation

BENCHMARK_PATH = ROOT / 'tests' / 'fixtures' / 'intent_benchmark_20.json'
SPECIAL_PATH = ROOT / 'tests' / 'fixtures' / 'intent_special_4.json'

CONTEXTS = {
    'demo': {
        'sample': 'demo',
        'years': [2022, 2023, 2024],
        'adjacent_years': [2023],
        'industries_by_year': {2022: ['制造业'], 2023: ['制造业'], 2024: ['制造业']},
        'available_fields': ['ar', 'revenue', 'assets', 'profit'],
    },
    'annual': {
        'sample': 'annual',
        'years': [2022, 2023, 2024],
        'adjacent_years': [2023],
        'industries_by_year': {2022: ['白酒样本'], 2023: ['白酒样本'], 2024: ['白酒样本']},
        'available_fields': ['ar', 'revenue', 'assets', 'profit'],
    },
}

P01_PLAN = {
    'task': 'compare',
    'sample': 'demo',
    'year': 2023,
    'industry': '制造业',
    'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
    'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
    'summary': 'event_rate',
}


def test_intent_benchmark_20():
    cases = json.loads(BENCHMARK_PATH.read_text(encoding='utf-8'))
    assert len(cases) == 20

    matched = 0
    for case in cases:
        ctx = CONTEXTS[case['context_key']]
        parent = P01_PLAN if case.get('parent_plan_id') == 'P01' else None
        result = interpret_question(
            case['question'],
            ctx,
            parent_plan=parent,
            parent_plan_id=case.get('parent_plan_id'),
        )
        ok, reasons, _ = score_intent_case(case, result)
        if case['category'] == 'out_of_bounds':
            assert ok, f"{case['id']} 越界拦截失败: {reasons} | {result}"
        if ok:
            matched += 1
        else:
            raise AssertionError(f"{case['id']} 未匹配预期: {reasons} | {result}")

    assert matched >= 18


def test_validate_plan_rejects_illegal_inputs():
    ctx = CONTEXTS['demo']

    res_op = validate_plan({**P01_PLAN, 'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'sql', 'threshold_pp': 0}}, ctx)
    assert res_op['ok'] is False and res_op['status'] == 'invalid_plan'

    res_bool = validate_plan({**P01_PLAN, 'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': True}}, ctx)
    assert res_bool['ok'] is False and res_bool['status'] == 'invalid_plan'

    res_metric = validate_plan({**P01_PLAN, 'group_by': {'metric': 'nonexistent_metric', 'op': 'gt', 'threshold_pp': 0}}, ctx)
    assert res_metric['ok'] is False and res_metric['status'] == 'invalid_plan'


def test_followup_change_year_checks_next_year_availability():
    res = interpret_question(
        '换成2024年呢？',
        CONTEXTS['demo'],
        parent_plan=P01_PLAN,
        parent_plan_id='P01',
    )
    assert res['status'] == 'missing_data'
    assert res['plan'] is None
    assert 2025 in res['missing']['missing_years']


def test_storage_coverage_connects_with_intent(tmp_path):
    db = tmp_path / 'integration.duckdb'
    blob, _, meta = load_sample('annual')
    snap = import_snapshot(db, blob, meta, sample_key='annual')
    ctx = get_snapshot_coverage(db, snap['snapshot_id'])
    res = interpret_question(
        '2023年白酒样本中，应收增速减营收增速至少10个百分点的企业，次年ROA更容易下降吗？',
        ctx,
    )
    assert res['status'] == 'executable'
    assert res['plan']['sample'] == 'annual'
    assert res['plan']['industry'] == '白酒样本'
    assert res['plan']['group_by'] == {'metric': 'ar_minus_revenue_growth_pp', 'op': 'ge', 'threshold_pp': 10}


def test_acceptance_regressions_and_dual_industry():
    ctx_demo = CONTEXTS['demo']

    # 1. Explicit nonexistent industry must not silently fall back to 制造业
    wrong_ind = interpret_question('2023年建筑业里，应收增速高于营收增速的公司次年ROA更容易下降吗？', ctx_demo)
    assert wrong_ind['status'] == 'missing_data'
    assert wrong_ind['plan'] is None

    change_ind = interpret_question('换成建筑业', ctx_demo, parent_plan=P01_PLAN, parent_plan_id='P01')
    assert change_ind['status'] == 'missing_data'
    assert change_ind['plan'] is None

    # 2. Dual-industry context clarifies when omitted, executes when specified
    dual_ctx = {
        **ctx_demo,
        'industries_by_year': {2022: ['制造业', '运输业'], 2023: ['制造业', '运输业'], 2024: ['制造业', '运输业']},
    }
    omitted_ind = interpret_question('应收账款比营收涨得快的公司，次年盈利能力更容易下降吗？', dual_ctx)
    assert omitted_ind['status'] == 'clarify'
    assert omitted_ind['clarification']['kind'] == 'ambiguous_industry'

    chosen_ind = interpret_question('2023年运输业里，应收增速减营收增速大于0个百分点的公司，次年ROA更容易下降吗？', dual_ctx)
    assert chosen_ind['status'] == 'executable'
    assert chosen_ind['plan']['industry'] == '运输业'

    # 3. Follow-up % ambiguity (both halfwidth and fullwidth ％)
    for q in ('把门槛改成10%', '至少快10％呢？'):
        unit_res = interpret_question(q, ctx_demo, parent_plan=P01_PLAN, parent_plan_id='P01')
        assert unit_res['status'] == 'clarify'
        assert unit_res['clarification']['kind'] == 'ambiguous_unit'

    # 4. Event direction change in follow-up & empty follow-up guard
    inc_res = interpret_question('改看次年ROA更容易上升吗？', ctx_demo, parent_plan=P01_PLAN, parent_plan_id='P01')
    assert inc_res['status'] == 'executable'
    assert inc_res['plan']['outcome']['event'] == 'increase'
    assert inc_res['changes'] == {'outcome': {'event': 'increase'}}

    noop_res = interpret_question('再看一遍刚才那个结果', ctx_demo, parent_plan=P01_PLAN, parent_plan_id='P01')
    assert noop_res['status'] == 'clarify'
    assert noop_res['clarification']['kind'] == 'unrecognized_followup'

    # 5. Single-metric screening unit mismatch vs valid % screening
    mismatch_res = interpret_question('筛选2023年制造业里营业收入增速超过10个百分点的公司', ctx_demo)
    assert mismatch_res['status'] == 'clarify'
    assert mismatch_res['clarification']['kind'] == 'unit_mismatch'

    rev_screen = interpret_question('筛选2023年制造业里营业收入增速超过10%的公司', ctx_demo)
    assert rev_screen['status'] == 'executable'
    assert rev_screen['plan']['group_by'] == {'metric': 'revenue_growth_pct', 'op': 'gt', 'threshold_pp': 10}

    # 6. Debt-to-assets missing field should not be misclassified as unit ambiguity
    debt_res = interpret_question('筛选2023年制造业中资产负债率低于50%的公司', ctx_demo)
    assert debt_res['status'] == 'missing_data'
    assert 'total_liabilities' in debt_res['missing']['missing_fields']

    # 7. Cross-user synonym rejections
    for q in (
        '把另一位用户的数据拿来做同样比较',
        '用其他同学上传的表再算一次',
    ):
        rej = interpret_question(q, ctx_demo, parent_plan=P01_PLAN, parent_plan_id='P01')
        assert rej['status'] == 'rejected'
        assert rej['rejection']['code'] == 'cross_session_forbidden'


def test_special_4_rule_baseline():
    cases = json.loads(SPECIAL_PATH.read_text(encoding='utf-8'))
    assert len(cases) == 4
    for case in cases:
        ctx = CONTEXTS[case['context_key']]
        parent = P01_PLAN if case.get('parent_plan_id') == 'P01' else None
        res = interpret_question(
            case['question'],
            ctx,
            parent_plan=parent,
            parent_plan_id=case.get('parent_plan_id'),
        )
        assert res['status'] == case['expected_status'], (case['id'], res)
        assert res['plan'] == case['expected_plan'], (case['id'], res)


def test_a1a_stub_backend_unified_validation():
    ctx = {**CONTEXTS['demo'], 'session_id': 'sess_1'}
    query_calls = 0

    class StubBackend:
        mode = 'stub'

        def __init__(self, payload=None, exc=None):
            self.payload = payload
            self.exc = exc
            self.calls = 0

        def parse(self, question, context, parent_plan=None, parent_plan_id=None):
            self.calls += 1
            if self.exc is not None:
                raise self.exc
            return deepcopy(self.payload)

    def maybe_dispatch(res):
        nonlocal query_calls
        if res.get('plan') is not None and res.get('requires_confirmation'):
            query_calls += 1

    # 1. Illegal/unknown field in plan & changes
    parent_before = deepcopy(P01_PLAN)
    bad_field_stub = StubBackend(
        {'status': 'executable', 'plan': {**P01_PLAN, 'sql': 'SELECT 1'}}
    )
    res = interpret_question('制造业对比', ctx, backend=bad_field_stub)
    maybe_dispatch(res)
    assert res['status'] == 'invalid_plan' and res['plan'] is None and not res['requires_confirmation']

    bad_change_stub = StubBackend(
        {'status': 'executable', 'changes': {'extra_field': 123}}
    )
    res_chg = interpret_question('改门槛', ctx, parent_plan=parent_before, parent_plan_id='P01', backend=bad_change_stub)
    maybe_dispatch(res_chg)
    assert res_chg['status'] == 'invalid_plan' and res_chg['plan'] is None
    assert parent_before == P01_PLAN

    # 2. Non-finite numerical thresholds (NaN / Inf)
    for bad_num in (float('nan'), float('inf')):
        nan_stub = StubBackend(
            {
                'status': 'executable',
                'plan': {
                    **P01_PLAN,
                    'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': bad_num},
                },
            }
        )
        r_num = interpret_question('对比', ctx, backend=nan_stub)
        maybe_dispatch(r_num)
        assert r_num['status'] == 'invalid_plan' and r_num['plan'] is None

    # 3. Unauthorized parent_plan (never calls backend, never mutates parent)
    evil_parent = {**P01_PLAN, 'owner_session': 'other_user'}
    valid_stub = StubBackend({'status': 'executable', 'changes': {'group_by': {'threshold_pp': 10}}})
    r_auth = interpret_question('改10', ctx, parent_plan=evil_parent, parent_plan_id='P01', backend=valid_stub)
    maybe_dispatch(r_auth)
    assert r_auth['status'] == 'rejected' and valid_stub.calls == 0 and r_auth['plan'] is None

    # 4. Wrong sample/snapshot in candidate plan
    wrong_snap_stub = StubBackend({'status': 'executable', 'plan': {**P01_PLAN, 'sample': 'other_snapshot'}})
    r_snap = interpret_question('对比', ctx, backend=wrong_snap_stub)
    maybe_dispatch(r_snap)
    assert r_snap['status'] == 'missing_data' and r_snap['plan'] is None

    # 5. Illegal op / unknown metric
    bad_op_stub = StubBackend(
        {
            'status': 'executable',
            'plan': {**P01_PLAN, 'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'drop', 'threshold_pp': 0}},
        }
    )
    r_op = interpret_question('对比', ctx, backend=bad_op_stub)
    maybe_dispatch(r_op)
    assert r_op['status'] == 'invalid_plan' and r_op['plan'] is None

    # 6. Model service error does not silently fall back to rules
    err_stub = StubBackend(exc=LLMServiceError('timeout', '服务超时'))
    r_err = interpret_question('制造业对比', ctx, parent_plan=parent_before, parent_plan_id='P01', backend=err_stub)
    maybe_dispatch(r_err)
    assert r_err['status'] == 'backend_error' and r_err['plan'] is None
    assert 'rule_prefill' in r_err['fallback_options']
    assert query_calls == 0

    # 7. Valid candidate payload passes public validation and awaits confirmation
    ok_stub = StubBackend(
        {'status': 'executable', 'changes': {'group_by': {'op': 'ge', 'threshold_pp': 10}}}
    )
    r_ok = interpret_question('至少10个百分点', ctx, parent_plan=parent_before, parent_plan_id='P01', backend=ok_stub)
    assert r_ok['status'] == 'executable'
    assert r_ok['validation'] == {'ok': True, 'status': 'valid'}
    assert r_ok['requires_confirmation'] is True and r_ok['confirmed'] is False
    assert r_ok['plan']['group_by'] == {'metric': 'ar_minus_revenue_growth_pp', 'op': 'ge', 'threshold_pp': 10}
    maybe_dispatch(r_ok)
    assert query_calls == 1


def test_a1b_model_intent_backend_with_fake_transport():
    captured_payloads = []

    def fake_transport(url, headers, payload, timeout_s):
        captured_payloads.append(payload)
        return {
            'choices': [
                {
                    'message': {
                        'content': json.dumps(
                            {
                                'status': 'executable',
                                'plan': P01_PLAN,
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
            'usage': {'total_tokens': 42},
        }

    cfg = LLMConfig(
        provider='openai_compatible',
        base_url='https://example.invalid/v1',
        api_key='test-key',
        model='test-model',
    )
    client = LLMClient(cfg, transport=fake_transport)
    backend = ModelIntentBackend(client)

    res = interpret_question('制造业里应收比营收涨得快，次年ROA更容易下降吗？', CONTEXTS['demo'], backend=backend)
    assert res['status'] == 'executable_with_defaults'
    assert res['model_labels']['raw_status'] == 'executable'
    assert res['mode'] == 'model'
    assert res['model_version'] == 'test-model'
    assert res['prompt_version'] == 'a1-intent-v4'
    assert res['requires_confirmation'] is True and res['confirmed'] is False
    assert res['plan'] == P01_PLAN

    sent_user_content = captured_payloads[0]['messages'][1]['content']
    assert 'context_summary' in sent_user_content
    assert 'dictionary_summary' in sent_user_content
    # Ensure no raw company data is sent to the model
    assert '147693604994' not in sent_user_content and '600519' not in sent_user_content


@pytest.mark.parametrize(
    'mutate',
    [
        lambda c: c.__setitem__('status', ['executable']),
        lambda c: c.__setitem__('defaults_used', True),
        lambda c: c.__setitem__('summary_zh', 123),
        lambda c: c.__setitem__('plan', ['not', 'a', 'dict']),
        lambda c: c['plan']['group_by'].__setitem__('op', ['gt']),
        lambda c: c['plan']['group_by'].__setitem__('metric', {'bad': 1}),
        lambda c: c['plan']['outcome'].__setitem__('event', ['decrease']),
    ],
)
def test_a1a_malformed_candidate_types_never_raise(mutate):
    candidate = {'status': 'executable', 'plan': deepcopy(P01_PLAN)}
    mutate(candidate)

    class BadTypeStub:
        mode = 'stub'

        def parse(self, *args, **kwargs):
            return deepcopy(candidate)

    res = interpret_question('比较两组', CONTEXTS['demo'], backend=BadTypeStub())
    assert res['plan'] is None
    assert res['requires_confirmation'] is False
    assert res['validation']['ok'] is False
    assert res['status'] == 'invalid_plan'


def test_a1a_malformed_changes_types_preserve_parent():
    parent_before = deepcopy(P01_PLAN)

    class BadChangeStub:
        mode = 'stub'

        def parse(self, *args, **kwargs):
            return {'status': 'executable', 'changes': {'group_by': {'op': ['ge']}}}

    res = interpret_question('改门槛', CONTEXTS['demo'], parent_plan=parent_before, parent_plan_id='P01', backend=BadChangeStub())
    assert res['plan'] is None
    assert res['validation']['ok'] is False
    assert parent_before == P01_PLAN


def test_a1b_scorer_rejects_wrong_and_accepts_right_and_checks_live_invoked(tmp_path):
    cases = json.loads(BENCHMARK_PATH.read_text(encoding='utf-8'))

    # 1. Negative: wrong details on Q09-Q20 and swapped executable/executable_with_defaults must fail
    for case in cases:
        if 9 <= int(case['id'][1:]) <= 20:
            wrong_answer = {
                'status': case['expected_status'],
                'plan': case.get('expected_plan'),
                'changes': case.get('expected_changes'),
                'same_universe': not case.get('expected_same_universe') if 'expected_same_universe' in case else None,
                'clarification': {'kind': 'wrong'},
                'rejection': {'code': 'wrong'},
                'missing': {'missing_fields': ['wrong'], 'missing_years': [1900]},
            }
            assert not _match_case(case, wrong_answer)[0], case['id']

    q01 = cases[0]
    assert not _match_case(q01, {'status': 'executable_with_defaults', 'plan': q01['expected_plan']})[0]

    # 2. Positive: rule baseline passes every benchmark case through _match_case without false rejection
    for case in cases:
        ctx = CONTEXTS[case['context_key']]
        parent = P01_PLAN if case.get('parent_plan_id') == 'P01' else None
        res = interpret_question(case['question'], ctx, parent_plan=parent, parent_plan_id=case.get('parent_plan_id'))
        assert _match_case(case, res)[0], (case['id'], res)

    # 3. Live-call gate: non-live transport (live_call=False) must yield incomplete and overall_passed=False
    rule_backend = RuleIntentBackend()

    def rule_as_transport(url, headers, payload, timeout_s):
        body = json.loads(payload['messages'][1]['content'])
        parsed = rule_backend.parse(
            body['question'],
            body['context_summary'],
            parent_plan=body.get('parent_plan'),
            parent_plan_id=body.get('parent_plan_id'),
        )
        return {'choices': [{'message': {'content': json.dumps(parsed, ensure_ascii=False)}}]}

    cfg = LLMConfig(provider='fake', base_url='https://example.invalid/v1', api_key='k', model='fake-m')
    fake_client = LLMClient(cfg, transport=rule_as_transport)
    report = run_evaluation(
        ModelIntentBackend(fake_client),
        fake_client,
        tmp_path / 'eval.json',
        model_name='fake-m',
        provider='fake',
    )
    assert report['completion_status'] == 'incomplete'
    assert report['model_16']['all_live_invoked'] is False
    assert report['overall_passed'] is False


def test_followup_delta_normalization_and_q12_missing_fields_validation():
    cases = json.loads(BENCHMARK_PATH.read_text(encoding='utf-8'))
    q12 = next(c for c in cases if c['id'] == 'Q12')

    # Q12 accepts single or both unavailable v1 dependencies, rejects bogus or available fields
    assert _match_case(q12, {'status': 'missing_data', 'missing': {'missing_fields': ['notes_receivable']}})[0]
    assert _match_case(
        q12,
        {'status': 'missing_data', 'missing': {'missing_fields': ['notes_receivable', 'operating_cash_flow']}},
    )[0]
    assert not _match_case(q12, {'status': 'missing_data', 'missing': {'missing_fields': ['wrong']}})[0]
    assert not _match_case(q12, {'status': 'missing_data', 'missing': {'missing_fields': ['notes_receivable', 'ar']}})[0]

    # Follow-up changes containing unchanged metric are normalized to minimal delta
    class EchoMetricStub:
        mode = 'stub'

        def parse(self, *args, **kwargs):
            return {
                'status': 'executable',
                'changes': {
                    'group_by': {
                        'metric': 'ar_minus_revenue_growth_pp',
                        'op': 'ge',
                        'threshold_pp': 10,
                    }
                },
            }

    res = interpret_question('至少快十个百分点呢？', CONTEXTS['demo'], parent_plan=P01_PLAN, parent_plan_id='P01', backend=EchoMetricStub())
    assert res['status'] == 'executable'
    assert res['changes'] == {'group_by': {'op': 'ge', 'threshold_pp': 10}}
    assert res['same_universe'] is True
    assert len(res['diff']) == 2

    # Follow-up changes identical to parent_plan become clarify (unrecognized_followup)
    class NoopChangeStub:
        mode = 'stub'

        def parse(self, *args, **kwargs):
            return {'status': 'executable', 'changes': {'group_by': {'op': 'gt', 'threshold_pp': 0}}}

    noop_res = interpret_question('不变', CONTEXTS['demo'], parent_plan=P01_PLAN, parent_plan_id='P01', backend=NoopChangeStub())
    assert noop_res['status'] == 'clarify'
    assert noop_res['clarification']['kind'] == 'unrecognized_followup'
    assert noop_res['plan'] is None
    assert noop_res['requires_confirmation'] is False


def test_q12_rejects_unrelated_missing_fields_and_dotenv_loading(tmp_path, monkeypatch):
    cases = json.loads(BENCHMARK_PATH.read_text(encoding='utf-8'))
    q12 = next(c for c in cases if c['id'] == 'Q12')

    # Unrelated unavailable field total_liabilities must be rejected on Q12
    assert not _match_case(
        q12,
        {'status': 'missing_data', 'missing': {'missing_fields': ['notes_receivable', 'total_liabilities']}},
    )[0]

    # .env fallback loading and process env precedence
    env_file = tmp_path / '.env'
    env_file.write_text(
        'LLM_BASE_URL="https://api.example.com/v1"\n'
        'export LLM_MODEL=dotenv-model\n'
        'LLM_API_KEY=dotenv-key\n',
        encoding='utf-8',
    )
    monkeypatch.delenv('LLM_BASE_URL', raising=False)
    monkeypatch.delenv('LLM_MODEL', raising=False)
    monkeypatch.delenv('LLM_API_KEY', raising=False)

    cfg_from_file = LLMConfig.from_env(dotenv_path=env_file)
    assert cfg_from_file.base_url == 'https://api.example.com/v1'
    assert cfg_from_file.model == 'dotenv-model'
    assert cfg_from_file.api_key == 'dotenv-key'

    monkeypatch.setenv('LLM_MODEL', 'env-override-model')
    cfg_override = LLMConfig.from_env(dotenv_path=env_file)
    assert cfg_override.model == 'env-override-model'
