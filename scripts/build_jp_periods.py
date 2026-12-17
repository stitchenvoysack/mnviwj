"""B7-4：为日本年报样本发布季度期间数据（默认 2019–2025）。

EDINET 书类一览只读本机缓存（先跑 scripts/scan_edinet.py）；J-Quants 免费计划每分钟 5 次，按公司缓存。
"""
import argparse
import json
from datetime import date, timedelta

from finance_lab.sources.jp.client import EdinetClient, JQuantsClient
from finance_lab.sources.jp.quarters import build_jp_periods

if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('sample', nargs='+')
    ap.add_argument('--years', default='2019-2025')
    ap.add_argument('--offline', action='store_true')
    a = ap.parse_args()
    lo, hi = map(int, a.years.split('-'))
    ed = EdinetClient(offline=a.offline)
    days, d = [], date(lo, 4, 1)
    while d <= date.today() - timedelta(days=8):
        if (ed.cache_dir / 'documents' / f'{d.isoformat()}.json').is_file():
            days.append(d.isoformat())
        d += timedelta(days=1)
    for s in a.sample:
        r = build_jp_periods(s, years=tuple(range(lo, hi + 1)), edinet=ed, jquants=JQuantsClient(offline=a.offline),
                             days=days)
        print(s, json.dumps({k: r[k] for k in ('version', 'totals', 'blocked', 'reconciliation')}, ensure_ascii=False),
              flush=True)
