# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""韩国按 KRX 业种（KSIC）建年报样本的命令行入口，与网页导入共用同一份代码。

规则见 finance_lab/sources/kr/industry.py。
用法：PYTHONPATH=. .isolated/bin/python scripts/build_kr_industry.py [--key ...] [--offline]
"""
from __future__ import annotations

import argparse
import json

from finance_lab.sources.kr.industry import INDUSTRIES, build

BUILT_IN_B7 = ['kr_ksic_vehicles', 'kr_ksic_semis']  # 不带 --key 时的默认范围

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key', nargs='+', default=BUILT_IN_B7, choices=list(INDUSTRIES))
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    for key in args.key:
        print(json.dumps(build(key, offline=args.offline), ensure_ascii=False), flush=True)
