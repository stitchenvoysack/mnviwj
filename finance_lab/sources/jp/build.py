# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B7-4：日本上市公司年报样本（EDINET 有价证券报告书 type=5 CSV，JPY 原币，合并口径）。

- 名单：EDINET 提交者代码表（下载日）中「上場」「内国法人」「連結有」且提交者业种为目标东证 33 业种的公司。
- 书类：书类一览中 docTypeCode=120（有価証券報告書）、未撤回、有 CSV 的原始提交；不采用订正报告（130）。
- 财年：按期末日标注（6 月及以后为当年，否则为上一年），3 月期末的 2025/3 期记为 2024 财年。
- 会计准则：jpdei_cor:AccountingStandardsDEI（Japan GAAP / IFRS / US GAAP），逐年记录；准则切换写入成员信息。
- 取值：合并当期上下文（CurrentYearDuration / CurrentYearInstant，不含 NonConsolidatedMember）。科目按顺序匹配：
  标准科目（jppfs_cor / jpigp_cor）→ 经营指标摘要（jpcrp_cor *SummaryOfBusinessResults）→ 公司自定义同名科目；
  匹配方式写入 provenance。US GAAP 公司的报表正文不是 XBRL 明细，只能取经营指标摘要中的项目。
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
from ..base import FISCAL_YEAR_RULE, SourceError, _fmt, fiscal_year_label
from ..sample_files import write_sample
from .client import EdinetClient

JP_ROOT = ROOT / 'samples/jp'
CUR_CTX = {'CurrentYearDuration', 'CurrentYearInstant'}
ANNUAL_DOC = '120'

# field -> 候选科目本地名（不含命名空间），按顺序取第一个有值的
FIELD_MAP: dict[str, list[str]] = {
    'revenue': ['NetSales', 'RevenueIFRS', 'NetSalesIFRS', 'SalesRevenuesIFRS', 'OperatingRevenue1', 'OperatingRevenueIFRS',
                'NetSalesSummaryOfBusinessResults', 'RevenueIFRSSummaryOfBusinessResults',
                'RevenuesUSGAAPSummaryOfBusinessResults', 'NetSalesIFRSSummaryOfBusinessResults',
                'OperatingRevenuesIFRSKeyFinancialData', 'TotalNetRevenuesIFRS'],
    'cost_of_revenue': ['CostOfSales', 'CostOfSalesIFRS'],
    'sga_expense': ['SellingGeneralAndAdministrativeExpenses', 'SellingGeneralAndAdministrativeExpensesIFRS'],
    'operating_profit': ['OperatingIncome', 'OperatingProfitLossIFRS', 'OperatingIncomeLossUSGAAPSummaryOfBusinessResults'],
    'pretax_income': ['IncomeBeforeIncomeTaxes', 'ProfitLossBeforeTaxIFRS',
                      'ProfitLossBeforeTaxIFRSSummaryOfBusinessResults',
                      'IncomeBeforeIncomeTaxesUSGAAPSummaryOfBusinessResults',
                      'ProfitLossBeforeTaxUSGAAPSummaryOfBusinessResults'],
    'income_tax': ['IncomeTaxes', 'IncomeTaxExpenseIFRS'],
    'profit': ['ProfitLoss', 'ProfitLossIFRS'],
    'parent_profit': ['ProfitLossAttributableToOwnersOfParent', 'ProfitLossAttributableToOwnersOfParentIFRS',
                      'ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults',
                      'ProfitLossAttributableToOwnersOfParentIFRSSummaryOfBusinessResults',
                      'NetIncomeLossAttributableToOwnersOfParentUSGAAPSummaryOfBusinessResults'],
    'assets': ['Assets', 'AssetsIFRS', 'TotalAssetsSummaryOfBusinessResults', 'TotalAssetsIFRSSummaryOfBusinessResults',
               'TotalAssetsUSGAAPSummaryOfBusinessResults'],
    'current_assets': ['CurrentAssets', 'CurrentAssetsIFRS'],
    'current_liabilities': ['CurrentLiabilities', 'TotalCurrentLiabilitiesIFRS'],
    'total_liabilities': ['Liabilities', 'LiabilitiesIFRS'],
    'total_equity': ['NetAssets', 'EquityIFRS', 'NetAssetsSummaryOfBusinessResults'],
    'parent_equity': ['EquityAttributableToOwnersOfParentIFRS',
                      'EquityAttributableToOwnersOfParentIFRSSummaryOfBusinessResults',
                      'EquityAttributableToOwnersOfParentUSGAAPSummaryOfBusinessResults'],
    'cash': ['CashAndCashEquivalentsIFRS', 'CashAndCashEquivalentsSummaryOfBusinessResults',
             'CashAndCashEquivalentsIFRSSummaryOfBusinessResults', 'CashAndCashEquivalentsUSGAAPSummaryOfBusinessResults'],
    'ar': ['NotesAndAccountsReceivableTrade', 'TradeAndOtherReceivablesCAIFRS',
           'NotesAndAccountsReceivableTradeAndContractAssets'],
    'inventory': ['InventoriesCAIFRS', 'Inventories'],
    'ap': ['NotesAndAccountsPayableTrade', 'TradeAndOtherPayablesCLIFRS'],
    'fixed_assets': ['PropertyPlantAndEquipment', 'PropertyPlantAndEquipmentIFRS'],
    'intangible_assets': ['IntangibleAssets', 'IntangibleAssetsIFRS'],
    'goodwill': ['Goodwill', 'GoodwillIFRS'],
    'retained_earnings': ['RetainedEarnings', 'RetainedEarningsIFRS'],
    'operating_cash_flow': ['NetCashProvidedByUsedInOperatingActivities', 'NetCashProvidedByUsedInOperatingActivitiesIFRS',
                            'CashFlowsFromUsedInOperatingActivitiesSummaryOfBusinessResults',
                            'CashFlowsFromUsedInOperatingActivitiesIFRSSummaryOfBusinessResults',
                            'CashFlowsFromUsedInOperatingActivitiesUSGAAPSummaryOfBusinessResults'],
    'cash_for_long_term_assets': ['PurchaseOfPropertyPlantAndEquipmentInvCF', 'PurchaseOfPropertyPlantAndEquipmentInvCFIFRS'],
    'dividends_paid': ['CashDividendsPaidFinCF', 'DividendsPaidToOwnersOfParentFinCFIFRS'],
    'depreciation_amortization': ['DepreciationAndAmortizationOpeCF', 'DepreciationAndAmortizationOpeCFIFRS'],
}
OUTFLOWS = {'cash_for_long_term_assets', 'dividends_paid'}
NOTES = {
    'total_equity': '日本会计准则下为純資産（含非控股权益和新股预约权）',
    'cash': '日本会计准则的資産负债表只有現金及び預金，取经营指标摘要中的現金及び現金同等物',
}
STANDARD_NS = ('jppfs_cor', 'jpigp_cor', 'jpcrp_cor')


def parse_csv(text: str) -> list[dict[str, str]]:
    rd = csv.reader(io.StringIO(text), delimiter='\t')
    head = next(rd)
    return [dict(zip(head, r)) for r in rd]


def _num(v: str) -> Decimal | None:
    s = (v or '').replace(',', '').strip()
    if not s or s in ('－', '-'):
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def facts_of(rows: list[dict[str, str]]) -> tuple[dict[str, tuple[str, Decimal, str]], str | None]:
    """合并当期值：本地名 -> (完整科目, 值, 项目名)；同一本地名标准命名空间优先。"""
    out: dict[str, tuple[str, Decimal, str]] = {}
    standard = None
    for r in rows:
        el, ctx = r.get('要素ID', ''), r.get('コンテキストID', '')
        if el == 'jpdei_cor:AccountingStandardsDEI':
            standard = r.get('値')
        if ctx not in CUR_CTX:
            continue
        v = _num(r.get('値', ''))
        if v is None or ':' not in el:
            continue
        ns, local = el.split(':', 1)
        if local in out and out[local][0].split(':')[0] in STANDARD_NS:
            continue
        out[local] = (el, v, r.get('項目名', ''))
    return out, standard


def element_standard(name: str) -> str:
    """科目名所属的会计准则：名称带 IFRS / USGAAP 的分别归 IFRS、美国准则，其余为日本准则。"""
    return 'IFRS' if 'IFRS' in name else 'US GAAP' if 'USGAAP' in name else 'Japan GAAP'


def pick(facts: dict[str, tuple[str, Decimal, str]], field: str,
         standard: str | None = None) -> tuple[Decimal | None, dict | None]:
    """按候选顺序取值；给出报告所用准则时，同准则的科目优先。
    首次采用 IFRS 的年报（如朝日 2016 年）经营指标摘要同时列日本准则与 IFRS 两套当期数，不按准则排序会取到日本准则的含酒税销售额。"""
    names = FIELD_MAP.get(field, [])
    if standard in ('IFRS', 'US GAAP', 'Japan GAAP'):
        names = sorted(names, key=lambda n: element_standard(n) != standard)
    for name in names:
        hit = facts.get(name)
        if hit is None:
            continue
        el, v, label = hit
        how = ('summary' if 'SummaryOfBusinessResults' in name or 'KeyFinancialData' in name
               else 'standard' if el.split(':')[0] in STANDARD_NS else 'company_extension')
        if field in OUTFLOWS:
            v = abs(v)
        return v, {'element': el, 'label': label, 'matched_by': how, 'note': NOTES.get(field)}
    return None, None


def annual_docs(client: EdinetClient, days: list[str], codes: set[str],
                progress: Callable[[str, int, int, str], None] | None = None) -> dict[str, list[dict]]:
    """在已缓存的书类一览中找目标公司的有价证券报告书原始提交。"""
    out: dict[str, list[dict]] = {}
    for i, d in enumerate(days):
        if progress and i % 100 == 0:
            progress('listing', i, len(days), f'在书类一览中查找年报（{d}）')
        for doc in client.documents(d):
            if (doc.get('edinetCode') in codes and doc.get('docTypeCode') == ANNUAL_DOC
                    and doc.get('withdrawalStatus') == '0' and doc.get('periodEnd')):
                out.setdefault(doc['edinetCode'], []).append(doc)
    return out


def load_names() -> dict[str, dict]:
    p = ROOT / 'samples/names/jp.json'
    return json.loads(p.read_text(encoding='utf-8')).get('companies', {}) if p.is_file() else {}


def build_jp_sample(key: str, spec: dict, candidates: list[dict], excluded: list[dict], docs: dict[str, list[dict]], *,
                    years: tuple[int, ...], client: EdinetClient, min_years: int = 5, listed_count: int,
                    selection_rules: list[str], out_root: Path | None = None,
                    progress: Callable[[str, int, int, str], None] | None = None) -> dict[str, Any]:
    """candidates: [{edinet_code, sec_code, name, name_en, fy_end, industry}]"""
    names = load_names()
    fields = list(ALL_REGISTERED_FIELDS)
    rows_out, provenance, value_states, periods, members, fetches = [], {}, {}, {}, [], []
    excluded = list(excluded)
    say = progress or (lambda *a: None)
    for i, c in enumerate(candidates):
        say('companies', i, len(candidates), f'读取 {c["name"]} 的有价证券报告书')
        by_year: dict[int, dict] = {}
        for doc in sorted(docs.get(c['edinet_code'], []), key=lambda d: d['submitDateTime']):
            y = fiscal_year_label(doc['periodEnd'])
            if y in years and y not in by_year:  # 同一期取最早的原始提交
                by_year[y] = doc
        got, skipped = {}, {}
        for y, doc in sorted(by_year.items()):
            if doc.get('csvFlag') != '1':
                skipped[y] = 'no_csv'
                continue
            say('companies', i, len(candidates), f'读取 {c["name"]} 的有价证券报告书（{y} 财年）')
            try:
                files, meta = client.csv_files(doc['docID'])
            except SourceError as exc:
                if exc.code in ('network_error', 'bad_key'):  # 断网或密钥失效不能当成「没有年报」
                    raise
                skipped[y] = exc.code
                continue
            main = [t for n, t in files.items() if '/jpcrp' in n]
            if not main:
                skipped[y] = 'no_main_csv'
                continue
            facts, standard = facts_of(parse_csv(main[0]))
            fetches.append({'doc_id': doc['docID'], 'fetched_at': meta.get('fetched_at'), 'sha256': meta.get('sha256')})
            got[y] = (doc, facts, standard)
        if len(got) < min_years:
            excluded.append({'code': c['sec_code'], 'name': c['name'], 'reason': 'incomplete_years',
                             'years_found': sorted(got), 'skipped': {str(k): v for k, v in skipped.items()}})
            continue
        code = c['sec_code']
        zh = (names.get(code) or {}).get('zh')
        display = zh or c['name']
        aliases = [a for a in dict.fromkeys([zh, c['name'], c.get('name_en'), *((names.get(code) or {}).get('aliases') or [])]) if a]
        periods[code] = {}
        standards = {}
        for y, (doc, facts, standard) in got.items():
            vals, prov = {}, {}
            for f in fields:
                v, src = pick(facts, f, standard)
                vals[f] = v
                if v is None:
                    value_states[f'{code}|{y}|{f}'] = 'not_separately_reported'
                    prov[f] = {'state': 'not_separately_reported', 'note': 'EDINET CSV 中无对应科目或为空'}
                else:
                    prov[f] = {'value': _fmt(v), 'state': 'reported', 'doc_id': doc['docID'],
                               **{k: x for k, x in src.items() if x}}
            standards[str(y)] = standard
            periods[code][str(y)] = {'period_end': doc['periodEnd'], 'period_start': doc.get('periodStart'),
                                     'filed': doc['submitDateTime'][:10], 'accn': doc['docID'],
                                     'accounting_standard': standard}
            rows_out.append([code, display, spec['label'], str(y), '', *[_fmt(vals[f]) for f in fields]])
            provenance.setdefault(code, {})[str(y)] = prov
        switch = [y for y in sorted(standards, key=int)[1:] if standards[y] != standards[str(int(y) - 1)]
                  and str(int(y) - 1) in standards]
        members.append({'code': code, 'name': display, 'name_ja': c['name'], 'name_en': c.get('name_en'),
                        'aliases': aliases, 'edinet_code': c['edinet_code'], 'fiscal_year_end': c['fy_end'],
                        'industry_ja': c['industry'], 'accounting_standards': standards,
                        'standard_switch_years': switch, 'missing_years': [y for y in years if y not in got]})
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
    meta = {
        'schema_version': 2,
        'title': f'日股·{spec["label"]}（东证 33 业种） {years[0]}–{years[-1]}',
        'source': 'EDINET 有価証券報告書（XBRL 转 CSV，合并口径）',
        'source_ids': ['edinet_api'],
        'kind': 'edinet',
        'unit': 'JPY',
        'currency': 'JPY',
        'scope': '合并',
        'market': 'jp',
        'industry_standard': 'EDINET 提出者業種（东证 33 业种）',
        'industry_version': spec['as_of'],
        'statement_template': 'general',
        'as_of': max(p['period_end'] for c in periods.values() for p in c.values()),
        'selection_as_of': date.today().isoformat(),
        'report_periods': sorted({p['period_end'] for c in periods.values() for p in c.values()}),
        'info_available_as_of': max(p['filed'] for c in periods.values() for p in c.values()),
        'panel_mode': 'unbalanced',
        'requested_years': list(years),
        'coverage_by_year': {str(y): {'reports': sum(1 for c in periods if (c, y) in have)} for y in years},
        'point_in_time_note': '仅用于回顾性研究；取各期有价证券报告书原始提交，不采用订正报告。多数公司 3 月期末，财年按期末月份标注。',
        'fields': fields,
        'columns': {f: 'EDINET 科目映射，逐值见 provenance.json' for f in fields},
        'value_states': value_states,
        'license_scope': 'EDINET 公开数据，转发授权待核实（导出包不含原始数据）',
        'fiscal_year_rule': FISCAL_YEAR_RULE,
        'value_rule': '取合并当期值；标准科目优先，其次经营指标摘要，再次公司自定义同名科目；会计准则逐年记录；流出项按正数记录',
        'accounting_standard_note': '日本会计准则、IFRS、US GAAP 混在同一样本：比率比较时注意口径（例如日本准则的純資産含非控股权益）',
        'selection_rules': selection_rules,
        'exclusions_summary': {'listed_count': listed_count, 'member_count': len(members),
                               'excluded_count': len(excluded), 'by_reason': reasons, 'excluded': excluded},
        'members': members,
        'periods': periods,
        'provenance_file': 'provenance.json',
        'source_fetch_count': len(fetches),
    }
    out = (out_root or JP_ROOT) / key
    write_sample(out, buf.getvalue().encode('utf-8'), meta, {'fetches': fetches, 'values': provenance})
    return {'sample': key, 'members': len(members), 'excluded': reasons, 'coverage': meta['coverage_by_year'],
            'network': client.stats['network'], 'cache': client.stats['cache']}
