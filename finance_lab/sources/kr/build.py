# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B7-3：韩国上市公司年报样本（OpenDART 合并报表，KRW 原币）。

- 名单：KRX 上市公司名单（KIND 下载）中业种为目标 KSIC 行业的有价证券（KOSPI）与 KOSDAQ 公司；
  剔除 KONEX、截至 2025 年末上市不满 5 年、非 12 月结算、没有合并报表的公司。
- 取值：每个财年取该年事业报告（11011）合并报表（CFS）的当期数（thstrm_amount），不用后续年报的比较期数。
- 科目：按 OpenDART 标准科目编号（``ifrs_``/``ifrs-full_`` 前缀归一）匹配，编号缺失时按韩文科目名兜底，
  兜底与合计都写入 provenance。
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ...schema import ALL_REGISTERED_FIELDS
from ..base import FISCAL_YEAR_RULE, SourceError, _fmt
from ..sample_files import write_sample
from .client import NO_DATA, DartClient

KR_ROOT = ROOT / 'samples/kr'
ANNUAL = '11011'
STATEMENT_ORDER = {'IS': ('IS', 'CIS'), 'BS': ('BS',), 'CF': ('CF',)}

# field -> [(报表, [标准科目编号（去前缀）], [韩文科目名兜底], 说明)]；按顺序取第一组全部有值的
FIELD_MAP: dict[str, list[tuple[str, list[str], list[str], str | None]]] = {
    'cash': [('BS', ['CashAndCashEquivalents'], ['현금및현금성자산'], None)],
    'ar': [('BS', ['TradeAndOtherCurrentReceivables'], ['매출채권및기타채권', '매출채권 및 기타채권', '매출채권'], None),
           ('BS', ['ShortTermTradeReceivable'], [], None)],
    'inventory': [('BS', ['Inventories'], ['재고자산'], None)],
    'current_assets': [('BS', ['CurrentAssets'], ['유동자산'], None)],
    'fixed_assets': [('BS', ['PropertyPlantAndEquipment'], ['유형자산'], None)],
    'assets': [('BS', ['Assets'], ['자산총계'], None)],
    'ap': [('BS', ['TradeAndOtherCurrentPayables'], ['매입채무및기타채무', '매입채무 및 기타채무', '매입채무'], None),
           ('BS', ['ShortTermTradePayables'], [], None)],
    'current_liabilities': [('BS', ['CurrentLiabilities'], ['유동부채'], None)],
    'total_liabilities': [('BS', ['Liabilities'], ['부채총계'], None)],
    'total_equity': [('BS', ['Equity'], ['자본총계'], None)],
    'parent_equity': [('BS', ['EquityAttributableToOwnersOfParent'], ['지배기업소유주지분', '지배기업의 소유주에게 귀속되는 자본'], None)],
    'goodwill': [('BS', ['Goodwill'], ['영업권'], None)],
    'intangible_assets': [('BS', ['IntangibleAssetsOtherThanGoodwill'], ['무형자산'], None)],
    'retained_earnings': [('BS', ['RetainedEarnings'], ['이익잉여금'], None)],
    'short_term_debt': [('BS', ['ShortTermBorrowings'], ['단기차입금'], '仅短期借款')],
    'long_term_debt': [('BS', ['LongTermBorrowingsGross'], ['장기차입금'], '仅长期借款'),
                       ('BS', ['LongtermBorrowings'], [], '仅长期借款')],
    'revenue': [('IS', ['Revenue'], ['매출액', '수익(매출액)', '영업수익', '매출'], None)],
    'cost_of_revenue': [('IS', ['CostOfSales'], ['매출원가', '영업비용'], None)],
    'sga_expense': [('IS', ['TotalSellingGeneralAdministrativeExpenses', 'SellingGeneralAndAdministrativeExpense'],
                     ['판매비와관리비', '판매비와 관리비'], '판매비와관리비（销售及管理费用合计）')],
    'operating_profit': [('IS', ['OperatingIncomeLoss'], ['영업이익', '영업이익(손실)', '영업손실'], None)],
    'pretax_income': [('IS', ['ProfitLossBeforeTax'], ['법인세비용차감전순이익', '법인세비용차감전순이익(손실)'], None)],
    'income_tax': [('IS', ['IncomeTaxExpenseContinuingOperations'], ['법인세비용', '법인세비용(수익)'], None)],
    'profit': [('IS', ['ProfitLoss'], ['당기순이익', '당기순이익(손실)', '연결당기순이익'], None)],
    'parent_profit': [('IS', ['ProfitLossAttributableToOwnersOfParent'],
                       ['지배기업소유주지분', '지배기업의 소유주에게 귀속되는 당기순이익', '지배기업 소유주지분',
                        '지배기업소유주지분순이익'], None)],
    'operating_cash_flow': [('CF', ['CashFlowsFromUsedInOperatingActivities'], ['영업활동현금흐름', '영업활동으로 인한 현금흐름'], None)],
    'cash_for_long_term_assets': [('CF', ['PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities'],
                                   ['유형자산의 취득', '유형자산의취득'], '仅购置不动产、厂房和设备（按流出取正数）')],
    'dividends_paid': [('CF', ['DividendsPaidClassifiedAsFinancingActivities'], ['배당금의 지급', '배당금지급'], '按流出取正数')],
}
OUTFLOWS = {'cash_for_long_term_assets', 'dividends_paid'}
# 兜底按名称匹配时，parent_profit 必须出现在利润表净利润之后（韩文“지배기업소유주지분”同时用于资本项目）
AFTER_PROFIT = {'parent_profit'}


def norm_id(account_id: str) -> str:
    a = (account_id or '').strip()
    for p in ('ifrs-full_', 'ifrs_', 'dart_'):
        if a.startswith(p):
            return a[len(p):]
    return ''


def amount(v: Any) -> Decimal | None:
    s = str(v or '').replace(',', '').strip()
    if not s or s == '-':
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def pick(rows: list[dict], field: str, column: str = 'thstrm_amount') -> tuple[Decimal | None, dict | None]:
    """从一份报告的科目行中取字段值。返回 (值, 来源说明)。"""
    for sheet, tags, names, note in FIELD_MAP.get(field, []):
        sheets = STATEMENT_ORDER[sheet]
        for sj in sheets:
            cand = [r for r in rows if r.get('sj_div') == sj]
            if not cand:
                continue
            hit = next((r for r in cand if norm_id(r.get('account_id')) in tags), None)
            how = 'account_id'
            if hit is None and names:
                start = 0
                if field in AFTER_PROFIT:
                    idx = [i for i, r in enumerate(cand) if norm_id(r.get('account_id')) == 'ProfitLoss']
                    start = idx[0] + 1 if idx else len(cand)
                hit = next((r for r in cand[start:] if r.get('account_nm', '').replace(' ', '') in
                            {n.replace(' ', '') for n in names}), None)
                how = 'account_nm'
            if hit is None:
                continue
            v = amount(hit.get(column))
            if v is None:
                continue
            if field in OUTFLOWS:
                v = abs(v)
            return v, {'sj_div': sj, 'account_id': hit.get('account_id'), 'account_nm': hit.get('account_nm'),
                       'matched_by': how, 'column': column, 'note': note, 'rcept_no': hit.get('rcept_no')}
    return None, None


def load_names(market: str) -> dict[str, dict]:
    """组内维护的中文名对照（程序只读）：data/settings 下不存在时用 samples/names。"""
    p = ROOT / 'samples/names' / f'{market}.json'
    if not p.is_file():
        return {}
    return {str(k): v for k, v in json.loads(p.read_text(encoding='utf-8')).get('companies', {}).items()}


def build_kr_sample(key: str, spec: dict, candidates: list[dict], excluded: list[dict], *, years: tuple[int, ...],
                    client: DartClient, min_years: int = 5, listed_count: int | None = None,
                    out_root: Path | None = None, selection_rules: list[str] | None = None,
                    progress: Callable[[str, int, int, str], None] | None = None) -> dict[str, Any]:
    """candidates: [{stock_code, corp_code, name, name_en, market, list_date, ksic, industry}]"""
    names = load_names('kr')
    fields = list(ALL_REGISTERED_FIELDS)
    rows_out: list[list[str]] = []
    provenance: dict[str, dict] = {}
    value_states: dict[str, str] = {}
    periods: dict[str, dict] = {}
    members: list[dict] = []
    fetches: list[dict] = []
    excluded = list(excluded)
    say = progress or (lambda *a: None)
    for i, c in enumerate(candidates):
        got: dict[int, list[dict]] = {}
        missing = []
        for y in years:
            say('companies', i, len(candidates), f'读取 {c["name"]} 的事业报告（{y} 年）')
            try:
                data, meta = client.statements(c['corp_code'], y, ANNUAL, 'CFS')
            except SourceError as exc:
                if exc.code == 'offline_cache_miss':
                    missing.append(y)
                    continue
                raise
            fetches.append({k: meta.get(k) for k in ('endpoint', 'params', 'fetched_at', 'sha256', 'status')})
            if meta.get('status') == NO_DATA or not data.get('list'):
                missing.append(y)
                continue
            if any(r.get('currency') not in (None, '', 'KRW') for r in data['list']):
                missing.append(y)
                continue
            got[y] = data['list']
        if len(got) < min_years:
            excluded.append({'code': c['stock_code'], 'name': c['name'], 'reason': 'incomplete_years', 'missing_years': missing})
            continue
        code = c['stock_code']
        zh = (names.get(code) or {}).get('zh')
        display = zh or c['name']
        aliases = [a for a in dict.fromkeys([zh, c['name'], c.get('name_en'), *((names.get(code) or {}).get('aliases') or [])]) if a]
        periods[code] = {}
        for y, rows in sorted(got.items()):
            vals, prov = {}, {}
            for f in fields:
                v, src = pick(rows, f)
                vals[f] = v
                if v is None:
                    value_states[f'{code}|{y}|{f}'] = 'not_separately_reported'
                    prov[f] = {'state': 'not_separately_reported', 'note': 'OpenDART 合并报表中无对应科目或为空'}
                else:
                    prov[f] = {'value': _fmt(v), 'state': 'reported', **{k: x for k, x in src.items() if x is not None}}
            rcept = rows[0].get('rcept_no') or ''
            filed = f'{rcept[:4]}-{rcept[4:6]}-{rcept[6:8]}' if len(rcept) >= 8 else None
            periods[code][str(y)] = {'period_end': f'{y}-12-31', 'filed': filed, 'accn': rcept}
            rows_out.append([code, display, spec['label'], str(y), '', *[_fmt(vals[f]) for f in fields]])
            provenance.setdefault(code, {})[str(y)] = prov
        members.append({'code': code, 'name': display, 'name_ko': c['name'], 'name_en': c.get('name_en'),
                        'aliases': aliases, 'corp_code': c['corp_code'], 'market_segment': c['market'],
                        'list_date': c['list_date'], 'ksic': c.get('ksic'), 'industry_ko': c['industry'],
                        'missing_years': missing})
    if not members:
        raise SourceError('empty_sample', f'{key} 没有满足规则的公司', {'excluded': excluded})
    say('writing', len(candidates), len(candidates), '写入样本文件')
    rows_out.sort(key=lambda r: (r[0], int(r[3])))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(['code', 'name', 'industry', 'year', 'sub_industry', *fields])
    w.writerows(rows_out)
    reasons: dict[str, int] = {}
    for e in excluded:
        reasons[e['reason']] = reasons.get(e['reason'], 0) + 1
    have = {(r[0], int(r[3])) for r in rows_out}
    today = date.today().isoformat()
    meta = {
        'schema_version': 2,
        'title': f'韩股·{spec["label"]}（KSIC {spec["ksic_label"]}） {years[0]}–{years[-1]}',
        'source': 'OpenDART 单一公司全部财务报表（事业报告，合并报表 CFS）',
        'source_ids': ['opendart_api', 'krx_kind_list'],
        'kind': 'opendart',
        'unit': 'KRW',
        'currency': 'KRW',
        'scope': '合并',
        'market': 'kr',
        'industry_standard': 'KRX 上市公司业种（韩国标准产业分类 KSIC）',
        'industry_version': spec['as_of'],
        'statement_template': 'general',
        'as_of': f'{years[-1]}-12-31',
        'selection_as_of': today,
        'report_periods': [f'{y}-12-31' for y in years],
        'info_available_as_of': max((p['filed'] or '' for c in periods.values() for p in c.values()), default='') or None,
        'panel_mode': 'unbalanced',
        'requested_years': list(years),
        'coverage_by_year': {str(y): {'reports': sum(1 for c in periods if (c, y) in have)} for y in years},
        'point_in_time_note': ('仅用于回顾性研究。OpenDART 财务接口只返回各年事业报告的最新更正版：取该版本的当期数（不用后续年报的比较数），'
                               '披露日也按更正版记，因此按截止日查看时偏保守（更正前的原始数取不到）。'),
        'fields': fields,
        'columns': {f: 'OpenDART 标准科目映射，逐值见 provenance.json' for f in fields},
        'value_states': value_states,
        'license_scope': 'OpenDART 公开数据，转发授权待核实（导出包不含原始数据）',
        'fiscal_year_rule': FISCAL_YEAR_RULE,
        'value_rule': '取该财年事业报告合并报表当期数；缺科目编号时按韩文科目名匹配；流出项按正数记录',
        'selection_rules': selection_rules or [],
        'exclusions_summary': {'listed_count': listed_count if listed_count is not None else len(candidates) + len(excluded),
                               'member_count': len(members), 'excluded_count': len(excluded),
                               'by_reason': reasons, 'excluded': excluded},
        'members': members,
        'periods': periods,
        'provenance_file': 'provenance.json',
        'source_fetch_count': len(fetches),
    }
    out = (out_root or KR_ROOT) / key
    write_sample(out, buf.getvalue().encode('utf-8'), meta, {'fetches': fetches, 'values': provenance})
    return {'sample': key, 'members': len(members), 'excluded': reasons,
            'coverage': meta['coverage_by_year'], 'network': client.stats['network'], 'cache': client.stats['cache']}
