"""B7-6：按 samples/xm_definitions.json 组合跨市场数据集（只拼接已发布的年报样本，不重新取数）。

- 金额保留各公司原币，不做汇率换算；panel.json 的 company_currency 记录每家公司的币种，
  引擎据此拒绝跨币种的金额比较（比率、增速可比）。
- 代码加市场后缀避免撞号：A 股保持 6 位代码，韩国 ``005380.KR``，日本 ``7203.JP``，美股保持交易代码。
- 记录各成分样本的 panel.csv 哈希；成分样本更新后需重新组合。
"""
import argparse
import csv
import hashlib
import io
import json
from datetime import date

from finance_lab.samples import ROOT, SAMPLES, sample_metadata
from finance_lab.schema import ALL_REGISTERED_FIELDS

XM_ROOT = ROOT / 'samples/xm'
DEFS = ROOT / 'samples/xm_definitions.json'
MARKET_ZH = {'us': '美股', 'cn': 'A股', 'kr': '韩股', 'jp': '日股'}


def market_of(key, meta):
    return meta.get('market') or ('us' if key.startswith('us_') else 'cn')


def new_code(code, market):
    if market == 'kr':
        return f'{code}.KR'
    if market == 'jp':
        return f'{code[:4]}.JP' if len(code) == 5 and code.endswith('0') else f'{code}.JP'
    return code


def build(key, spec):
    fields = list(ALL_REGISTERED_FIELDS)
    out_rows, members, periods, currency, comps, value_states = [], [], {}, {}, [], {}
    for comp in spec['components']:
        sk = comp['sample']
        meta = sample_metadata(sk)
        market = market_of(sk, meta)
        cur = meta.get('currency') or ('USD' if market == 'us' else 'CNY')
        path = SAMPLES[sk][1]
        blob = path.read_bytes()
        rows = list(csv.DictReader(io.StringIO(blob.decode('utf-8-sig'))))
        want = set(comp.get('codes') or [])
        by_code = {}
        for m in meta.get('members') or []:
            by_code[str(m['code']).split('.')[0] if market == 'us' else str(m['code'])] = m
        picked = set()
        for r in rows:
            raw = r['code'].split('.')[0] if market == 'us' else r['code']
            if want and raw not in want:
                continue
            code = new_code(raw, market)
            picked.add(raw)
            out_rows.append([code, r['name'], spec['industry'], r['year'], MARKET_ZH[market],
                             *[r.get(f, '') for f in fields]])
            for f in fields:
                st = (meta.get('value_states') or {}).get(f"{r['code']}|{r['year']}|{f}")
                if st:
                    value_states[f"{code}|{r['year']}|{f}"] = st
        missing = want - picked
        if missing:
            raise SystemExit(f'{sk} 中没有这些公司：{sorted(missing)}')
        for raw in sorted(picked):
            code = new_code(raw, market)
            m = by_code.get(raw) or {}
            currency[code] = cur
            src_periods = (meta.get('periods') or {}).get(raw) or (meta.get('periods') or {}).get(m.get('code', ''), {})
            periods[code] = src_periods
            members.append({'code': code, 'name': m.get('name') or raw, 'aliases': m.get('aliases') or [],
                            'market': market, 'currency': cur, 'component': sk, 'component_code': raw,
                            **({'accounting_standards': m['accounting_standards']} if m.get('accounting_standards') else {}),
                            **({'fiscal_year_end': m['fiscal_year_end']} if m.get('fiscal_year_end') else {})})
        comps.append({'sample': sk, 'market': market, 'currency': cur, 'title': meta.get('title'),
                      'panel_csv_sha256': hashlib.sha256(blob).hexdigest(), 'companies': len(picked),
                      'source': meta.get('source'), 'source_ids': meta.get('source_ids') or []})
    out_rows.sort(key=lambda r: (r[0], int(r[3])))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(['code', 'name', 'industry', 'year', 'sub_industry', *fields])
    w.writerows(out_rows)
    years = sorted({int(r[3]) for r in out_rows})
    src_ids = sorted({s for c in comps for s in c['source_ids']})
    meta = {
        'schema_version': 2,
        'title': f"{spec['title']} {years[0]}–{years[-1]}",
        'source': '组合：' + '；'.join(f"{c['title']}（{c['companies']} 家）" for c in comps),
        'source_ids': src_ids,
        'kind': 'composite',
        'unit': '原币',
        'currency': 'MIXED',
        'company_currency': currency,
        'scope': '合并',
        'market': 'xm',
        'industry_standard': '组内定义的跨市场组合（各成分样本按本市场行业分类选出）',
        'industry_version': date.today().isoformat(),
        'statement_template': 'general',
        'as_of': f'{years[-1]}-12-31',
        'selection_as_of': date.today().isoformat(),
        'report_periods': years,
        'info_available_as_of': max((p.get('filed') or '' for c in periods.values() for p in c.values()), default=None),
        'panel_mode': 'unbalanced',
        'point_in_time_note': '金额为各公司原币，不做汇率换算；跨币种只比较比率与增速。各市场财年截止月不同，按统一财年标签对齐。',
        'fields': fields,
        'columns': {f: '沿用成分样本' for f in fields},
        'value_states': value_states,
        'license_scope': '沿用各成分样本的授权；任一来源未核实转发授权时，导出包不含原始数据',
        'fiscal_year_rule': '期末在 6 月及以后记为当年，否则记为上一年',
        'selection_rules': [f"{c['title']}：{c['companies']} 家" for c in comps],
        'exclusions_summary': {'listed_count': len(members), 'member_count': len(members), 'excluded_count': 0,
                               'by_reason': {}, 'excluded': []},
        'components': comps,
        'members': members,
        'periods': periods,
        'source_fetch_count': 0,
    }
    out = XM_ROOT / key
    out.mkdir(parents=True, exist_ok=True)
    (out / 'panel.csv').write_bytes(buf.getvalue().encode('utf-8'))
    (out / 'panel.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
    return {'sample': key, 'members': len(members), 'rows': len(out_rows), 'currencies': sorted(set(currency.values()))}


if __name__ == '__main__':
    defs = json.loads(DEFS.read_text(encoding='utf-8'))['datasets']
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--key', nargs='+', default=list(defs), choices=list(defs))
    for k in ap.parse_args().key:
        print(json.dumps(build(k, defs[k]), ensure_ascii=False))
