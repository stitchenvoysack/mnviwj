"""B7-4：日本季度期间数据。

来源按财年选一个，保证同一财年的累计值同口径、可差分：
- 2023 财年及以前：EDINET 四半期報告書（140，第一至三季度累计）+ 有価証券報告書（120，全年）。
- 2024 年 4 月起第一、三季度报告书废止，只剩半期報告書（160）。J-Quants 决算短信摘要有该财年的第一、三季度时，
  整个财年改用 J-Quants（第一季度至全年累计）；EDINET 的半期与全年值用来与 J-Quants 对账（两条独立发布链）。
- J-Quants 免费计划只有约 2 年、延迟 12 周：窗口外的季度记为缺口并写明原因。
- J-Quants 的 NP 是归属于母公司股东的净利润；它不给含少数股东的净利润、营业成本和负债合计，这几项在 J-Quants 财年记为缺口。
- 同一期多份提交时取最早的原始提交，不采用订正。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

from ... import period_store
from ...periods import encode
from ...quarters import rounding_unit
from ..base import CompanyPeriod, Disclosure, SourceError, fiscal_year_label
from ..cn.period_build import _coverage
from ..reconcile import reconcile_company
from ..registry import public_view
from .build import FIELD_MAP as ANNUAL_MAP, STANDARD_NS, facts_of, parse_csv, pick
from .client import EdinetClient, JQuantsClient

ADAPTER = 'finance_lab.sources.jp.quarters@1'
FIELD_MAP_VERSION = 'jp-quarter-fields-v1'
VERSION_POLICY = 'edinet-original-or-jquants-v1'
# field -> (报表, 说明, flow|instant, 中文名)
FIELD_MAP: dict[str, tuple[str, str, str, str]] = {
    'revenue': ('PL', '累计', 'flow', '营业收入'),
    'cost_of_revenue': ('PL', '累计', 'flow', '营业成本'),
    'profit': ('PL', '累计', 'flow', '净利润'),
    'parent_profit': ('PL', '累计', 'flow', '归属于母公司股东的净利润'),
    'operating_cash_flow': ('CF', '累计', 'flow', '经营活动产生的现金流量净额'),
    'assets': ('BS', '期末', 'instant', '资产总计'),
    'total_liabilities': ('BS', '期末', 'instant', '负债合计'),
}
JQ_FIELDS = {'revenue': 'Sales', 'parent_profit': 'NP', 'operating_cash_flow': 'CFO', 'assets': 'TA'}
YTD_CTX = {'CurrentYTDDuration', 'InterimDuration', 'CurrentInterimDuration'}
QTR_CTX = {'CurrentQuarterDuration'}
INST_CTX = {'CurrentQuarterInstant', 'InterimInstant', 'CurrentInterimInstant'}
GAP_ZH = {
    'report_missing': '来源中没有该期报告',
    'not_disclosed': '该期报告未单独披露此项',
    'no_csv': '该期报告没有 CSV',
    'not_in_jquants': 'J-Quants 决算短信不提供此项',
    'outside_jquants_window': '2024 年 4 月起无第一、三季度报告书，且该期超出 J-Quants 免费计划的数据窗口',
}
DOC_Q = {'140', '160'}


def stable_tag(element: str) -> str:
    """公司自定义科目的命名空间前缀随报告类型变化（丰田 jpcrp040300-q1r_E02144-000、-q2r_、030000-asr_），
    差分时会被当成不同科目；统一记为「company_ext:本地名」。标准科目保持原样。"""
    ns, _, local = element.partition(':')
    return element if ns in STANDARD_NS else f'company_ext:{local}'


def company_id(edinet_code: str) -> str:
    return f'EDINET:{edinet_code}'


def _num(v: Any) -> Decimal | None:
    s = str(v if v is not None else '').strip()
    if not s:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _quarter_of(period_end: str, fy_end_month: int) -> int:
    m = date.fromisoformat(period_end).month
    return ((m - fy_end_month - 1) % 12) // 3 + 1


def _fy_end(period_end: str, fy_end_month: int) -> str:
    d = date.fromisoformat(period_end)
    y = d.year if d.month <= fy_end_month else d.year + 1
    import calendar
    return f'{y}-{fy_end_month:02d}-{calendar.monthrange(y, fy_end_month)[1]:02d}'


def _ctx_facts(rows, ctxs):
    """指定上下文的合并值：本地名 -> (科目, 值, 项目名)。"""
    out = {}
    for r in rows:
        if r.get('コンテキストID') not in ctxs:
            continue
        el = r.get('要素ID', '')
        if ':' not in el:
            continue
        try:
            v = Decimal((r.get('値') or '').replace(',', ''))
        except InvalidOperation:
            continue
        local = el.split(':', 1)[1]
        if local in out and out[local][0].split(':')[0] in ('jppfs_cor', 'jpigp_cor', 'jpcrp_cor'):
            continue
        out[local] = (el, v, r.get('項目名', ''))
    return out


def edinet_disclosures(member, docs, client, years):
    """EDINET：返回 {fy: {(field, q): Disclosure}}、当季三个月值、缺口。"""
    cid = company_id(member['edinet_code'])
    fy_m = int(member['fiscal_year_end_month'])
    out: dict[int, dict] = {}
    three: dict[tuple, dict] = {}
    fetches = []
    for doc in sorted(docs, key=lambda d: d['submitDateTime']):
        end = doc['periodEnd']
        if doc['docTypeCode'] == '160':
            # 半期報告書的 periodStart/periodEnd 是整个财年（丰田 2024 年半期为 2024-04-01～2025-03-31），半年末按财年起点推算
            end = _half_end(doc.get('periodStart') or _fy_start(end))
            q = 2
        else:
            q = 4 if doc['docTypeCode'] == '120' else _quarter_of(end, fy_m)
        fy_end = end if q == 4 else _fy_end(end, fy_m)
        fy = fiscal_year_label(fy_end)
        if fy not in years or (fy in out and any(k[1] == q for k in out[fy])):
            continue  # 同一期取最早的原始提交
        if doc.get('csvFlag') != '1':
            out.setdefault(fy, {})[('__no_csv__', q)] = None
            continue
        try:
            files, meta = client.csv_files(doc['docID'])
        except SourceError:
            continue
        main = [t for n, t in files.items() if '/jpcrp' in n]
        if not main:
            continue
        rows = parse_csv(main[0])
        std = next((r.get('値') for r in rows if r.get('要素ID') == 'jpdei_cor:AccountingStandardsDEI'), None)
        fetches.append({'doc_id': doc['docID'], 'fetched_at': meta.get('fetched_at'), 'sha256': meta.get('sha256')})
        if q == 4:
            facts, std = facts_of(rows)
            ytd = inst = facts
        else:
            ytd, inst = _ctx_facts(rows, YTD_CTX), _ctx_facts(rows, INST_CTX)
            qtr = _ctx_facts(rows, QTR_CTX)
        fy_start = doc.get('periodStart') if q == 4 else None
        start = fy_start or _fy_start(fy_end)
        for fld, (_s, _d, kind, _z) in FIELD_MAP.items():
            v, src = pick(inst if kind == 'instant' else ytd, fld, std)
            if v is None:
                out.setdefault(fy, {})[(fld, q)] = None
                continue
            if kind == 'instant':
                per = CompanyPeriod(cid, fy, None if q == 4 else q, 'FY' if q == 4 else 'Q', None, end)
            else:
                per = CompanyPeriod(cid, fy, None if q == 4 else q, 'FY' if q == 4 else 'YTD', start, end)
            out.setdefault(fy, {})[(fld, q)] = Disclosure(
                per, fld, kind, v, 'edinet_api', doc['docID'], doc['submitDateTime'][:10], f"edinet@{doc['docID']}",
                'JPY', 'JPY', stable_tag(src['element']), 'reported', {'120': '有価証券報告書', '140': '四半期報告書', '160': '半期報告書'}[doc['docTypeCode']])
            if q in (2, 3) and kind == 'flow' and doc['docTypeCode'] == '140':
                t, _ = pick(qtr, fld, std)
                if t is not None:
                    three[(fld, fy, q)] = {'value': t}
    return out, three, fetches


def _half_end(fy_start: str) -> str:
    import calendar
    d = date.fromisoformat(fy_start)
    y, m = (d.year, d.month + 5) if d.month <= 7 else (d.year + 1, d.month - 7)
    return f'{y}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}'


def _fy_start(fy_end: str) -> str:
    d = date.fromisoformat(fy_end)
    import calendar
    y, m = (d.year - 1, d.month + 1) if d.month < 12 else (d.year, 1)
    return f'{y}-{m:02d}-01'


def jquants_disclosures(member, rows, years):
    """J-Quants：{fy: {(field, q): Disclosure}}（只取合并财务报表行，同一期取最早披露）。"""
    cid = company_id(member['edinet_code'])
    out: dict[int, dict] = {}
    for r in sorted(rows, key=lambda r: (r.get('DiscDate') or '', r.get('DiscNo') or '')):
        doc = str(r.get('DocType') or '')
        if 'FinancialStatements' not in doc or 'NonConsolidated' in doc:
            continue
        ptype = r.get('CurPerType')
        q = {'1Q': 1, '2Q': 2, '3Q': 3, 'FY': 4}.get(ptype)
        if not q or not r.get('CurFYEn') or not r.get('CurPerEn'):
            continue
        fy = fiscal_year_label(r['CurFYEn'])
        if fy not in years or (fy in out and any(k[1] == q for k in out[fy])):
            continue
        for fld, (_s, _d, kind, _z) in FIELD_MAP.items():
            col = JQ_FIELDS.get(fld)
            v = _num(r.get(col)) if col else None
            if v is None:
                out.setdefault(fy, {})[(fld, q)] = 'not_in_jquants' if not col else None
                continue
            end = r['CurPerEn']
            if kind == 'instant':
                per = CompanyPeriod(cid, fy, None if q == 4 else q, 'FY' if q == 4 else 'Q', None, end)
            else:
                per = CompanyPeriod(cid, fy, None if q == 4 else q, 'FY' if q == 4 else 'YTD', r['CurPerSt'], end)
            out.setdefault(fy, {})[(fld, q)] = Disclosure(
                per, fld, kind, v, 'jquants_api', str(r.get('DiscNo')), r['DiscDate'], f"jq@{r.get('DiscNo')}",
                'JPY', 'JPY', f'jquants:{col}', 'reported', doc[:60])
    return out


def build_jp_periods(sample: str, *, years: tuple[int, ...], edinet: EdinetClient | None = None,
                     jquants: JQuantsClient | None = None, days: list[str], root: Path | None = None,
                     publish: bool = True) -> dict[str, Any]:
    from ...ops.panel import Panel
    from ...samples import load_sample
    blob, _, meta = load_sample(sample)
    if (meta or {}).get('market') != 'jp':
        raise ValueError(f'{sample} 不是日本样本')
    panel = Panel.from_blob(blob, None)
    edinet = edinet or EdinetClient()
    jquants = jquants or JQuantsClient()
    members = meta['members']
    codes = {m['edinet_code']: m for m in members}
    docs: dict[str, list[dict]] = {}
    for d in days:
        for doc in edinet.documents(d):
            if (doc.get('edinetCode') in codes and doc.get('docTypeCode') in DOC_Q | {'120'}
                    and doc.get('withdrawalStatus') == '0' and doc.get('periodEnd')):
                docs.setdefault(doc['edinetCode'], []).append(doc)
    data, entities, coverage, gaps_all, recon, blocked, excluded, fetches = {}, {}, {}, {}, {}, {}, {}, []
    sources_used = {'edinet_api'}
    for m in members:
        code = m['code']
        m = {**m, 'fiscal_year_end_month': int(str(m['fiscal_year_end']).split('月')[0])}
        ed, three, f1 = edinet_disclosures(m, docs.get(m['edinet_code'], []), edinet, years)
        fetches += f1
        try:
            jrows, jmeta = jquants.summary(code)
            fetches.append({k: jmeta.get(k) for k in ('endpoint', 'code', 'fetched_at', 'sha256', 'rows')})
        except SourceError as exc:
            if exc.code != 'offline_cache_miss':
                raise
            jrows = []
        jq = jquants_disclosures(m, jrows, years)
        facts, gaps, cross = [], [], []
        for fy in years:
            jq_y = jq.get(fy, {})
            use_jq = any(isinstance(jq_y.get(('revenue', q)), Disclosure) for q in (1, 3))
            chosen = jq_y if use_jq else ed.get(fy, {})
            if use_jq:
                sources_used.add('jquants_api')
            for fld in FIELD_MAP:
                for q in range(1, 5):
                    f = chosen.get((fld, q))
                    if isinstance(f, Disclosure):
                        facts.append(f)
                        if use_jq and isinstance(e := ed.get(fy, {}).get((fld, q)), Disclosure):
                            a, b = Fraction(f.value), Fraction(e.value)
                            # 决算短信按百万日元截尾，容差取两边较粗的取整单位
                            tol = max(rounding_unit(f.value), rounding_unit(e.value))
                            st = 'match' if a == b else 'rounding' if abs(a - b) <= tol else 'conflict'
                            cross.append({'kind': 'cross_source', 'field': fld, 'fiscal_year': fy, 'quarter': q,
                                          'status': st, 'values': {'J-Quants': str(f.value), 'EDINET': str(e.value)},
                                          'difference': str(f.value - e.value)})
                        continue
                    if f == 'not_in_jquants':
                        state = 'not_in_jquants'
                    elif fy >= 2024 and q in (1, 3) and not use_jq:
                        state = 'outside_jquants_window'
                    elif ('__no_csv__', q) in chosen:
                        state = 'no_csv'
                    elif (fld, q) in chosen:
                        state = 'not_disclosed'
                    else:
                        state = 'report_missing'
                    gaps.append({'field': fld, 'fiscal_year': fy, 'quarter': q, 'state': state})
        if not facts:
            excluded[code] = '所选年份没有季度数据'
            continue
        annual = {y: {f: panel.raw(code, f, y) for f in FIELD_MAP if f in panel.fields}
                  for y in years if y in panel.year_map(code)}
        rc = reconcile_company(code, facts, three, annual, tuple(sorted(sources_used)), unit='日元',
                               labels=('季度累计', 'EDINET 当季三个月', '年度样本'), rounded=True)
        rc['checks'] += cross
        for c in cross:
            rc['summary'][c['status']] = rc['summary'].get(c['status'], 0) + 1
            if c['status'] == 'conflict':
                for q in (1, 2, 3, 4):
                    rc['blocked'][f"{c['fiscal_year']}Q{q}:{c['field']}"] = (
                        f"{c['fiscal_year']} 财年{FIELD_MAP[c['field']][3]}：J-Quants 与 EDINET 第{'一二三四'[c['quarter'] - 1]}季度累计值"
                        f"相差 {c['difference']} 日元，待人工核对")
        entities[code] = {'company_id': company_id(m['edinet_code']), 'symbol': code[:4], 'exchange': 'TSE',
                          'name': m.get('name') or code}
        data[code] = {}
        for f in facts:
            data[code].setdefault(str(f.period.fiscal_year), []).append(json.loads(encode(f)))
        for y in data[code]:
            data[code][y].sort(key=lambda r: (r['field'], r['period']['period_end']))
        coverage[code] = _coverage(facts, gaps, years, FIELD_MAP)
        gaps_all[code] = gaps
        recon[code] = rc
        if rc['blocked']:
            blocked[code] = rc['blocked']
    if not data:
        raise ValueError('没有任何公司取到季度数据：' + json.dumps(excluded, ensure_ascii=False))
    totals = {'companies': len(members), 'with_data': len(data), 'excluded': excluded,
              'candidate_company_quarters': len(members) * len(years) * 4,
              'reports': sum(c['reports'] for c in coverage.values())}
    manifest = {
        'sample': sample, 'market': 'jp', 'currency': 'JPY', 'adapter': ADAPTER,
        'annual': {'panel_csv_sha256': panel.dataset_sha256},
        'entities': entities, 'field_map_version': FIELD_MAP_VERSION,
        'field_map': {f: {'sheet': s, 'column': c, 'kind': k, 'zh': z,
                          'edinet_candidates': ANNUAL_MAP.get(f, []), 'jquants': JQ_FIELDS.get(f)}
                      for f, (s, c, k, z) in FIELD_MAP.items()},
        'sources': [public_view(s) for s in sorted(sources_used)],
        'fiscal_years': list(years), 'version_policy': VERSION_POLICY,
        'note': period_store.MARKET_NOTE['jp'],
        'coverage': {'totals': totals, 'companies': coverage},
        'gap_states': GAP_ZH, 'blocked': blocked,
        'fetches': fetches,
        'built_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    if not publish:
        return {'manifest': manifest, 'data': data, 'reconciliation': recon, 'gaps': gaps_all}
    vid = period_store.publish(sample, manifest, data, {'reconciliation.json': recon, 'gaps.json': gaps_all}, root=root)
    return {'version': vid, 'totals': totals, 'blocked': blocked,
            'reconciliation': {c: r['summary'] for c, r in recon.items()}}
