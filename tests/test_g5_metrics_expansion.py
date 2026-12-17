# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G5-2R1：30 个新增衍生指标的手算锚点、边界与真实覆盖。

统一合成面板（2021/2023/2024）逐指标手算核对；负利润、零分母、负权益、缺基期、
CAGR 近似精度分别覆盖；真实样本统计可算公司数（登记 ≠ 实际可算）。
"""
from __future__ import annotations

from fractions import Fraction as F

import pytest

from finance_lab.dictionary import INDICATOR_DICTIONARY
from finance_lab.metrics_engine import evaluate_metric
from finance_lab.ops.panel import Panel
from finance_lab.samples import load_sample

_YM = {
    2021: {'revenue': F(500), 'parent_profit': F(50)},
    2023: {'fixed_assets': F(200), 'current_assets': F(400), 'assets': F(1800),
           'operating_cash_flow': F(150), 'cash_for_long_term_assets': F(60), 'total_equity': F(900)},
    2024: {'current_assets': F(500), 'current_liabilities': F(300), 'revenue': F(1000), 'cost_of_revenue': F(600),
           'fixed_assets': F(300), 'ar': F(100), 'inventory': F(150), 'sales_expense': F(50), 'admin_expense': F(40),
           'finance_expense': F(10), 'parent_profit': F(90), 'profit': F(100), 'operating_cash_flow': F(200),
           'cash_for_long_term_assets': F(80), 'assets': F(2000), 'short_term_debt': F(100), 'long_term_debt': F(200),
           'cash': F(250), 'parent_equity': F(1000), 'total_equity': F(1000), 'goodwill': F(50), 'intangible_assets': F(30)},
}

ANCHORS = {
    'fixed_asset_turnover': 1000 / 250,
    'current_asset_turnover': 1000 / 450,
    'net_working_capital': 200.0,
    'nwc_to_revenue_pct': 20.0,
    'ar_to_revenue_pct': 10.0,
    'inventory_to_current_assets_pct': 30.0,
    'gross_profit': 400.0,
    'cost_of_revenue_pct': 60.0,
    'sales_expense_ratio_pct': 5.0,
    'admin_expense_ratio_pct': 4.0,
    'finance_expense_ratio_pct': 1.0,
    'parent_to_profit_pct': 90.0,
    'fcf_to_revenue_pct': 12.0,
    'ocf_to_capex_cover': 2.5,
    'simplified_accrual_pct': 100 * (100 - 200) / 1900,
    'ocf_to_assets_pct': 100 * 200 / 1900,
    'ocf_growth_pct': 100 * (200 / 150 - 1),
    'fcf_change': 30.0,
    'net_borrowings': 50.0,
    'short_term_debt_share_pct': 100 / 3,
    'cash_to_short_term_debt': 2.5,
    'equity_multiplier': 2.0,
    'long_term_capital_debt_ratio_pct': 100 * 200 / 1200,
    'tangible_net_assets': 920.0,
    'fixed_assets_to_assets_pct': 15.0,
    'goodwill_to_assets_pct': 2.5,
    'current_assets_to_assets_pct': 25.0,
    'equity_growth_pct': 100 * (1000 / 900 - 1),
    'revenue_cagr_pct': 100 * ((1000 / 500) ** (1 / 3) - 1),
    'parent_profit_cagr_pct': 100 * ((90 / 50) ** (1 / 3) - 1),
}


@pytest.mark.parametrize('mid,expected', sorted(ANCHORS.items()))
def test_hand_computed_anchor(mid, expected):
    v, err = evaluate_metric(mid, _YM, 2024)
    assert err is None, (mid, err)
    assert v is not None and abs(float(v) - expected) < 0.01, (mid, float(v), expected)


def test_all_30_registered_with_semantics():
    from finance_lab.metrics_g5 import METRICS_G5
    from finance_lab.semantics import metric_semantics
    assert len(METRICS_G5) == 30
    for mid in METRICS_G5:
        assert mid in INDICATOR_DICTIONARY
        spec = INDICATOR_DICTIONARY[mid]
        assert spec['depends_on'] and spec['expr_spec']['ast'] and spec['scope_rule'] and spec['anomaly_rule']
        sem = metric_semantics(mid)  # 语义层完整（不抛 KeyError）
        assert sem['direction'] and sem['dimension']


def test_zero_capex_cover_not_applicable():
    ym = {2024: {'operating_cash_flow': F(200), 'cash_for_long_term_assets': F(0)}}
    v, err = evaluate_metric('ocf_to_capex_cover', ym, 2024)
    assert v is None and err  # 零支出标不适用，不做无穷大


def test_negative_equity_rejected():
    ym = {2024: {'assets': F(2000), 'parent_equity': F(-100)}}
    v, err = evaluate_metric('equity_multiplier', ym, 2024)
    assert v is None and err  # 负权益不适用


def test_growth_negative_base_rejected():
    ym = {2023: {'operating_cash_flow': F(-150)}, 2024: {'operating_cash_flow': F(200)}}
    v, err = evaluate_metric('ocf_growth_pct', ym, 2024)
    assert v is None and err  # 基期非正不算增速


def test_cagr_negative_profit_rejected():
    ym = {2021: {'parent_profit': F(-50)}, 2024: {'parent_profit': F(90)}}
    v, err = evaluate_metric('parent_profit_cagr_pct', ym, 2024)
    assert v is None and err  # 负利润不能开方


def test_missing_base_year_rejected():
    ym = {2024: {'operating_cash_flow': F(200)}}
    v, err = evaluate_metric('ocf_growth_pct', ym, 2024)
    assert v is None and err


def test_real_sample_coverage():
    """真实样本覆盖：c15（23 字段，缺借款/扩展字段）与美股汽车（40 字段）分别统计可算公司数。"""
    out = {}
    for sample in ('c15', 'us_sic3711'):
        blob, _, meta = load_sample(sample)
        panel = Panel.from_blob(blob, meta)
        y = panel.years[-1]
        members = panel.members(y, panel.industries(y)[0])
        cov = {}
        for mid in ANCHORS:
            n = 0
            for code in members:
                v, err = evaluate_metric(mid, panel.year_map(code), y)
                if v is not None:
                    n += 1
            cov[mid] = {'computable': n, 'members': len(members)}
        out[sample] = cov
    # 美股汽车 40 字段：绝大多数指标在多数公司可算
    us = out['us_sic3711']
    assert us['gross_profit']['computable'] > 0
    assert us['equity_multiplier']['computable'] > 0
    # c15 缺借款字段：net_borrowings 在所有公司不可算（合法缺口）
    assert out['c15']['net_borrowings']['computable'] == 0
    # c15 字段齐全项：gross_profit 普遍可算
    assert out['c15']['gross_profit']['computable'] > 20
    import json
    from pathlib import Path
    dest = Path('reports/g5/metric_coverage.json')
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    print('coverage written', dest)


def test_all_33_new_metrics_share_ops_with_explicit_legal_missing():
    from finance_lab.metrics_g5 import METRICS_G5
    from finance_lab.ops import validate_program
    blob, _, meta = load_sample('us_sic3711')
    panel = Panel.from_blob(blob, meta)
    code = panel.codes[0]
    industry = panel.industry(code, 2025)
    for mid in sorted(set(METRICS_G5) | {'ap_turnover_days', 'operating_cycle_days', 'ccc_days'}):
        programs = [
            {'steps': [{'id': 'R1', 'op': 'series', 'args': {'company': code, 'metrics': [mid], 'years': [2025]}}]},
            {'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'year': 2025, 'metric': mid, 'peers': industry}}]},
            {'steps': [{'id': 'R1', 'op': 'screen', 'args': {'year': 2025, 'peers': industry,
                                                              'conditions': [{'metric': mid, 'op': 'gt', 'threshold': 0}]}}]},
            {'steps': [{'id': 'R1', 'op': 'trend', 'args': {'company': code, 'metric': mid, 'start_year': 2024, 'end_year': 2025}}]},
        ]
        for program in programs:
            errors = validate_program(program, panel)
            assert all(e['code'] == 'missing_data' for e in errors), (mid, program, errors)
