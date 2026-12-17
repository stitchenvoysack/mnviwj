# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G5-2R1：新增衍生指标定义集（30 个，独立财务意义）。

生成器只消除定义样板；每项指标有独立公式、依赖、单位、方向与异常规则。
禁止用别名、单位换算、显示精度、简单倒数或等价公式凑数量。
- ratio：期末值 ÷ 分母（分母须为正；负利润/负权益等符号问题按项说明）
- growth：同比增速（基期须为正；基期非正返回缺口，不做增速）
- avg_ratio：流量 ÷ 相邻期初期末平均存量（需两期齐全）
- cagr：多年复合增速，开方为浮点近似（独立声明，不参与精确恒等式）
"""
from __future__ import annotations


VERSION = 'g5-2a-v1'


def _spec(required, guards, missing, ast):
    return {'required': required, 'guards': guards, 'missing_reason': missing, 'ast': ast}


def _ge0(field, offset, reason):
    return {'op': 'ge0', 'field': field, 'offset': offset, 'reason': reason}


def _gt0(field, offset, reason):
    return {'op': 'gt0', 'field': field, 'offset': offset, 'reason': reason}


def _base(mid, zh, aliases, category, formula, deps, unit, scope, anomaly, expr, na=None, approx=False):
    return mid, {
        'metric_id': mid, 'version': VERSION, 'zh_name': zh, 'aliases': aliases, 'kind': 'derived',
        'category': category, 'formula': formula, 'depends_on': deps, 'unit': unit,
        'window_offsets': sorted({o for _, offs in expr['required'] for o in offs}) or [0],
        'window_years': 0, 'role': 'both', 'scope_rule': scope, 'anomaly_rule': anomaly,
        'available_in_v1': True, 'alternatives': [], 'test_cases': [],
        'expr_spec': expr, 'g5_na': na, 'approx': approx,
    }


def ratio(mid, zh, aliases, category, field, denom, *, na=None, note='', scale=100):
    """期末 field ÷ denom（×100 为百分比）。分母须为正。"""
    unit = '%' if scale == 100 else 'x'
    ast = ('div', ('field', field, 0), ('field', denom, 0)) if scale == 1 else \
        ('div', ('mul', ('const', scale), ('field', field, 0)), ('field', denom, 0))
    return _base(
        mid, zh, aliases, category,
        f'{"100 * " if scale == 100 else ""}{field} / {denom}', [field, denom], unit,
        f'{field} 与 {denom} 同口径相除；分母须为正。{note}',
        f'{denom} 非正或缺失时排除',
        _spec([(field, [0]), (denom, [0])], [_gt0(denom, 0, f'{denom} 非正')],
              f'缺 {field} 或 {denom}，或分母非正', ast), na=na)


def growth(mid, zh, aliases, category, field, *, na=None, note=''):
    """同比增速：100 × (field[t] / field[t-1] − 1)。基期须为正，负值/零基期不算增速。"""
    return _base(
        mid, zh, aliases, category, f'100 * ({field}[t] / {field}[t-1] - 1)', [field], '%',
        f'同比增速，基期须为正；基期非正或缺失时返回缺口，不补零。{note}',
        '基期非正或缺失时排除',
        _spec([(field, [-1, 0])], [_gt0(field, -1, '基期非正，增速无意义')],
              f'缺相邻两年 {field} 或基期非正',
              ('mul', ('const', 100), ('sub', ('div', ('field', field, 0), ('field', field, -1)), ('const', 1)))), na=na)


def avg_ratio(mid, zh, aliases, category, field, denom, *, scale=100, na=None, note=''):
    """流量 denom ÷ 平均存量 field（turnover），或流量/平均资产的回报（×100）。相邻两期齐全。"""
    unit = '%' if scale == 100 else 'x'
    ast = ('div', ('field', denom, 0), ('avg', field)) if scale == 1 else \
        ('div', ('mul', ('const', scale), ('field', denom, 0)), ('avg', field))
    return _base(
        mid, zh, aliases, category,
        f'{"100 * " if scale == 100 else ""}{denom}[t] / (({field}[t-1] + {field}[t]) / 2)',
        [field, denom], unit,
        f'相邻期初期末平均存量；两期须齐全。{note}',
        '缺相邻两期或分母非正时排除',
        _spec([(field, [-1, 0]), (denom, [0])],
              [_ge0(field, -1, '基期为负'), _ge0(field, 0, '本期为负'), _gt0(denom, 0, '分母非正')],
              f'缺相邻两期 {field} 或 {denom}，或分母非正', ast), na=na)


def expr_metric(mid, zh, aliases, category, formula, deps, unit, scope, anomaly, ast, required, guards, missing,
                *, na=None, approx=False):
    """自定义表达式指标（差额、净额、多字段组合）。"""
    return _base(mid, zh, aliases, category, formula, deps, unit, scope, anomaly,
                 _spec(required, guards, missing, ast), na=na, approx=approx)


def cagr(mid, zh, aliases, field, years: int, *, na=None):
    """多年复合增速：100 × ((field[t] / field[t-n]) ** (1/n) − 1)。
    开方为浮点近似（approx=True，独立声明），基期与本期须为正；不参与精确恒等式。
    """
    return _base(
        mid, zh, aliases, '成长能力',
        f'100 * (({field}[t] / {field}[t-{years}]) ** (1/{years}) - 1)（开方为浮点近似）', [field], '%',
        f'{years} 年复合增速；开方无法精确表示，按浮点近似并保留两位小数，不参与精确恒等式',
        '基期或本期非正、缺年份时排除',
        _spec([(field, [-years, 0])], [_gt0(field, -years, '基期非正，不能开方'), _gt0(field, 0, '本期非正，不能开方')],
              f'缺 {years} 年前或当年 {field}，或任一期非正',
              ('cagr', ('field', field, 0), years)), na=na, approx=True)


# 各项定义在下方分组展开；METRICS_G5 在文件末尾汇总。
METRICS_G5: dict[str, dict] = {}


def _add(*entries) -> None:
    for mid, spec in entries:
        spec['window_years'] = len(spec['window_offsets'])
        METRICS_G5[mid] = spec


# ---------------------------------------------------------------- 营运能力（6）
_add(
    avg_ratio('fixed_asset_turnover', '固定资产周转率', ['固定资产周转率', '固定资产周转次数'], '营运能力',
              'fixed_assets', 'revenue', scale=1, note='营收 ÷ 平均固定资产净额；净额与原值不可混用'),
    avg_ratio('current_asset_turnover', '流动资产周转率', ['流动资产周转率', '流动资产周转次数'], '营运能力',
              'current_assets', 'revenue', scale=1),
    expr_metric('net_working_capital', '净营运资本', ['净营运资本', '营运资本', '营运资金'], '营运能力',
                'current_assets - current_liabilities（期末金额）', ['current_assets', 'current_liabilities'], '元',
                '期末流动资产减流动负债；负值表示流动负债超过流动资产，允许存在',
                '缺流动资产或流动负债时排除',
                ('sub', ('field', 'current_assets', 0), ('field', 'current_liabilities', 0)),
                [('current_assets', [0]), ('current_liabilities', [0])], [], '缺流动资产或流动负债'),
    expr_metric('nwc_to_revenue_pct', '净营运资本占营收比例', ['净营运资本占营收比例', '营运资本占营收比'], '营运能力',
                '100 * (current_assets - current_liabilities) / revenue', ['current_assets', 'current_liabilities', 'revenue'], '%',
                '净营运资本占当年营收；净营运资本可为负，比例允许为负',
                '营业收入非正或缺流动项目时排除',
                ('div', ('mul', ('const', 100), ('sub', ('field', 'current_assets', 0), ('field', 'current_liabilities', 0))),
                 ('field', 'revenue', 0)),
                [('current_assets', [0]), ('current_liabilities', [0]), ('revenue', [0])],
                [_gt0('revenue', 0, '营业收入非正')], '缺流动项目或营业收入非正'),
    ratio('ar_to_revenue_pct', '应收账款占营收比例', ['应收账款占营收比例', '应收占营收比'], '营运能力',
          'ar', 'revenue', na='no_ar', note='期末应收 ÷ 当年营收；与周转天数互补'),
    ratio('inventory_to_current_assets_pct', '存货占流动资产比例', ['存货占流动资产比例', '存货占流动资产比'], '营运能力',
          'inventory', 'current_assets', na='no_inventory'),
)

# ---------------------------------------------------------------- 盈利能力与费用结构（6）
_add(
    expr_metric('gross_profit', '毛利额', ['毛利额', '毛利润', '毛利'], '盈利能力',
                'revenue - cost_of_revenue', ['revenue', 'cost_of_revenue'], '元',
                '营业收入减营业成本；为金额指标，与毛利率互补',
                '缺营业收入或营业成本时排除；金融模板无营业成本概念',
                ('sub', ('field', 'revenue', 0), ('field', 'cost_of_revenue', 0)),
                [('revenue', [0]), ('cost_of_revenue', [0])], [], '缺营业收入或营业成本', na='no_cost'),
    ratio('cost_of_revenue_pct', '营业成本率', ['营业成本率', '成本率'], '盈利能力',
          'cost_of_revenue', 'revenue', na='no_cost', note='营业成本 ÷ 营收；与毛利率合计为 100%'),
    ratio('sales_expense_ratio_pct', '销售费用率', ['销售费用率', '销售费用占比'], '费用结构',
          'sales_expense', 'revenue', na='no_expense_split'),
    ratio('admin_expense_ratio_pct', '管理费用率', ['管理费用率', '管理费用占比'], '费用结构',
          'admin_expense', 'revenue', na='no_expense_split'),
    ratio('finance_expense_ratio_pct', '财务费用率', ['财务费用率', '财务费用占比'], '费用结构',
          'finance_expense', 'revenue', na='no_expense_split',
          note='财务费用可为负（利息收入大于支出），比率允许为负；不得把财务费用当作利息费用'),
    ratio('parent_to_profit_pct', '归母净利润占合并净利润比例', ['归母净利润占合并净利润比例', '归母占比'], '盈利能力',
          'parent_profit', 'profit', note='合并净利润为正才有意义；亏损时不适用'),
)

# ---------------------------------------------------------------- 现金流与盈利质量（6）
_add(
    expr_metric('fcf_to_revenue_pct', '自由现金流率', ['自由现金流率', '自由现金流占营收比'], '现金流质量',
                '100 * (operating_cash_flow - cash_for_long_term_assets) / revenue',
                ['operating_cash_flow', 'cash_for_long_term_assets', 'revenue'], '%',
                '自由现金流（经营现金流 − 购建长期资产支出）占营收；自由现金流为负时比率允许为负',
                '营业收入非正或缺现金流项目时排除',
                ('div', ('mul', ('const', 100), ('sub', ('field', 'operating_cash_flow', 0), ('field', 'cash_for_long_term_assets', 0))),
                 ('field', 'revenue', 0)),
                [('operating_cash_flow', [0]), ('cash_for_long_term_assets', [0]), ('revenue', [0])],
                [_gt0('revenue', 0, '营业收入非正')], '缺现金流项目或营业收入非正'),
    ratio('ocf_to_capex_cover', '经营现金流对资本开支覆盖倍数', ['经营现金流对资本开支覆盖倍数', '资本开支覆盖倍数'], '现金流质量',
          'operating_cash_flow', 'cash_for_long_term_assets', scale=1,
          note='支出按正数；零支出标不适用，不做无穷大'),
    expr_metric('simplified_accrual_pct', '简化应计比率', ['简化应计比率', '应计比率'], '现金流质量',
                '100 * (profit - operating_cash_flow) / 平均总资产', ['profit', 'operating_cash_flow', 'assets'], '%',
                '现金流量表法简化应计：（合并净利润 − 经营现金流）÷ 平均总资产；不是操纵判定',
                '缺相邻两期总资产或缺净利润、经营现金流时排除',
                ('div', ('mul', ('const', 100), ('sub', ('field', 'profit', 0), ('field', 'operating_cash_flow', 0))),
                 ('avg', 'assets')),
                [('assets', [-1, 0]), ('profit', [0]), ('operating_cash_flow', [0])],
                [_ge0('assets', -1, '基期总资产为负'), _gt0('assets', 0, '总资产非正')], '缺相邻两期总资产或当年净利润、经营现金流'),
    avg_ratio('ocf_to_assets_pct', '经营现金流资产回报率', ['经营现金流资产回报率', '经营现金流回报率'], '现金流质量',
              'assets', 'operating_cash_flow', note='经营现金流 ÷ 平均总资产；期初期末齐全'),
    growth('ocf_growth_pct', '经营现金流同比增速', ['经营现金流同比增速', '经营现金流增长率'], '现金流质量',
           'operating_cash_flow', note='经营现金流可正可负；基期非正不算增速，标缺口'),
    expr_metric('fcf_change', '自由现金流同比变化额', ['自由现金流同比变化额', '自由现金流变化额'], '现金流质量',
                '(ocf - capex)[t] - (ocf - capex)[t-1]（金额变化，非增速）',
                ['operating_cash_flow', 'cash_for_long_term_assets'], '元',
                '自由现金流两年差额；基期为负也可计算变化额，不作增速',
                '缺相邻两年现金流项目时排除',
                ('sub',
                 ('sub', ('field', 'operating_cash_flow', 0), ('field', 'cash_for_long_term_assets', 0)),
                 ('sub', ('field', 'operating_cash_flow', -1), ('field', 'cash_for_long_term_assets', -1))),
                [('operating_cash_flow', [-1, 0]), ('cash_for_long_term_assets', [-1, 0])], [], '缺相邻两年经营现金流或购建支出'),
)

# ---------------------------------------------------------------- 偿债能力与资本结构（6）
_add(
    expr_metric('net_borrowings', '借款净额', ['借款净额', '净借款'], '偿债能力',
                'short_term_debt + long_term_debt - cash', ['short_term_debt', 'long_term_debt', 'cash'], '元',
                '短期借款 + 长期借款 − 货币资金；不代表完整净债务，提示受限资金与租赁负债缺口',
                '缺借款或货币资金时排除',
                ('sub', ('add', ('field', 'short_term_debt', 0), ('field', 'long_term_debt', 0)), ('field', 'cash', 0)),
                [('short_term_debt', [0]), ('long_term_debt', [0]), ('cash', [0])], [], '缺短期借款、长期借款或货币资金',
                na='nonfin_debt'),
    expr_metric('short_term_debt_share_pct', '短期借款占总借款比例', ['短期借款占总借款比例', '短借占比'], '偿债能力',
                '100 * short_term_debt / (short_term_debt + long_term_debt)',
                ['short_term_debt', 'long_term_debt'], '%',
                '短期借款占总借款；总借款为零时不适用',
                '总借款为零或缺失时排除',
                ('div', ('mul', ('const', 100), ('field', 'short_term_debt', 0)),
                 ('add', ('field', 'short_term_debt', 0), ('field', 'long_term_debt', 0))),
                [('short_term_debt', [0]), ('long_term_debt', [0])], [], '缺借款或总借款为零', na='nonfin_debt'),
    ratio('cash_to_short_term_debt', '现金对短期借款覆盖倍数', ['现金对短期借款覆盖倍数', '现金短债比'], '偿债能力',
          'cash', 'short_term_debt', scale=1, na='nonfin_debt', note='货币资金 ÷ 短期借款；短期借款为零不适用'),
    ratio('equity_multiplier', '权益乘数', ['权益乘数', '权益倍数'], '偿债能力',
          'assets', 'parent_equity', scale=1, note='总资产 ÷ 归母权益（与杜邦同口径）；负权益不适用'),
    expr_metric('long_term_capital_debt_ratio_pct', '长期资本负债率', ['长期资本负债率', '长期负债率'], '偿债能力',
                '100 * long_term_debt / (long_term_debt + total_equity)',
                ['long_term_debt', 'total_equity'], '%',
                '长期借款 ÷（长期借款 + 权益合计）；权益为负时不适用',
                '缺长期借款或权益，或长期资本非正时排除',
                ('div', ('mul', ('const', 100), ('field', 'long_term_debt', 0)),
                 ('add', ('field', 'long_term_debt', 0), ('field', 'total_equity', 0))),
                [('long_term_debt', [0]), ('total_equity', [0])], [], '缺长期借款或权益，或长期资本非正', na='nonfin_debt'),
    expr_metric('tangible_net_assets', '有形净资产', ['有形净资产', '有形资产净值'], '偿债能力',
                'total_equity - goodwill - intangible_assets', ['total_equity', 'goodwill', 'intangible_assets'], '元',
                '权益合计扣除商誉与无形资产；可为负（资不抵债的有形口径）',
                '缺权益、商誉或无形资产时排除',
                ('sub', ('sub', ('field', 'total_equity', 0), ('field', 'goodwill', 0)), ('field', 'intangible_assets', 0)),
                [('total_equity', [0]), ('goodwill', [0]), ('intangible_assets', [0])], [], '缺权益、商誉或无形资产'),
)

# ---------------------------------------------------------------- 资产结构与成长能力（6）
_add(
    ratio('fixed_assets_to_assets_pct', '固定资产占比', ['固定资产占比', '固定资产占总资产比'], '资产结构',
          'fixed_assets', 'assets', note='期末固定资产净额 ÷ 期末总资产；净额与原值不可混用'),
    ratio('goodwill_to_assets_pct', '商誉占总资产比例', ['商誉占总资产比例', '商誉资产比'], '资产结构',
          'goodwill', 'assets', note='与商誉占净资产比分母不同，衡量资产结构而非减值冲击'),
    ratio('current_assets_to_assets_pct', '流动资产占比', ['流动资产占比', '流动资产占总资产比'], '资产结构',
          'current_assets', 'assets'),
    growth('equity_growth_pct', '权益同比增速', ['权益同比增速', '净资产同比增速'], '成长能力',
           'total_equity', note='权益合计同比；基期非正（资不抵债）不算增速'),
    cagr('revenue_cagr_pct', '营业收入三年复合增速', ['营业收入三年复合增速', '营收三年复合增速', '营收CAGR'], 'revenue', 3),
    cagr('parent_profit_cagr_pct', '归母净利润三年复合增速', ['归母净利润三年复合增速', '归母净利润CAGR'], 'parent_profit', 3),
)
