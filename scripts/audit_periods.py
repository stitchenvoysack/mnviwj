# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Offline verification of extended EDGAR samples. Run after scripts.extend_annual."""
import csv
import json
from fractions import Fraction
from pathlib import Path

from finance_lab.ops import Panel, run_program, replay_program
from finance_lab.periods import annual_disclosures, encode
from finance_lab.quarters import single_quarter, ttm, trailing_margin, quarter_change
from finance_lab.sources.edgar.client import EdgarClient
from finance_lab.sources.edgar.concepts import CONCEPTS
from finance_lab.sources.edgar.quarters import FIELDS, quarterly_disclosures
from finance_lab.storage import load_period_snapshot, save_period_snapshot


def inventory(root=Path('samples')):
    paths = {file.parent for file in root.rglob('panel.csv')}
    paths.update(root/'edgar'/f'us_sic{sic}' for sic in ('2834', '6331'))
    result = {}
    for path in sorted(paths):
        key = str(path.relative_to(root))
        if not (path/'panel.csv').exists():
            result[key] = dict(status='not_installed')
            continue
        with (path/'panel.csv').open(encoding='utf-8-sig') as f:
            rows = list(csv.DictReader(f))
        meta = json.loads((path/'panel.json').read_text())
        counts = {year:len({r['code'] for r in rows if r['year'] == year})
                  for year in sorted({r['year'] for r in rows})}
        result[key] = dict(status='installed', source=meta.get('source'), reports=counts,
                           companies=len({r['code'] for r in rows}))
    return result


def coverage(directory, meta):
    blob = (directory/'panel.csv').read_bytes()
    panel = Panel.from_blob(blob, meta)
    out = {}
    for mode in ('dynamic', 'fixed', 'balanced'):
        args = dict(metric='revenue', start_year=2016, end_year=2025, sample_mode=mode)
        record = run_program({'steps':[dict(id='R1', op='coverage', args=args)]}, panel)
        if not replay_program(record, blob, meta)['ok']:
            raise ValueError(f'{mode} 覆盖矩阵复算失败')
        data = record['results'][0]['output']
        for period, total in zip(data['cohort']['periods'], data['per_year'], strict=True):
            if len(period['effective']) != total['available_n']:
                raise ValueError('有效名单和覆盖矩阵人数不符')
        out[mode] = data
    return out


def check_filing_anchors(annual):
    # Independently transcribed 10-K table entries in USD millions.
    with (Path(__file__).resolve().parents[1]/'docs/sec_annual_anchors.csv').open() as f:
        anchors = {(x['ticker'], int(x['year']), x['field']):x for x in csv.DictReader(f)}
    if len(anchors) != 48:
        raise ValueError('原文核对清单不完整')
    for industry in annual.values():
        for row in industry['checked']:
            anchor = anchors.pop((row['code'],row['year'],row['field']))
            e = row['evidence']
            if (not row['verified'] or Fraction(e['value']) != 1000000 * Fraction(anchor['usd_millions'])
                    or e['accn'].replace('-', '') != anchor['source'].split('/')[-2]):
                raise ValueError(f"原文核对失败 {row['code']} {row['year']} {row['field']}")
            row.update(source=anchor['source'], comparative=anchor['comparative']=='true')
    if anchors:
        raise ValueError('存在未核对的申报原文')


def audit_years(root, sic, client):
    directory = root / sic
    meta = json.loads((directory / 'panel.json').read_text())
    panel = Panel.from_blob((directory / 'panel.csv').read_bytes(), meta)
    provenance = json.loads((directory / 'provenance.json').read_text())
    facts = list(annual_disclosures(panel, provenance))
    db = root / 'annual.duckdb'
    key = save_period_snapshot(db, facts)
    if sorted(map(encode, facts)) != [encode(x) for x in load_period_snapshot(db, key)]:
        raise ValueError('披露快照读写不一致')
    audit = []
    for member in meta['members']:
        code = member['ticker']
        if not all(panel.has_year(code, y) for y in (2016, 2025)):
            continue
        source, _ = client.company_facts(member['cik'])
        for year in (2016, 2025):
            for field in ('revenue','profit','assets','operating_cash_flow'):
                data = provenance['values'][member['code']][str(year)][field]
                tag = (data.get('concept') or '').removeprefix('us-gaap:')
                proxy = tag == 'derived: NetIncomeLoss'
                if proxy:
                    tag = 'NetIncomeLoss'
                raw = source['facts']['us-gaap'].get(tag, {}).get('units', {}).get('USD', [])
                matches = [x for x in raw if x.get('accn') == data.get('accn')
                           and x.get('end') == data.get('period_end') and x.get('start') == data.get('period_start')
                           and x.get('filed') == data.get('filed') and x.get('form') == '10-K']
                values = {Fraction(str(x['val'])) for x in matches}
                ok = len(values) == 1 and panel.raw(code, field, year) in values
                if proxy:
                    minority = source['facts']['us-gaap'].get(
                        'NetIncomeLossAttributableToNoncontrollingInterest', {}).get('units', {}).get('USD', [])
                    ok = ok and not any(x.get('accn') == data.get('accn') and
                                        x.get('start') == data.get('period_start') and
                                        x.get('end') == data.get('period_end') for x in minority)
                audit.append(dict(code=code, year=year, field=field, evidence=data, verified=ok,
                                  status=('matched_proxy' if proxy else 'matched') if ok else 'requires_review'))
        if len(audit) >= 24:
            break
    return dict(revenue_coverage=coverage(directory, meta), snapshot=key, fields=len(facts), rows=sum(len(panel.year_map(c)) for c in panel.codes),
                checked=audit, matched=sum(r['verified'] for r in audit))


def audit_quarters(client, cik, year=2025):
    source, _ = client.company_facts(cik)
    items = list(quarterly_disclosures(source, cik=cik, year=year, start=f'{year}-01-01', end=f'{year}-12-31'))
    results, issues, series, windows = {}, [], {}, {}
    for field in FIELDS:
        obs = {(v.period.fiscal_quarter or 4, v.period.period_type):v for v in items if v.field == field}
        points = []
        for i in range(1,5):
            try:
                if CONCEPTS[field]['kind'] == 'instant':
                    p = single_quarter(obs[i, 'Q' if i < 4 else 'FY'])
                else:
                    cur = obs[i, 'YTD' if i < 4 else 'FY']
                    prev = obs.get((i-1,'YTD'))
                    direct = obs.get((i,'Q'))
                    p = single_quarter(cur, prev, direct=direct)
                points.append(p)
            except (KeyError, ValueError) as exc:
                issue = dict(field=field, quarter=i, reason='缺少可匹配的直接字段或累计输入' if isinstance(exc,KeyError) else str(exc))
                if '冲突' in str(exc):
                    issue.update(inputs=[json.loads(encode(f)) for f in (direct,cur,prev)],
                                 reported=str(direct.value), calculated=str(single_quarter(cur,prev).value))
                issues.append(issue)
        results[field] = [dict(quarter=x.quarter, start=x.start, end=x.end, available_on=x.available_on,
                               value=str(x.value), method=x.method, evidence=[json.loads(encode(f)) for f in x.inputs],
                               **({'rounding': dict(calculated=str(x.rounding['calculated']), unit=x.rounding['unit'])}
                                  if x.rounding else {}))
                          for x in points]
        if len(points) == 4 and CONCEPTS[field]['kind'] == 'flow':
            window = ttm(points)
            # 采用直接披露值的季度可能与差分差一个取整单位，合计允许相应的差额
            slack = sum(p.rounding['unit'] for p in points if p.rounding)
            if abs(window.value - Fraction(obs[4,'FY'].value)) > slack:
                issues.append(dict(field=field,reason='四季合计与年报不符'))
            else:
                series[field] = points
                windows[field] = dict(method=window.method, value=str(window.value),
                                      available_on=window.available_on,
                                      refs=[f'/results/{field}/{i}' for i in range(4)],
                                      q4_minus_q3=str(quarter_change(points[3],points[2],mode='qoq').value))
    margin = None
    if 'revenue' in series and 'profit' in series:
        margin = str(trailing_margin(series['profit'],series['revenue']))
    return dict(cik=cik, year=year, results=results, windows=windows, ttm_margin_pct=margin, issues=issues)


if __name__ == '__main__':
    root = Path('reports/g2_13b')
    client = EdgarClient(offline=True)
    annual = {sic: audit_years(root, sic, client) for sic in ['3711','3674']}
    check_filing_anchors(annual)
    quarterly = {code:audit_quarters(client,cik) for code,cik in [('TSLA',1318605),('F',37996),('GM',1467858)]}
    report = dict(inventory=inventory(), annual=annual, quarterly=quarterly, network_requests=client.stats['network'])
    (root / 'audit.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for sic, a in annual.items():
        print(sic, a['fields'], a['rows'], a['matched'], [r['code'] for r in a['checked'][::8]])
    for ticker, q in quarterly.items():
        print(ticker, q['ttm_margin_pct'], [i['reason'] for i in q['issues']])
