# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Build a standard industry sample (panel.csv + panel.json + provenance.json) from EDGAR."""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ...schema import ALL_REGISTERED_FIELDS
from ..base import FISCAL_YEAR_RULE, SEC_SIC_STANDARD, SEC_SIC_VERSION, CompanyYear, SourceError
from ..sample_files import write_sample
from .client import EdgarClient
from .concepts import CONCEPTS
from .extract import annual_filings, annual_filings_from_facts, extract_company_years, filing_events, merge_filings
from .industry import industry_label, list_sic_companies, statement_template
from .names import aliases_for, display_name

SAMPLES_ROOT = ROOT / 'samples/edgar'
DEFAULT_YEARS = tuple(range(2021, 2026))
MIN_REVENUE_USD = Decimal('100000000')  # 1 亿美元
MIN_ASSETS_USD_FIN = Decimal('1000000000')  # 金融业 10 亿美元总资产
_REVENUE_FRAME_TAGS = ('Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'SalesRevenueNet')

assert set(CONCEPTS) == set(ALL_REGISTERED_FIELDS), 'EDGAR 口径映射必须覆盖全部登记字段'


@dataclass
class BuildProgress:
    stage: str = 'pending'
    done: int = 0
    total: int = 0
    message: str = ''
    callback: Callable[['BuildProgress'], None] | None = field(default=None, repr=False)

    def update(self, stage: str, done: int = 0, total: int = 0, message: str = '') -> None:
        self.stage, self.done, self.total, self.message = stage, done, total, message
        if self.callback:
            self.callback(self)


def sample_key(sic: str) -> str:
    return f'us_sic{sic}'


def sample_dir(sic: str) -> Path:
    return SAMPLES_ROOT / sample_key(sic)


def _size_filter(client: EdgarClient, template: str, last_year: int) -> tuple[dict[int, Decimal], str, list[dict]]:
    """CIK -> size measure from XBRL frames (one request per tag/period)."""
    best: dict[int, Decimal] = {}
    records = []
    if template == 'general':
        measure = '营业收入'
        requests = [(t, f'CY{y}') for t in _REVENUE_FRAME_TAGS for y in (last_year, last_year - 1)]
    else:
        measure = '总资产'
        requests = [('Assets', f'CY{y}Q4I') for y in (last_year, last_year - 1)]
    for tag, period in requests:
        try:
            data, meta = client.frame(tag, period)
        except SourceError as exc:
            if exc.code == 'not_found':
                continue
            raise
        records.append({k: meta[k] for k in ('url', 'fetched_at', 'sha256')})
        for row in data.get('data') or []:
            v = Decimal(str(row.get('val', 0)))
            cik = int(row['cik'])
            if v > best.get(cik, Decimal('-1')):
                best[cik] = v
    return best, measure, records


def _fmt(v: Decimal | None) -> str:
    if v is None:
        return ''
    return format(v.normalize() if v == v.to_integral() else v, 'f')


def build_industry_sample(
    sic: str,
    *,
    years: tuple[int, ...] = DEFAULT_YEARS,
    client: EdgarClient | None = None,
    out_dir: Path | None = None,
    max_companies: int | None = None,
    progress: BuildProgress | None = None,
) -> dict[str, Any]:
    """Select companies for one SIC code, extract canonical annual data and write the sample files."""
    client = client or EdgarClient()
    progress = progress or BuildProgress()
    years = tuple(sorted(set(years)))
    if not years:
        raise ValueError('请至少选择一个财年')
    template = statement_template(sic)
    fetches: list[dict] = []

    progress.update('listing', message=f'读取 SIC {sic} 的公司名单')
    listed, recs = list_sic_companies(client, sic)
    fetches += recs
    if not listed:
        raise SourceError('empty_industry', f'SEC 上没有 SIC {sic} 的 10-K 申报公司', {'sic': sic})

    tick_data, meta = client.tickers()
    fetches.append({k: meta[k] for k in ('url', 'fetched_at', 'sha256')})
    tickers: dict[int, dict] = {}
    # 代码表按市值排序；一家公司有多个代码时取第一个（主要交易代码）。
    for _, row in sorted(tick_data.items(), key=lambda kv: int(kv[0])):
        tickers.setdefault(int(row['cik_str']), row)

    progress.update('sizing', message='按规模预筛')
    sizes, size_measure, recs = _size_filter(client, template, years[-1])
    fetches += recs
    threshold = MIN_REVENUE_USD if template == 'general' else MIN_ASSETS_USD_FIN

    exclusions: list[dict] = []
    candidates = []
    for c in listed:
        t = tickers.get(c['cik'])
        if t is None:
            exclusions.append({'cik': c['cik'], 'name': c['name'], 'reason': 'no_ticker'})
            continue
        size = sizes.get(c['cik'])
        if size is None or size < threshold:
            exclusions.append({'cik': c['cik'], 'name': t['title'], 'ticker': t['ticker'], 'reason': 'below_size'})
            continue
        candidates.append({**c, 'ticker': t['ticker'], 'title': t['title'], 'size': size})
    candidates.sort(key=lambda c: -c['size'])
    if max_companies is not None:
        for c in candidates[max_companies:]:
            exclusions.append({'cik': c['cik'], 'name': c['title'], 'ticker': c['ticker'], 'reason': 'over_cap'})
        candidates = candidates[:max_companies]

    return _build_panel(sic, years, client, out_dir, progress, candidates, exclusions,
                        len(listed), fetches, size_measure)


def extend_frozen_sample(metadata: dict, years: tuple[int, ...], *, client: EdgarClient,
                         out_dir: Path) -> dict:
    """Extend the original roster without reapplying today's size or listing filters."""
    sic = metadata['sic']
    if not years or not metadata.get('members') or Path(out_dir).resolve() == sample_dir(sic).resolve():
        raise ValueError('请提供有效的公司名单、财年和独立输出目录')
    candidates = [{'cik': int(m['cik']), 'title': m['sec_name'], 'ticker': m['ticker']}
                  for m in metadata['members']]
    return _build_panel(sic, tuple(sorted(set(years))), client, out_dir, BuildProgress(),
                        candidates, [], len(candidates), [], None, metadata)


def _build_panel(sic, years, client, out_dir, progress, candidates, exclusions,
                 listed_count, fetches, size_measure, frozen=None):
    template = statement_template(sic)
    rows: list[CompanyYear] = []
    members: list[dict] = []
    disclosure_events: dict[str, list[dict]] = {}
    for i, c in enumerate(candidates, 1):
        progress.update('companies', i - 1, len(candidates), f"{c['title']}（{c['ticker']}）")
        try:
            sub, smeta = client.submissions(c['cik'])
            filings = annual_filings(sub)
            facts, fmeta = client.company_facts(c['cik'])
            # 大型申报者的 submissions 只覆盖最近一年左右，用 companyfacts 中的申报记录补齐更早的 10-K
            filings = merge_filings(filings, annual_filings_from_facts(facts))
            amendments = [e for e in filing_events(sub) if e['basis'] == 'amendment']
        except SourceError as exc:
            if frozen and exc.code == 'offline_cache_miss':
                exclusions.append({'cik': c['cik'], 'ticker': c['ticker'], 'reason': exc.code})
                continue
            if exc.code in ('not_found',):
                exclusions.append({'cik': c['cik'], 'name': c['title'], 'ticker': c['ticker'], 'reason': 'no_xbrl'})
                continue
            raise
        code = f"{c['ticker']}.US"
        got, missing = extract_company_years(facts, filings, years, code=code, name=display_name(c['ticker'], c['title']),
                                             template=template)
        if not got:
            exclusions.append({'cik': c['cik'], 'name': c['title'], 'ticker': c['ticker'], 'reason': 'incomplete_10k',
                               'missing_years': missing})
            continue
        if not any(v.value is not None for row in got for v in row.fields.values()):
            exclusions.append({'cik': c['cik'], 'name': c['title'], 'ticker': c['ticker'], 'reason': 'core_fields_missing'})
            continue
        rows += got
        if amendments:
            disclosure_events[code] = amendments
        fetches += [{k: m[k] for k in ('url', 'fetched_at', 'sha256')} for m in (smeta, fmeta)]
        members.append({'code': code, 'ticker': c['ticker'], 'cik': c['cik'], 'name': display_name(c['ticker'], c['title']),
                        'sec_name': c['title'], 'aliases': list(aliases_for(c['ticker'], c['title'])),
                        'sic': sub.get('sic'), 'sic_description': sub.get('sicDescription'),
                        'fiscal_year_end': sub.get('fiscalYearEnd'), 'missing_years': missing})
    progress.update('writing', len(candidates), len(candidates), '写入样本文件')
    if not rows:
        raise SourceError('empty_sample', f'SIC {sic} 没有满足选样规则的公司', {'sic': sic, 'excluded': len(exclusions)})

    # 清单外的 SIC 用 SEC 的英文行业描述作名称
    desc = next((m.get('sic_description') for m in members if m.get('sic') == sic and m.get('sic_description')), None)
    label = industry_label(sic, desc)
    fields = list(ALL_REGISTERED_FIELDS)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(['code', 'name', 'industry', 'year', 'sub_industry', *fields])
    value_states: dict[str, str] = {}
    provenance: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: (r.code, r.year)):
        w.writerow([r.code, r.name, label, r.year, '', *[_fmt(r.fields[f].value) for f in fields]])
        for f in fields:
            fv = r.fields[f]
            if fv.state not in ('reported', 'reported_zero'):
                value_states[f'{r.code}|{r.year}|{f}'] = fv.state
        provenance.setdefault(r.code, {})[str(r.year)] = {
            '_filing': {'accn': r.accn, 'period_end': r.period_end},
            **{f: r.fields[f].provenance() for f in fields},
        }
    csv_bytes = buf.getvalue().encode('utf-8')

    reason_counts: dict[str, int] = {}
    for e in exclusions:
        reason_counts[e['reason']] = reason_counts.get(e['reason'], 0) + 1
    period_ends = sorted({r.period_end for r in rows})
    today = date.today().isoformat()
    metadata = {
        'schema_version': '2.0',
        'title': f'{label} {years[0]}–{years[-1]}',
        'source': 'SEC EDGAR XBRL（companyfacts，10-K 原始披露值）',
        'kind': 'edgar',
        'unit': 'USD',
        'currency': 'USD',
        'scope': '合并',
        'industry_standard': SEC_SIC_STANDARD,
        'industry_version': SEC_SIC_VERSION,
        'sic': sic,
        'statement_template': template,
        'as_of': period_ends[-1],
        'selection_as_of': today,
        'report_periods': period_ends,
        'info_available_as_of': max((v.filed or '' for r in rows for v in r.fields.values() if v.value is not None), default='') or None,
        'panel_mode': 'unbalanced',
        'requested_years': list(years),
        'coverage_by_year': {str(y): {
            'reports': sum(r.year == y for r in rows),
            'available': {f: sum(r.year == y and r.fields[f].value is not None for r in rows) for f in fields},
        } for y in years},
        'point_in_time_note': '仅用于回顾性研究；各公司财年截止日不同，财年按期末日期标注（6 月及以后为当年，否则为上一年）。',
        'fields': fields,
        'columns': {f: 'us-gaap 科目映射，逐值见 provenance.json' for f in fields},
        'value_states': value_states,
        'license_scope': 'public_domain_sec',
        'fiscal_year_rule': FISCAL_YEAR_RULE,
        'value_rule': '取该财年原始 10-K 披露值（申报编号与期末日期匹配，流量项期间 350–380 天）；原始 10-K 未披露时取后续 10-K 比较期数据并注明；不采用 10-K/A 修订值',
        'selection_rules': [
            f'SEC 当前 SIC 代码为 {sic}，且申报过 10-K',
            '在 SEC 公司代码表中有交易代码',
            f"{years[-1]} 或 {years[-1] - 1} 年{size_measure}不低于 {'1 亿' if template == 'general' else '10 亿'}美元（XBRL frames）",
            f'{years[0]}–{years[-1]} 至少一个财年有原始 10-K 和可用字段，按查询期间与指标确定有效样本',
        ],
        'exclusions_summary': {
            'listed_count': listed_count,
            'member_count': len(members),
            'excluded_count': len(exclusions),
            'by_reason': reason_counts,
            'excluded': exclusions,
        },
        'members': members,
        # D-01：每家公司每个财年的期末日期与 10-K 申报日期（用于财年对齐与截止日过滤）
        'periods': {r.code.split('.')[0]: {} for r in rows},
        'provenance_file': 'provenance.json',
        **({'disclosure_events': disclosure_events} if disclosure_events else {}),
        'source_fetch_count': len(fetches),
    }

    if frozen:
        metadata['selection_as_of'] = frozen.get('selection_as_of')
        metadata['selection_rules'] = ['固定原样本候选名单，保留所选区间内有可用财务数据的公司',
                                       *(f'原名单选样规则：{r}' for r in frozen.get('selection_rules') or []
                                         if not r.startswith(('固定原样本', '原名单选样规则')))]
        if frozen.get('exclusions_summary', {}).get('listed_count', 0) > len(candidates):
            metadata['original_exclusions_summary'] = frozen['exclusions_summary']
        metadata['frozen_roster'] = [m['cik'] for m in candidates]
    for r in rows:
        metadata['periods'][r.code.split('.')[0]][str(r.year)] = {
            'period_end': r.period_end, 'filed': r.filed, 'accn': r.accn,
            'field_filed': {key: v.filed for key, v in r.fields.items()
                            if v.value is not None and v.filed != r.filed},
        }
    out = Path(out_dir) if out_dir else sample_dir(sic)
    write_sample(out, csv_bytes, metadata, {'fetches': fetches, 'values': provenance})
    progress.update('done', len(candidates), len(candidates), f'完成：{len(members)} 家公司')
    return {
        'sample': sample_key(sic),
        'dir': str(out),
        'title': metadata['title'],
        'members': len(members),
        'rows': len(rows),
        'excluded': reason_counts,
        'network_requests': client.stats['network'],
        'cache_hits': client.stats['cache'],
    }
