# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G5-2A 首批：应付账款周转天数、营业周期、现金转换周期（CCC）。

手算锚点：ar/inventory 100→200、ap 50→100、revenue 1000、cost 800 时，
应付天数 34.21875、营业周期 123.1875、CCC 88.96875（负值允许，缺项不补零）。
集成：快答可问、同业可比、目录可查、结果可导出。
"""
from __future__ import annotations

from fractions import Fraction as F

import pytest

from finance_lab.dictionary import INDICATOR_DICTIONARY
from finance_lab.metrics_engine import evaluate_metric
from tests.g3_baseline import environment, quick, research_chain

YM = {2023: {'ar': F(100), 'inventory': F(100), 'ap': F(50)},
      2024: {'ar': F(200), 'inventory': F(200), 'ap': F(100), 'revenue': F(1000), 'cost_of_revenue': F(800)}}


@pytest.mark.parametrize('mid,expected', [
    ('ap_turnover_days', 34.21875),
    ('operating_cycle_days', 123.1875),
    ('ccc_days', 88.96875),
])
def test_hand_computed_values(mid, expected):
    v, err = evaluate_metric(mid, YM, 2024)
    assert err is None and v is not None
    assert abs(float(v) - expected) < 1e-9


def test_missing_inputs_never_zero_filled():
    ym = {2023: {'ar': F(100)}, 2024: {'ar': F(200), 'revenue': F(1000), 'cost_of_revenue': F(800)}}
    v, err = evaluate_metric('ccc_days', ym, 2024)
    assert v is None and '缺' in err


def test_negative_ccc_allowed():
    ym = {2023: {'ar': F(10), 'inventory': F(10), 'ap': F(500)},
          2024: {'ar': F(10), 'inventory': F(10), 'ap': F(500), 'revenue': F(1000), 'cost_of_revenue': F(800)}}
    v, err = evaluate_metric('ccc_days', ym, 2024)
    assert err is None and v < 0  # 先收款后付款，负 CCC 合法


def test_nonpositive_denominator_rejected():
    ym = {2023: {'ar': F(100), 'inventory': F(100), 'ap': F(50)},
          2024: {'ar': F(200), 'inventory': F(200), 'ap': F(100), 'revenue': F(0), 'cost_of_revenue': F(800)}}
    v, err = evaluate_metric('ccc_days', ym, 2024)
    assert v is None and err


def test_dictionary_registration():
    for mid in ('ap_turnover_days', 'operating_cycle_days', 'ccc_days'):
        m = INDICATOR_DICTIONARY[mid]
        assert m['available_in_v1'] and m['unit'] == '天'
        assert m['depends_on'] and m['expr_spec']['ast']
    assert '365' in INDICATOR_DICTIONARY['ap_turnover_days']['scope_rule']
    assert '不含应付票据' in INDICATOR_DICTIONARY['ap_turnover_days']['scope_rule']


def test_quick_answer_ccc_trend():
    with environment() as env:
        obs = quick(env, 'c15', '茅台2021到2024年现金转换周期怎么变的', export=False)
        ex = obs.get('execution') or {}
        assert ex, obs  # 可执行
        text = str(ex)
        assert '现金转换周期' in text or 'ccc' in text
        assert '2021' in text and '2024' in text


def test_peer_compare_ccc():
    with environment() as env:
        obs = quick(env, 'c15', '2024年贵州茅台的现金转换周期在同业中排第几', export=False)
        ex = obs.get('execution') or {}
        assert ex, obs
        # 同业排名可用：有逐家明细与有效样本
        assert 'result' in ex or 'e1' in ex


def test_research_ccc_question():
    with environment() as env:
        out = research_chain(env, 'c15', ['茅台的现金转换周期这几年怎么变的'], engine='rule', export=False)
        assert out[0]['status'] in ('done', 'budget_exhausted')
        assert out[0]['results']
