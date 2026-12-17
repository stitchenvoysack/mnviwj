# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""A 股自选组合样本：输入股票代码，按年报三大表生成 panel.csv + panel.json + provenance.json。

- 年度：报告期为 12-31 的年报；窗口内每年都有年报的公司才入选。
- 报表模板：东方财富 ORG_TYPE 为“银行”的按银行模板，“通用”的按一般企业模板；
  一个样本只用一种模板，其余公司排除并注明原因（券商、保险报表结构不同，暂不支持）。
- 字段：与美股样本相同的 40 个统一字段；没有对应列的记为“未单独披露”并注明。
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ...schema import ALL_REGISTERED_FIELDS
from ..base import SourceError, _dec
from ..sample_files import write_sample
from .client import AkClient, em_symbol

CN_ROOT = ROOT / 'samples/cn'
DEFAULT_YEARS = tuple(range(2021, 2026))
MAX_CODES = 60

# field -> (sheet, [columns summed], note)；多个候选按顺序尝试，第一组全部有值的生效
_COMMON: dict[str, list[tuple[str, list[str], str | None]]] = {
    'cash': [('balance', ['MONETARYFUNDS'], None)],
    'notes_receivable': [('balance', ['NOTE_RECE'], None)],
    'ar': [('balance', ['ACCOUNTS_RECE'], None)],
    'inventory': [('balance', ['INVENTORY'], None)],
    'current_assets': [('balance', ['TOTAL_CURRENT_ASSETS'], None)],
    'fixed_assets': [('balance', ['FIXED_ASSET'], None)],
    'assets': [('balance', ['TOTAL_ASSETS'], None)],
    'ap': [('balance', ['ACCOUNTS_PAYABLE'], None)],
    'current_liabilities': [('balance', ['TOTAL_CURRENT_LIAB'], None)],
    'total_liabilities': [('balance', ['TOTAL_LIABILITIES'], None)],
    'total_equity': [('balance', ['TOTAL_EQUITY'], None)],
    'parent_equity': [('balance', ['TOTAL_PARENT_EQUITY'], None)],
    'revenue': [('profit', ['OPERATE_INCOME'], None), ('profit', ['TOTAL_OPERATE_INCOME'], '营业总收入（含利息等收入）')],
    'cost_of_revenue': [('profit', ['OPERATE_COST'], None)],
    'sales_expense': [('profit', ['SALE_EXPENSE'], None)],
    'admin_expense': [('profit', ['MANAGE_EXPENSE'], None)],
    'rd_expense': [('profit', ['RESEARCH_EXPENSE'], None)],
    'finance_expense': [('profit', ['FINANCE_EXPENSE'], None)],
    'operating_profit': [('profit', ['OPERATE_PROFIT'], None)],
    'profit': [('profit', ['NETPROFIT'], None)],
    'parent_profit': [('profit', ['PARENT_NETPROFIT'], None)],
    'operating_cash_flow': [('cashflow', ['NETCASH_OPERATE'], None)],
    'cash_for_long_term_assets': [('cashflow', ['CONSTRUCT_LONG_ASSET'], None)],
    'sga_expense': [('profit', ['SALE_EXPENSE', 'MANAGE_EXPENSE'], '按“销售费用 + 管理费用”合计')],
    'pretax_income': [('profit', ['TOTAL_PROFIT'], None)],
    'income_tax': [('profit', ['INCOME_TAX'], None)],
    'depreciation_amortization': [
        ('cashflow', ['FA_IR_DEPR', 'IA_AMORTIZE', 'LPE_AMORTIZE'], '按“固定资产折旧 + 无形资产摊销 + 长期待摊费用摊销”合计'),
        ('cashflow', ['FA_IR_DEPR', 'IA_AMORTIZE'], '按“固定资产折旧 + 无形资产摊销”合计'),
        ('cashflow', ['FA_IR_DEPR'], '仅固定资产折旧'),
    ],
    'goodwill': [('balance', ['GOODWILL'], None)],
    'intangible_assets': [('balance', ['INTANGIBLE_ASSET'], None)],
    'short_term_debt': [
        ('balance', ['SHORT_LOAN', 'NONCURRENT_LIAB_1YEAR'], '按“短期借款 + 一年内到期的非流动负债”合计（后者可能含租赁负债等）'),
        ('balance', ['SHORT_LOAN'], '仅短期借款'),
    ],
    'long_term_debt': [
        ('balance', ['LONG_LOAN', 'BOND_PAYABLE'], '按“长期借款 + 应付债券”合计'),
        ('balance', ['LONG_LOAN'], '仅长期借款'),
        ('balance', ['BOND_PAYABLE'], '仅应付债券'),
    ],
    'dividends_paid': [('cashflow', ['ASSIGN_DIVIDEND_PORFIT'], '分配股利、利润或偿付利息支付的现金（含偿付利息）')],
    'retained_earnings': [('balance', ['UNASSIGN_RPOFIT'], None)],
}

_BANK: dict[str, list[tuple[str, list[str], str | None]]] = {
    'deposits': [('balance', ['ACCEPT_DEPOSIT'], None)],
    'loans': [('balance', ['LOAN_ADVANCE'], None)],
    'net_interest_income': [('profit', ['INTEREST_NI'], None)],
    'credit_loss_provision': [('profit', ['CREDIT_IMPAIRMENT_LOSS'], '信用减值损失（含非信贷资产）')],
    'noninterest_expense': [('profit', ['BUSINESS_MANAGE_EXPENSE'], '业务及管理费')],
}

_TEMPLATE_BY_ORG = {'通用': 'general', '银行': 'bank', '保险': 'insurance'}


def _fmt(v: Decimal | None) -> str:
    if v is None:
        return ''
    q = v.quantize(Decimal('0.01'))
    return format(q.normalize(), 'f') if q == q.to_integral() else format(q, 'f')


def _annual(rows: list[dict]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for r in rows:
        d = str(r.get('REPORT_DATE') or '')[:10]
        if d.endswith('-12-31'):
            out.setdefault(int(d[:4]), r)
    return out


def sample_key(name: str, codes: list[str]) -> str:
    h = hashlib.sha1(','.join(sorted(codes)).encode()).hexdigest()[:8]
    return f'cn_{h}'


def parse_codes(text: str) -> list[str]:
    codes = list(dict.fromkeys(re.findall(r'(?<!\d)(\d{6})(?!\d)', text or '')))
    if not codes:
        raise SourceError('bad_codes', '没有识别到 6 位 A 股代码')
    if len(codes) > MAX_CODES:
        raise SourceError('too_many_codes', f'一次最多 {MAX_CODES} 只股票')
    return codes


def build_cn_sample(
    name: str,
    codes: list[str],
    *,
    years: tuple[int, ...] = DEFAULT_YEARS,
    client: AkClient | None = None,
    out_root: Path | None = None,
    progress: Callable[[str, int, int, str], None] | None = None,
    min_years: int | None = None,
    selection: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    on_fetch_error: Callable[[str, SourceError, int], None] | None = None,
) -> dict[str, Any]:
    """min_years=None：窗口内每年都要有年报（平衡面板）；给定整数时保留至少有这么多年年报的公司，
    缺的年份不写行（非平衡面板）。selection 覆盖行业、选样规则和名单来源等元数据（按行业建样时用）。
    pool={'listed_count', 'excluded'}：取数前的候选数与已排除公司，并入排除统计。
    on_fetch_error(代码, 异常, 连续失败次数) 可抛异常中止构建；不给时把该公司记为 fetch_failed。"""
    client = client or AkClient()
    name = (name or '').strip()[:30] or '自选组合'
    say = progress or (lambda *a: None)
    fetched: dict[str, dict[str, dict[int, dict]]] = {}
    fetches: list[dict] = []
    excluded: list[dict] = []
    org: dict[str, str] = {}
    names: dict[str, str] = {}
    have: dict[str, list[int]] = {}
    non_cny: dict[str, list[int]] = {}
    failed_in_a_row = 0
    for i, code in enumerate(codes):
        say('companies', i, len(codes), f'读取 {code} 的年报三大表')
        try:
            sym = em_symbol(code)
            sheets = {}
            for sh in ('profit', 'balance', 'cashflow'):
                rows, meta = client.sheet(sh, sym)
                sheets[sh] = _annual(rows)
                fetches.append({k: meta.get(k) for k in ('source', 'symbol', 'fetched_at', 'sha256', 'cache_file')})
        except SourceError as exc:
            failed_in_a_row += 1
            if on_fetch_error:
                on_fetch_error(code, exc, failed_in_a_row)
            excluded.append({'code': code, 'reason': 'fetch_failed', 'detail': str(exc)})
            continue
        failed_in_a_row = 0
        foreign = sorted({y for y in years for sh in sheets.values()
                          if y in sh and str(sh[y].get('CURRENCY') or 'CNY') != 'CNY'})
        if foreign:  # 例如中芯国际科创板上市前的年报以美元列示，不与人民币年份混在一起
            non_cny[code] = foreign
        missing = [y for y in years if y not in sheets['profit'] or y not in sheets['balance'] or y not in sheets['cashflow']
                   or y in foreign]
        if missing and (min_years is None or len(years) - len(missing) < min_years):
            excluded.append({'code': code, 'reason': 'incomplete_years', 'missing_years': missing})
            continue
        have[code] = [y for y in years if y not in missing]
        last = sheets['profit'][have[code][-1]]
        org[code] = str(last.get('ORG_TYPE') or '通用')
        names[code] = str(last.get('SECURITY_NAME_ABBR') or code).replace(' ', '')
        fetched[code] = sheets
    if not fetched:
        raise SourceError('empty_sample', '没有满足规则的公司（每年都需要有年报）', {'excluded': excluded})
    # 一个样本一种模板：取多数
    counts: dict[str, int] = {}
    for c in fetched:
        t = _TEMPLATE_BY_ORG.get(org[c])
        if t:
            counts[t] = counts.get(t, 0) + 1
    if not counts:
        raise SourceError('unsupported_template', '所选公司都是券商、保险等暂不支持的报表格式')
    template = max(counts, key=lambda t: (counts[t], t == 'general'))
    for c in list(fetched):
        if _TEMPLATE_BY_ORG.get(org[c]) != template:
            excluded.append({'code': c, 'name': names[c], 'reason': 'template_mismatch', 'org_type': org[c]})
            fetched.pop(c)
    mapping = dict(_COMMON, **(_BANK if template == 'bank' else {}))
    label = f'A股·{name}'
    fields = list(ALL_REGISTERED_FIELDS)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(['code', 'name', 'industry', 'year', 'sub_industry', *fields])
    provenance: dict[str, dict] = {}
    value_states: dict[str, str] = {}
    say('writing', len(codes), len(codes), '写入样本文件')
    for code in sorted(fetched):
        sheets = fetched[code]
        for y in have[code]:
            vals: dict[str, Decimal | None] = {}
            prov: dict[str, Any] = {}
            for f in fields:
                v, src = None, None
                for sheet, cols, note in mapping.get(f, []):
                    parts = [_dec(sheets[sheet][y].get(c)) for c in cols]
                    if all(p is not None for p in parts):
                        v = sum(parts, Decimal(0))
                        src = {'sheet': sheet, 'columns': cols, 'note': note}
                        break
                if f == 'noninterest_income' and template == 'bank':
                    oi, ni = _dec(sheets['profit'][y].get('OPERATE_INCOME')), _dec(sheets['profit'][y].get('INTEREST_NI'))
                    if oi is not None and ni is not None:
                        v, src = oi - ni, {'sheet': 'profit', 'columns': ['OPERATE_INCOME', '-INTEREST_NI'], 'note': '按“营业收入 − 利息净收入”推算'}
                vals[f] = v
                if v is None:
                    value_states[f'{code}|{y}|{f}'] = 'not_separately_reported'
                    prov[f] = {'state': 'not_separately_reported', 'note': '东方财富年报数据中无对应列或为空'}
                else:
                    prov[f] = {'value': _fmt(v), 'state': 'reported', **src, 'report_date': f'{y}-12-31',
                               'notice_date': str(sheets[src['sheet']][y].get('NOTICE_DATE') or '')[:10]}
            w.writerow([code, names[code], label, y, '', *[_fmt(vals[f]) for f in fields]])
            provenance.setdefault(code, {})[str(y)] = prov
    csv_bytes = buf.getvalue().encode('utf-8')
    sel = selection or {}
    key = sel.get('key') or sample_key(name, sorted(fetched))
    out_dir = (out_root or CN_ROOT) / key
    reasons: dict[str, int] = {}
    if pool:
        excluded = [*pool['excluded'], *excluded]
    for e in excluded:
        reasons[e['reason']] = reasons.get(e['reason'], 0) + 1
    rules = sel.get('selection_rules') or [
        f'用户输入的 {len(codes)} 个代码',
        f'{years[0]}–{years[-1]} 每年都有年报' if min_years is None else f'{years[0]}–{years[-1]} 至少 {min_years} 年有年报，缺的年份不补',
        f'报表模板一致（{template}）']
    meta = {
        'schema_version': 2,
        'title': sel.get('title') or f'{label} {years[0]}–{years[-1]}',
        'source': '东方财富数据中心年报三大表（经 AKShare 读取）',
        'kind': 'akshare_em',
        'unit': '元',
        'currency': 'CNY',
        'scope': '合并',
        'industry_standard': sel.get('industry_standard', 'user_selection'),
        'industry_version': sel.get('industry_version', 'cn-custom-v1'),
        'statement_template': template,
        'as_of': date.today().isoformat(),
        'selection_as_of': date.today().isoformat(),
        'report_periods': list(years),
        'info_available_as_of': f'{years[-1] + 1}-04-30',
        'point_in_time_note': '使用最新披露版本（东方财富数据可能已按更正公告调整）',
        'fields': fields,
        'columns': {f: f for f in fields},
        'value_states': value_states,
        'license_scope': '公开年报数据，仅供研究使用',
        'selection_rules': rules,
        'exclusions_summary': {'listed_count': pool['listed_count'], 'member_count': len(fetched),
                               'excluded_count': len(excluded), 'by_reason': reasons, 'excluded': excluded} if pool else
        sel.get('exclusions_summary') or
        {'member_count': len(fetched), 'listed_count': len(codes), 'by_reason': reasons, 'excluded': excluded},
        'members': [{'code': c, 'name': names[c], 'aliases': [names[c]], 'org_type': org[c]} for c in sorted(fetched)],
        'periods': {c: {str(y): {'period_end': f'{y}-12-31',
                                 'filed': str(fetched[c]['profit'][y].get('NOTICE_DATE') or '')[:10] or None} for y in have[c]}
                    for c in sorted(fetched)},
        'market': 'cn',
        **({'non_cny_years_dropped': non_cny} if non_cny else {}),
        **({'panel_mode': 'unbalanced', 'requested_years': list(years),
            'coverage_by_year': {str(y): {'reports': sum(y in have[c] for c in fetched)} for y in years}}
           if min_years is not None else {}),
        **{k: v for k, v in sel.items() if k not in ('key', 'title', 'selection_rules', 'exclusions_summary',
                                                     'industry_standard', 'industry_version')},
        'provenance_file': 'provenance.json',
        'source_fetch_count': len(fetches),
    }
    write_sample(out_dir, csv_bytes, meta, {'fetches': fetches, 'values': provenance})
    return {'sample': key, 'label': label, 'members': len(fetched), 'excluded': excluded, 'template': template, 'dir': str(out_dir)}
