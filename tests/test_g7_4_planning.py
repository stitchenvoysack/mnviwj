# free signals: https://194-242-56-10.sslip.io/m/gh
"""G7-4：B-42 发给模型的参数写法可直接通过校验；B-43 公司缺数时有带公司名的可引用条目。"""
from __future__ import annotations

import pytest

from finance_lab.conclusion import build_catalog, report_catalog, verify_fact
from finance_lab.ops import ARG_SHAPES, OP_SPECS, Panel, run_program, validate_program
from finance_lab.samples import load_sample

_PLAIN = {'int', 'str', 'number', 'bool', 'date', 'metric', 'company', 'order', 'window', 'period', 'transform', 'chain_order'}


@pytest.fixture(scope='module')
def c15() -> Panel:
    blob, _, meta = load_sample('c15')
    return Panel.from_blob(blob, meta)


@pytest.fixture(scope='module')
def autos() -> Panel:
    blob, _, meta = load_sample('us_sic3711')
    return Panel.from_blob(blob, meta)


def test_every_structured_type_tells_the_model_how_to_write_it() -> None:
    """period、transform 见 period_contract，chain_order 见规划规则 11；其余带结构的类型都要有写法。"""
    types = {t for s in OP_SPECS.values() if not s.get('legacy') for t in {**s['required'], **s['optional']}.values()}
    assert {t for t in types if not t.startswith('enum:')} - _PLAIN <= set(ARG_SHAPES)


def test_shown_examples_pass_validation(c15: Panel) -> None:
    ex = {k: v['example'] for k, v in ARG_SHAPES.items()}
    code = '600519'
    steps = [
        {'op': 'peer_set', 'args': {'year': 2023, 'size_near': {**ex['size_near'], 'company': code}}},
        {'op': 'screen', 'args': {'year': 2023, 'conditions': ex['conditions'], 'sort_by': ex['sort_by'], 'peers': ex['peers']}},
        {'op': 'group_compare', 'args': {'year': 2023, 'group_by': ex['group_by'], 'outcome': ex['outcome']}},
        {'op': 'series', 'args': {'company': code, 'metrics': ex['metrics'], 'years': ex['years']}},
        {'op': 'derive', 'args': {'name': '存货占比', 'year': 2023, 'expr': ex['expr']}},
        {'op': 'threshold_sweep', 'args': {'year': 2023, 'metric': 'roe', 'op': 'gt', 'thresholds': ex['thresholds']}},
    ]
    assert validate_program({'steps': [{'id': f'R{i + 1}', **s} for i, s in enumerate(steps)]}, c15) == []


def _missing(autos: Panel) -> tuple[dict, list]:
    out = run_program({'steps': [
        {'id': 'R1', 'op': 'peer_set', 'args': {'year': 2024, 'industry': autos.industries()[0]}},
        {'id': 'R2', 'op': 'cross_section', 'args': {'metric': 'gross_margin_pct', 'year': 2024, 'peers': {'ref': 'R1'}, 'target': 'GM'}},
        {'id': 'R3', 'op': 'series', 'args': {'company': 'GM', 'metrics': ['gross_margin_pct'], 'years': [2021, 2024]}},
        {'id': 'R4', 'op': 'trend', 'args': {'company': 'GM', 'metric': 'gross_margin_pct', 'start_year': 2021, 'end_year': 2024}},
        {'id': 'R5', 'op': 'coverage', 'args': {'metric': 'gross_margin_pct', 'start_year': 2021, 'end_year': 2024, 'companies': ['GM']}},
    ]}, autos)
    return build_catalog(out['results'], 'USD'), out['results']


def test_missing_company_can_be_named_but_supports_no_number(autos: Panel) -> None:
    cat, results = _missing(autos)
    names = ['通用汽车（General Motors）', '通用汽车']
    refs = ['R2:target.missing', 'R3:metrics[0].points[1].missing', 'R4:points[3].missing', 'R5:rows[0].cells[3].missing']
    for ref in refs:
        assert cat[ref]['value'] is None and '无法计算' in cat[ref]['display']
        assert verify_fact({'id': 'F1', 'refs': [ref], 'text': '通用汽车 2024 年毛利率无法计算。'}, cat, results, names)['ok'], ref
        for bad in ('通用汽车 2024 年毛利率为 12.50%。', '通用汽车 2023 年毛利率无法计算。', '通用汽车 2024 年净利率表现良好。'):
            assert not verify_fact({'id': 'F1', 'refs': [ref], 'text': bad}, cat, results, names)['ok'], bad
    assert '只统计通用汽车' in cat['R5:per_year[3].available_n']['label']


def test_counted_event_and_threshold_can_be_cited(c15: Panel) -> None:
    """“改善比例之差为负”说的是家数，不是数值下降；门槛本身也可引用。写反事件、拿平均变化充数仍会被拦。"""
    results = run_program({'steps': [
        {'id': 'R1', 'op': 'group_compare', 'args': {'year': 2023, 'group_by': ARG_SHAPES['group_by']['example'], 'outcome': ARG_SHAPES['outcome']['example']}},
        {'id': 'R2', 'op': 'threshold_sweep', 'args': {'year': 2023, 'metric': 'net_margin', 'op': 'gt', 'thresholds': [10, 20]}},
    ]}, c15)['results']
    cat = build_catalog(results, 'CNY')
    counts = [f'R1:groups[{i}].{k}' for i in (0, 1) for k in ('n', 'event_count')]
    text = '按 2023 年销售净利率 20.00% 门槛分组，15 家中有 5 家次年上升，其余 21 家中有 11 家上升，两组比例之差为 -19.05 个百分点。'

    def ok(t: str, refs: list[str]) -> bool:
        return verify_fact({'id': 'F1', 'refs': refs, 'text': t}, cat, results, [], direction=True)['ok']

    assert ok(text, [*counts, 'R1:diff_pp', 'R1:group_by.threshold'])
    assert ok(text, [*counts, 'R1:diff_pp', 'R2:rows[1].threshold'])
    assert not ok(text.replace('上升', '下降'), [*counts, 'R1:diff_pp', 'R1:group_by.threshold'])
    assert not ok(text.replace('20.00%', '25.00%'), [*counts, 'R1:diff_pp', 'R1:group_by.threshold'])
    assert not ok('符合条件组次年平均上升 -2.40 个百分点。', ['R1:groups[0].mean_change'])
    assert not ok('符合条件组次年净利率平均上升，变化为 -2.40 个百分点。', ['R1:groups[0].mean_change'])


def test_long_screen_lists_and_thresholds_can_be_cited(c15: Panel) -> None:
    results = run_program({'steps': [{'id': 'R1', 'op': 'screen', 'args': {'year': 2023, 'conditions': [{'metric': 'roe', 'op': 'gt', 'threshold': 15}]}}]}, c15)['results']
    cat, matched = build_catalog(results, 'CNY'), results[0]['output']['matched']
    assert len(matched) > 10 and f'R1:matched[{len(matched) - 1}].values.roe' in cat
    assert cat['R1:funnel[0].threshold']['display'] == '15.00%'


def test_new_entries_do_not_change_old_report_appendix(c15: Panel, autos: Panel) -> None:
    """旧包复核会逐字重现报告：新增条目没被引用时不能出现在附录里，覆盖统计的标签保持原样。"""
    screen = run_program({'steps': [
        {'id': 'R1', 'op': 'screen', 'args': {'year': 2023, 'conditions': [{'metric': 'roe', 'op': 'gt', 'threshold': 15}]}},
        {'id': 'R2', 'op': 'group_compare', 'args': {'year': 2023, 'group_by': ARG_SHAPES['group_by']['example'], 'outcome': ARG_SHAPES['outcome']['example']}},
    ]}, c15)['results']
    cat = build_catalog(screen, 'CNY')
    old = report_catalog(cat, set())
    assert not [k for k in old if 'threshold' in k or 'matched[10]' in k] and 'R1:matched[9].values.roe' in old
    assert 'R1:funnel[0].threshold' in report_catalog(cat, {'R1:funnel[0].threshold'})
    gaps, _ = _missing(autos)
    old = report_catalog(gaps, set())
    assert not [k for k in old if k.endswith('.missing')]
    assert old['R5:per_year[3].available_n']['label'] == '2024 年可计算毛利率的家数'
