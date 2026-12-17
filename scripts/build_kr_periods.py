"""B7-3：为韩国年报样本发布季度期间数据（默认 2019–2025）。"""
import argparse
import json

from finance_lab.sources.kr.client import DartClient
from finance_lab.sources.kr.quarters import build_kr_periods

if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('sample', nargs='+')
    ap.add_argument('--years', default='2019-2025')
    ap.add_argument('--offline', action='store_true')
    a = ap.parse_args()
    lo, hi = map(int, a.years.split('-'))
    for s in a.sample:
        r = build_kr_periods(s, years=tuple(range(lo, hi + 1)), client=DartClient(offline=a.offline))
        print(s, json.dumps({k: r[k] for k in ('version', 'totals', 'blocked', 'reconciliation', 'network')},
                            ensure_ascii=False), flush=True)
