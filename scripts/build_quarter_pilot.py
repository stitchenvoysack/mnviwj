# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""美股汽车整车季度数据：从冻结的 10-Q/10-K 原始披露生成，按版本发布到 ``samples/periods/us_sic3711``。

用法（仓库根目录）：
    PYTHONPATH=. .isolated/bin/python scripts/build_quarter_pilot.py            # 读本地 SEC 缓存重建并发布
    PYTHONPATH=. .isolated/bin/python scripts/build_quarter_pilot.py --from-frozen samples/quarterly/us_sic3711.json
        # B7-0：把旧试点文件原样迁成期间版本（不联网，数据逐条不变）

研究只读发布后的版本；旧快照里冻结的 ``quarter_v1`` 仍按原方式复算。
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

from finance_lab import period_store
from finance_lab.periods import encode
from finance_lab.samples import load_sample
from finance_lab.sources.registry import public_view

SAMPLE = 'us_sic3711'
FIELD_MAP_VERSION = 'sec-quarter-tags-v1'
ADAPTER = 'finance_lab.sources.edgar.quarters@1'
# 字段 -> (报表, XBRL 标签说明, 流量或余额, 中文名)；具体标签按 sources/edgar/concepts.py 的既有规则选取
FIELD_MAP = {
    'revenue': ('income', 'Revenues 等收入标签', 'flow', '营业收入'),
    'cost_of_revenue': ('income', 'CostOfRevenue 等成本标签', 'flow', '营业成本'),
    'profit': ('income', 'ProfitLoss / NetIncomeLoss', 'flow', '净利润'),
    'operating_cash_flow': ('cashflow', 'NetCashProvidedByUsedInOperatingActivities', 'flow', '经营活动现金流净额'),
    'assets': ('balance', 'Assets', 'instant', '总资产'),
    'total_liabilities': ('balance', 'Liabilities', 'instant', '总负债'),
}


def fetch_companies(blob: bytes, meta: dict) -> tuple[dict, dict]:
    from finance_lab.sources.edgar.client import EdgarClient
    from finance_lab.sources.edgar.quarters import quarterly_disclosures

    client = EdgarClient(offline=True)
    companies, errors = {}, {}
    for m in meta['members']:
        code, cik = m['ticker'], m['cik']
        source, _ = client.company_facts(cik)
        periods = meta['periods'][code]
        years = {}
        for y, fy in sorted(periods.items()):
            prev = periods.get(str(int(y) - 1))
            if not prev:
                continue  # 没有确认的上年期末，财年起点不可知
            start = (date.fromisoformat(prev['period_end']) + timedelta(days=1)).isoformat()
            try:
                data = list(quarterly_disclosures(source, cik=cik, year=int(y), start=start, end=fy['period_end']))
                if any(f.form == '10-K' and f.accession != fy['accn'] for f in data):
                    raise ValueError('年报版本不一致')
                if data:
                    years[y] = [json.loads(encode(f)) for f in data]
            except ValueError as exc:
                errors[f'{code}/{y}'] = str(exc)
        if years:
            companies[code] = years
    return companies, errors


def _book_coverage(blob: bytes, meta: dict, companies: dict, years: list[int]) -> dict:
    """按研究实际使用的取值规则（QuarterBook：直接披露与累计差分并存）统计可算单季和滚动四季期数。"""
    from finance_lab.ops import Panel
    from finance_lab.period_values import QuarterBook

    panel = Panel.from_blob(blob, {**meta, 'quarter_v1': companies})
    out = {}
    for code, ys in companies.items():
        book = QuarterBook(panel, code, None)
        rows = [r for rr in ys.values() for r in rr]
        fields = {}
        for fld, (_, _, kind, zh) in FIELD_MAP.items():
            singles = ttm = 0
            for y in years:
                for q in range(1, 5):
                    try:
                        book.single(fld, y, q)
                        singles += 1
                    except (ValueError, KeyError, LookupError):
                        continue
                    if kind == 'flow':
                        try:
                            book.ttm(fld, y, q)
                            ttm += 1
                        except (ValueError, KeyError, LookupError):
                            pass
            mine = [r for r in rows if r['field'] == fld]
            fields[fld] = {'zh': zh, 'reported': len(mine), 'with_notice_date': sum(1 for r in mine if r.get('filed_at')),
                           'single_computable': singles, 'ttm_computable': ttm, 'gaps': {}}
        out[code] = {'candidate_quarters': len(years) * 4,
                     'reports': len({r['accession'] for r in rows}), 'fields': fields}
    return out


def build(frozen: Path | None = None, *, root: Path | None = None) -> str:
    blob, _, meta = load_sample(SAMPLE)
    sha = hashlib.sha256(blob).hexdigest()
    if frozen:
        payload = json.loads(frozen.read_text(encoding='utf-8'))
        if payload['sha256'] != sha:
            raise ValueError('旧试点文件绑定的年度样本与当前样本不一致')
        companies, errors = payload['companies'], payload.get('errors') or {}
    else:
        companies, errors = fetch_companies(blob, meta)
    ciks = {m['ticker']: m['cik'] for m in meta['members']}
    entities = {c: {'company_id': f'SEC:{int(ciks[c]):010d}', 'symbol': c} for c in companies}  # 币种在清单层
    years = sorted({int(y) for ys in companies.values() for y in ys})
    coverage = _book_coverage(blob, meta, companies, years)
    totals = {f: {k: sum(cov['fields'][f][k] for cov in coverage.values()) for k in ('reported', 'single_computable', 'ttm_computable')}
              for f in FIELD_MAP}
    manifest = {
        'sample': SAMPLE, 'market': 'us', 'currency': 'USD', 'adapter': ADAPTER,
        'annual': {'panel_csv_sha256': sha},
        'entities': entities, 'field_map_version': FIELD_MAP_VERSION,
        'field_map': {f: {'sheet': s, 'column': c, 'kind': k, 'zh': z} for f, (s, c, k, z) in FIELD_MAP.items()},
        'sources': [public_view('sec_companyfacts')],
        'fiscal_years': years, 'version_policy': 'sec-filing-v1',
        'note': period_store.MARKET_NOTE['us'],
        'coverage': {'totals': totals, 'companies': coverage},
        'gap_states': {}, 'blocked': {},
    }
    gaps = [{'company': k.split('/')[0], 'fiscal_year': k.split('/')[1], 'state': 'format', 'reason': v}
            for k, v in sorted(errors.items())]
    return period_store.publish(SAMPLE, manifest, companies, {'gaps.json': gaps}, root=root)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--from-frozen', type=Path, help='旧试点文件路径，原样迁成期间版本')
    print(build(ap.parse_args().from_frozen))
