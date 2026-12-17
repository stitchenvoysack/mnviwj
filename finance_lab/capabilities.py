# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R4：Agent 能力发现。指标 ↔ 分解方法 ↔ 图表的映射与按需补查。

- 紧凑能力目录按研究主题组织（不重复全部公式；公式留在按需补查里）。
- 按需补查（E4）：模型批量请求指标/操作的详细定义，程序从本地只读目录返回；
  不计为研究步骤、不生成 R 编号；ID 列表设上限、未知键拒绝；模型再次请求按实际发送扣额。
"""
from __future__ import annotations

from typing import Any

from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id

# 主题 →（指标示例，分解方法，图表）。模型按主题发现能力，不需要全量公式。
_TOPICS: list[dict[str, Any]] = [
    {'topic': '现金转换周期与营运', 'metrics': ['ccc_days', 'operating_cycle_days', 'ap_turnover_days',
                                               'ar_turnover_days', 'inventory_turnover_days', 'net_working_capital'],
     'methods': ['ccc', 'inventory_days_change', 'ar_days_change', 'nwc_change'],
     'views': ['waterfall', 'factor_tree', 'diverging_bar']},
    {'topic': '盈利能力与杜邦', 'metrics': ['roe', 'roa', 'net_margin', 'gross_margin_pct', 'gross_profit'],
     'methods': ['dupont', 'roa_two_factor', 'gross_profit_change', 'profit'],
     'views': ['waterfall', 'factor_tree', 'diverging_bar']},
    {'topic': '现金流与盈利质量', 'metrics': ['free_cash_flow', 'ocf_to_profit', 'fcf_to_revenue_pct',
                                              'simplified_accrual_pct', 'ocf_to_assets_pct', 'fcf_change'],
     'methods': ['fcf_change'], 'views': ['waterfall', 'diverging_bar', 'line']},
    {'topic': '费用与成本结构', 'metrics': ['sales_expense_ratio_pct', 'admin_expense_ratio_pct',
                                            'rd_expense_ratio_pct', 'finance_expense_ratio_pct', 'cost_of_revenue_pct'],
     'methods': ['expense_structure', 'expense_change', 'rd_change'],
     'views': ['share_bars', 'stacked_bar', 'waterfall']},
    {'topic': '偿债与资本结构', 'metrics': ['debt_to_assets', 'equity_multiplier', 'net_borrowings',
                                            'cash_to_short_term_debt', 'long_term_capital_debt_ratio_pct', 'tangible_net_assets'],
     'methods': ['net_borrowings_change'], 'views': ['waterfall', 'diverging_bar']},
    {'topic': '资产结构与增长', 'metrics': ['fixed_assets_to_assets_pct', 'goodwill_to_assets_pct',
                                            'current_assets_to_assets_pct', 'equity_growth_pct',
                                            'revenue_cagr_pct', 'parent_profit_cagr_pct'],
     'methods': ['asset_growth_structure'], 'views': ['stacked_bar', 'waterfall']},
    {'topic': '同业比较与排名', 'metrics': [], 'methods': [],
     'views': ['rank_strip', 'box_plot', 'histogram', 'rank_path', 'quantile_band', 'dumbbell',
               'small_multiples', 'indexed_trend', 'slope_chart']},
    {'topic': '季度与季节性', 'metrics': [], 'methods': [], 'views': ['period_heatmap', 'line']},
]


def compact_capability_catalog() -> list[dict[str, Any]]:
    """紧凑能力目录：主题 → 指标示例 + 分解方法 + 图表。用于规划器提示（约 1KB，不含公式）。"""
    return _TOPICS


def methods_for(metric_id: str) -> list[str]:
    """该指标在能力目录里出现的分解方法。"""
    mid = canonical_metric_id(metric_id)
    return [m for t in _TOPICS if mid in t['metrics'] for m in t['methods']]


def views_for_method(kind: str) -> list[str]:
    return [v for t in _TOPICS if kind in t['methods'] for v in t['views']]


_VIEW_CONTRACTS: dict[str, dict[str, Any]] = {
    'factor_tree': {'ops': ['decompose'], 'required_output': ['factor_tree'], 'period': '两期', 'min_companies': 1},
    'diverging_bar': {'ops': ['decompose'], 'required_output': ['contributions'], 'period': '两期', 'min_companies': 1},
    'period_heatmap': {'ops': ['series'], 'required_output': ['metrics.points'], 'period': '季度', 'min_companies': 1},
    'quantile_band': {'ops': ['company_compare'], 'required_output': ['metrics.by_year.reference'], 'period': '至少两年', 'min_companies': 1},
    'rank_path': {'ops': ['company_compare'], 'required_output': ['metrics.by_year.rows.industry_rank'], 'period': '至少两年', 'min_companies': 1},
    'indexed_trend': {'ops': ['company_compare'], 'required_output': ['metrics.indexed_series'], 'period': '共同正基期', 'min_companies': 2},
    'slope_chart': {'ops': ['company_compare'], 'required_output': ['metrics.slope_changes'], 'period': '至少两年', 'min_companies': 1},
    'dumbbell': {'ops': ['company_compare'], 'required_output': ['metrics.latest_comparison'], 'period': '最新期', 'min_companies': 2},
    'small_multiples': {'ops': ['company_compare'], 'required_output': ['metrics.by_year'], 'period': '至少一年', 'min_companies': 2},
    'box_plot': {'ops': ['cross_section'], 'required_output': ['stats.q1', 'stats.q3', 'stats.min', 'stats.max'], 'period': '单期', 'min_companies': 1},
    'histogram': {'ops': ['cross_section'], 'required_output': ['stats.histogram'], 'period': '单期', 'min_companies': 1},
    'stacked_bar': {'ops': ['decompose'], 'required_output': ['items.share_of_disclosed_expenses_pct'], 'period': '单期', 'min_companies': 1},
}


_MAX_LOOKUP_IDS = 12


def lookup_catalog(*, metric_ids: list[str] | None = None, ops: list[str] | None = None,
                   views: list[str] | None = None) -> dict[str, Any]:
    """E4 按需补查：只读目录。返回已登记指标定义（公式/依赖/单位/适用性）与操作详细参数。
    ID 列表设上限并拒绝未知键；不执行财务操作，不生成结果编号。
    """
    from .ops import OP_SPECS
    out: dict[str, Any] = {}
    if metric_ids is not None:
        if not isinstance(metric_ids, list) or len(metric_ids) > _MAX_LOOKUP_IDS:
            raise ValueError(f'指标 ID 列表最多 {_MAX_LOOKUP_IDS} 个')
        unknown = [m for m in metric_ids if canonical_metric_id(str(m)) not in INDICATOR_DICTIONARY]
        if unknown:
            raise ValueError(f'未登记的指标：{unknown}')
        out['metrics'] = {}
        for m in metric_ids:
            mid = canonical_metric_id(str(m))
            d = INDICATOR_DICTIONARY[mid]
            out['metrics'][mid] = {'zh_name': d['zh_name'], 'formula': d['formula'], 'unit': d['unit'],
                                   'depends_on': d.get('depends_on'), 'scope_rule': d.get('scope_rule'),
                                   'anomaly_rule': d.get('anomaly_rule'), 'window_offsets': d.get('window_offsets'),
                                   'approx': bool(d.get('approx')),
                                   'available_methods': methods_for(mid)}
    if ops is not None:
        if not isinstance(ops, list) or len(ops) > _MAX_LOOKUP_IDS:
            raise ValueError(f'操作 ID 列表最多 {_MAX_LOOKUP_IDS} 个')
        unknown = [o for o in ops if o not in OP_SPECS]
        if unknown:
            raise ValueError(f'未登记的操作：{unknown}')
        out['ops'] = {o: {'zh': OP_SPECS[o]['zh'], 'required': OP_SPECS[o].get('required'),
                          'optional': OP_SPECS[o].get('optional'), 'description': OP_SPECS[o].get('description')}
                      for o in ops}
    if views is not None:
        if not isinstance(views, list) or len(views) > _MAX_LOOKUP_IDS:
            raise ValueError(f'视图 ID 列表最多 {_MAX_LOOKUP_IDS} 个')
        unknown = [v for v in views if v not in _VIEW_CONTRACTS]
        if unknown:
            raise ValueError(f'未登记的视图：{unknown}')
        out['views'] = {v: dict(_VIEW_CONTRACTS[v]) for v in views}
    return out
