# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B-32：解读只差引用时由程序补上已核对的事实，避免总述被连带删除；没有依据的说法不能借总述留下。"""
from __future__ import annotations

import json

import pytest

from finance_lab.blocks import BLOCKS_VERSION, _figure_for_result, verify_blocks
from finance_lab.conclusion import build_catalog, complete_basis, reverify_conclusion, scope_errors, write_conclusion
from finance_lab.llm_client import LLMServiceError
from finance_lab.model_gateway import ModelGateway, empty_usage
from finance_lab.ops import run_program
from finance_lab.research import ResearchEngine
from finance_lab.research_progress import Cancelled, ProgressRegistry, model_started
from tests.test_conclusion_scope_v7 import _FakeClient, panel  # noqa: F401


@pytest.fixture(scope='module')
def base(panel):  # noqa: F811
    results = run_program({'steps': [{'id': 'R1', 'op': 'decompose', 'args': {
        'company': 'X', 'kind': 'ccc', 'year': 2024, 'base_year': 2023}}]}, panel)['results']
    cat = build_catalog(results, 'CNY')
    record = {'question': '现金转换周期为何变化', 'sub_questions': [{'id': 'Q1', 'text': '变化'}], 'results': results,
              'currency': 'CNY', 'limitations': [], 'budget': {'model_calls': 9}, 'usage': {}, 'hypotheses': []}
    fact = {'id': 'F1', 'text': f'测试公司 2024 年现金转换周期变化 {cat["R1:delta"]["display"]}。',
            'refs': ['R1:delta']}
    ar = {'id': 'F2', 'text': f'2024 年测试公司应收账款周转天数贡献 {cat["R1:contributions.ar_turnover_days"]["display"]}。',
          'refs': ['R1:contributions.ar_turnover_days']}
    return record, cat, fact, ar


AR = {'id': 'I1', 'text': '应收账款周转天数的变化只是会计分解，经营原因需要年报核实。', 'based_on': ['F1']}  # 漏引 F2


def _write(base, rounds: list[dict]):
    record = base[0]
    drafts = [{'answers': [], **d} for d in rounds]
    client = _FakeClient(drafts + [drafts[-1]] * 4)
    seen: list[dict] = []
    real = client.complete_json
    client.complete_json = lambda system, payload, **kw: seen.append(json.loads(json.dumps(payload, ensure_ascii=False, default=str))) or real(system, payload, **kw)
    out = write_conclusion({**record, 'usage': {}}, client, ['测试公司'])
    assert out['source'] == 'model'
    assert reverify_conclusion(out, record, ['测试公司']) == []  # 保存的结论必须能复算通过
    return out, seen


def _take(base, based: list[str]) -> dict:
    return {'text': base[2]['text'], 'based_on': based}


def test_missing_citation_is_completed_from_verified_facts(base) -> None:
    out, seen = _write(base, [{'facts': [base[2], base[3]], 'interpretations': [AR], 'takeaway': _take(base, ['I1'])}])
    assert out['interpretations'] == [{**AR, 'based_on': ['F1', 'F2']}]  # 文字不变，只补依据
    assert out['takeaway'] == _take(base, ['I1']) and len(seen) == 1


def test_metric_without_any_verified_fact_is_still_dropped_and_named(base) -> None:
    bad = {'id': 'I1', 'text': '测试公司的毛利率走低，原因需要年报核实。', 'based_on': ['F1']}
    out, seen = _write(base, [{'facts': [base[2], base[3]], 'interpretations': [bad], 'takeaway': _take(base, ['F1', 'I1'])}])
    assert out['interpretations'] == [] and out['takeaway'] is None  # 总述不能丢掉失效依据后继续保留
    assert next(r for r in seen[1]['rejected'] if r['id'] == 'I1')['missing_metrics'] == ['毛利率']


def test_failed_fact_is_never_used_to_complete(base) -> None:
    wrong = {**base[3], 'text': '2024 年测试公司应收账款周转天数贡献 99.9 天。'}
    out, _ = _write(base, [{'facts': [base[2], wrong], 'interpretations': [AR], 'takeaway': _take(base, ['I1'])}])
    assert out['interpretations'] == [] and out['takeaway'] is None


def test_other_errors_are_not_hidden_by_completion(base) -> None:
    bad = {**AR, 'text': '应收账款周转天数贡献 99.9 天，原因需要年报核实。'}
    out, _ = _write(base, [{'facts': [base[2], base[3]], 'interpretations': [bad], 'takeaway': _take(base, ['I1'])}])
    assert out['interpretations'] == [] and out['takeaway'] is None


def test_completion_never_borrows_another_company(base) -> None:
    cat = {k: dict(v) for k, v in base[1].items()}
    cat['R1:contributions.ar_turnover_days']['names'] = ['另一家公司']
    fixed, lack = complete_basis(AR, {'F1': base[2], 'F2': base[3]}, cat, base[0]['results'])
    assert fixed is None and lack == ['应收账款周转天数']


def test_takeaway_is_rechecked_when_its_basis_passes_later(base) -> None:
    first = {'facts': [base[2]], 'interpretations': [AR], 'takeaway': _take(base, ['I1'])}
    out, _ = _write(base, [first, {'facts': [base[3]], 'interpretations': [AR]}])  # 第二轮没有重写总述
    assert out['takeaway'] == _take(base, ['I1']) and 'TAKEAWAY' not in {d['id'] for d in out['dropped']}


def test_missing_takeaway_is_requested_only_when_rewriting_anyway(base) -> None:
    bad = {'id': 'I1', 'text': '毛利率走低。', 'based_on': ['F1']}
    _, seen = _write(base, [{'facts': [base[2]], 'interpretations': [bad]}])
    assert 'takeaway_missing' in seen[1] and 'takeaway_missing' not in seen[0]
    _, seen = _write(base, [{'facts': [base[2]], 'interpretations': []}])
    assert 'rejected' not in seen[1] and 'citable_values' not in seen[1]  # 其他内容都通过时不重写全文，只单独写总述


def test_working_capital_wording_is_not_a_separate_metric(base) -> None:
    refs = base[2]['refs']
    assert scope_errors('现金转换周期拉长意味着营运资本占用增加。', refs, base[1], base[0]['results']) == []
    for text in ('净营运资本占用增加。', '净营运资本增加。', '营运资本增加了。'):
        assert scope_errors(text, refs, base[1], base[0]['results']), text


def test_trend_figure_may_mark_its_own_years(panel) -> None:  # noqa: F811
    """走势图标出的年份在结果的逐年数值里，复算不应判错；不存在的年份仍要判错。"""
    r = run_program({'steps': [{'id': 'R1', 'op': 'trend', 'args': {
        'company': 'X', 'metric': 'ccc_days', 'start_year': 2022, 'end_year': 2024}}]}, panel)['results']
    fig = {**_figure_for_result(r[0], None), 'id': 'B1', 'type': 'figure', 'result': 'R1'}
    for year, bad in ((2023, False), (2019, True)):
        errs = verify_blocks({'version': BLOCKS_VERSION, 'items': [{**fig, 'mark': {'years': [year], 'label': '低点'}}]}, {}, {'results': r})
        assert any('年不在结果中' in e for e in errs) is bad, errs


def test_uncited_number_in_takeaway_is_completed(base) -> None:
    v = base[1]['R1:contributions.ar_turnover_days']['display']
    tk = {'text': f'测试公司应收账款周转天数贡献 {v}。', 'based_on': ['F1']}  # 数字在 F2，漏引
    out, _ = _write(base, [{'facts': [base[2], base[3]], 'interpretations': [], 'takeaway': tk}])
    assert out['takeaway'] == {**tk, 'based_on': ['F1', 'F2']}


@pytest.mark.parametrize('text', ['测试公司应收账款周转天数贡献 99.9 天。',  # 数字写错
                                  '测试公司存货周转天数贡献 {v}。',  # 数字属于另一个指标
                                  '测试公司贡献 {v}。'])  # 没写明是什么指标，不能只凭数字相同就补
def test_number_that_no_fact_supports_is_not_completed(base, text: str) -> None:
    v = base[1]['R1:contributions.ar_turnover_days']['display']
    out, _ = _write(base, [{'facts': [base[2], base[3]], 'interpretations': [],
                            'takeaway': {'text': text.format(v=v), 'based_on': ['F1']}}])
    assert out['takeaway'] is None


BAD_VALUES = [{'a': 1}, [{'a': 1}], [[1]], 5, True, None]


def _paths(o, p=()):
    if p:
        yield p
    for k, v in (o.items() if isinstance(o, dict) else enumerate(o) if isinstance(o, list) else ()):
        yield from _paths(v, p + (k,))


def _put(o, path, value):
    o = json.loads(json.dumps(o))
    t = o
    for k in path[:-1]:
        t = t[k]
    t[path[-1]] = value
    return o


def test_wrong_types_from_the_writer_never_crash(base) -> None:
    """B-34：模型把某个字段写成别的类型时，只影响那一条，不能让整项研究报错丢失。"""
    draft = {'facts': [{**base[2], 'refs': ['R1:delta', 'R1:ccc_curr', 'R1:ccc_base'],
                        'compare': {'left': 'R1:ccc_curr', 'right': 'R1:ccc_base'}}],
             'interpretations': [{'id': 'I1', 'text': '变化需要年报核实。', 'based_on': ['F1']}],
             'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': ['I1'], 'figure': 'R1',
                          'plain': _take(base, ['F1'])}], 'takeaway': _take(base, ['F1'])}
    for path in _paths(draft):
        for value in BAD_VALUES:
            out = write_conclusion({**base[0], 'usage': {}}, _FakeClient([_put(draft, path, value)] * 8), ['测试公司'])
            assert reverify_conclusion(out, base[0], ['测试公司']) == [], (path, value)


def test_ids_written_as_objects_are_read(base) -> None:
    out, _ = _write(base, [{'facts': [base[2]], 'interpretations': [], 'takeaway': _take(base, 'F1'),
                            'answers': [{'sub_question': 'Q1', 'facts': [{'id': 'F1'}], 'interpretations': []}]}])
    assert out['answers'][0]['facts'] == ['F1'] and out['takeaway']['based_on'] == ['F1']


def test_wrong_types_from_the_planner_never_crash(panel) -> None:  # noqa: F811
    step = {'id': 'R1', 'op': 'decompose', 'args': {'company': 'X', 'kind': 'ccc', 'year': 2024, 'base_year': 2023}, 'reason': '看'}
    hyp = {'id': 'H1', 'text': '周期变长', 'scope': 'in_data', 'guide': 'x', 'forbidden_claims': ['降价'],
           'checks': [{'id': 'C1', 'role': 'support', 'kind': 'trend_dir', 'args': {}, 'expect': 'up'}]}
    plan = {'status': 'executable', 'intent': '看周期', 'sub_questions': [{'id': 'Q1', 'text': '变化'}], 'steps': [step], 'hypotheses': [hyp]}
    for path in _paths(plan):
        for value in BAD_VALUES:
            eng = ResearchEngine(panel, template='general', currency='CNY', client=_FakeClient([_put(plan, path, value)] * 3))
            rec = eng.new_record('测试公司现金转换周期为什么变长', 'synthetic', 'auto', None)
            eng.plan(rec, {})
            assert rec['status'] in ('awaiting_confirmation', 'failed', 'needs_clarification', 'rejected'), (path, value)


# ---- 总述缺失时单独请模型写：不占额度，仍要通过核对

def _extra(base, replies: list, used: int = 0, limit: int = 1, facts: list | None = None):
    """首轮只给事实、不给总述，随后按 replies 回答单独的总述请求。"""
    record = {**base[0], 'budget': {'model_calls': limit}, 'usage': {**empty_usage(), 'model_calls': used}, 'model_calls': []}
    calls: list[dict] = []

    class Client:
        script = [{'facts': facts or [base[2], base[3]], 'interpretations': [], 'answers': []}, *replies]

        def complete_json(self, system, payload, *, prompt_version, timeout_s=None):
            calls.append({'system': system, 'payload': json.loads(json.dumps(payload, ensure_ascii=False)), 'version': prompt_version})
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return {'parsed': item, 'meta': {'model': 'fake', 'latency_ms': 1, 'raw_text': '{}',
                                             'usage': {'prompt_tokens': 10, 'completion_tokens': 3}}}

    out = write_conclusion(record, ModelGateway(Client(), record), ['测试公司'])
    assert reverify_conclusion(out, record, ['测试公司']) == []
    return out, record, calls


def test_takeaway_is_written_by_the_model_after_budget_is_spent(base) -> None:
    out, rec, calls = _extra(base, [_take(base, ['F1'])])
    assert out['takeaway'] == _take(base, ['F1']) and out['blocks']['items'][0]['text'] == base[2]['text']
    u = rec['usage']
    assert (u['model_calls'], u['successes'], u['failures'], u['extra_calls']) == (1, 1, 0, 1)
    assert (u['prompt_tokens'], u['completion_tokens']) == (20, 6)  # 不占额度，但用量照实计入
    assert [(c['role'], c.get('off_budget', False)) for c in rec['model_calls']] == [('writer', False), ('takeaway', True)]
    assert [f['id'] for f in calls[1]['payload']['facts']] == ['F1', 'F2'] and 'citable_values' not in calls[1]['payload']


def test_takeaway_retry_gets_the_reasons_and_stops_after_two(base) -> None:
    wrong = {'text': '测试公司 2024 年现金转换周期变化 99.9 天。', 'based_on': ['F1']}
    out, rec, calls = _extra(base, [wrong, _take(base, ['F1'])])
    assert out['takeaway'] == _take(base, ['F1']) and '99.9' in calls[2]['payload']['rejected']['errors'][0]
    out, rec, calls = _extra(base, [wrong, wrong])
    assert out['takeaway'] is None and len(calls) == 3 and rec['usage']['extra_calls'] == 2 and rec['usage']['model_calls'] == 1


@pytest.mark.parametrize('reply', [
    {'text': '测试公司毛利率走低。', 'based_on': ['F1']},  # 指标没有依据
    {'text': '周期变长，建议买入。', 'based_on': ['F1']},
    {'text': '周期变长。', 'based_on': []}, {'text': None}, {'based_on': [{'a': 1}]}, [], None, 'x'])
def test_unsupported_or_malformed_extra_takeaway_is_refused(base, reply) -> None:
    assert _extra(base, [reply, reply])[0]['takeaway'] is None


def test_extra_takeaway_failure_keeps_the_conclusion(base) -> None:
    out, rec, _ = _extra(base, [LLMServiceError('timeout', 't'), LLMServiceError('timeout', 't')])
    assert out['source'] == 'model' and out['facts'] and out['takeaway'] is None and rec['usage']['failures'] == 0
    out, _, calls = _extra(base, [LLMServiceError('auth_error', 'x')])
    assert out['takeaway'] is None and len(calls) == 2  # 认证失败不重试


def test_no_extra_call_when_takeaway_exists_or_no_model_was_allowed(base) -> None:
    record = {**base[0], 'usage': {}, 'budget': {'model_calls': 3}}
    out = write_conclusion(record, _FakeClient([{'facts': [base[2]], 'takeaway': _take(base, ['F1'])}]), ['测试公司'])
    assert out['takeaway'] and 'takeaway_writer' not in out
    out, rec, calls = _extra(base, [], used=1, limit=1)
    assert calls == [] and out['source'] == 'rule' and 'extra_calls' not in rec['usage']


def test_extra_call_is_not_shown_as_budget_use_and_can_be_stopped(base) -> None:
    record: dict = {'budget': {'model_calls': 1}, 'usage': {**empty_usage(), 'model_calls': 1}}
    seen = {}

    class Client:
        def complete_json(self, *a, **kw):
            model_started()
            seen.update(reg.read('s', 't'))
            return {'parsed': {}, 'meta': {}}

    reg = ProgressRegistry()
    with reg.track('s', 't') as p:
        p.model_calls = 1
        ModelGateway(Client(), record).call('takeaway', 's', {}, 'v', off_budget=True)
        assert seen['model_calls'] == 1 and seen['stage'] == '模型正在写总述'
        p.cancel.set()
        with pytest.raises(Cancelled):
            ModelGateway(Client(), record).call('takeaway', 's', {}, 'v', off_budget=True)
    assert record['usage']['extra_calls'] == 1 and record['usage']['model_calls'] == 1
