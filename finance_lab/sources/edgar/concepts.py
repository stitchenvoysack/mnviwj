"""US-GAAP → canonical field mapping (G1-A 口径映射).

Each canonical field lists US-GAAP tags in priority order. The first tag reported for
the period wins; if none is reported, optional derivations are tried. Fields with no
honest US-GAAP equivalent are not forced: they are recorded as
``not_separately_reported`` with a note, so metrics that need them become
explicitly unavailable instead of silently wrong.
"""
from __future__ import annotations

from typing import Any

# kind: 'instant' (balance sheet) or 'flow' (income / cash-flow statement, ~1 year)
CONCEPTS: dict[str, dict[str, Any]] = {
    'cash': {
        'kind': 'instant',
        'tags': ['CashAndCashEquivalentsAtCarryingValue', 'Cash', 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents'],
        'notes': {'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents': '含受限现金'},
    },
    'notes_receivable': {
        'kind': 'instant',
        'tags': ['NotesReceivableNetCurrent'],
        'absent_note': '美国公司通常不单独披露应收票据',
    },
    'ar': {
        'kind': 'instant',
        'tags': [
            'AccountsReceivableNetCurrent',
            'ReceivablesNetCurrent',
            'AccountsAndOtherReceivablesNetCurrent',
            'AccountsNotesAndLoansReceivableNetCurrent',
        ],
        'notes': {
            'ReceivablesNetCurrent': '应收款项合计（可能含非贸易应收）',
            'AccountsAndOtherReceivablesNetCurrent': '含其他应收款',
            'AccountsNotesAndLoansReceivableNetCurrent': '含应收票据与贷款',
        },
    },
    'inventory': {'kind': 'instant', 'tags': ['InventoryNet']},
    'current_assets': {'kind': 'instant', 'tags': ['AssetsCurrent'], 'absent_note': '未区分流动与非流动（银行、保险常见）'},
    'fixed_assets': {
        'kind': 'instant',
        'tags': [
            'PropertyPlantAndEquipmentNet',
            'PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization',
            'PublicUtilitiesPropertyPlantAndEquipmentNet',
        ],
        'notes': {
            'PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization': '含融资租赁使用权资产',
        },
    },
    'assets': {'kind': 'instant', 'tags': ['Assets']},
    'ap': {
        'kind': 'instant',
        'tags': ['AccountsPayableCurrent', 'AccountsPayableTradeCurrent', 'AccountsPayableAndAccruedLiabilitiesCurrent'],
        'notes': {'AccountsPayableAndAccruedLiabilitiesCurrent': '含应计负债'},
    },
    'current_liabilities': {'kind': 'instant', 'tags': ['LiabilitiesCurrent'], 'absent_note': '未区分流动与非流动（银行、保险常见）'},
    'total_liabilities': {
        'kind': 'instant',
        'tags': ['Liabilities'],
        'derive': [
            {
                'formula': 'LiabilitiesAndStockholdersEquity - StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest',
                'plus': ['LiabilitiesAndStockholdersEquity'],
                'minus': ['StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'],
                'note': '未单独披露负债合计，按“负债和权益合计 − 权益合计”推算（可能含夹层权益）',
            },
            {
                'formula': 'LiabilitiesAndStockholdersEquity - StockholdersEquity',
                'plus': ['LiabilitiesAndStockholdersEquity'],
                'minus': ['StockholdersEquity'],
                'requires_absent': ['MinorityInterest'],
                'note': '未单独披露负债合计，按“负债和权益合计 − 股东权益”推算（无少数股东权益；可能含夹层权益）',
            },
        ],
    },
    'total_equity': {
        'kind': 'instant',
        'tags': ['StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'],
        'derive': [
            {
                'formula': 'StockholdersEquity + MinorityInterest',
                'plus': ['StockholdersEquity', 'MinorityInterest'],
                'minus': [],
                'note': '按“归母权益 + 少数股东权益”推算',
            },
            {
                'formula': 'StockholdersEquity',
                'plus': ['StockholdersEquity'],
                'minus': [],
                'requires_absent': ['MinorityInterest'],
                'note': '未披露少数股东权益，权益合计等于归母权益',
            },
        ],
    },
    'parent_equity': {
        'kind': 'instant',
        'tags': ['StockholdersEquity'],
        'derive': [
            {
                'formula': 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest - MinorityInterest',
                'plus': ['StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'],
                'minus': ['MinorityInterest'],
                'note': '按“权益合计 − 少数股东权益”推算',
            },
            {
                'formula': 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest',
                'plus': ['StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'],
                'minus': [],
                'requires_absent': ['MinorityInterest'],
                'note': '未披露少数股东权益，归母权益等于权益合计',
            },
        ],
    },
    'revenue': {
        'kind': 'flow',
        'tags': [
            'Revenues',
            'RevenueFromContractWithCustomerExcludingAssessedTax',
            'RevenueFromContractWithCustomerIncludingAssessedTax',
            'SalesRevenueNet',
            'RevenuesNetOfInterestExpense',
        ],
        'notes': {'RevenuesNetOfInterestExpense': '银行口径：扣除利息支出后的收入'},
    },
    'cost_of_revenue': {
        'kind': 'flow',
        'tags': [
            'CostOfRevenue',
            'CostOfGoodsAndServicesSold',
            'CostOfGoodsSold',
            'CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization',
        ],
        'notes': {'CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization': '不含折旧摊销'},
        'absent_note': '未单独披露营业成本',
        'derive': [
            {'formula': f'{rev} - GrossProfit', 'plus': [rev], 'minus': ['GrossProfit'],
             'note': '未单独披露营业成本，按“营业收入 − 毛利”推算'}
            for rev in ('Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'SalesRevenueNet')
        ],
    },
    'sales_expense': {
        'kind': 'flow',
        'tags': ['SellingAndMarketingExpense', 'SellingExpense'],
        'sga_note': True,
    },
    'admin_expense': {
        'kind': 'flow',
        'tags': ['GeneralAndAdministrativeExpense'],
        'sga_note': True,
    },
    'rd_expense': {
        'kind': 'flow',
        'tags': [
            'ResearchAndDevelopmentExpense',
            'ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost',
            'ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost',
        ],
        'notes': {
            'ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost': '不含收购的在研项目费用',
            'ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost': '不含收购的在研项目费用',
        },
    },
    'finance_expense': {
        'kind': 'flow',
        'tags': ['InterestExpense', 'InterestExpenseNonoperating', 'InterestExpenseDebt'],
        'all_note': '美国准则没有“财务费用”，此处为利息费用，未扣除利息收入',
    },
    'operating_profit': {'kind': 'flow', 'tags': ['OperatingIncomeLoss'], 'absent_note': '未单独披露营业利润'},
    'profit': {
        'kind': 'flow',
        'tags': ['ProfitLoss'],
        'absent_note': '披露了少数股东损益但未披露合并净利润',
        'derive': [
            {
                'formula': 'IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest + IncomeLossFromDiscontinuedOperationsNetOfTax',
                'plus': [
                    'IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest',
                    'IncomeLossFromDiscontinuedOperationsNetOfTax',
                ],
                'minus': [],
                'note': '按“持续经营净利润（含少数股东损益）+ 终止经营净利润”推算',
            },
            {
                'formula': 'IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest',
                'plus': ['IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest'],
                'minus': [],
                'requires_absent': [
                    'IncomeLossFromDiscontinuedOperationsNetOfTax',
                    'IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity',
                ],
                'note': '无终止经营，净利润等于持续经营净利润（含少数股东损益）',
            },
            {
                'formula': 'NetIncomeLoss + NetIncomeLossAttributableToNoncontrollingInterest',
                'plus': ['NetIncomeLoss', 'NetIncomeLossAttributableToNoncontrollingInterest'],
                'minus': [],
                'note': '按“归母净利润 + 少数股东损益”推算',
            },
            {
                'formula': 'NetIncomeLoss',
                'plus': ['NetIncomeLoss'],
                'minus': [],
                'requires_absent': ['NetIncomeLossAttributableToNoncontrollingInterest'],
                'note': '利润表未列示少数股东损益，净利润按归母净利润计',
            },
        ],
    },
    'parent_profit': {
        'kind': 'flow',
        'tags': ['NetIncomeLoss'],
        'derive': [
            {
                'formula': 'ProfitLoss - NetIncomeLossAttributableToNoncontrollingInterest',
                'plus': ['ProfitLoss'],
                'minus': ['NetIncomeLossAttributableToNoncontrollingInterest'],
                'note': '按“合并净利润 − 少数股东损益”推算',
            },
            {
                'formula': 'ProfitLoss',
                'plus': ['ProfitLoss'],
                'minus': [],
                'requires_absent': ['NetIncomeLossAttributableToNoncontrollingInterest'],
                'note': '利润表未列示少数股东损益，归母净利润等于合并净利润',
            },
        ],
    },
    'operating_cash_flow': {
        'kind': 'flow',
        'tags': ['NetCashProvidedByUsedInOperatingActivities', 'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations'],
        'notes': {'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations': '仅持续经营部分'},
    },
    'cash_for_long_term_assets': {
        'kind': 'flow',
        'tags': [
            'PaymentsToAcquirePropertyPlantAndEquipment',
            'PaymentsToAcquireProductiveAssets',
            'PaymentsToAcquireOtherPropertyPlantAndEquipment',
        ],
        'notes': {
            'PaymentsToAcquirePropertyPlantAndEquipment': '仅购建固定资产，不含无形资产',
            'PaymentsToAcquireOtherPropertyPlantAndEquipment': '公司以“其他固定资产购置”科目披露资本开支',
        },
    },
}

CONCEPTS['sga_expense'] = {
    'kind': 'flow',
    'tags': ['SellingGeneralAndAdministrativeExpense'],
    'derive': [
        {
            'formula': 'SellingAndMarketingExpense + GeneralAndAdministrativeExpense',
            'plus': ['SellingAndMarketingExpense', 'GeneralAndAdministrativeExpense'],
            'minus': [],
            'note': '按“销售费用 + 管理费用”合计',
        },
        {
            'formula': 'SellingExpense + GeneralAndAdministrativeExpense',
            'plus': ['SellingExpense', 'GeneralAndAdministrativeExpense'],
            'minus': [],
            'note': '按“销售费用 + 管理费用”合计',
        },
    ],
    'absent_note': '未披露销售及管理费用',
}

# G1-A 扩充字段
CONCEPTS.update({'pretax_income': {'kind': 'flow', 'tags': ['IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic'], 'notes': {'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments': '不含权益法投资收益', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic': '仅境内部分（公司未披露合计时）'}, 'all_note': '持续经营税前利润'}, 'income_tax': {'kind': 'flow', 'tags': ['IncomeTaxExpenseBenefit', 'IncomeTaxExpenseBenefitContinuingOperations']}, 'depreciation_amortization': {'kind': 'flow', 'tags': ['DepreciationDepletionAndAmortization', 'DepreciationAndAmortization', 'DepreciationAmortizationAndAccretionNet', 'DepreciationDepletionAndAmortizationPropertyPlantAndEquipment'], 'notes': {'DepreciationAmortizationAndAccretionNet': '含增值摊销', 'DepreciationDepletionAndAmortizationPropertyPlantAndEquipment': '仅固定资产部分'}, 'derive': [{'formula': 'Depreciation + AmortizationOfIntangibleAssets', 'plus': ['Depreciation', 'AmortizationOfIntangibleAssets'], 'minus': [], 'note': '按“折旧 + 无形资产摊销”合计'}, {'formula': 'Depreciation', 'plus': ['Depreciation'], 'minus': [], 'requires_absent': ['AmortizationOfIntangibleAssets'], 'note': '仅折旧（公司未以标准科目披露摊销）'}]}, 'goodwill': {'kind': 'instant', 'tags': ['Goodwill']}, 'intangible_assets': {'kind': 'instant', 'tags': ['IntangibleAssetsNetExcludingGoodwill', 'FiniteLivedIntangibleAssetsNet'], 'notes': {'FiniteLivedIntangibleAssetsNet': '仅有限寿命无形资产'}}, 'short_term_debt': {'kind': 'instant', 'tags': ['DebtCurrent', 'ShortTermBorrowingsAndCurrentPortionOfLongTermDebt'], 'derive': [{'formula': 'LongTermDebtCurrent + ShortTermBorrowings', 'plus': ['LongTermDebtCurrent', 'ShortTermBorrowings'], 'minus': [], 'note': '按“一年内到期长期借款 + 短期借款”合计'}, {'formula': 'LongTermDebtCurrent', 'plus': ['LongTermDebtCurrent'], 'minus': [], 'note': '未披露短期借款，按一年内到期长期借款计', 'requires_absent': ['ShortTermBorrowings', 'CommercialPaper']}, {'formula': 'ShortTermBorrowings', 'plus': ['ShortTermBorrowings'], 'minus': [], 'note': '未披露一年内到期长期借款，按短期借款计', 'requires_absent': ['LongTermDebtCurrent']}]}, 'long_term_debt': {'kind': 'instant', 'tags': ['LongTermDebtNoncurrent', 'LongTermDebtAndCapitalLeaseObligations', 'OtherLongTermDebtNoncurrent'], 'notes': {'LongTermDebtAndCapitalLeaseObligations': '含融资租赁负债'}, 'derive': [{'formula': 'LongTermDebt - LongTermDebtCurrent', 'plus': ['LongTermDebt'], 'minus': ['LongTermDebtCurrent'], 'note': '按“长期借款合计 − 一年内到期部分”推算'}, {'formula': 'LongTermDebt', 'plus': ['LongTermDebt'], 'minus': [], 'note': '未披露一年内到期部分，长期借款按合计计', 'requires_absent': ['LongTermDebtCurrent']}]}, 'dividends_paid': {'kind': 'flow', 'tags': ['PaymentsOfDividendsCommonStock', 'PaymentsOfDividends', 'PaymentsOfOrdinaryDividends', 'DividendsCommonStockCash'], 'notes': {'PaymentsOfDividends': '含优先股等全部股利', 'DividendsCommonStockCash': '宣告口径（非现金流量表口径）'}}, 'share_repurchase': {'kind': 'flow', 'tags': ['PaymentsForRepurchaseOfCommonStock', 'PaymentsForRepurchaseOfEquity'], 'notes': {'PaymentsForRepurchaseOfEquity': '含其他权益工具回购'}}, 'retained_earnings': {'kind': 'instant', 'tags': ['RetainedEarningsAccumulatedDeficit']}, 'deposits': {'kind': 'instant', 'tags': ['Deposits']}, 'loans': {'kind': 'instant', 'tags': ['LoansAndLeasesReceivableNetReportedAmount', 'FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss', 'LoansAndLeasesReceivableNetOfDeferredIncome', 'FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss'], 'notes': {'LoansAndLeasesReceivableNetOfDeferredIncome': '扣减拨备前的贷款总额', 'FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss': '扣减拨备前的贷款总额'}}, 'net_interest_income': {'kind': 'flow', 'tags': ['InterestIncomeExpenseNet']}, 'credit_loss_provision': {'kind': 'flow', 'tags': ['ProvisionForLoanLeaseAndOtherLosses', 'ProvisionForCreditLosses', 'ProvisionForLoanAndLeaseLosses', 'ProvisionForLoanLossesExpensed', 'FinancingReceivableExcludingAccruedInterestCreditLossExpenseReversal', 'FinancingReceivableCreditLossExpenseReversal'], 'notes': {'ProvisionForLoanLeaseAndOtherLosses': '含其他资产减值', 'ProvisionForCreditLosses': '含表外信用承诺等'}, 'derive': [{'formula': 'InterestIncomeExpenseNet - InterestIncomeExpenseAfterProvisionForLoanLoss', 'plus': ['InterestIncomeExpenseNet'], 'minus': ['InterestIncomeExpenseAfterProvisionForLoanLoss'], 'note': '按“净利息收入 − 拨备后净利息收入”推算'}]}, 'noninterest_expense': {'kind': 'flow', 'tags': ['NoninterestExpense']}})

CONCEPTS['noninterest_income'] = {'kind': 'flow', 'tags': ['NoninterestIncome']}

# 按报表模板覆盖的口径。银行的营业收入按“净利息收入 + 非利息收入”计（与 A 股银行营业收入口径一致）；
# 银行常用的 RevenueFromContractWithCustomer… 只含手续费等收入（不含利息），不能作营业收入。
TEMPLATE_CONCEPTS: dict[str, dict[str, dict[str, Any]]] = {
    'bank': {
        'revenue': {
            'kind': 'flow',
            'tags': [],
            'derive': [
                {'formula': 'InterestIncomeExpenseNet + NoninterestIncome', 'plus': ['InterestIncomeExpenseNet', 'NoninterestIncome'],
                 'minus': [], 'note': '银行营业收入 = 净利息收入 + 非利息收入'},
                {'formula': 'RevenuesNetOfInterestExpense', 'plus': ['RevenuesNetOfInterestExpense'], 'minus': [],
                 'note': '银行营业收入：扣除利息支出后的收入'},
                {'formula': 'Revenues', 'plus': ['Revenues'], 'minus': [],
                 'note': '未披露净利息收入或非利息收入，按 Revenues 科目计（口径可能含利息支出前收入）'},
            ],
            'absent_note': '未披露可用于计算银行营业收入的科目',
        },
    },
}

SGA_TAG = 'SellingGeneralAndAdministrativeExpense'
SGA_NOTE = '销售费用与管理费用合并披露为 SG&A，未单独披露'
