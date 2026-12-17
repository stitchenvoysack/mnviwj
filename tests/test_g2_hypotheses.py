# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-4：假设与反证机制。

合成样本（营收每年 100，利润 = 营收 − 营业成本 − 期间费用，总资产 200 不变）：

| 情形 | 目标公司营业成本 | 期间费用 | 净利率 2021→2024 | 毛利率变化 | 费用率变化 |
|---|---|---|---|---|---|
| gross（毛利率拖累） | 60 → 70 | 10 → 10 | 30 → 20 | −10 | 0 |
| expense（反例：费用拖累） | 60 → 60 | 10 → 20 | 30 → 20 | 0 | +10 |
| rise（前提不成立） | 70 → 60 | 10 → 10 | 20 → 30 | +10 | 0 |

同行三家净利率每年都是 20%，同行中位数变化 0。
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest

from finance_lab.conclusion import build_catalog, verify_fact, verify_interpretation
from finance_lab.hypotheses import (METHOD_GUIDES, evaluate, guard_phrases, required_steps, unproven_claim_errors,
                                    validate_hypotheses)
from finance_lab.ops import Panel, run_program
from finance_lab.research import ResearchEngine
from finance_lab.research_store import build_research_bundle, verify_research_bundle

IND = '测试行业'
YEARS = (2021, 2022, 2023, 2024)
CASES = {
    'gross': {2021: (60, 10), 2022: (63, 10), 2023: (67, 10), 2024: (70, 10)},
    'expense': {2021: (60, 10), 2022: (60, 13), 2023: (60, 17), 2024: (60, 20)},
    'rise': {2021: (70, 10), 2022: (67, 10), 2023: (63, 10), 2024: (60, 10)},
}


def _blob(case: str, with_expenses: bool = True) -> bytes:
    cols = ['code', 'name', 'industry', 'year', 'assets', 'total_equity', 'parent_equity', 'revenue', 'cost_of_revenue',
            'profit', 'parent_profit']
    if with_expenses:
        cols += ['sales_expense', 'admin_expense', 'rd_expense', 'finance_expense']
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    firms = [('600001', '青松电子')] + [(f'60000{i}', n) for i, n in ((2, '红杉材料'), (3, '白桦机械'), (4, '黑石能源'))]
    for code, name in firms:
        for y in YEARS:
            cost, exp = CASES[case][y] if code == '600001' else (70, 10)
            p = 100 - cost - exp
            row = [code, name, IND, y, 200, 100, 100, 100, cost, p, p]
            if with_expenses:
                row += [exp, 0, 0, 0]
            w.writerow(row)
    return buf.getvalue().encode('utf-8')


def _engine(blob: bytes, client: Any = None) -> ResearchEngine:
    return ResearchEngine(Panel.from_blob(blob), template='general', currency='CNY', client=client)


def _research(blob: bytes, q: str, budget: dict | None = None) -> dict:
    eng = _engine(blob)
    rec = eng.new_record(q, 'synthetic', 'auto', budget)
    eng.plan(rec, {})
    assert rec['understanding']['source'] == 'rule_topic', rec['understanding']
    eng.confirm(rec)
    return rec


def _status(rec: dict) -> dict[str, str]:
    return {h['text']: h['status'] for h in rec['hypotheses']}


def test_eight_method_guides() -> None:
    assert set(METHOD_GUIDES) == {'earnings_quality', 'profit_diagnosis', 'working_capital', 'cash_flow', 'peer_comparison',
                                  'growth_quality', 'financial_risk', 'hypothesis_testing'}
    for g in METHOD_GUIDES.values():
        assert g['method'] and g['evidence'] and g['pitfalls'] and g['stop']


def test_gross_margin_case() -> None:
    rec = _research(_blob('gross'), '青松电子利润为什么下降')
    assert rec['status'] == 'done' and rec['understanding']['topic'] == 'profit_diagnosis'
    st = _status(rec)
    assert st['青松电子的销售净利率确实下降了'] == 'supported'
    assert st['毛利率下降是主要原因'] == 'supported'
    assert st['期间费用率上升是主要原因'] == 'contradicted'
    assert st['资产扩张快于收入，摊薄了资产回报'] == 'contradicted'  # 资产周转率没有下降
    assert st['同行也普遍下降，不是公司独有的问题'] == 'contradicted'
    assert st['产品降价或价格竞争压低了利润率'] == 'out_of_scope'
    h2 = next(h for h in rec['hypotheses'] if h['id'] == 'H2')
    # 支持证据与已检查但不成立的反证都有数值，均由程序给出
    assert any(e['role'] == 'refute' and e['outcome'] == 'fails' for e in h2['supporting'])
    assert all(e['values'] for e in h2['supporting'])


def test_counter_example_changes_judgment() -> None:
    """数据换成“费用拖累”：同一组假设的判断随之翻转。"""
    a = _status(_research(_blob('gross'), '青松电子利润为什么下降'))
    b = _status(_research(_blob('expense'), '青松电子利润为什么下降'))
    assert (a['毛利率下降是主要原因'], b['毛利率下降是主要原因']) == ('supported', 'contradicted')
    assert (a['期间费用率上升是主要原因'], b['期间费用率上升是主要原因']) == ('contradicted', 'supported')


def test_refute_that_holds_overturns_supported_hypothesis() -> None:
    """支持检验成立，但反证也成立 → 矛盾，而不是支持。"""
    p = Panel.from_blob(_blob('expense'))
    hyps, notes = validate_hypotheses([{
        'id': 'H1', 'text': '利润率下降', 'checks': [
            {'role': 'support', 'kind': 'change', 'expect': 'decrease',
             'args': {'company': '600001', 'metric': 'net_margin', 'start_year': 2021, 'end_year': 2024}},
            {'role': 'refute', 'kind': 'change', 'expect': 'increase',
             'args': {'company': '600001', 'metric': 'period_expense_ratio_pct', 'start_year': 2021, 'end_year': 2024}}]}],
        p, 'general')
    assert not notes
    steps = required_steps(hyps, [], p)
    res = run_program({'steps': [{'id': f'R{i + 1}', 'op': s['op'], 'args': s['args']} for i, s in enumerate(steps)]}, p)['results']
    out = evaluate(hyps, res, p)
    assert out[0]['status'] == 'contradicted' and out[0]['contradicting'][0]['role'] == 'refute'
    # 没有反证检验 → 只能是证据不足
    out2 = evaluate([{**hyps[0], 'checks': hyps[0]['checks'][:1]}], res, p)
    assert out2[0]['status'] == 'insufficient' and '推翻' in out2[0]['note']


def test_premise_false_stops_explanations() -> None:
    rec = _research(_blob('rise'), '青松电子利润为什么下降')
    hs = {h['id']: h for h in rec['hypotheses']}
    assert hs['H1']['status'] == 'contradicted'
    for hid in ('H2', 'H3', 'H4', 'H5'):
        assert hs[hid]['status'] == 'insufficient' and '前提' in hs[hid]['note']
    assert '与数据不符' in rec['conclusion']['takeaway']['text']


def test_missing_data_keeps_uncertainty() -> None:
    """样本没有费用字段：毛利率假设缺少反证 → 证据不足，并在局限里说明。"""
    rec = _research(_blob('gross', with_expenses=False), '青松电子利润为什么下降')
    hs = {h['id']: h for h in rec['hypotheses']}
    assert 'H3' not in hs
    assert hs['H2']['status'] == 'insufficient'
    assert any(l['code'] == 'hypothesis_open' and 'H2' in l['text'] for l in rec['limitations'])
    assert all('得到数据支持' not in i['text'] or 'H2' in i['text'] or '毛利率' not in i['text']
               for i in rec['conclusion']['interpretations'])


def test_budget_shortfall_reported() -> None:
    rec = _research(_blob('gross'), '青松电子利润为什么下降', {'op_steps': 4})
    assert len(rec['steps']) <= 4
    assert any(h['status'] == 'insufficient' and h['missing'] for h in rec['hypotheses'])
    assert rec['unfinished']


def test_unproven_claims_rejected_in_conclusion() -> None:
    rec = _research(_blob('gross'), '青松电子利润为什么下降')
    guards = guard_phrases(rec['hypotheses'])
    assert guards and guards[0]['id'] == 'H6'
    assert unproven_claim_errors('利润率下降是因为降价。', guards)
    assert not unproven_claim_errors('利润率下降可能与降价有关，有待年报售价数据验证。', guards)
    cat = build_catalog(rec['results'], 'CNY')
    fact = rec['conclusion']['facts'][0]
    bad = verify_fact({**fact, 'text': fact['text'].rstrip('。') + '，主要因为价格战。'}, cat, rec['results'], ['青松电子'], guards=guards)
    assert not bad['ok'] and any('H6' in e for e in bad['errors'])
    facts_ok = {f['id']: f for f in rec['conclusion']['facts']}
    item = {'id': 'I9', 'based_on': [fact['id']], 'text': '净利率下降源于降价。'}
    assert not verify_interpretation(item, facts_ok, cat, ['青松电子'], guards=guards)['ok']
    # 规则结论本身不含这些说法
    assert not rec['conclusion']['dropped']


def test_model_hypotheses_validated() -> None:
    p = Panel.from_blob(_blob('gross'))
    ok_check = {'role': 'support', 'kind': 'change', 'expect': 'decrease',
                'args': {'company': '600001', 'metric': 'net_margin', 'start_year': 2021, 'end_year': 2024}}
    hyps, notes = validate_hypotheses([
        {'text': '净利率下降了 10 个百分点', 'checks': [ok_check]},  # 含数字
        {'text': '毛利率下降', 'checks': [{**ok_check, 'kind': 'guess'}]},  # 不认识的检验
        {'text': '某公司下滑', 'checks': [{**ok_check, 'args': {**ok_check['args'], 'company': '999999'}}]},
        {'text': '年份越界', 'checks': [{**ok_check, 'args': {**ok_check['args'], 'end_year': 2030}}]},
        {'text': '需求疲软', 'scope': 'out_of_data', 'requires': ['行业销量'], 'forbidden_claims': ['需求疲软']},
        {'text': '净利率确实下降', 'premise': True, 'checks': [ok_check]},
    ], p, 'general')
    assert [h['text'] for h in hyps] == ['需求疲软', '净利率确实下降']
    assert len(notes) == 7 and sum('已丢弃' in n for n in notes) == 7


class _ModelPlanner:
    """模型提出含反证的假设：程序补上检验步骤并判定状态，模型给的 status 被忽略。"""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def complete_json(self, system: str, payload: dict, **kw: Any) -> dict:
        self.payloads.append(payload)
        if 'method_guides' in payload and 'topic_hint' in payload:
            return {'parsed': {
                'status': 'plan', 'intent': '诊断利润率下降',
                'sub_questions': [{'id': 'Q1', 'text': '利润率是否下降'}],
                'steps': [{'op': 'trend', 'args': {'company': '600001', 'metric': 'net_margin', 'start_year': 2021, 'end_year': 2024},
                           'reason': '确认现象', 'sub_question': 'Q1'}],
                'hypotheses': [{'id': 'H1', 'text': '费用上升拖累利润', 'status': 'supported', 'checks': [
                    {'role': 'support', 'kind': 'change', 'expect': 'increase',
                     'args': {'company': '600001', 'metric': 'period_expense_ratio_pct', 'start_year': 2021, 'end_year': 2024}},
                    {'role': 'refute', 'kind': 'larger_change', 'expect': 'larger',
                     'args': {'company': '600001', 'metric': 'gross_margin_pct', 'other_metric': 'period_expense_ratio_pct',
                              'start_year': 2021, 'end_year': 2024}}]}]},
                'meta': {'raw_text': '{}', 'model': 'fake'}}
        if 'results' in payload or 'hypotheses' in payload:
            return {'parsed': {'action': 'stop', 'reason': '够了'}, 'meta': {'raw_text': '{}', 'model': 'fake'}}
        return {'parsed': {'facts': [], 'interpretations': []}, 'meta': {'raw_text': '{}', 'model': 'fake'}}


def test_model_hypotheses_checked_by_program() -> None:
    fake = _ModelPlanner()
    eng = _engine(_blob('gross'), client=fake)
    rec = eng.new_record('青松电子利润为什么下降', 'synthetic', 'auto', None)
    eng.plan(rec, {'use_model': True})
    assert rec['understanding']['source'] == 'model', rec['understanding']
    assert 'check_kinds' in fake.payloads[0] and len(fake.payloads[0]['method_guides']) == 8
    # 程序补了检验步骤
    assert any(s['op'] == 'trend' and s['args']['metric'] == 'period_expense_ratio_pct' for s in rec['pending']['steps'])
    eng.confirm(rec)
    h = rec['hypotheses'][0]
    assert h['status'] == 'contradicted'  # 模型自称 supported，程序按数据判为矛盾


def test_bundle_replays_hypotheses_and_detects_tamper() -> None:
    blob = _blob('gross')
    rec = _research(blob, '青松电子利润为什么下降')
    for variant in ('share', 'audit'):
        v = verify_research_bundle(build_research_bundle(rec, blob, None, variant=variant))
        assert v['ok'], v['mismatches']
    bad = json.loads(json.dumps(rec))
    bad['hypotheses'][2]['status'] = 'supported'
    v = verify_research_bundle(build_research_bundle(bad, blob, None, variant='audit'))
    assert not v['ok'] and any(m['field'] == 'hypotheses' for m in v['mismatches'])


def _out_of_data(panel, **kw):
    hyps, _ = validate_hypotheses([{'text': '供应商账期延长支撑现金流', 'scope': 'out_of_data', **kw}], panel, 'general')
    return [{**h, 'status': 'out_of_scope'} for h in hyps]


NORMAL_TEXT = '福特对供应商的付款周转天数从 70.9 天变为 52.2 天，销售费用率在 2025 年上升。'


def test_claims_written_as_a_sentence_are_not_split_into_characters():
    """B-29：模型把列表写成一句话时，曾被逐字拆开，“应”“销”“在”成了禁用词。"""
    p = Panel.from_blob(_blob('gross'))
    h = _out_of_data(p, requires='供应商付款条款', forbidden_claims='在缺少应付账款证据时不能断言账期延长')
    assert h[0]['requires'] == ['供应商付款条款']
    assert all(len(x) >= 2 for x in h[0]['forbidden_claims'])
    assert not unproven_claim_errors(NORMAL_TEXT, guard_phrases(h))


def test_claims_in_a_sentence_still_guard_the_named_phrases():
    p = Panel.from_blob(_blob('gross'))
    quoted = _out_of_data(p, forbidden_claims='没有证据时不能写“降价”或“价格战”')
    assert quoted[0]['forbidden_claims'] == ['降价', '价格战']
    assert _out_of_data(p, forbidden_claims='降价、价格战')[0]['forbidden_claims'] == ['降价', '价格战']
    assert unproven_claim_errors('利润率下降是因为降价。', guard_phrases(quoted))
    assert not unproven_claim_errors('利润率下降可能与降价有关。', guard_phrases(quoted))


def test_claim_lists_keep_working_and_bad_types_are_ignored():
    p = Panel.from_blob(_blob('gross'))
    assert _out_of_data(p, forbidden_claims=['降价', ' 价格战 ', '应', '', 3, '降价'])[0]['forbidden_claims'] == ['降价', '价格战']
    for bad in (None, 5, {'a': 1}, True):
        h = _out_of_data(p, requires=bad, forbidden_claims=bad)
        assert h[0]['forbidden_claims'] == [] and h[0]['requires'] == ['财报以外的资料']


def test_single_characters_in_old_records_no_longer_reject_normal_text():
    old = [{'id': 'H2', 'text': '占用上游资金', 'status': 'contradicted', 'forbidden_claims': ['在', '缺', '少', '应']},
           {'id': 'H3', 'text': '需求疲软', 'status': 'out_of_scope', 'forbidden_claims': ['销', '需求疲软']}]
    guards = guard_phrases(old)
    assert [g['phrases'] for g in guards] == [['需求疲软']]
    assert not unproven_claim_errors(NORMAL_TEXT, guards)
    assert unproven_claim_errors('收入下滑来自需求疲软。', guards)
