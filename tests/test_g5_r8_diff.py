# free signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R8：分解结果的通用差值。

四种方法（ccc/fcf_change/operating_profit_bridge/ocf_profit_gap）分别计算两个相邻区间，
diff_results 返回 start/end/delta/contributions 的有效差值；不同方法或单位不得相减。
"""
from __future__ import annotations

import pytest

from finance_lab.ops import Panel, run_program, validate_program
from finance_lab.samples import load_sample


def _panel():
    blob, _, meta = load_sample('c15')
    return Panel.from_blob(blob, meta)


def _diff_two_periods(kind: str):
    """同一方法、同一年、两家可算公司的结果差值（2024 年茅台 vs 五粮液）。"""
    panel = _panel()
    prog = {'steps': [
        {'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': kind, 'year': 2024, 'base_year': 2023}},
        {'id': 'R2', 'op': 'decompose', 'args': {'company': '000858', 'kind': kind, 'year': 2024, 'base_year': 2023}},
        {'id': 'R3', 'op': 'diff_results', 'args': {'base': {'ref': 'R1'}, 'target': {'ref': 'R2'}}},
    ]}
    rec = run_program(prog, panel)
    return rec['results']


@pytest.mark.parametrize('kind', ['ccc', 'fcf_change', 'operating_profit_bridge', 'ocf_profit_gap'])
def test_decompose_diff_returns_values(kind):
    results = _diff_two_periods(kind)
    out = results[-1]['output']
    items = out['items']
    assert items, f'{kind} 的 diff_results 返回空'
    labels = {i['label'] for i in items}
    # 含统一归因字段的差值（起点/终点/总变化）与分项贡献差值
    assert any(l in ('start', 'end', 'delta', 'ccc_base', 'ccc_curr') for l in labels), labels
    assert any(l.startswith('contributions.') for l in labels), labels
    for i in items:
        assert i['delta'] is not None


def test_diff_rejects_different_methods():
    panel = _panel()
    prog = {'steps': [
        {'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024, 'base_year': 2023}},
        {'id': 'R2', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'fcf_change', 'year': 2024, 'base_year': 2023}},
        {'id': 'R3', 'op': 'diff_results', 'args': {'base': {'ref': 'R1'}, 'target': {'ref': 'R2'}}},
    ]}
    with pytest.raises(ValueError, match='不同分解方法'):
        run_program(prog, panel)


def test_v6_replay_keeps_legacy_empty_diff():
    panel = _panel()
    prog = {'steps': [
        {'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024, 'base_year': 2023}},
        {'id': 'R2', 'op': 'decompose', 'args': {'company': '000858', 'kind': 'ccc', 'year': 2024, 'base_year': 2023}},
        {'id': 'R3', 'op': 'diff_results', 'args': {'base': {'ref': 'R1'}, 'target': {'ref': 'R2'}}},
    ]}
    out = run_program(prog, panel, version='g3-ops-v6', replay=True)['results'][-1]['output']
    assert out['items'] == []


def test_diff_rejects_different_units():
    # ccc 单位为天，profit 单位为元：不得相减
    panel = _panel()
    prog = {'steps': [
        {'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024, 'base_year': 2023}},
        {'id': 'R2', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'profit', 'year': 2024, 'base_year': 2023}},
        {'id': 'R3', 'op': 'diff_results', 'args': {'base': {'ref': 'R1'}, 'target': {'ref': 'R2'}}},
    ]}
    with pytest.raises(ValueError, match='不同单位|不同分解方法'):
        run_program(prog, panel)
