# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Pure-Fraction statistical tests and DuPont chain-substitution engine (Q3c)."""
from __future__ import annotations

import math
import random
from fractions import Fraction
from typing import Any, Sequence

from .metrics_engine import evaluate_dupont_roe

DEFAULT_DUPONT_CHAIN_ORDER: tuple[str, str, str] = (
    'net_profit_margin_parent',
    'asset_turnover',
    'equity_multiplier',
)
_DUPONT_FACTOR_LABELS: dict[str, str] = {
    'net_profit_margin_parent': '归母销售净利率',
    'asset_turnover': '总资产周转率',
    'equity_multiplier': '归母权益乘数',
}

PERM_ALGORITHM_VERSION = 'perm_mean_diff_v1'
NON_RANDOM_SAMPLE_DISCLAIMER = '样本不是随机抽样，p 值仅作描述参考，不构成因果或总体推断。'


def _frac_str(val: Fraction) -> str:
    return f'{val.numerator}/{val.denominator}'


def _as_fraction(val: Fraction | int | float | str) -> Fraction:
    if isinstance(val, Fraction):
        return val
    if type(val) is int:
        return Fraction(val, 1)
    if type(val) is float:
        if not math.isfinite(val):
            raise ValueError(f'非有限数值: {val!r}')
        return Fraction(str(val))
    return Fraction(str(val).strip())


def _chain_contributions(
    base_factors: dict[str, Fraction],
    curr_factors: dict[str, Fraction],
    order: Sequence[str],
) -> dict[str, Fraction]:
    f1, f2, f3 = order[0], order[1], order[2]
    a0, b0, c0 = base_factors[f1], base_factors[f2], base_factors[f3]
    a1, b1, c1 = curr_factors[f1], curr_factors[f2], curr_factors[f3]
    return {
        f1: (a1 - a0) * b0 * c0,
        f2: a1 * (b1 - b0) * c0,
        f3: a1 * b1 * (c1 - c0),
    }


def _rank_dominant_factors(
    contributions: dict[str, Fraction],
    order: Sequence[str],
    delta_roe: Fraction,
) -> tuple[list[str], list[str]]:
    max_abs = max(abs(contributions[f]) for f in order)
    dominant = [f for f in order if abs(contributions[f]) == max_abs]

    if delta_roe == 0:
        same_sign: list[str] = []
    else:
        sign = 1 if delta_roe > 0 else -1
        same_sign_cands = [f for f in order if (contributions[f] * sign) > 0]
        if not same_sign_cands:
            same_sign = []
        else:
            max_same_abs = max(abs(contributions[f]) for f in same_sign_cands)
            same_sign = [f for f in same_sign_cands if abs(contributions[f]) == max_same_abs]
    return dominant, same_sign


def dupont_chain_decomposition(
    base_factors: dict[str, Fraction | int | float | str],
    curr_factors: dict[str, Fraction | int | float | str],
    chain_order: Sequence[str] = DEFAULT_DUPONT_CHAIN_ORDER,
) -> dict[str, Any]:
    """Perform exact 3-factor DuPont chain-substitution decomposition using Fractions.

    Note: `net_profit_margin_parent` is expressed in percentage (`%`), while
    `asset_turnover` (turns) and `equity_multiplier` (multiple) are raw ratios,
    so `A * B * C == ROE (%)` and contributions are in percentage points (`pp`).
    """
    order_tuple = tuple(chain_order)
    if len(order_tuple) != 3 or set(order_tuple) != set(DEFAULT_DUPONT_CHAIN_ORDER):
        raise ValueError(f'chain_order 必须为 {DEFAULT_DUPONT_CHAIN_ORDER} 的排列: {chain_order!r}')

    b_norm = {k: _as_fraction(base_factors[k]) for k in DEFAULT_DUPONT_CHAIN_ORDER}
    c_norm = {k: _as_fraction(curr_factors[k]) for k in DEFAULT_DUPONT_CHAIN_ORDER}

    roe0 = b_norm['net_profit_margin_parent'] * b_norm['asset_turnover'] * b_norm['equity_multiplier']
    roe1 = c_norm['net_profit_margin_parent'] * c_norm['asset_turnover'] * c_norm['equity_multiplier']
    delta_roe = roe1 - roe0

    contribs = _chain_contributions(b_norm, c_norm, order_tuple)
    contrib_sum = sum(contribs.values(), Fraction(0, 1))
    identity_exact = contrib_sum == delta_roe
    if not identity_exact:
        raise AssertionError(f'杜邦连环替代加和恒等校验失败: {contrib_sum} != {delta_roe}')

    dominant, same_sign_top = _rank_dominant_factors(contribs, order_tuple, delta_roe)

    rev_order = tuple(reversed(order_tuple))
    rev_contribs = _chain_contributions(b_norm, c_norm, rev_order)
    rev_dominant, rev_same_sign_top = _rank_dominant_factors(rev_contribs, rev_order, delta_roe)
    order_sensitive = set(dominant) != set(rev_dominant)

    return {
        'ok': True,
        'chain_order': list(order_tuple),
        'reverse_order': list(rev_order),
        'roe_base_pct': float(roe0),
        'roe_base_fraction': _frac_str(roe0),
        'roe_curr_pct': float(roe1),
        'roe_curr_fraction': _frac_str(roe1),
        'delta_roe_pp': float(delta_roe),
        'delta_roe_fraction': _frac_str(delta_roe),
        'base_factors': {k: float(v) for k, v in b_norm.items()},
        'base_factors_fraction': {k: _frac_str(v) for k, v in b_norm.items()},
        'curr_factors': {k: float(v) for k, v in c_norm.items()},
        'curr_factors_fraction': {k: _frac_str(v) for k, v in c_norm.items()},
        'contributions_pp': {k: float(contribs[k]) for k in order_tuple},
        'contributions_fraction': {k: _frac_str(contribs[k]) for k in order_tuple},
        'reverse_contributions_pp': {k: float(rev_contribs[k]) for k in rev_order},
        'reverse_contributions_fraction': {k: _frac_str(rev_contribs[k]) for k in rev_order},
        'dominant_factor': dominant[0],
        'dominant_factors': dominant,
        'dominant_tied': len(dominant) > 1,
        'same_sign_top_factors': same_sign_top,
        'reverse_dominant_factors': rev_dominant,
        'reverse_same_sign_top_factors': rev_same_sign_top,
        'order_sensitive': order_sensitive,
        'identity_exact': identity_exact,
        'factor_labels': dict(_DUPONT_FACTOR_LABELS),
    }


def evaluate_dupont_change(
    year_map: dict[int, dict[str, Fraction | None]],
    base_year: int,
    target_year: int,
    chain_order: Sequence[str] = DEFAULT_DUPONT_CHAIN_ORDER,
) -> dict[str, Any]:
    """Compute exact 3-factor DuPont decomposition from `base_year` to `target_year`."""
    d0 = evaluate_dupont_roe(year_map, int(base_year))
    if not d0.get('ok'):
        return {'ok': False, 'failed_year': int(base_year), 'reason': d0.get('reason') or '基准年杜邦因子缺失'}
    d1 = evaluate_dupont_roe(year_map, int(target_year))
    if not d1.get('ok'):
        return {'ok': False, 'failed_year': int(target_year), 'reason': d1.get('reason') or '目标年杜邦因子缺失'}

    res = dupont_chain_decomposition(
        {
            'net_profit_margin_parent': d0['net_profit_margin_parent_pct'],
            'asset_turnover': d0['asset_turnover'],
            'equity_multiplier': d0['equity_multiplier'],
        },
        {
            'net_profit_margin_parent': d1['net_profit_margin_parent_pct'],
            'asset_turnover': d1['asset_turnover'],
            'equity_multiplier': d1['equity_multiplier'],
        },
        chain_order=chain_order,
    )
    res['base_year'] = int(base_year)
    res['target_year'] = int(target_year)
    return res


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> dict[str, Any]:
    """Exact two-sided Fisher's test on a 2x2 contingency table using Fractions."""
    for name, v in (('a', a), ('b', b), ('c', c), ('d', d)):
        if type(v) is not int or v < 0:
            raise ValueError(f'列联表计数 {name} 必须为非负整数: {v!r}')

    n1 = a + b
    n2 = c + d
    total_n = n1 + n2
    total_events = a + c

    base_out: dict[str, Any] = {
        'table': {'a': a, 'b': b, 'c': c, 'd': d, 'n1': n1, 'n2': n2, 'n': total_n, 'k': total_events},
        'disclaimer': NON_RANDOM_SAMPLE_DISCLAIMER,
    }

    if n1 == 0 or n2 == 0:
        reason = '空组' if total_n > 5 else '空组且样本量过小 (N <= 5)'
        return {
            **base_out,
            'suppressed': True,
            'suppressed_code': 'empty_group',
            'p_suppressed_reason': reason,
            'p_value': None,
            'p_value_fraction': None,
            'p_obs_fraction': None,
        }

    if total_n <= 5:
        return {
            **base_out,
            'suppressed': True,
            'suppressed_code': 'small_sample',
            'p_suppressed_reason': '样本量过小 (N <= 5)',
            'p_value': None,
            'p_value_fraction': None,
            'p_obs_fraction': None,
        }

    denom = math.comb(total_n, total_events)
    k_min = max(0, total_events - n2)
    k_max = min(n1, total_events)
    p_obs = Fraction(math.comb(n1, a) * math.comb(n2, total_events - a), denom)

    p_two = Fraction(0, 1)
    for k in range(k_min, k_max + 1):
        pk = Fraction(math.comb(n1, k) * math.comb(n2, total_events - k), denom)
        if pk <= p_obs:
            p_two += pk
    if p_two > 1:
        p_two = Fraction(1, 1)

    return {
        **base_out,
        'suppressed': False,
        'suppressed_code': None,
        'p_suppressed_reason': None,
        'p_value': float(p_two),
        'p_value_fraction': _frac_str(p_two),
        'p_obs_fraction': _frac_str(p_obs),
    }


def permutation_mean_diff_test(
    observed_values: Sequence[Fraction | int | float | str],
    control_values: Sequence[Fraction | int | float | str],
    *,
    seed: int = 42,
    n_permutations: int = 2000,
) -> dict[str, Any]:
    """Deterministic two-sided Monte Carlo permutation test (Phipson-Smyth, perm_mean_diff_v1)."""
    if type(seed) is not int:
        raise ValueError(f'permutation_seed 必须为整数: {seed!r}')
    if type(n_permutations) is not int or not (500 <= n_permutations <= 10000):
        raise ValueError(f'n_permutations 必须为 500–10000 的整数: {n_permutations!r}')

    obs = [_as_fraction(v) for v in observed_values]
    ctrl = [_as_fraction(v) for v in control_values]
    n1, n2 = len(obs), len(ctrl)
    total_n = n1 + n2

    base_out: dict[str, Any] = {
        'algorithm_version': PERM_ALGORITHM_VERSION,
        'permutation_seed': seed,
        'n_permutations': n_permutations,
        'n1': n1,
        'n2': n2,
        'n': total_n,
        'is_monte_carlo_estimate': True,
        'disclaimer': NON_RANDOM_SAMPLE_DISCLAIMER,
    }

    if n1 == 0 or n2 == 0:
        reason = '空组' if total_n > 5 else '空组且样本量过小 (N <= 5)'
        return {
            **base_out,
            'suppressed': True,
            'suppressed_code': 'empty_group',
            'p_suppressed_reason': reason,
            'obs_diff': None,
            'obs_diff_fraction': None,
            'extreme_count': None,
            'p_value': None,
            'p_value_fraction': None,
        }

    obs_diff = (sum(obs, Fraction(0, 1)) / n1) - (sum(ctrl, Fraction(0, 1)) / n2)
    if total_n <= 5:
        return {
            **base_out,
            'suppressed': True,
            'suppressed_code': 'small_sample',
            'p_suppressed_reason': '样本量过小 (N <= 5)',
            'obs_diff': float(obs_diff),
            'obs_diff_fraction': _frac_str(obs_diff),
            'extreme_count': None,
            'p_value': None,
            'p_value_fraction': None,
        }

    obs_abs = abs(obs_diff)
    z = obs + ctrl
    rng = random.Random(seed)
    extreme_count = 0
    for _ in range(n_permutations):
        idx = list(range(total_n))
        rng.shuffle(idx)
        sim_obs = sum((z[i] for i in idx[:n1]), Fraction(0, 1)) / n1
        sim_ctrl = sum((z[i] for i in idx[n1:]), Fraction(0, 1)) / n2
        if abs(sim_obs - sim_ctrl) >= obs_abs:
            extreme_count += 1

    p_frac = Fraction(extreme_count + 1, n_permutations + 1)
    return {
        **base_out,
        'suppressed': False,
        'suppressed_code': None,
        'p_suppressed_reason': None,
        'obs_diff': float(obs_diff),
        'obs_diff_fraction': _frac_str(obs_diff),
        'extreme_count': extreme_count,
        'p_value': float(p_frac),
        'p_value_fraction': _frac_str(p_frac),
    }
