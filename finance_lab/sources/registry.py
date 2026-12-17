# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B6-0：来源登记。

每个来源说明原始发布方、传输渠道、适配器版本、支持的市场与报表、限额、授权和再分发范围。
``upstream`` 是原始发布链：同一上游的两个接口只算一致性检查，不算两份独立证据。

研究与复算只读本地冻结快照，这里的信息只用于取数、对账和导出时按授权过滤。
"""
from __future__ import annotations

from typing import Any


# 早期披露记录里的来源名（B4 试点写作 'SEC'）与登记编号的对应；记录本身保持原样以免改变复算输入
LEGACY_SOURCE_IDS = {'SEC': 'sec_companyfacts'}

SOURCES: dict[str, dict[str, Any]] = {
    'sec_companyfacts': {
        'name': 'SEC XBRL Company Facts',
        'publisher': 'SEC EDGAR（公司向 SEC 报送的 10-K/10-Q XBRL）',
        'upstream': 'sec_edgar_filing',
        'channel': 'data.sec.gov/api/xbrl/companyfacts',
        'adapter': 'finance_lab.sources.edgar.quarters@1',
        'markets': ['us'],
        'statements': ['income', 'balance', 'cashflow'],
        'reports': ['10-K', '10-Q'],
        'rate_limit': 'SEC 公平访问：每秒不超过 10 次，须带联系方式（取自本机 .env）',
        'license': '美国政府公开数据',
        'redistribution': 'allowed',
        'locator': '申报编号（accession）+ XBRL 标签',
        'history': '每份申报单独保留，可按申报日取历史版本',
        'status': 'active',
    },
    'sec_filing': {
        'name': 'SEC 申报原文',
        'publisher': 'SEC EDGAR',
        'upstream': 'sec_edgar_filing',
        'channel': 'www.sec.gov/Archives/edgar/data',
        'adapter': 'finance_lab.filing_evidence@1',
        'markets': ['us'],
        'statements': ['text'],
        'reports': ['10-K', '10-Q'],
        'rate_limit': '同上',
        'license': '美国政府公开数据',
        'redistribution': 'allowed',
        'locator': '申报编号 + 段落位置',
        'history': '原文不可变',
        'status': 'active',
    },
    'em_report': {
        'name': '东方财富数据中心·按报告期三大表',
        'publisher': '沪深北交易所上市公司定期报告（经东方财富整理）',
        'upstream': 'cn_periodic_report',
        'channel': 'AKShare stock_{profit,balance,cash_flow}_sheet_by_report_em',
        'adapter': 'finance_lab.sources.cn.quarters@1',
        'markets': ['cn'],
        'statements': ['income', 'balance', 'cashflow'],
        'reports': ['一季报', '中报', '三季报', '年报'],
        'rate_limit': '本地自限：每次请求间隔不少于 0.6 秒',
        'license': '公开定期报告数据，经第三方整理，仅供研究使用',
        'redistribution': 'restricted',  # 分享包只带标准化数值与定位，不附原始返回
        'locator': '证券代码 + 报告期 + 报表 + 列名（无公告编号）',
        'history': '只提供当前版本；UPDATE_DATE 晚于公告日时可能已按后续报告调整，历史原值无法从该接口取得',
        'status': 'active',
    },
    'em_quarterly': {
        'name': '东方财富数据中心·单季度利润表与现金流量表',
        'publisher': '沪深北交易所上市公司定期报告（经东方财富整理）',
        'upstream': 'cn_periodic_report',
        'channel': 'AKShare stock_{profit,cash_flow}_sheet_by_quarterly_em',
        'adapter': 'finance_lab.sources.cn.quarters@1',
        'markets': ['cn'],
        'statements': ['income', 'cashflow'],
        'reports': ['单季'],
        'rate_limit': '同上',
        'license': '同上',
        'redistribution': 'restricted',
        'locator': '证券代码 + 报告期 + 列名',
        'history': '只提供当前版本；单季值由东方财富整理，不是独立披露',
        'status': 'active',
    },
    'em_yearly': {
        'name': '东方财富数据中心·年报三大表',
        'publisher': '沪深北交易所上市公司年报（经东方财富整理）',
        'upstream': 'cn_periodic_report',
        'channel': 'AKShare stock_*_sheet_by_yearly_em',
        'adapter': 'finance_lab.sources.cn.build@1',
        'markets': ['cn'],
        'statements': ['income', 'balance', 'cashflow'],
        'reports': ['年报'],
        'rate_limit': '同上',
        'license': '同上',
        'redistribution': 'restricted',
        'locator': '证券代码 + 报告期 + 列名',
        'history': '只提供当前版本',
        'status': 'active',
    },
    'cninfo': {
        'name': '巨潮资讯公告原文',
        'publisher': '沪深北交易所上市公司公告',
        'upstream': 'cn_periodic_report',
        'channel': 'www.cninfo.com.cn',
        'adapter': None,
        'markets': ['cn'],
        'statements': ['text'],
        'reports': ['一季报', '中报', '三季报', '年报', '更正公告'],
        'rate_limit': '未评估',
        'license': '未评估',
        'redistribution': 'unknown',
        'locator': '公告编号',
        'history': '更正公告单独发布',
        'status': 'candidate',  # 尚未接入，见 B6-3
    },
    # ---- B7：海外来源。授权与再分发核实前一律记 unknown，导出包不带其原始返回 ----
    'edinet_api': {
        'name': 'EDINET API v2',
        'publisher': '日本金融厅 EDINET（有价证券报告书、半期报告书、2024 年 3 月前的四半期报告书）',
        'upstream': 'jp_statutory_filing',
        'channel': 'api.edinet-fsa.go.jp/api/v2',
        'adapter': 'finance_lab.sources.jp',
        'markets': ['jp'],
        'statements': ['income', 'balance', 'cashflow'],
        'reports': ['有価証券報告書', '半期報告書', '四半期報告書'],
        'rate_limit': '未公布，按每秒 1 次自限；密钥为查询参数 Subscription-Key（取自本机 .env，记录前脱敏）',
        'license': '待核实（EDINET 利用规约）',
        'redistribution': 'unknown',
        'locator': '书类管理番号（docID）+ XBRL 元素',
        'history': '每份书类单独保留，订正报告书单独提交；书类一览可查范围滚动约 10 年（2026-12 实测），取到即存缓存',
        'status': 'active',
    },
    'jquants_api': {
        'name': 'J-Quants API（Free 计划）',
        'publisher': '日本交易所集团（东证决算短信）',
        'upstream': 'jp_tse_earnings_summary',
        'channel': 'api.jquants.com/v2',
        'adapter': 'finance_lab.sources.jp.quarters',
        'markets': ['jp'],
        'statements': ['summary'],
        'reports': ['決算短信（第一至第四季度）'],
        'rate_limit': 'Free 计划每分钟 5 次；数据延迟 12 周、只含约过去 2 年；密钥为请求头 x-api-key',
        'license': '待核实（J-Quants 利用规约）',
        'redistribution': 'unknown',
        'locator': '公告编号 + 公告日',
        'history': '更正决算短信单独公告',
        'status': 'active',
    },
    'opendart_api': {
        'name': 'OpenDART',
        'publisher': '韩国金融监督院 DART（事业报告书、半期报告书、分期报告书）',
        'upstream': 'kr_statutory_filing',
        'channel': 'opendart.fss.or.kr/api',
        'adapter': 'finance_lab.sources.kr',
        'markets': ['kr'],
        'statements': ['income', 'balance', 'cashflow'],
        'reports': ['사업보고서', '반기보고서', '분기보고서'],
        'rate_limit': '每日 20,000 次（待官方文档核对）；密钥为查询参数 crtfc_key（记录前脱敏）；财务数据 2015 年起（2026-12 实测）',
        'license': '待核实（OpenDART 利用条款）',
        'redistribution': 'unknown',
        'locator': '接收编号（rcept_no）+ 科目编码',
        'history': '更正报告单独接收，带原接收编号',
        'status': 'active',
    },
    'krx_kind_list': {
        'name': 'KRX KIND 上市公司名单',
        'publisher': '韩国交易所 KIND（上市公司名单：市场、业种、上市日、结算月）',
        'upstream': 'kr_exchange_listing',
        'channel': 'kind.krx.co.kr/corpgeneral/corpList.do',
        'adapter': 'scripts/build_kr_industry.py',
        'markets': ['kr'],
        'statements': [],
        'reports': ['상장법인목록'],
        'rate_limit': '一次下载全部名单',
        'license': '待核实（KRX 利用条款）',
        'redistribution': 'unknown',
        'locator': '股票代码',
        'history': '只有当前名单，没有历史版本；下载日期即行业判断日',
        'status': 'active',
    },
    'companies_house_api': {
        'name': 'Companies House API',
        'publisher': '英国公司登记处（公司档案、申报记录、iXBRL 账目）',
        'upstream': 'uk_company_register',
        'channel': 'api.company-information.service.gov.uk',
        'adapter': None,
        'markets': ['uk'],
        'statements': ['register', 'accounts'],
        'reports': ['年度账目（AA）'],
        'rate_limit': '每 5 分钟 600 次；密钥为 HTTP Basic 用户名',
        'license': '待核实（公司登记信息多按开放政府许可发布）',
        'redistribution': 'unknown',
        'locator': '公司注册号 + 申报交易编号',
        'history': '每次申报单独保留；2026-12 实测 10 家上市公司近 3 年账目全为 PDF、6 家 SIC 只有 70100（总部活动），只用于主体、注册号与申报日',
        'status': 'candidate',
    },
    'fca_nsm': {
        'name': 'FCA 国家存储机制（NSM）',
        'publisher': '英国金融行为监管局（上市公司 ESEF 年报、半年报）',
        'upstream': 'uk_listed_disclosure',
        'channel': 'data.fca.org.uk',
        'adapter': None,
        'markets': ['uk'],
        'statements': ['income', 'balance', 'cashflow'],
        'reports': ['年度财务报告', '半年报'],
        'rate_limit': '未评估',
        'license': '未评估',
        'redistribution': 'unknown',
        'locator': 'NSM 公告编号',
        'history': '未评估',
        'status': 'candidate',  # B7-5：英国财务数据的原始发布方
    },
    'xbrl_filings_index': {
        'name': 'filings.xbrl.org（XBRL International ESEF 索引）',
        'publisher': '各国官方存储机制中的 ESEF 年报（英国为 FCA NSM）',
        'upstream': 'uk_listed_disclosure',  # 与 fca_nsm 同一发布链，不算独立来源
        'channel': 'filings.xbrl.org/api',
        'adapter': None,
        'markets': ['uk'],
        'statements': ['income', 'balance', 'cashflow'],
        'reports': ['ESEF 年度财务报告'],
        'rate_limit': '未公布，按每秒 1 次自限；无需密钥',
        'license': '待核实',
        'redistribution': 'unknown',
        'locator': 'LEI + 报告期末 + 申报包哈希',
        'history': '2026-12 实测：10 家主板上市公司均有 2021/2022 财年起的年报且带 xBRL-JSON；AIM 公司不要求 ESEF',
        'status': 'candidate',
    },
}

SOURCES['cninfo_table'] = dict(SOURCES['cninfo'], name='巨潮资讯·本地年报分季度表',
    adapter='finance_lab.sources.cn.originals@1', status='offline', reports=['年报'],
    statements=['income', 'cashflow'], locator='公告 URL、页码及文件 SHA-256',
    history='仅按已保存原文的公告日可用', license='本地核验，未确认再分发授权')
SOURCES['tushare_pro'] = dict(SOURCES['em_report'], name='Tushare Pro', channel='tushare.pro',
    adapter=None, status='candidate', rate_limit='按账号权限', license='待确认账号与授权范围',
    redistribution='unknown', history='尚未核验', locator='证券代码、报告期、公告日')

REDISTRIBUTION_ZH = {'allowed': '可随包分享', 'restricted': '只分享数值与定位', 'unknown': '授权未评估'}


def source(sid: str) -> dict[str, Any]:
    if sid not in SOURCES:
        raise KeyError(f'未登记的来源：{sid}')
    return SOURCES[sid]


def independent(sids) -> int:
    """独立来源数按原始发布链计：同一上游的多个接口只算一个。"""
    return len({source(s)['upstream'] for s in sids})


def public_view(sid: str) -> dict[str, Any]:
    """导出和页面可展示的登记信息（不含任何凭证）。"""
    s = source(sid)
    return {'id': sid, **{k: s[k] for k in ('name', 'publisher', 'channel', 'license', 'redistribution', 'history', 'status')},
            'redistribution_zh': REDISTRIBUTION_ZH[s['redistribution']]}
