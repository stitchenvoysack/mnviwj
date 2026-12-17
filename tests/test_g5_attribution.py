# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G5-2R2：通用归因算法的手算与边界。

ROA 锚点（G5 计划）：净利率 10%→12%、周转率 1→1.5、ROA 10%→18%，
对称分摊贡献 +2.5 与 +5.5 个百分点，合计 +8pp。
"""
from __future__ import annotations

from fractions import Fraction as F

import pytest

from finance_lab.attribution import (AttributionResult, Factor, additive, chain_substitution,
                                     multiplicative, order_sensitivity, shapley, symmetric_two_factor)


def _product(vals):
    out = F(1)
    for v in vals.values():
        out *= v
    return out


def test_additive_identity_and_unexplained():
    # 完整恒等式
    r = additive([Factor('a', 'A', F(10), F(15)), Factor('b', 'B', F(20), F(18))], start=F(30), end=F(33),
                 method_version='v1')
    assert r.identity_exact and r.total_change == 3
    assert r.contributions == {'a': F(5), 'b': F(-2)}
    assert r.unexplained == 0
    # 部分可计算因素 + 剩余项：剩余项单独列出，不包装成已知原因
    r2 = additive([Factor('a', 'A', F(10), F(15))], start=F(30), end=F(40), method_version='v1')
    assert not r2.identity_exact and r2.unexplained == 5


def test_chain_substitution_sums_to_total():
    factors = [Factor('a', '净利率', F(1, 10), F(3, 25)), Factor('b', '周转率', F(1), F(3, 2))]
    r = chain_substitution(factors, _product, method_version='v1')
    assert r.identity_exact
    assert r.start == F(1, 10) and r.end == F(9, 50)
    assert sum(r.contributions.values()) == r.end - r.start


def test_symmetric_two_factor_roa_anchor():
    a = Factor('margin', '净利率', F(1, 10), F(3, 25))
    b = Factor('turnover', '周转率', F(1), F(3, 2))
    r = symmetric_two_factor(a, b, _product, method_version='v1')
    assert r.start == F(1, 10) and r.end == F(9, 50)
    assert r.contributions['margin'] == F(1, 40)  # +2.5pp
    assert r.contributions['turnover'] == F(11, 200)  # +5.5pp
    assert r.identity_exact and r.order_sensitive is False
    assert r.dominant == 'turnover'
    assert r.offsetting == []


def test_shapley_exact_and_order_independent():
    factors = [Factor('a', 'A', F(2), F(4)), Factor('b', 'B', F(3), F(5))]
    r = shapley(factors, _product, method_version='v1')
    assert r.identity_exact and r.order_sensitive is False
    # Shapley 与对称两因素在双因子乘法上等价
    s = symmetric_two_factor(factors[0], factors[1], _product, method_version='v1')
    assert r.contributions == s.contributions


def test_shapley_rejects_too_many_factors():
    factors = [Factor(str(i), str(i), F(1), F(2)) for i in range(5)]
    with pytest.raises(ValueError, match='最多支持'):
        shapley(factors, _product, method_version='v1')


def test_multiplicative_order_sensitivity_flag():
    factors = [Factor('a', 'A', F(2), F(4)), Factor('b', 'B', F(3), F(6)), Factor('c', 'C', F(1), F(2))]
    r = multiplicative(factors, _product, method_version='v1')
    assert r.identity_exact
    assert r.order_sensitive is True  # 连环替代与 Shapley 不一致时标敏感
    assert 'Shapley' in r.notes[0]


def test_order_sensitivity_forward_backward():
    factors = [Factor('a', 'A', F(2), F(4)), Factor('b', 'B', F(3), F(6))]
    r = order_sensitivity(factors, _product, method_version='v1')
    assert r['order_sensitive'] is True
    assert r['forward']['identity_exact'] and r['backward']['identity_exact']


def test_zero_total_change_has_no_offsetting():
    r = additive([Factor('a', 'A', F(10), F(15)), Factor('b', 'B', F(10), F(5))], start=F(20), end=F(20),
                 method_version='v1')
    assert r.total_change == 0 and r.offsetting == []  # 总差额为零时不报抵消百分比失真
