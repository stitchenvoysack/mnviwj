# free signals: https://194-242-56-10.sslip.io/m/gh
"""G7-4：没有写数字的涨跌说法与逐年数值核对。数据为虚构公司。"""
from __future__ import annotations

from fractions import Fraction

import pytest

from finance_lab.conclusion import CONCLUSION_VERSION, reverify_conclusion, verify_fact, verify_interpretation, verify_plain, write_conclusion
from finance_lab.direction_check import direction_errors
from tests.test_conclusion_scope_v7 import _FakeClient, panel  # noqa: F401
from tests.test_takeaway_basis import base  # noqa: F401

NAME = '远山科技'
DATA = {
    'gross_margin_pct': ('%', (30, 32, 35, 33, 36)),
    'finance_expense_ratio_pct': ('%', ('3.37', '3.90', '4.20', '1.10', '0.67')),
    'inventory_turnover_days': ('天', (40, 45, 50, 44, 38)),
    'ap_turnover_days': ('天', (70, 66, 60, 57, 52)),
    'ccc_days': ('天', (-6, -2, 3, 5, 7)),
    'revenue': ('元', (100, 120, 150, 140, 160)),
    'profit': ('元', (8, 12, 15, -3, 9)),
    'debt_to_assets': ('%', (60, 58, 55, 57, 50)),
}


def catalog(data=DATA, name=NAME, years=range(2021, 2026), rid='R1') -> dict:
    return {f'{rid}:metrics[{i}].points[{j}].value': {
        'value': Fraction(v), 'unit': unit, 'label': '', 'display': str(v), 'names': [name], 'kind': 'level',
        'years': [y], 'metrics': [mid]}
        for i, (mid, (unit, vals)) in enumerate(data.items()) for j, (y, v) in enumerate(zip(years, vals)) if v is not None}


CAT = catalog()


@pytest.mark.parametrize('text', [
    '2021→2025 年财务费用率上升。',  # G7 在线复测中真实出现过的错误
    '2021→2025 年毛利率上升，财务费用率也上升。',  # 沿用前一分句的期间
    '2025 年较 2024 年，存货周转天数延长。',
    '2024 年毛利率较上年提高。',
    '应付账款周转天数在 2023 年后拉长。',
    '毛利率从 2024 年到 2025 年下滑。',
    '资产负债率由 2021 年的 60.00% 升至 2025 年的 50.00%。',
    '2021→2025 年毛利率和财务费用率均上升。',
    '应付账款周转天数一直在延长。',
    '毛利率 2024 年回落、2025 年继续下降，而应付账款周转天数增加。',
])
def test_reversed_direction_is_rejected(text: str) -> None:
    errs = direction_errors(text, CAT, [NAME])
    assert errs and all('方向相反' in e for e in errs)


@pytest.mark.parametrize('text', [
    '2021→2025 年财务费用率下降，毛利率上升。',
    '财务费用率先上升，2023 年后大幅回落。',
    '毛利率 2023 年上升、2024 年回落、2025 年回升。',
    '2021→2025 年毛利率总体上升，最近一年也上升，但 2024 年下降。',
    '2021→2025 年，毛利率先升至高点后回落，随后回升。',
    '营收增长放缓。', '毛利率没有上升。', '如果财务费用率上升，利润会受影响。',
    '财务费用率与同业中位数的差距上升。', '同业财务费用率上升。', '财务费用率上升的假设与数据不符。',
    '财务费用占营收比上升。', '应付账款周转天数对现金转换周期的贡献上升。',
    '财务费用率在 2025 年第一季度上升。', '研发费用率上升。',
])
def test_consistent_or_undecidable_wording_passes(text: str) -> None:
    assert direction_errors(text, CAT, [NAME]) == []


def test_missing_years_are_not_judged() -> None:
    cat = catalog({'gross_margin_pct': ('%', (30, None, 35, None, 36))})
    assert direction_errors('2024 年毛利率下降。', cat, [NAME]) == []
    assert direction_errors('毛利率下降。', cat, [NAME]) == []  # 中间年份缺数
    assert direction_errors('2021→2025 年毛利率下降。', cat, [NAME])  # 两端都有


def test_each_company_is_checked_against_its_own_numbers() -> None:
    cat = {**CAT, **catalog({'gross_margin_pct': ('%', (36, 33, 32, 31, 30))}, name='长河股份', rid='R2')}
    names = [NAME, '长河股份']
    assert direction_errors('2021→2025 年远山科技毛利率上升，长河股份毛利率下降。', cat, names) == []
    assert direction_errors('2021→2025 年远山科技毛利率上升，长河股份毛利率也上升。', cat, names)
    assert direction_errors('2021→2025 年毛利率下降。', cat, names) == []  # 没写公司，有一家说得通


def test_every_layer_uses_the_check_only_when_asked() -> None:
    ref = 'R1:metrics[1].points[4].value'
    fact = {'id': 'F1', 'text': '远山科技 2025 年财务费用率为 0.67%。', 'refs': [ref]}
    bad = {'id': 'I1', 'text': '2021→2025 年财务费用率上升。', 'based_on': ['F1']}
    cat = CAT
    fact_all = {**fact, 'refs': [f'R1:metrics[1].points[{j}].value' for j in range(5)]}
    for run in (lambda **k: verify_interpretation(bad, {'F1': fact_all}, cat, [NAME], **k),
                lambda **k: verify_plain(bad, {'F1': fact_all}, {}, cat, [NAME], **k)):
        assert run()['ok'] and any('方向相反' in e for e in run(direction=True)['errors'])
    mixed = {'text': '2021→2025 年毛利率下降、财务费用率上升。', 'refs': fact_all['refs'] + [f'R1:metrics[0].points[{j}].value' for j in range(5)]}
    assert verify_fact(mixed, cat, [], [NAME])['ok']  # 旧规则在一句里同时有升有降时不核对
    assert len(verify_fact(mixed, cat, [], [NAME], direction=True)['errors']) == 2


def test_written_conclusion_drops_reversed_claim_but_keeps_facts(base) -> None:  # noqa: F811
    record, cat, fact, _ = base
    up = cat['R1:delta']['value'] > 0
    word, wrong = ('变长', '缩短') if up else ('缩短', '变长')
    good = {'id': 'I1', 'text': f'2023→2024 年现金转换周期{word}。', 'based_on': ['F1']}
    bad = {'id': 'I2', 'text': f'2023→2024 年现金转换周期{wrong}。', 'based_on': ['F1']}
    draft = {'facts': [fact], 'interpretations': [good, bad], 'answers': [], 'takeaway': {'text': bad['text'], 'based_on': ['F1']}}
    out = write_conclusion({**record, 'usage': {}}, _FakeClient([draft] * 6), ['测试公司'])
    assert [f['id'] for f in out['facts']] == ['F1'] and [i['id'] for i in out['interpretations']] == ['I1']
    assert out['takeaway'] is None and {'I2', 'TAKEAWAY'} <= {d['id'] for d in out['dropped']}
    assert out['version'] == CONCLUSION_VERSION == 'g2-13-conclusion-v9'
    assert reverify_conclusion(out, record, ['测试公司']) == []
    forged = {**out, 'interpretations': [good, bad]}
    forged.pop('blocks')
    assert any('方向相反' in e for x in reverify_conclusion(forged, record, ['测试公司']) for e in x['errors'])
    assert reverify_conclusion({**forged, 'version': 'g2-13-conclusion-v7'}, record, ['测试公司']) == []  # 旧结论按旧规则复算
