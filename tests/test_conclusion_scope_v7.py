# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G7-4：拆解事实的解读范围指标（scope_metrics）与 g2-13-conclusion-v7 版本核验。"""
from __future__ import annotations

import copy
import csv
import io

import pytest

from finance_lab.company_resolver import extract_mentioned_metrics
from finance_lab.conclusion import (
    CONCLUSION_VERSION,
    _DECOMPOSE_SCOPE_METRICS,
    _EXPENSE_STRUCTURE_SCOPE_METRICS,
    build_catalog,
    reverify_conclusion,
    scope_errors,
    verify_fact,
    verify_interpretation,
    write_conclusion,
)
from finance_lab.dictionary import INDICATOR_DICTIONARY
from finance_lab.ops import Panel, run_program

FIELDS = {
    'revenue': (900, 1000, 1200),
    'cost_of_revenue': (500, 600, 650),
    'profit': (80, 100, 90),
    'parent_profit': (78, 95, 88),
    'operating_profit': (110, 130, 120),
    'assets': (1800, 2000, 2300),
    'parent_equity': (900, 1000, 1100),
    'total_equity': (920, 1020, 1130),
    'current_assets': (700, 800, 950),
    'current_liabilities': (300, 350, 420),
    'fixed_assets': (500, 550, 580),
    'intangible_assets': (60, 70, 90),
    'goodwill': (20, 25, 22),
    'ar': (100, 120, 160),
    'inventory': (90, 110, 150),
    'ap': (70, 80, 95),
    'cash': (200, 210, 170),
    'short_term_debt': (50, 60, 85),
    'long_term_debt': (100, 130, 140),
    'sales_expense': (50, 55, 70),
    'admin_expense': (40, 45, 48),
    'rd_expense': (30, 35, 60),
    'finance_expense': (5, 8, 6),
    'operating_cash_flow': (95, 105, 70),
    'cash_for_long_term_assets': (30, 40, 65),
}

UNREGISTERED_DECOMPOSE_KINDS = ('expense_change', 'asset_growth_structure', 'ocf_profit_gap')


@pytest.fixture(scope='module')
def panel() -> Panel:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['code', 'name', 'industry', 'year', *FIELDS])
    for i, year in enumerate((2022, 2023, 2024)):
        w.writerow(['X', '测试公司', '测试行业', year, *[v[i] for v in FIELDS.values()]])
    return Panel.from_blob(buf.getvalue().encode('utf-8'), None)


@pytest.fixture(scope='module')
def sga_panel() -> Panel:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['code', 'name', 'industry', 'year', 'revenue', 'cost_of_revenue', 'sga_expense', 'rd_expense', 'finance_expense'])
    w.writerow(['Y', '美股样本公司', '测试行业', 2024, 1200, 700, 150, 80, 10])
    return Panel.from_blob(buf.getvalue().encode('utf-8'), None)


def _run_decompose(panel: Panel, kind: str, company: str = 'X') -> list[dict]:
    args: dict[str, object] = {'company': company, 'kind': kind, 'year': 2024}
    if kind != 'expense_structure':
        args['base_year'] = 2023
    res = run_program({'steps': [{'id': 'R1', 'op': 'decompose', 'args': args}]}, panel)['results']
    assert res[0]['output']['available'], (kind, res[0]['output'].get('reason'))
    return res


def _ccc_fixture(panel: Panel) -> tuple[list[dict], dict, dict, dict, dict]:
    results = _run_decompose(panel, 'ccc')
    cat = build_catalog(results, 'CNY')
    refs = [
        'R1:ccc_base',
        'R1:ccc_curr',
        'R1:delta',
        'R1:contributions.ar_turnover_days',
        'R1:contributions.inventory_turnover_days',
        'R1:contributions.ap_turnover_days',
    ]
    fact = {
        'id': 'F1',
        'refs': refs,
        'text': (
            f'测试公司 2023 年现金转换周期为 {cat["R1:ccc_base"]["display"]}，'
            f'2024 年为 {cat["R1:ccc_curr"]["display"]}，'
            f'变化 {cat["R1:delta"]["display"]}。'
        ),
    }
    interp = {
        'id': 'I1',
        'based_on': ['F1'],
        'text': f'测试公司的现金转换周期变化 {cat["R1:delta"]["display"]}，主要来自存货周转天数的变化。',
    }
    record = {
        'question': '测试公司现金转换周期为何变化',
        'sub_questions': [{'id': 'Q1', 'text': '现金转换周期变化'}],
        'results': results,
        'currency': 'CNY',
        'limitations': [],
    }
    return results, cat, fact, interp, record


class _FakeClient:
    def __init__(self, responses: list[dict]):
        self.responses = list(responses)

    def complete_json(self, system, payload, *, prompt_version, timeout_s=None):
        return {'parsed': self.responses.pop(0), 'meta': {'model': 'fake', 'latency_ms': 1, 'raw_text': '{}'}}


def test_conclusion_version() -> None:
    assert CONCLUSION_VERSION == 'g2-13-conclusion-v9'


def test_ccc_interpretation_passes_in_v7_and_is_rejected_under_v6(panel: Panel) -> None:
    results, cat, fact, interp, record = _ccc_fixture(panel)
    assert verify_fact(fact, cat, results, ['测试公司'], causes=True)['ok']

    # v7 规则：通过
    assert scope_errors(interp['text'], fact['refs'], cat, results) == []
    assert verify_interpretation(interp, {'F1': fact}, cat, ['测试公司'], causes=True, scope=results)['ok']
    concl_v7 = {'version': CONCLUSION_VERSION, 'source': 'model', 'facts': [fact], 'interpretations': [interp]}
    assert reverify_conclusion(concl_v7, record, ['测试公司']) == []

    # v6 规则：只看 metrics，仍按旧规则拒绝
    assert scope_errors(interp['text'], fact['refs'], cat, results, use_scope_metrics=False) == [
        '解读提到的指标不在所依据的事实中'
    ]
    concl_v6 = {**concl_v7, 'version': 'g2-13-conclusion-v6'}
    errs_v6 = reverify_conclusion(concl_v6, record, ['测试公司'])
    assert any(e['id'] == 'I1' and any('指标不在所依据的事实中' in msg for msg in e['errors']) for e in errs_v6)

    # v5 及更早版本：不做 scope_errors 核对，保持原行为
    concl_v5 = {**concl_v7, 'version': 'g2-13-conclusion-v5'}
    assert reverify_conclusion(concl_v5, record, ['测试公司']) == []


@pytest.mark.parametrize('bad_text', [
    '测试公司的毛利率出现明显下滑。',
    '测试公司的资产负债率偏高。',
])
def test_wrong_metric_is_rejected_in_v7(panel: Panel, bad_text: str) -> None:
    results, cat, fact, _, record = _ccc_fixture(panel)
    bad_interp = {'id': 'I1', 'based_on': ['F1'], 'text': bad_text}

    # 全部 ccc 事实
    assert scope_errors(bad_text, fact['refs'], cat, results) == ['解读提到的指标不在所依据的事实中']
    concl_v7 = {'version': CONCLUSION_VERSION, 'source': 'model', 'facts': [fact], 'interpretations': [bad_interp]}
    errs = reverify_conclusion(concl_v7, record, ['测试公司'])
    assert any(e['id'] == 'I1' and any('指标不在所依据的事实中' in msg for msg in e['errors']) for e in errs)

    # 仅引用 ccc_base / ccc_curr / delta 也拦截无关指标，但放行现金转换周期
    total_only_refs = ['R1:ccc_base', 'R1:ccc_curr', 'R1:delta']
    assert scope_errors('测试公司的现金转换周期有所延长。', total_only_refs, cat, results) == []
    assert scope_errors(bad_text, total_only_refs, cat, results) == ['解读提到的指标不在所依据的事实中']


@pytest.mark.parametrize(('kind', 'good_text', 'bad_text'), [
    (
        'ccc',
        '现金转换周期变化来自应收账款周转天数、存货周转天数与应付账款周转天数。',
        '资产负债率偏高。',
    ),
    (
        'expense_structure',
        '营业成本率占主导，销售费用率、管理费用率、研发费用率与财务费用率共同构成费用结构。',
        '资产负债率偏高。',
    ),
    (
        'fcf_change',
        '自由现金流与自由现金流变化额主要受经营现金流与资本开支变动影响。',
        '资产负债率偏高。',
    ),
    (
        'roa_two_factor',
        '总资产收益率的变化由销售净利率与总资产周转率共同贡献。',
        '毛利率偏低。',
    ),
    (
        'gross_profit_change',
        '毛利额变化由毛利率变动与营收规模变动共同作用。',
        '销售净利率偏低。',
    ),
    (
        'nwc_change',
        '净营运资本变化反映流动资产与流动负债的相对变动。',
        '流动比率偏低。',
    ),
    (
        'net_borrowings_change',
        '借款净额变化来自短期借款、长期借款与货币资金变动。',
        '资产负债率偏高。',
    ),
    (
        'inventory_days_change',
        '存货周转天数变化由平均存货与营业成本规模共同决定。',
        '应收账款周转天数偏高。',
    ),
    (
        'ar_days_change',
        '应收账款周转天数变化反映平均应收账款与营业收入变动。',
        '存货周转天数偏高。',
    ),
    (
        'rd_change',
        '研发投入变化来自营收规模与研发强度的共同作用。',
        '毛利率偏低。',
    ),
    (
        'operating_profit_bridge',
        '营业利润变化中，毛利额变化与期间费用变化共同作用。',
        '毛利率偏低。',
    ),
])
def test_every_registered_decompose_kind_passes_positive_and_rejects_wrong_metric(
    panel: Panel, kind: str, good_text: str, bad_text: str
) -> None:
    results = _run_decompose(panel, kind)
    cat = build_catalog(results, 'CNY')
    refs = list(cat)
    assert refs
    # 确认文本确实命中了非原始指标，不是因为没提取出指标而侥幸通过
    assert extract_mentioned_metrics(good_text, include_raw=False)
    assert scope_errors(good_text, refs, cat, results) == []
    assert scope_errors(bad_text, refs, cat, results) == ['解读提到的指标不在所依据的事实中']


def test_expense_structure_sga_scope_metric_in_v7_and_rejected_in_v6(sga_panel: Panel) -> None:
    results = _run_decompose(sga_panel, 'expense_structure', company='Y')
    cat = build_catalog(results, 'USD')
    refs = list(cat)
    good_text = '营业成本率与销售及管理费用率、研发费用率、财务费用率共同构成费用结构。'
    assert scope_errors(good_text, refs, cat, results) == []
    assert scope_errors(good_text, refs, cat, results, use_scope_metrics=False) == [
        '解读提到的指标不在所依据的事实中'
    ]
    assert scope_errors('毛利率明显偏低。', refs, cat, results) == ['解读提到的指标不在所依据的事实中']


def test_all_registered_scope_metrics_are_real_non_raw_metrics() -> None:
    registered = set(_EXPENSE_STRUCTURE_SCOPE_METRICS.values())
    for spec in _DECOMPOSE_SCOPE_METRICS.values():
        for key in ('level', 'delta'):
            registered.update(spec.get(key) or ())
        for mids in (spec.get('parts') or {}).values():
            registered.update(mids)
    for mid in sorted(registered):
        assert mid in INDICATOR_DICTIONARY
        assert INDICATOR_DICTIONARY[mid]['kind'] != 'raw'
        assert mid in extract_mentioned_metrics(INDICATOR_DICTIONARY[mid]['zh_name'], include_raw=False)


@pytest.mark.parametrize('kind', UNREGISTERED_DECOMPOSE_KINDS)
def test_unregistered_decompose_kinds_alone_and_mixed_with_metric_fact(panel: Panel, kind: str) -> None:
    prog = {
        'steps': [
            {'id': 'R1', 'op': 'decompose', 'args': {'company': 'X', 'kind': kind, 'year': 2024, 'base_year': 2023}},
            {'id': 'R2', 'op': 'series', 'args': {'company': 'X', 'metrics': ['gross_margin_pct'], 'years': [2023, 2024]}},
        ]
    }
    results = run_program(prog, panel)['results']
    cat = build_catalog(results, 'CNY')
    r1_refs = [k for k in cat if k.startswith('R1:')]
    r2_refs = [k for k in cat if k.startswith('R2:')]
    assert r1_refs and r2_refs
    assert all(not cat[k]['metrics'] and 'scope_metrics' not in cat[k] for k in r1_refs)

    # 单独引用无指标登记的条目时保持原有行为（不拦截）
    assert scope_errors('资产负债率偏高。', r1_refs, cat, results) == []
    # 与带指标的事实混合引用时：原始科目表述 + 已覆盖指标通过，无关派生指标仍拦截
    assert scope_errors('毛利率有所变动，同时费用、资产与现金流项目发生相应变化。', r1_refs + r2_refs, cat, results) == []
    assert scope_errors('毛利率有所变动，同时资产负债率偏高。', r1_refs + r2_refs, cat, results) == [
        '解读提到的指标不在所依据的事实中'
    ]


def test_catalog_metrics_field_is_unchanged(panel: Panel) -> None:
    # ccc：总值与变化仍为空，分项仅含各分项指标
    ccc_cat = build_catalog(_run_decompose(panel, 'ccc'), 'CNY')
    for key in ('R1:ccc_base', 'R1:ccc_curr', 'R1:delta'):
        assert ccc_cat[key]['metrics'] == []
        assert ccc_cat[key]['scope_metrics'] == ['ccc_days']
    assert ccc_cat['R1:contributions.ar_turnover_days']['metrics'] == ['ar_turnover_days']
    assert ccc_cat['R1:contributions.inventory_turnover_days']['metrics'] == ['inventory_turnover_days']
    assert ccc_cat['R1:contributions.ap_turnover_days']['metrics'] == ['ap_turnover_days']

    # expense_structure：metrics 仍为原始字段名
    exp_res = _run_decompose(panel, 'expense_structure')
    exp_cat = build_catalog(exp_res, 'CNY')
    for i, item in enumerate(exp_res[0]['output']['items']):
        key = f'R1:items[{i}].share_of_revenue_pct'
        assert exp_cat[key]['metrics'] == [item['field']]
        assert exp_cat[key]['scope_metrics'] == [_EXPENSE_STRUCTURE_SCOPE_METRICS[item['field']]]

    # 其余 12 种 G5 拆解：既有 metrics 仍全部为空
    g5_kinds = (
        'fcf_change',
        'roa_two_factor',
        'gross_profit_change',
        'nwc_change',
        'expense_change',
        'asset_growth_structure',
        'net_borrowings_change',
        'inventory_days_change',
        'ar_days_change',
        'rd_change',
        'operating_profit_bridge',
        'ocf_profit_gap',
    )
    for kind in g5_kinds:
        cat = build_catalog(_run_decompose(panel, kind), 'CNY')
        assert cat and all(entry['metrics'] == [] for entry in cat.values()), kind


def test_tampered_number_is_still_rejected_in_v7_and_writer_uses_v7(panel: Panel) -> None:
    results, cat, fact, interp, record = _ccc_fixture(panel)
    concl = {'version': CONCLUSION_VERSION, 'source': 'model', 'facts': [fact], 'interpretations': [interp]}
    assert reverify_conclusion(concl, record, ['测试公司']) == []

    # 篡改事实中的数字仍被拒
    bad_fact_concl = copy.deepcopy(concl)
    bad_fact_concl['facts'][0]['text'] = bad_fact_concl['facts'][0]['text'].replace(cat['R1:delta']['display'], '999.9 天')
    errs_fact = reverify_conclusion(bad_fact_concl, record, ['测试公司'])
    assert any(e['id'] == 'F1' and any('对不上' in msg for msg in e['errors']) for e in errs_fact)

    # 篡改解读中的数字仍被拒
    bad_interp_concl = copy.deepcopy(concl)
    bad_interp_concl['interpretations'][0]['text'] = bad_interp_concl['interpretations'][0]['text'].replace(
        cat['R1:delta']['display'], '999.9 天'
    )
    errs_interp = reverify_conclusion(bad_interp_concl, record, ['测试公司'])
    assert any(e['id'] == 'I1' and any('对不上' in msg for msg in e['errors']) for e in errs_interp)

    # write_conclusion 写出 v7：接受正确现金转换周期解读，拒绝错误指标与篡改数字
    bad_metric_interp = {'id': 'I2', 'based_on': ['F1'], 'text': '测试公司的毛利率下降。'}
    bad_num_interp = {
        'id': 'I3',
        'based_on': ['F1'],
        'text': '测试公司的现金转换周期变化 999.9 天。',
    }
    client = _FakeClient([
        {
            'facts': [fact],
            'interpretations': [interp, bad_metric_interp, bad_num_interp],
            'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': ['I1', 'I2', 'I3']}],
        },
        {
            'interpretations': [bad_metric_interp, bad_num_interp],
        },
        {'text': '测试公司的毛利率下降。', 'based_on': ['F1']},  # 单独写总述时，没有依据的指标同样被拒
        {'text': '测试公司的现金转换周期变化 999.9 天。', 'based_on': ['F1']},
    ])
    out = write_conclusion(record, client, ['测试公司'])
    assert out['version'] == CONCLUSION_VERSION
    assert [i['id'] for i in out['interpretations']] == ['I1']
    assert {d['id'] for d in out['dropped']} == {'I2', 'I3'}
    assert out['takeaway'] is None and out['takeaway_writer']['calls'] == 2
    assert reverify_conclusion(out, record, ['测试公司']) == []


def test_rule_conclusions_keep_v6_so_exported_bundles_still_match(panel: Panel) -> None:
    """没有模型参与的结论继续记为 v6：旧复算包会逐项重算快答，版本变了就会误报不一致。"""
    *_, record = _ccc_fixture(panel)
    out = write_conclusion(record, None, ['测试公司'])
    assert out['version'] == 'g2-13-conclusion-v6'
    assert reverify_conclusion(out, record, ['测试公司']) == []


@pytest.mark.parametrize('kind', [*sorted(_DECOMPOSE_SCOPE_METRICS), *UNREGISTERED_DECOMPOSE_KINDS, 'expense_structure', 'dupont', 'profit'])
def test_fallback_after_model_failure_reverifies_for_every_kind(panel: Panel, kind: str) -> None:
    """模型两次都没给出可用内容时退回程序文字，仍按 v7 记录，且自身能通过复核。"""
    record = {'question': '变化原因', 'sub_questions': [{'id': 'Q1', 'text': '变化原因'}], 'results': _run_decompose(panel, kind),
              'currency': 'CNY', 'limitations': []}
    out = write_conclusion(record, _FakeClient([{}, {}, {}]), ['测试公司'])
    assert out['version'] == CONCLUSION_VERSION
    assert reverify_conclusion(out, record, ['测试公司']) == []
