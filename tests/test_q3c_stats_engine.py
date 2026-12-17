# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Golden tests for Q3c pure statistical & DuPont chain-substitution engine."""
from __future__ import annotations

import csv
import io
from fractions import Fraction

import pytest

from finance_lab.samples import load_sample
from finance_lab.stats_engine import (
    DEFAULT_DUPONT_CHAIN_ORDER,
    NON_RANDOM_SAMPLE_DISCLAIMER,
    PERM_ALGORITHM_VERSION,
    dupont_chain_decomposition,
    evaluate_dupont_change,
    fisher_exact_two_sided,
    permutation_mean_diff_test,
)


def _c15_company_year_map(company_code: str) -> dict[int, dict[str, Fraction | None]]:
    blob, _, _ = load_sample('c15')
    ymap: dict[int, dict[str, Fraction | None]] = {}
    reader = csv.DictReader(io.StringIO(blob.decode('utf-8')))
    meta_cols = {'code', 'name', 'year', 'industry', 'sub_industry'}
    for row in reader:
        if str(row.get('code') or '').strip() != company_code:
            continue
        yr = int(row['year'])
        fmap: dict[str, Fraction | None] = {}
        for k, v in row.items():
            if k in meta_cols:
                continue
            s = '' if v is None else str(v).strip()
            fmap[k] = Fraction(s) if s != '' else None
        ymap[yr] = fmap
    return ymap


def test_dupont_synthetic_dominant_vs_same_sign_and_ties():
    # Spec sample 1: A: 20->25, B: 1.0->1.2, C: 2.0->1.5 => d_A=+10, d_B=+10, d_C=-15, d_ROE=+5
    res = dupont_chain_decomposition(
        {
            'net_profit_margin_parent': Fraction(20, 1),
            'asset_turnover': Fraction(1, 1),
            'equity_multiplier': Fraction(2, 1),
        },
        {
            'net_profit_margin_parent': Fraction(25, 1),
            'asset_turnover': Fraction(6, 5),
            'equity_multiplier': Fraction(3, 2),
        },
    )
    assert res['ok'] is True
    assert res['chain_order'] == list(DEFAULT_DUPONT_CHAIN_ORDER)
    assert res['identity_exact'] is True
    assert res['roe_base_fraction'] == '40/1'
    assert res['roe_curr_fraction'] == '45/1'
    assert res['delta_roe_fraction'] == '5/1'
    assert res['contributions_fraction'] == {
        'net_profit_margin_parent': '10/1',
        'asset_turnover': '10/1',
        'equity_multiplier': '-15/1',
    }
    assert res['dominant_factor'] == 'equity_multiplier'
    assert res['dominant_factors'] == ['equity_multiplier']
    assert res['dominant_tied'] is False
    assert res['same_sign_top_factors'] == ['net_profit_margin_parent', 'asset_turnover']

    # Tied absolute dominant factors preserved in chain_order
    tied = dupont_chain_decomposition(
        {
            'net_profit_margin_parent': Fraction(10, 1),
            'asset_turnover': Fraction(1, 1),
            'equity_multiplier': Fraction(2, 1),
        },
        {
            'net_profit_margin_parent': Fraction(15, 1),
            'asset_turnover': Fraction(4, 3),
            'equity_multiplier': Fraction(2, 1),
        },
    )
    # d_A = (15-10)*1*2 = +10; d_B = 15*(4/3-1)*2 = +10; d_C = 0
    assert tied['dominant_factors'] == ['net_profit_margin_parent', 'asset_turnover']
    assert tied['dominant_tied'] is True

    # Order-sensitive case: reverse order flips dominant factor
    # A: 10->20, B: 1->2, C: 1->1 => A->B->C: d_A=10, d_B=20 (dom=B); rev C->B->A: d_B=10, d_A=20 (dom=A)
    sens = dupont_chain_decomposition(
        {
            'net_profit_margin_parent': Fraction(10, 1),
            'asset_turnover': Fraction(1, 1),
            'equity_multiplier': Fraction(1, 1),
        },
        {
            'net_profit_margin_parent': Fraction(20, 1),
            'asset_turnover': Fraction(2, 1),
            'equity_multiplier': Fraction(1, 1),
        },
    )
    assert sens['dominant_factors'] == ['asset_turnover']
    assert sens['reverse_dominant_factors'] == ['net_profit_margin_parent']
    assert sens['order_sensitive'] is True


def test_dupont_c15_moutai_2023_to_2024_golden():
    ymap = _c15_company_year_map('600519')
    res = evaluate_dupont_change(ymap, 2023, 2024)
    assert res['ok'] is True
    assert res['identity_exact'] is True
    assert res['order_sensitive'] is False
    assert res['dominant_factors'] == ['asset_turnover']
    assert res['same_sign_top_factors'] == ['asset_turnover']

    assert res['base_factors']['net_profit_margin_parent'] == pytest.approx(50.600750, abs=1e-5)
    assert res['base_factors']['asset_turnover'] == pytest.approx(0.560294, abs=1e-5)
    assert res['base_factors']['equity_multiplier'] == pytest.approx(1.276055, abs=1e-5)
    assert res['roe_base_pct'] == pytest.approx(36.177816, abs=1e-5)

    assert res['curr_factors']['net_profit_margin_parent'] == pytest.approx(50.455573, abs=1e-5)
    assert res['curr_factors']['asset_turnover'] == pytest.approx(0.597921, abs=1e-5)
    assert res['curr_factors']['equity_multiplier'] == pytest.approx(1.273789, abs=1e-5)
    assert res['roe_curr_pct'] == pytest.approx(38.428269, abs=1e-5)
    assert res['delta_roe_pp'] == pytest.approx(2.250453, abs=1e-5)

    assert res['contributions_pp']['net_profit_margin_parent'] == pytest.approx(-0.103797, abs=1e-5)
    assert res['contributions_pp']['asset_turnover'] == pytest.approx(2.422611, abs=1e-5)
    assert res['contributions_pp']['equity_multiplier'] == pytest.approx(-0.068362, abs=1e-5)

    assert res['reverse_contributions_pp']['net_profit_margin_parent'] == pytest.approx(-0.110570, abs=1e-5)
    assert res['reverse_contributions_pp']['asset_turnover'] == pytest.approx(2.425268, abs=1e-5)
    assert res['reverse_contributions_pp']['equity_multiplier'] == pytest.approx(-0.064244, abs=1e-5)


def test_fisher_exact_two_sided_golden_and_suppression():
    # N=6: 3/3 vs 0/3 => p = 1/10
    r6 = fisher_exact_two_sided(3, 0, 0, 3)
    assert r6['suppressed'] is False
    assert r6['p_value_fraction'] == '1/10'
    assert r6['p_value'] == pytest.approx(0.1)
    assert r6['disclaimer'] == NON_RANDOM_SAMPLE_DISCLAIMER

    # N=5: suppressed small_sample
    r5 = fisher_exact_two_sided(3, 0, 0, 2)
    assert r5['suppressed'] is True
    assert r5['suppressed_code'] == 'small_sample'
    assert r5['p_suppressed_reason'] == '样本量过小 (N <= 5)'
    assert r5['p_value'] is None
    assert r5['disclaimer'] == NON_RANDOM_SAMPLE_DISCLAIMER

    # N=6 with empty group => reason must be "空组"
    r_empty6 = fisher_exact_two_sided(6, 0, 0, 0)
    assert r_empty6['suppressed'] is True
    assert r_empty6['suppressed_code'] == 'empty_group'
    assert r_empty6['p_suppressed_reason'] == '空组'
    assert r_empty6['p_value'] is None

    # N=4 with empty group => empty + small_sample
    r_empty4 = fisher_exact_two_sided(0, 0, 2, 2)
    assert r_empty4['suppressed'] is True
    assert r_empty4['suppressed_code'] == 'empty_group'
    assert r_empty4['p_suppressed_reason'] == '空组且样本量过小 (N <= 5)'


def test_permutation_mean_diff_golden_and_guards():
    res = permutation_mean_diff_test(
        [Fraction(-4), Fraction(-3), Fraction(-2)],
        [Fraction(0), Fraction(1), Fraction(2)],
        seed=42,
        n_permutations=2000,
    )
    assert res['algorithm_version'] == PERM_ALGORITHM_VERSION
    assert res['suppressed'] is False
    assert res['obs_diff_fraction'] == '-4/1'
    assert res['extreme_count'] == 216
    assert res['p_value_fraction'] == '217/2001'
    assert res['is_monte_carlo_estimate'] is True
    assert res['disclaimer'] == NON_RANDOM_SAMPLE_DISCLAIMER

    # Small sample & empty group suppression
    p5 = permutation_mean_diff_test([1, 2, 3], [4, 5], seed=42, n_permutations=2000)
    assert p5['suppressed'] is True and p5['suppressed_code'] == 'small_sample' and p5['p_value'] is None

    p_emp = permutation_mean_diff_test([1, 2, 3, 4, 5, 6], [], seed=42, n_permutations=2000)
    assert p_emp['suppressed'] is True and p_emp['suppressed_code'] == 'empty_group' and p_emp['p_suppressed_reason'] == '空组'

    with pytest.raises(ValueError):
        permutation_mean_diff_test([1, 2, 3], [4, 5, 6], seed=42, n_permutations=100)
