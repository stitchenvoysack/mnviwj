# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Canonical 40-field registry, amount normalization, and mapping checks."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

STANDARD_FIELDS = ('ar', 'revenue', 'assets', 'profit')
# 金额单位。USD 为美股样本的原币单位，不做汇率换算；币种记录在快照元数据中。
UNIT_MULTIPLIERS = {'原币': Decimal('1'), '元': Decimal('1'), '万元': Decimal('10000'), 'USD': Decimal('1'),
                    'JPY': Decimal('1'), 'KRW': Decimal('1'), 'GBP': Decimal('1'),
                    '美元': Decimal('1'), '日元': Decimal('1'), '韩元': Decimal('1'), '英镑': Decimal('1')}  # 原币，不换算
_MARKETS = ('SH', 'SZ', 'BJ')


def _spec(
    field_id: str,
    zh_name: str,
    *,
    statement: str,
    timing: str,
    api_endpoint: str,
    api_col: str,
    sign_rule: str,
    missing_rule: str,
    is_core: bool,
) -> dict:
    return {
        'field_id': field_id,
        'zh_name': zh_name,
        'statement': statement,
        'scope': '合并报表',
        'timing': timing,
        'unit': '元',
        'api_endpoint': api_endpoint,
        'api_col': api_col,
        'sign_rule': sign_rule,
        'missing_rule': missing_rule,
        'is_core': is_core,
        'verify_method': f'年报{statement}原文',
    }


FIELD_REGISTRY: dict[str, dict] = {
    'cash': _spec(
        'cash',
        '货币资金',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='MONETARYFUNDS',
        sign_rule='非负',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'notes_receivable': _spec(
        'notes_receivable',
        '应收票据',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='NOTE_RECE',
        sign_rule='非负',
        missing_rule='留空不填零（区分confirmed_zero/not_separately_reported/api_missing）',
        is_core=False,
    ),
    'ar': _spec(
        'ar',
        '应收账款',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='ACCOUNTS_RECE',
        sign_rule='非负（不与应收票据混用）',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'inventory': _spec(
        'inventory',
        '存货',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='INVENTORY',
        sign_rule='非负',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'current_assets': _spec(
        'current_assets',
        '流动资产合计',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='TOTAL_CURRENT_ASSETS',
        sign_rule='非负（<=总资产）',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'fixed_assets': _spec(
        'fixed_assets',
        '固定资产',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='FIXED_ASSET',
        sign_rule='非负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'assets': _spec(
        'assets',
        '总资产',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='TOTAL_ASSETS',
        sign_rule='资产类计算须严格>0',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'ap': _spec(
        'ap',
        '应付账款',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='ACCOUNTS_PAYABLE',
        sign_rule='非负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'current_liabilities': _spec(
        'current_liabilities',
        '流动负债合计',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='TOTAL_CURRENT_LIAB',
        sign_rule='非负',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'total_liabilities': _spec(
        'total_liabilities',
        '负债合计',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='TOTAL_LIABILITIES',
        sign_rule='非负',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'total_equity': _spec(
        'total_equity',
        '所有者权益合计',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='TOTAL_EQUITY',
        sign_rule='可正可负',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'parent_equity': _spec(
        'parent_equity',
        '归母所有者权益',
        statement='资产负债表',
        timing='期末余额',
        api_endpoint='stock_balance_sheet_by_yearly_em',
        api_col='TOTAL_PARENT_EQUITY',
        sign_rule='可正可负（不与所有者权益合计混用）',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'revenue': _spec(
        'revenue',
        '营业收入',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='OPERATE_INCOME',
        sign_rule='不与营业总收入混用',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'cost_of_revenue': _spec(
        'cost_of_revenue',
        '营业成本',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='OPERATE_COST',
        sign_rule='正数计成本',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'sales_expense': _spec(
        'sales_expense',
        '销售费用',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='SALE_EXPENSE',
        sign_rule='正数计费用',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'admin_expense': _spec(
        'admin_expense',
        '管理费用',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='MANAGE_EXPENSE',
        sign_rule='正数计费用',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'rd_expense': _spec(
        'rd_expense',
        '研发费用',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='RESEARCH_EXPENSE',
        sign_rule='正数计费用',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'finance_expense': _spec(
        'finance_expense',
        '财务费用',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='FINANCE_EXPENSE',
        sign_rule='净支出为正，净利息收入为负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'operating_profit': _spec(
        'operating_profit',
        '营业利润',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='OPERATE_PROFIT',
        sign_rule='可正可负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'profit': _spec(
        'profit',
        '净利润',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='NETPROFIT',
        sign_rule='合并净利润，不与归母净利润混用',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'parent_profit': _spec(
        'parent_profit',
        '归母净利润',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='stock_profit_sheet_by_yearly_em',
        api_col='PARENT_NETPROFIT',
        sign_rule='归母净利润，用于ROE与杜邦',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'operating_cash_flow': _spec(
        'operating_cash_flow',
        '经营活动现金流净额',
        statement='现金流量表',
        timing='年度期间值',
        api_endpoint='stock_cash_flow_sheet_by_yearly_em',
        api_col='NETCASH_OPERATE',
        sign_rule='净流入为正，净流出为负',
        missing_rule='留空不填零',
        is_core=True,
    ),
    'cash_for_long_term_assets': _spec(
        'cash_for_long_term_assets',
        '购建长期资产支付的现金',
        statement='现金流量表',
        timing='年度期间值',
        api_endpoint='stock_cash_flow_sheet_by_yearly_em',
        api_col='CONSTRUCT_LONG_ASSET',
        sign_rule='正数计现金流出',
        missing_rule='留空不填零',
        is_core=True,
    ),
    # G1-B：美国公司常把销售与管理费用合并披露为 SG&A。单列合计字段，避免拆分。
    'sga_expense': _spec(
        'sga_expense',
        '销售及管理费用合计',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='SGA_EXPENSE',
        sign_rule='正数计费用',
        missing_rule='留空不填零',
        is_core=False,
    ),
    # G1-A 扩充：税费、折旧摊销、商誉无形、有息负债、股东回报，以及银行专用科目
    'pretax_income': _spec(
        'pretax_income',
        '利润总额（税前利润）',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='PRETAX_INCOME',
        sign_rule='亏损为负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'income_tax': _spec(
        'income_tax',
        '所得税费用',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='INCOME_TAX',
        sign_rule='费用为正，税收收益为负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'depreciation_amortization': _spec(
        'depreciation_amortization',
        '折旧与摊销',
        statement='现金流量表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='DEPRECIATION_AMORTIZATION',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'goodwill': _spec(
        'goodwill',
        '商誉',
        statement='资产负债表',
        timing='期末时点值',
        api_endpoint='edgar_companyfacts',
        api_col='GOODWILL',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'intangible_assets': _spec(
        'intangible_assets',
        '无形资产（不含商誉）',
        statement='资产负债表',
        timing='期末时点值',
        api_endpoint='edgar_companyfacts',
        api_col='INTANGIBLE_ASSETS',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'short_term_debt': _spec(
        'short_term_debt',
        '短期借款及一年内到期的长期借款',
        statement='资产负债表',
        timing='期末时点值',
        api_endpoint='edgar_companyfacts',
        api_col='SHORT_TERM_DEBT',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'long_term_debt': _spec(
        'long_term_debt',
        '长期借款（非流动部分）',
        statement='资产负债表',
        timing='期末时点值',
        api_endpoint='edgar_companyfacts',
        api_col='LONG_TERM_DEBT',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'dividends_paid': _spec(
        'dividends_paid',
        '分配股利支付的现金',
        statement='现金流量表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='DIVIDENDS_PAID',
        sign_rule='正数计现金流出',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'share_repurchase': _spec(
        'share_repurchase',
        '回购股份支付的现金',
        statement='现金流量表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='SHARE_REPURCHASE',
        sign_rule='正数计现金流出',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'retained_earnings': _spec(
        'retained_earnings',
        '未分配利润（留存收益）',
        statement='资产负债表',
        timing='期末时点值',
        api_endpoint='edgar_companyfacts',
        api_col='RETAINED_EARNINGS',
        sign_rule='累计亏损为负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'deposits': _spec(
        'deposits',
        '吸收存款',
        statement='资产负债表',
        timing='期末时点值',
        api_endpoint='edgar_companyfacts',
        api_col='DEPOSITS',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'loans': _spec(
        'loans',
        '发放贷款及垫款净额',
        statement='资产负债表',
        timing='期末时点值',
        api_endpoint='edgar_companyfacts',
        api_col='LOANS',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'net_interest_income': _spec(
        'net_interest_income',
        '净利息收入',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='NET_INTEREST_INCOME',
        sign_rule='净收入为正',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'credit_loss_provision': _spec(
        'credit_loss_provision',
        '信用减值损失（贷款拨备计提）',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='CREDIT_LOSS_PROVISION',
        sign_rule='计提为正，转回为负',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'noninterest_expense': _spec(
        'noninterest_expense',
        '非利息支出',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='NONINTEREST_EXPENSE',
        sign_rule='正数计',
        missing_rule='留空不填零',
        is_core=False,
    ),
    'noninterest_income': _spec(
        'noninterest_income',
        '非利息收入',
        statement='利润表',
        timing='年度期间值',
        api_endpoint='edgar_companyfacts',
        api_col='NONINTEREST_INCOME',
        sign_rule='净收入为正',
        missing_rule='留空不填零',
        is_core=False,
    ),
}

ALL_REGISTERED_FIELDS = tuple(FIELD_REGISTRY.keys())
CORE_FIELDS = tuple(fid for fid, spec in FIELD_REGISTRY.items() if spec['is_core'])
OPTIONAL_FIELDS = tuple(fid for fid, spec in FIELD_REGISTRY.items() if not spec['is_core'])


def is_registered_field(field_id: str) -> bool:
    return field_id in FIELD_REGISTRY


def validate_mapping(mapping):
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError('口径映射必须为非空对象')
    required = {fid: FIELD_REGISTRY[fid]['api_col'] for fid in STANDARD_FIELDS}
    errors = [
        f'{k}: 需要 {v}，得到 {mapping.get(k)}'
        for k, v in required.items()
        if mapping.get(k) != v
    ]
    for k, v in mapping.items():
        if k in FIELD_REGISTRY and k not in required:
            expected_col = FIELD_REGISTRY[k]['api_col']
            if v != expected_col:
                errors.append(f'{k}: 需要 {expected_col}，得到 {v}')
    if errors:
        raise ValueError('口径不匹配。' + ' / '.join(errors))
    return True


def normalize_stock_code(code: str, market: str | None = None) -> tuple[str, str, str]:
    """Normalize stock code while preserving leading zeros, returning (market, code, company_id)."""
    raw = str(code).strip()
    if not raw:
        raise ValueError('证券代码不能为空')

    detected_market = market.strip().upper() if market else None
    upper = raw.upper()
    if len(upper) > 2 and upper[:2] in _MARKETS and upper[2:].isdigit():
        detected_market = detected_market or upper[:2]
        raw = raw[2:]
    elif upper.endswith('.US') and len(upper) > 3:
        # 美股：交易代码 + '.US'，例如 LLY.US、BRK-B.US
        detected_market = detected_market or 'US'
        raw = raw[:-3]
    elif '.' in upper:
        head, tail = upper.split('.', 1)
        if tail in _MARKETS and head.isdigit():
            detected_market = detected_market or tail
            raw = raw.split('.', 1)[0]

    if not detected_market:
        if len(raw) == 6 and raw.isdigit():
            if raw.startswith('6'):
                detected_market = 'SH'
            elif raw.startswith(('0', '3')):
                detected_market = 'SZ'
            elif raw.startswith(('4', '8', '92')):
                detected_market = 'BJ'
            else:
                detected_market = 'CN'
        else:
            detected_market = 'SIM'

    return detected_market, raw, f'{detected_market}:{raw}'


def parse_decimal_amount(raw: str, field: str, row_num: int) -> Decimal | None:
    """Parse a plain numeric string without commas, percent signs, or NA tokens."""
    text = str(raw).strip()
    if not text:
        return None
    if '%' in text or ',' in text or text.upper() in {'NA', 'N/A', 'NULL', 'NONE', 'NAN', 'INF', '-INF'}:
        raise ValueError(
            f'第 {row_num} 行 {field} 列的值“{text}”格式非法（不是数字）；请去掉千分位逗号、百分号或 NA，缺失请留空'
        )
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(
            f'第 {row_num} 行 {field} 列的值“{text}”格式非法（不是数字）；请去掉千分位逗号、百分号或 NA，缺失请留空'
        ) from None
    if not value.is_finite():
        raise ValueError(f'第 {row_num} 行 {field} 列存在非有限值')
    return value


def to_yuan(value: Decimal | None, unit: str) -> Decimal | None:
    """按声明倍率换算到基础货币单位；保留有效精度，不做汇率换算或提前舍入。"""
    if value is None:
        return None
    if unit not in UNIT_MULTIPLIERS:
        raise ValueError(f'无法识别的金额单位: {unit}')
    return value * UNIT_MULTIPLIERS[unit]
