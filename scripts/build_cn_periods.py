# free signals: https://194-242-56-10.sslip.io/m/gh
"""B5-2：为 A 股年度样本生成季度期间数据并发布到 samples/periods/<样本>/。

用法（在 finance-lab 目录）：
    PYTHONPATH=. .isolated/bin/python scripts/build_cn_periods.py cn_1858ffc4 --years 2019-2026
    加 --refresh 重新联网获取（内容未变时不新增缓存版本），加 --offline 只读本地缓存。
"""
import argparse
import json

from finance_lab.sources.cn.period_build import build_cn_periods


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('sample')
    ap.add_argument('--years', default='2019-2026')
    ap.add_argument('--refresh', action='store_true')
    ap.add_argument('--offline', action='store_true')
    a = ap.parse_args()
    lo, hi = (int(x) for x in a.years.split('-'))
    out = build_cn_periods(a.sample, years=tuple(range(lo, hi + 1)), refresh=a.refresh, offline=a.offline)
    bad = [e for e in out['log'] if e['status'] != 'ok']
    print(json.dumps({k: out[k] for k in ('version', 'totals', 'blocked', 'reconciliation')}, ensure_ascii=False, indent=1))
    print('非成功的采集项：', json.dumps(bad, ensure_ascii=False) if bad else '无')


if __name__ == '__main__':
    main()
