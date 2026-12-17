# free signals: https://194-242-56-10.sslip.io/m/gh
"""G1-B 语义指标层：方向、分析维度、报表模板适用性与口语说法。

指标字典（``dictionary.py``）负责“怎么算”；本模块负责“怎么理解”：

- ``direction``：越高越好 / 越低越好 / 中性。决定同业排名的默认方向。
- ``dimension``：盈利、偿债、营运、成长、现金流、规模，供问题拆解时选指标。
- ``templates``：适用的报表模板（一般企业 / 银行 / 保险）。不适用时给出原因与替代指标。
- 口语说法：如“回款”“负债高不高”映射到具体指标；“赚钱能力”这类维度说法只在
  问题没有点名任何指标时兜底，并在默认项里写明如何理解。

语义元数据单独存放，不写进指标字典条目，保证旧证据与复算包里的指标定义不变。
"""
from __future__ import annotations

from typing import Any

from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id


HIGHER = 'higher_better'
LOWER = 'lower_better'
NEUTRAL = 'neutral'

DIRECTION_ZH = {HIGHER: '越高越好', LOWER: '越低越好', NEUTRAL: '中性（高低需结合情况判断）'}

TEMPLATES = ('general', 'bank', 'insurance')
TEMPLATE_ZH = {'general': '一般企业', 'bank': '银行', 'insurance': '保险公司'}

DIMENSIONS: dict[str, dict[str, Any]] = {
    'profitability': {
        'zh': '盈利能力',
        # 与规则通道既有约定一致：“盈利能力”默认先看 ROA
        'primary': ['roa', 'net_margin', 'roe', 'gross_margin_pct', 'net_interest_margin_pct', 'cost_income_ratio_pct'],
        'phrases': ['赚钱能力', '盈利能力', '赚不赚钱', '能不能赚钱', '获利能力', '盈利水平', '盈利状况', '盈利情况'],
    },
    'solvency': {
        'zh': '偿债能力',
        'primary': ['debt_to_assets', 'current_ratio', 'interest_coverage', 'credit_cost_pct', 'loan_to_deposit_pct'],
        'phrases': ['偿债能力', '还债能力', '偿债压力', '财务风险', '财务安全'],
    },
    'operations': {
        'zh': '营运能力',
        'primary': ['asset_turnover', 'ar_turnover_days', 'inventory_turnover_days'],
        'phrases': ['营运能力', '运营效率', '经营效率', '周转效率', '营运效率'],
    },
    'growth': {
        'zh': '成长能力',
        'primary': ['revenue_growth_pct', 'profit_growth_pct', 'assets_growth_pct'],
        'phrases': ['成长能力', '成长性', '增长能力', '增长潜力', '扩张速度'],
    },
    'cash_flow': {
        'zh': '现金流质量',
        'primary': ['ocf_to_profit', 'ocf_to_revenue_pct', 'free_cash_flow'],
        'phrases': ['现金流质量', '造血能力', '现金创造能力', '利润质量'],
    },
    'shareholder': {
        'zh': '股东回报',
        'primary': ['dividend_payout_pct', 'shareholder_return_pct', 'roe'],
        'phrases': ['股东回报', '分红能力', '回报股东', '分红多不多', '派息水平'],
    },
    'scale': {
        'zh': '规模',
        'primary': ['revenue', 'assets', 'profit'],
        'phrases': ['规模', '体量'],
    },
}

# 具体口语说法 → 指标。只放含义明确、不与既有别名冲突的说法。
COLLOQUIAL_METRIC_PHRASES: dict[str, str] = {
    '负债高不高': 'debt_to_assets',
    '负债多不多': 'debt_to_assets',
    '负债水平': 'debt_to_assets',
    '负债程度': 'debt_to_assets',
    '杠杆水平': 'debt_to_assets',
    '杠杆高不高': 'debt_to_assets',
    '债务负担': 'debt_to_assets',
    '短期偿债': 'current_ratio',
    '短期还债': 'current_ratio',
    '回款': 'ar_turnover_days',
    '收款速度': 'ar_turnover_days',
    '收钱快不快': 'ar_turnover_days',
    '现金转换周期': 'ccc_days',
    '现金周期': 'ccc_days',
    '现金循环周期': 'ccc_days',
    '营业周期': 'operating_cycle_days',
    '经营周期': 'operating_cycle_days',
    '应付账期': 'ap_turnover_days',
    '付款速度': 'ap_turnover_days',
    '付款账期': 'ap_turnover_days',
    '卖货快不快': 'inventory_turnover_days',
    '存货积压': 'inventory_turnover_days',
    '库存积压': 'inventory_turnover_days',
    '去库存': 'inventory_turnover_days',
    '利润含金量': 'ocf_to_profit',
    '盈利含金量': 'ocf_to_profit',
    '含金量': 'ocf_to_profit',
    '研发投入': 'rd_expense_ratio_pct',
    '税负': 'effective_tax_rate_pct',
    '税负高不高': 'effective_tax_rate_pct',
    '借钱多不多': 'interest_bearing_debt_ratio_pct',
    '借款多不多': 'interest_bearing_debt_ratio_pct',
    '利息压力': 'interest_coverage',
    '还得起利息': 'interest_coverage',
    '分红大方': 'dividend_payout_pct',
    '分红比例高不高': 'dividend_payout_pct',
    '商誉雷': 'goodwill_to_equity_pct',
    '商誉减值风险': 'goodwill_to_equity_pct',
    '息差': 'net_interest_margin_pct',
    '放贷能力': 'loan_to_deposit_pct',
    '资产质量': 'credit_cost_pct',
    '烧钱': 'capex_intensity_pct',
    '研发强度': 'rd_expense_ratio_pct',
    '资产周转': 'asset_turnover',
    '资产使用效率': 'asset_turnover',
    '自有资金回报': 'roe',
}

_GENERAL = ('general', 'bank', 'insurance')

_FIN_NA = {
    'no_cost': {
        'bank': '银行没有“营业成本”，收入主要是利息和手续费净收入，毛利率没有意义',
        'insurance': '保险公司没有“营业成本”，成本主要是赔付和准备金提取，毛利率没有意义',
    },
    'no_current': {
        'bank': '银行资产负债表不区分流动与非流动项目，流动性由监管指标（如流动性覆盖率）衡量，年报财务报表中没有对应科目',
        'insurance': '保险公司资产负债表不区分流动与非流动项目，流动比率类指标不适用',
    },
    'no_inventory': {
        'bank': '银行没有存货',
        'insurance': '保险公司没有存货',
    },
    'no_ar': {
        'bank': '银行的主营资产是贷款，没有经营性应收账款，应收类指标不适用',
        'insurance': '保险公司的应收保费与一般企业应收账款口径不同，应收类指标不适用',
    },
    'no_expense_split': {
        'bank': '银行费用按“非利息支出”披露，不区分销售、管理、研发费用',
        'insurance': '保险公司费用按赔付、佣金和业务管理费披露，不区分销售、管理、研发费用',
    },
    'nonfin_debt': {
        'bank': '银行的负债主要是存款，有息借款口径不能反映其负债结构；可看资产负债率或存贷比',
        'insurance': '保险公司的负债主要是保险合同准备金，有息借款口径不能反映其负债结构',
    },
    'bank_interest': {
        'bank': '银行的利息支出是主营成本而不是融资成本，利息保障倍数、EBITDA 没有意义',
        'insurance': '保险公司的利润结构与一般企业不同，该指标参考意义有限',
    },
    'bank_only': {
        'general': '这是银行专用指标（基于存款、贷款或净利息收入），一般企业没有对应科目',
        'insurance': '这是银行专用指标（基于存款、贷款或净利息收入），保险公司没有对应科目',
    },
}

# metric_id -> (direction, dimension, na_kind or None, note)
_SPEC: dict[str, tuple[str, str, str | None, str]] = {
    # 盈利能力
    'gross_margin_pct': (HIGHER, 'profitability', 'no_cost', ''),
    'operating_margin_pct': (HIGHER, 'profitability', None, ''),
    'net_margin': (HIGHER, 'profitability', None, ''),
    'period_expense_ratio_pct': (LOWER, 'profitability', 'no_expense_split', '费用率越低，同样收入留下的利润越多'),
    'rd_expense_ratio_pct': (NEUTRAL, 'profitability', 'no_expense_split', '研发投入高低取决于发展阶段与战略，不直接等于好坏'),
    'sga_ratio_pct': (LOWER, 'profitability', 'no_expense_split', '费用率越低，同样收入留下的利润越多'),
    'roa': (HIGHER, 'profitability', None, ''),
    'roe': (HIGHER, 'profitability', None, 'ROE 高也可能来自高杠杆，宜结合资产负债率看'),
    'dupont_roe': (HIGHER, 'profitability', None, ''),
    # 成长能力
    'revenue_growth_pct': (HIGHER, 'growth', None, ''),
    'profit_growth_pct': (HIGHER, 'growth', None, ''),
    'parent_profit_growth_pct': (HIGHER, 'growth', None, ''),
    'assets_growth_pct': (NEUTRAL, 'growth', None, '资产扩张不必然带来收益'),
    'revenue_3y_consecutive_growth': (NEUTRAL, 'growth', None, '是否判断，不用于排名'),
    'ar_growth_pct': (NEUTRAL, 'operations', 'no_ar', '应收增长需与营收增长对照'),
    'ar_minus_revenue_growth_pp': (LOWER, 'operations', 'no_ar', '应收增速明显快于营收，可能意味着回款变慢'),
    # 偿债能力
    'debt_to_assets': (LOWER, 'solvency', None, '负债率越低偿债压力越小；银行天然高杠杆，宜在同业内比较'),
    'current_ratio': (HIGHER, 'solvency', 'no_current', '通常越高短期偿债越有保障，过高也可能说明资金使用效率低'),
    'quick_ratio': (HIGHER, 'solvency', 'no_current', '通常越高短期偿债越有保障'),
    'cash_ratio': (HIGHER, 'solvency', 'no_current', '通常越高短期偿债越有保障'),
    # 营运能力
    'ar_turnover_days': (LOWER, 'operations', 'no_ar', '天数越少回款越快'),
    'inventory_turnover_days': (LOWER, 'operations', 'no_inventory', '天数越少存货周转越快'),
    # G5-2A 首批：现金转换周期线（经营性应收/存货/应付，金融模板不适用，同 no_ar 组）
    'ap_turnover_days': (LOWER, 'operations', 'no_ar', '天数越长占用供应商资金越久；为成本估算口径，不含应付票据'),
    'operating_cycle_days': (LOWER, 'operations', 'no_ar', '应收 + 存货天数；天数越少经营循环越快'),
    'ccc_days': (LOWER, 'operations', 'no_ar', '营业周期 − 应付天数；负值表示先收款后付款，属强势占用地位'),
    # G5-2R1：30 个新增衍生指标（na 组与 metrics_g5 定义一致）
    'fixed_asset_turnover': (HIGHER, 'operations', None, '营收 ÷ 平均固定资产净额；净额与原值不可混用'),
    'current_asset_turnover': (HIGHER, 'operations', None, '营收 ÷ 平均流动资产'),
    'net_working_capital': (NEUTRAL, 'operations', 'no_current', '期末流动资产减流动负债；负值允许'),
    'nwc_to_revenue_pct': (NEUTRAL, 'operations', 'no_current', '净营运资本占营收；负值允许'),
    'ar_to_revenue_pct': (LOWER, 'operations', 'no_ar', '期末应收 ÷ 当年营收；占比高需结合回款看'),
    'inventory_to_current_assets_pct': (NEUTRAL, 'operations', 'no_inventory', '存货占流动资产的结构比例'),
    'gross_profit': (NEUTRAL, 'profitability', 'no_cost', '营收减营业成本的金额；与毛利率互补'),
    'cost_of_revenue_pct': (LOWER, 'profitability', 'no_cost', '与毛利率合计为 100%'),
    'sales_expense_ratio_pct': (LOWER, 'profitability', 'no_expense_split', '销售费用 ÷ 营收'),
    'admin_expense_ratio_pct': (LOWER, 'profitability', 'no_expense_split', '管理费用 ÷ 营收'),
    'finance_expense_ratio_pct': (LOWER, 'profitability', 'no_expense_split', '财务费用可为负（净利息收入），比率允许为负；不等于利息费用'),
    'parent_to_profit_pct': (NEUTRAL, 'profitability', None, '归母占合并净利润比例；亏损时不适用'),
    'fcf_to_revenue_pct': (HIGHER, 'cash_flow', None, '自由现金流占营收；负值允许'),
    'ocf_to_capex_cover': (HIGHER, 'cash_flow', None, '经营现金流对资本开支的覆盖倍数；零支出不适用'),
    'simplified_accrual_pct': (LOWER, 'cash_flow', None, '（净利润 − 经营现金流）÷ 平均总资产；不是操纵判定'),
    'ocf_to_assets_pct': (HIGHER, 'cash_flow', None, '经营现金流 ÷ 平均总资产'),
    'ocf_growth_pct': (HIGHER, 'cash_flow', None, '基期非正不算增速，标缺口'),
    'fcf_change': (NEUTRAL, 'cash_flow', None, '自由现金流两年差额；负基期也可算变化额'),
    'net_borrowings': (LOWER, 'solvency', 'nonfin_debt', '短期 + 长期借款 − 货币资金；不代表完整净债务'),
    'short_term_debt_share_pct': (NEUTRAL, 'solvency', 'nonfin_debt', '短期借款占总借款；总借款为零不适用'),
    'cash_to_short_term_debt': (HIGHER, 'solvency', 'nonfin_debt', '货币资金 ÷ 短期借款'),
    'equity_multiplier': (NEUTRAL, 'solvency', None, '总资产 ÷ 归母权益；负权益不适用，杠杆高低需结合行业'),
    'long_term_capital_debt_ratio_pct': (LOWER, 'solvency', 'nonfin_debt', '长期借款 ÷ 长期资本；权益为负不适用'),
    'tangible_net_assets': (NEUTRAL, 'solvency', None, '权益扣除商誉与无形资产；可为负'),
    'fixed_assets_to_assets_pct': (NEUTRAL, 'operations', None, '固定资产净额 ÷ 总资产；净额与原值不可混用'),
    'goodwill_to_assets_pct': (LOWER, 'operations', None, '商誉 ÷ 总资产；占比高需关注减值风险'),
    'current_assets_to_assets_pct': (NEUTRAL, 'operations', None, '流动资产 ÷ 总资产'),
    'equity_growth_pct': (NEUTRAL, 'growth', None, '权益同比；基期资不抵债不算增速'),
    'revenue_cagr_pct': (HIGHER, 'growth', None, '三年复合增速；开方为浮点近似，保留两位小数'),
    'parent_profit_cagr_pct': (HIGHER, 'growth', None, '三年复合增速；负利润不能开方，开方为浮点近似'),
    'asset_turnover': (HIGHER, 'operations', None, ''),
    'ar_and_notes': (NEUTRAL, 'operations', 'no_ar', '金额规模指标'),
    # 现金流质量
    'ocf_to_profit': (HIGHER, 'cash_flow', None, '大于 1 说明利润有现金支撑；金融企业经营现金流波动大，参考意义有限'),
    'free_cash_flow': (HIGHER, 'cash_flow', None, ''),
    'ocf_to_revenue_pct': (HIGHER, 'cash_flow', None, ''),
    # G1 扩充
    'pretax_margin_pct': (HIGHER, 'profitability', None, '营业利润未单独披露时可用它替代营业利润率'),
    'ebitda_margin_pct': (HIGHER, 'profitability', 'bank_interest', 'EBITDA 为近似口径：利润总额 + 利息费用 + 折旧摊销'),
    'effective_tax_rate_pct': (NEUTRAL, 'profitability', None, '税率高低受地区与税收政策影响，不直接代表经营好坏'),
    'interest_coverage': (HIGHER, 'solvency', 'bank_interest', '倍数越高，利息负担越轻'),
    'interest_bearing_debt_ratio_pct': (LOWER, 'solvency', 'nonfin_debt', '有息负债越低，财务风险越小'),
    'debt_to_equity': (LOWER, 'solvency', 'nonfin_debt', ''),
    'goodwill_to_equity_pct': (LOWER, 'solvency', None, '商誉占净资产比例高，未来减值对利润的冲击风险大'),
    'dividend_payout_pct': (NEUTRAL, 'shareholder', None, '分红率高低取决于成长阶段与资本需求，不直接代表好坏'),
    'shareholder_return_pct': (NEUTRAL, 'shareholder', None, ''),
    'capex_intensity_pct': (NEUTRAL, 'cash_flow', None, '资本开支强度反映投入阶段，高低需结合行业判断'),
    'net_interest_margin_pct': (HIGHER, 'profitability', 'bank_only', '以总资产近似生息资产，数值低于银行自行披露的净息差'),
    'loan_to_deposit_pct': (NEUTRAL, 'solvency', 'bank_only', '存贷比过高流动性偏紧，过低资金运用不足'),
    'cost_income_ratio_pct': (LOWER, 'profitability', 'bank_only', '成本收入比越低，经营效率越高'),
    'credit_cost_pct': (LOWER, 'solvency', 'bank_only', '信用成本越高，说明贷款损失计提越多'),
    'noninterest_income_share_pct': (NEUTRAL, 'profitability', 'bank_only', '占比高说明收入结构更多元，对利率变化不那么敏感'),
    'deposits_growth_pct': (HIGHER, 'growth', 'bank_only', ''),
    'loans_growth_pct': (NEUTRAL, 'growth', 'bank_only', '贷款扩张快不必然是好事，需结合信用成本看'),
}

# 原始字段：方向中性（规模类），按报表项目归维度
_RAW_SPEC: dict[str, tuple[str, str | None]] = {
    'cash': ('solvency', None),
    'notes_receivable': ('operations', 'no_ar'),
    'ar': ('operations', 'no_ar'),
    'inventory': ('operations', 'no_inventory'),
    'current_assets': ('solvency', 'no_current'),
    'fixed_assets': ('scale', None),
    'assets': ('scale', None),
    'ap': ('operations', 'no_ar'),
    'current_liabilities': ('solvency', 'no_current'),
    'total_liabilities': ('solvency', None),
    'total_equity': ('scale', None),
    'parent_equity': ('scale', None),
    'revenue': ('scale', None),
    'cost_of_revenue': ('profitability', 'no_cost'),
    'sales_expense': ('profitability', 'no_expense_split'),
    'admin_expense': ('profitability', 'no_expense_split'),
    'rd_expense': ('profitability', 'no_expense_split'),
    'sga_expense': ('profitability', 'no_expense_split'),
    'pretax_income': ('scale', None),
    'income_tax': ('profitability', None),
    'depreciation_amortization': ('cash_flow', None),
    'goodwill': ('solvency', None),
    'intangible_assets': ('scale', None),
    'short_term_debt': ('solvency', None),
    'long_term_debt': ('solvency', None),
    'dividends_paid': ('shareholder', None),
    'share_repurchase': ('shareholder', None),
    'retained_earnings': ('scale', None),
    'deposits': ('scale', 'bank_only'),
    'loans': ('scale', 'bank_only'),
    'net_interest_income': ('profitability', 'bank_only'),
    'credit_loss_provision': ('solvency', 'bank_only'),
    'noninterest_expense': ('profitability', 'bank_only'),
    'noninterest_income': ('profitability', 'bank_only'),
    'finance_expense': ('profitability', None),
    'operating_profit': ('profitability', None),
    'profit': ('scale', None),
    'parent_profit': ('scale', None),
    'operating_cash_flow': ('cash_flow', None),
    'cash_for_long_term_assets': ('cash_flow', None),
}

# 金融业替代指标（按不适用原因）
_FIN_ALTERNATIVES = {
    'no_cost': ['net_margin', 'roa', 'roe'],
    'no_current': ['debt_to_assets'],
    'no_inventory': ['asset_turnover'],
    'no_ar': ['asset_turnover', 'revenue_growth_pct'],
    'no_expense_split': ['net_margin', 'roa'],
    'nonfin_debt': ['debt_to_assets', 'loan_to_deposit_pct'],
    'bank_interest': ['pretax_margin_pct', 'net_interest_margin_pct'],
    'bank_only': ['roa', 'net_margin', 'debt_to_assets'],
}


def _build() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for mid, entry in INDICATOR_DICTIONARY.items():
        if entry.get('kind') == 'raw':
            dim, na = _RAW_SPEC.get(mid, ('scale', None))
            direction, note = NEUTRAL, ''
        else:
            if mid not in _SPEC:
                raise AssertionError(f'语义层缺少指标 {mid} 的方向与维度定义')
            direction, dim, na, note = _SPEC[mid]
        templates = list(_GENERAL)
        na_reasons: dict[str, str] = {}
        if na:
            na_reasons = dict(_FIN_NA[na])
            templates = [t for t in _GENERAL if t not in na_reasons]
        colloquial = sorted(p for p, m in COLLOQUIAL_METRIC_PHRASES.items() if m == mid)
        out[mid] = {
            'metric_id': mid,
            'zh_name': entry['zh_name'],
            'kind': entry.get('kind'),
            'unit': entry.get('unit'),
            'direction': direction,
            'direction_zh': DIRECTION_ZH[direction],
            'dimension': dim,
            'dimension_zh': DIMENSIONS[dim]['zh'],
            'templates': templates,
            'not_applicable': na_reasons,
            'fin_alternatives': list(_FIN_ALTERNATIVES.get(na or '', [])),
            'synonyms': list(dict.fromkeys([entry['zh_name'], *entry.get('aliases', [])])),
            'colloquial': colloquial,
            'window_offsets': list(entry.get('window_offsets') or [0]),
            'note': note,
        }
    return out


SEMANTICS: dict[str, dict[str, Any]] = _build()


def metric_semantics(metric_id: str) -> dict[str, Any]:
    canon = canonical_metric_id(metric_id)
    if canon not in SEMANTICS:
        raise KeyError(f'未知指标: {metric_id}')
    return dict(SEMANTICS[canon])


def direction_of(metric_id: str) -> str:
    try:
        return SEMANTICS[canonical_metric_id(metric_id)]['direction']
    except KeyError:
        return NEUTRAL


def default_rank_order(metric_id: str) -> str:
    """排名默认方向：越低越好的指标从低到高排（第 1 名为最低值），其余从高到低。"""
    return 'asc' if direction_of(metric_id) == LOWER else 'desc'


def default_rank_note(metric_id: str) -> str | None:
    if direction_of(metric_id) != LOWER:
        return None
    zh = SEMANTICS[canonical_metric_id(metric_id)]['zh_name']
    return f'{zh}越低越好，默认从低到高排名（第 1 名为最低值）'


def normalize_template(template: Any) -> str:
    t = str(template or '').strip().lower()
    return t if t in TEMPLATES else 'general'


def applicability(metric_id: str, template: Any) -> dict[str, Any]:
    """指标在某报表模板下是否适用；不适用时给出原因与替代指标。"""
    tmpl = normalize_template(template)
    canon = canonical_metric_id(metric_id)
    sem = SEMANTICS.get(canon)
    if sem is None or tmpl in sem['templates']:
        return {'ok': True, 'metric_id': canon, 'template': tmpl}
    alts = [a for a in sem['fin_alternatives'] if a != canon and tmpl in SEMANTICS[a]['templates']]
    return {
        'ok': False,
        'metric_id': canon,
        'zh_name': sem['zh_name'],
        'template': tmpl,
        'template_zh': TEMPLATE_ZH[tmpl],
        'reason': sem['not_applicable'].get(tmpl) or f'{sem["zh_name"]}不适用于{TEMPLATE_ZH[tmpl]}',
        'alternatives': alts,
        'alternatives_zh': [SEMANTICS[a]['zh_name'] for a in alts],
    }


def not_applicable_message(check: dict[str, Any]) -> str:
    msg = f'{check["zh_name"]}不适用于{check["template_zh"]}：{check["reason"]}。'
    if check.get('alternatives_zh'):
        msg += '可改看：' + '、'.join(check['alternatives_zh']) + '。'
    return msg


def resolve_dimension(text: str, template: Any = 'general') -> dict[str, Any] | None:
    """维度说法（如“赚钱能力”）→ 该维度在当前模板下适用的代表指标。"""
    low = (text or '').lower()
    best: tuple[int, str, str] | None = None
    for dim, spec in DIMENSIONS.items():
        for phrase in spec['phrases']:
            pos = low.find(phrase.lower())
            if pos >= 0 and (best is None or len(phrase) > len(best[2])):
                best = (pos, dim, phrase)
    if best is None:
        return None
    _, dim, phrase = best
    tmpl = normalize_template(template)
    metrics = [m for m in DIMENSIONS[dim]['primary'] if tmpl in SEMANTICS[m]['templates']]
    if not metrics:
        return None
    names = '、'.join(SEMANTICS[m]['zh_name'] for m in metrics[:3])  # 与单公司查询实际使用的前三项一致
    return {
        'dimension': dim,
        'dimension_zh': DIMENSIONS[dim]['zh'],
        'phrase': phrase,
        'metrics': metrics,
        'note': f'将“{phrase}”理解为{DIMENSIONS[dim]["zh"]}，查看{names}',
        'primary_note': f'将“{phrase}”默认理解为{SEMANTICS[metrics[0]]["zh_name"]}（{DIMENSIONS[dim]["zh"]}），可改用'
        + '、'.join(SEMANTICS[m]['zh_name'] for m in metrics[1:3]),
    }


def plan_metric_ids(plan: dict | None) -> list[str]:
    """计划中引用的全部指标（含筛选条件、排序、分组与结果指标）。"""
    if not isinstance(plan, dict):
        return []
    ids: list[str] = []

    def add(v: Any) -> None:
        if isinstance(v, str) and v:
            ids.append(canonical_metric_id(v))

    add(plan.get('metric'))
    for m in plan.get('metrics') or []:
        add(m)
    for c in plan.get('conditions') or []:
        if isinstance(c, dict):
            add(c.get('metric'))
    for key in ('sort_by', 'group_by', 'outcome'):
        v = plan.get(key)
        if isinstance(v, dict):
            add(v.get('metric'))
    return list(dict.fromkeys(ids))


def model_dictionary_hints(template: Any) -> dict[str, dict[str, Any]]:
    """给模型解析用的语义摘要（方向、维度、适用性、口语说法）。"""
    tmpl = normalize_template(template)
    out: dict[str, dict[str, Any]] = {}
    for mid, sem in SEMANTICS.items():
        hint: dict[str, Any] = {
            'direction': sem['direction'],
            'dimension': sem['dimension'],
            'applicable': tmpl in sem['templates'],
        }
        if not hint['applicable']:
            hint['not_applicable_reason'] = sem['not_applicable'].get(tmpl)
        if sem['colloquial']:
            hint['colloquial'] = sem['colloquial']
        out[mid] = hint
    return out
