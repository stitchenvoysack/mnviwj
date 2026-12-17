# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import pytest

from finance_lab.ops import OpsValidationError, Panel, run_program, validate_program
from finance_lab.samples import load_sample
from tests.test_g2_13_b7_review import DIFF, _mixed_blob, MIXED_META, _prog


def _c15_program(base2: int, year2: int = 2024):
    return {'steps': [
        {'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'ccc', 'base_year': 2023, 'year': 2024}},
        {'id': 'R2', 'op': 'decompose', 'args': {'company': '000858', 'kind': 'ccc', 'base_year': base2, 'year': year2}},
        {'id': 'R3', 'op': 'diff_results', 'args': {'base': {'ref': 'R1'}, 'target': {'ref': 'R2'}}},
    ]}


def test_different_decompose_spans_are_rejected():
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    program = _c15_program(2022)
    assert not validate_program(program, panel)
    with pytest.raises(ValueError, match='时间跨度不同'):
        run_program(program, panel)


def test_missing_base_data_is_reported_before_unit_mismatch():
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    with pytest.raises(ValueError, match='至少一项无法计算') as exc:
        run_program(_c15_program(2021), panel)
    assert '缺' in str(exc.value)
    assert '单位' not in str(exc.value)


def test_cross_currency_amount_decomposition_diff_is_rejected():
    panel = Panel.from_blob(_mixed_blob(), MIXED_META)
    program = _prog(
        ('decompose', {'company': 'F', 'kind': 'profit', 'base_year': 2023, 'year': 2024}),
        ('decompose', {'company': '7203.JP', 'kind': 'profit', 'base_year': 2023, 'year': 2024}),
        DIFF,
    )
    errors = validate_program(program, panel)
    assert any(e['code'] == 'mixed_currency' for e in errors)
    with pytest.raises(OpsValidationError):
        run_program(program, panel)


def test_cross_currency_ratio_decomposition_diff_is_allowed():
    panel = Panel.from_blob(_mixed_blob(), MIXED_META)
    program = _prog(
        ('decompose', {'company': 'F', 'kind': 'dupont', 'base_year': 2023, 'year': 2024}),
        ('decompose', {'company': '7203.JP', 'kind': 'dupont', 'base_year': 2023, 'year': 2024}),
        DIFF,
    )
    assert validate_program(program, panel) == []
    out = run_program(program, panel)['results'][-1]['output']
    assert out['items'] and all(i['delta'] is not None for i in out['items'])
