# free signals: https://194-242-56-10.sslip.io/m/gh
"""B-44：结论里的“盈利能力”是泛称，不等于 ROA；写明 ROA 或依据与盈利无关时仍按原规则拦截。"""
from __future__ import annotations

import pytest

from finance_lab.company_resolver import extract_mentioned_metrics
from finance_lab.conclusion import missing_metrics
from finance_lab.direction_check import direction_errors
from tests.test_g7_4_direction import DATA, NAME, catalog

CAT = catalog({**DATA, 'net_margin': ('%', (10, 11, 12, 13, 14)), 'roa': ('%', (9, 8, 7, 6, 5))})
REF = {next(iter(e['metrics'])): k for k, e in CAT.items()}


@pytest.mark.parametrize('metric', ['net_margin', 'gross_margin_pct', 'roa'])
def test_generic_profitability_is_backed_by_any_profit_metric(metric: str) -> None:
    assert missing_metrics('名单内部的盈利能力分层明显。', [REF[metric]], CAT) == []


def test_unrelated_basis_or_named_roa_is_still_rejected() -> None:
    assert missing_metrics('公司盈利能力较强。', [REF['debt_to_assets']], CAT) == ['roa']
    assert missing_metrics('盈利能力（ROA）较强。', [REF['net_margin']], CAT) == ['roa']
    assert missing_metrics('盈利能力较强，毛利率也高。', [REF['net_margin']], CAT) == ['gross_margin_pct']
    # 旧版本（v6 及更早）的结论按原规则复核
    assert missing_metrics('公司盈利能力较强。', [REF['net_margin']], CAT, use_scope_metrics=False) == ['roa']


def test_direction_of_generic_term_is_not_compared_with_roa() -> None:
    assert direction_errors('2021→2025 年盈利能力上升。', CAT, [NAME]) == []
    assert direction_errors('2021→2025 年资产负债率下降使盈利能力上升。', CAT, [NAME]) == []
    assert direction_errors('2021→2025 年总资产收益率上升。', CAT, [NAME])
    assert direction_errors('2021→2025 年净利率下降，盈利能力上升。', CAT, [NAME])


def test_questions_still_read_it_as_roa() -> None:
    assert extract_mentioned_metrics('2024年盈利能力最强的公司', include_raw=False) == ['roa']
