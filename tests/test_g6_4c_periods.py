# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from dataclasses import replace
from fractions import Fraction

import pytest

from finance_lab.ops import Panel
from finance_lab.period_values import PeriodEngine
from finance_lab.periods import normalize_period, normalize_transform
from finance_lab.quarters import single_quarter, trailing_flow, trailing_margin
from tests.test_g2_13_periods import amount


def _split_cumulative(values, field='revenue'):
    facts = [amount(i, value, field) for i, value in enumerate(values, 1)]
    return [single_quarter(fact, facts[i - 1] if i else None) for i, fact in enumerate(facts)]


def test_hand_calculated_single_quarters_and_ttm():
    points = _split_cumulative([10, 25, 45, 70])
    assert [p.value for p in points] == [10, 15, 20, 25]
    assert trailing_flow(points) == 70
    with pytest.raises(ValueError, match='前期累计'):
        single_quarter(amount(3, 45), None)


def test_ttm_ratio_uses_matching_sums_not_average_of_quarterly_ratios():
    revenues = _split_cumulative([100, 300, 600, 1000], 'revenue')
    profits = _split_cumulative([10, 50, 140, 300], 'profit')
    assert [p.value for p in revenues] == [100, 200, 300, 400]
    assert [p.value for p in profits] == [10, 40, 90, 160]
    assert trailing_margin(profits, revenues) == 30
    assert sum((Fraction(10, 100), Fraction(20, 100), Fraction(30, 100), Fraction(40, 100))) / 4 == Fraction(25, 100)
    with pytest.raises(ValueError, match='零'):
        trailing_margin(profits, _split_cumulative([0, 0, 0, 0], 'revenue'))


def test_ratio_difference_is_percentage_points_and_growth_is_rejected():
    rows = {'001': {2023: ('001', '制造业', {'revenue': Fraction(100), 'profit': Fraction(20)}),
                    2024: ('001', '制造业', {'revenue': Fraction(100), 'profit': Fraction(23)})}}
    panel = Panel('fixture', rows, ['revenue', 'profit'])
    period = normalize_period({'frequency': 'annual', 'range': {'type': 'list', 'periods': ['2024']}}, kinds={'flow'})
    transform = normalize_transform({'type': 'difference', 'comparison': 'previous'}, period=period, unit='%')
    engine = PeriodEngine(panel, period, transform, 'net_margin')
    value, base = engine.value('001', '2024')
    assert value.value == 3 and engine.unit == 'percentage_point'
    assert base['value'] == 20
    with pytest.raises(Exception) as exc:
        normalize_transform({'type': 'growth_rate', 'comparison': 'yoy'}, period=period, unit='%')
    assert getattr(exc.value, 'code', None) == 'growth_of_ratio'


def test_noncontinuous_period_list_is_preserved_without_silent_clipping():
    period = normalize_period({'frequency': 'quarter', 'range': {'type': 'list', 'periods': ['2024Q3', '2024Q1']}}, kinds={'flow'})
    assert period['range']['periods'] == ['2024Q1', '2024Q3']
    assert normalize_transform({'type': 'difference', 'comparison': 'base_period', 'base': '2024Q1'},
                               period=period, unit='元')['base'] == '2024Q1'
