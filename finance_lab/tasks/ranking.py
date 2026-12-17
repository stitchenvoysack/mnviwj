# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Shared exact Fraction ranking, quantile, and unit formatting helpers for Q3b tasks."""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

_UNIT_LABELS = {
    '%': '%',
    'percentage_point': '个百分点',
    '倍': '倍',
    '天': '天',
    '次': '次',
    '元': '元',
    'boolean_0_1': '',
}


def unit_label(unit: str) -> str:
    return _UNIT_LABELS.get(unit, unit or '')


def delta_unit_label(unit: str) -> str:
    if unit in ('%', 'percentage_point'):
        return '个百分点'
    return _UNIT_LABELS.get(unit, unit or '')


def rank_metric_items(
    items: list[dict[str, Any]],
    *,
    order: str = 'desc',
) -> list[dict[str, Any]]:
    """Sort items deterministically by exact Fraction value (tie-break by code) and assign 1224 ranks & percentiles."""
    if not items:
        return []
    desc = order != 'asc'
    ordered = sorted(
        items,
        key=lambda it: (-it['value_frac'], str(it['code'])) if desc else (it['value_frac'], str(it['code'])),
    )
    n = len(ordered)
    all_vals_asc = sorted(it['value_frac'] for it in ordered)

    tie_counts: dict[Fraction, int] = {}
    for v in all_vals_asc:
        tie_counts[v] = tie_counts.get(v, 0) + 1

    # Empirical mid-rank percentile in ascending distribution: (2 * count_strictly_less + tie_count) / (2 * n) * 100
    less_counts: dict[Fraction, int] = {}
    seen = 0
    for v in sorted(tie_counts):
        less_counts[v] = seen
        seen += tie_counts[v]

    ranked: list[dict[str, Any]] = []
    prev_val: Fraction | None = None
    prev_rank = 0
    for idx, item in enumerate(ordered):
        val = item['value_frac']
        if prev_val is not None and val == prev_val:
            rank = prev_rank
        else:
            rank = idx + 1
            prev_val = val
            prev_rank = rank
        t_cnt = tie_counts[val]
        pct = Fraction(2 * less_counts[val] + t_cnt, 2 * n) * 100
        ranked.append(
            {
                **item,
                'rank': rank,
                'tie_count': t_cnt,
                'percentile_frac': pct,
            }
        )
    return ranked


def exact_quantiles(values: list[Fraction]) -> dict[str, Fraction]:
    """Compute exact Fraction R-7 linear-interpolated Q1, median, and Q3."""
    if not values:
        raise ValueError('至少需要 1 个有效样本计算分位数')
    xs = sorted(values)
    n = len(xs)

    def _interp(p: Fraction) -> Fraction:
        pos = p * (n - 1)
        lo = math.floor(pos)
        hi = min(lo + 1, n - 1)
        frac = pos - lo
        return xs[lo] + frac * (xs[hi] - xs[lo])

    return {
        'q1': _interp(Fraction(1, 4)),
        'median': _interp(Fraction(1, 2)),
        'q3': _interp(Fraction(3, 4)),
        'min': xs[0],
        'max': xs[-1],
    }
