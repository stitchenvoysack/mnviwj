# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""D-02 选样漏斗：从初始集合到最终入选的逐层排除、对账与偏差说明。"""
from __future__ import annotations

from typing import Any

# 各数据源的排除层级（按构建时的判定顺序）
_EDGAR_STAGES = [
    ('no_ticker', '没有交易代码（未上市、已退市或仅发债）'),
    ('below_size', '规模不足（最近一年营收低于 1 亿美元；金融业为总资产低于 10 亿美元）'),
    ('over_cap', '超过单次导入上限'),
    ('no_10k', '没有原始 10-K'),
    ('incomplete_10k', '窗口内有年份缺少原始 10-K（如中途上市、退市、被并购或只交 20-F）'),
    ('no_xbrl', '没有可用的 XBRL 财务数据'),
    ('core_fields_missing', '营业收入或总资产有年份未披露'),
]
_CN_STAGES = [
    ('beijing_exchange', '北交所股票'),
    ('b_share', 'B 股'),
    ('not_in_csrc_industry', '截止日的证监会（协会）行业分类不是目标行业'),
    ('st', 'ST / *ST 风险警示公司'),
    ('listed_too_late', '上市不满 5 年'),
    ('fetch_failed', '读取失败（代码不存在或网络错误）'),
    ('incomplete_years', '窗口内有年份缺少年报'),
    ('template_mismatch', '报表格式与组合不一致（如银行与一般企业混在一起）'),
]


def selection_funnel(key: str, meta: dict | None) -> dict[str, Any]:
    """返回 {stages, initial, final, reconciled, notes, uses_later_info}；内置样本返回固定说明。"""
    meta = meta or {}
    s = meta.get('exclusions_summary') or {}
    if not s:
        return {'available': False, 'notes': ['内置样本：选样过程未随数据记录，按样本说明使用。']}
    by_reason = dict(s.get('by_reason') or {})
    initial = int(s.get('listed_count') or 0)
    final = int(s.get('member_count') or 0)
    stages_def = _CN_STAGES if key.startswith('cn_') else _EDGAR_STAGES
    if meta.get('panel_mode') == 'unbalanced':
        labels = {'incomplete_10k': '所选期间没有原始 10-K', 'core_fields_missing': '所选期间无可用财务字段',
                  'incomplete_years': '所选期间有年报的年份不足要求'}
        stages_def = [(k, labels.get(k, v)) for k, v in stages_def]
    stages, remaining = [], initial
    for code, zh in stages_def:
        n = int(by_reason.pop(code, 0))
        if not n:
            continue
        stages.append({'code': code, 'zh': zh, 'count_in': remaining, 'excluded': n, 'count_out': remaining - n})
        remaining -= n
    for code, n in by_reason.items():  # 未登记的排除原因也要计入，保证对账
        stages.append({'code': code, 'zh': code, 'count_in': remaining, 'excluded': int(n), 'count_out': remaining - int(n)})
        remaining -= int(n)
    years = meta.get('report_periods') or []
    if key.startswith('cn_') and meta.get('csrc_code'):
        initial_zh = f'东方财富细分行业候选池中的 {initial} 只股票'
        notes = [f"行业按 {meta.get('industry_version')} 的分类记录判断，期间改过行业的公司按截止日行业计。",
                 '名单按截止日仍上市且满 5 年的公司确定，早年退市或被并购的公司不在其中，比较历史年份时存在幸存者偏差。',
                 '保留部分年度缺年报的公司（至少 5 年），逐年有效公司数取决于查询年份和指标。']
        later = True
    elif key.startswith('cn_'):
        initial_zh = f'用户输入的 {initial} 个代码'
        notes = ['样本由用户指定，只代表这几家公司，不代表行业全体。',
                 f'要求 {years[0]}–{years[-1]} 每年都有年报：期间上市或退市的公司不会入选。' if years else '']
        later = bool(years)
    else:
        initial_zh = f'SEC 当前行业代码下申报过 10-K 的 {initial} 家申报者'
        notes = [
            '行业归属按公司现在的 SIC 代码判断，历史上改过行业的公司按现行业计。',
            '规模门槛按最近一年（2025 或 2024）的数据判断，并要求每年都有原始 10-K：样本是“现在仍在、并持续申报的公司”，'
            '早年已退市、被并购或后来才上市的公司不在其中。比较历史年份时，不能把它当作当年的全行业（存在幸存者偏差）。',
            '各指标的同业统计只用该指标能计算的公司，有效家数见每个分析结果。',
        ]
        if meta.get('panel_mode') == 'unbalanced':
            notes[1] = '按近期规模和当前行业选样，存在幸存者偏差。保留部分年度缺失的公司，逐年有效数取决于查询指标。'
        later = True
    if meta.get('frozen_roster'):
        initial_zh = f'原快照的 {initial} 家公司'
        notes[1] = '固定原样本名单回看历史，存在幸存者偏差。各年有效公司数取决于查询指标。'
    return {
        'available': True,
        'initial': initial, 'initial_zh': initial_zh,
        'stages': stages,
        'final': final,
        'reconciled': remaining == final,
        'uses_later_info': later,
        'notes': [n for n in notes if n],
    }
