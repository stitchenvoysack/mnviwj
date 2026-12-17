"""A 股按证监会行业分类建年报样本的命令行入口，与网页导入共用同一份代码。

规则见 finance_lab/sources/cn/industry.py。
用法：PYTHONPATH=. .isolated/bin/python scripts/build_cn_industry.py [--key ...] [--offline]
"""
from __future__ import annotations

import argparse
import json

from finance_lab.sources.cn.industry import INDUSTRIES, build

BUILT_IN_B7 = ['cn_csrc_c36_vehicles', 'cn_csrc_c39_semis', 'cn_csrc_c15_beverages']  # 不带 --key 时的默认范围

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key', nargs='+', default=BUILT_IN_B7, choices=list(INDUSTRIES))
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    for key in args.key:
        r = build(key, offline=args.offline)
        reasons: dict[str, int] = {}
        for e in r.pop('excluded'):
            reasons[e['reason']] = reasons.get(e['reason'], 0) + 1
        print(json.dumps({**r, 'by_reason': reasons}, ensure_ascii=False), flush=True)
