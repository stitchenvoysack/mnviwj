# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Rebuild installed A-share custom samples for 2016–2025 under reports/; --install replaces the
installed panel only when every overlapping cell matches and no member was dropped."""
import argparse
import csv
import json
import shutil
from decimal import Decimal
from pathlib import Path

from finance_lab.sources.cn.build import CN_ROOT, build_cn_sample
from finance_lab.sources.cn.client import AkClient

OUT = Path('reports/g2_13b/cn')


def rows(directory):
    with (directory / 'panel.csv').open(encoding='utf-8-sig') as stream:
        return {(r['code'], int(r['year'])): r for r in csv.DictReader(stream)}


def build(key, start, end, offline=True):
    src = CN_ROOT / key
    meta = json.loads((src / 'panel.json').read_text())
    name = meta['title'].removeprefix('A股·').rsplit(' ', 1)[0]
    codes = [m['code'] for m in meta['members']]
    result = build_cn_sample(name, codes, years=tuple(range(start, end + 1)),
                             client=AkClient(offline=offline), out_root=OUT)
    if result['sample'] != key:
        raise SystemExit(f'{key}: 重建后名单变了（{result["sample"]}）')
    old, new = rows(src), rows(OUT / key)
    diffs, checked = [], 0
    for k, before in old.items():
        if k not in new:
            diffs.append([*k, 'missing_row'])
            continue
        for field in meta['fields']:
            a, b = before[field], new[k][field]
            checked += 1
            if a != b and (not a or not b or Decimal(a) != Decimal(b)):
                diffs.append([*k, field, a, b])
    report = {**result, 'checked_cells': checked, 'differences': diffs,
              'by_year': {y: sum(k[1] == y for k in new) for y in range(start, end + 1)}}
    (OUT / key / 'comparison.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


if __name__ == '__main__':
    installed = sorted(p.name for p in CN_ROOT.glob('cn_*') if (p / 'panel.json').exists()
                       and not json.loads((p / 'panel.json').read_text()).get('csrc_code'))  # 只含自选组合
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key', nargs='+', default=installed, choices=installed)
    parser.add_argument('--start', type=int, default=2016)
    parser.add_argument('--end', type=int, default=2025)
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--install', action='store_true')
    args = parser.parse_args()
    failed = False
    for key in args.key:
        r = build(key, args.start, args.end, not args.online)
        bad = bool(r['differences'] or r['excluded'])
        failed |= bad
        print(key, r['by_year'], r['checked_cells'], 'differences', len(r['differences']), 'excluded', r['excluded'])
        if args.install and not bad:
            for name in ('panel.csv', 'panel.json', 'provenance.json'):
                shutil.copyfile(OUT / key / name, CN_ROOT / key / name)
            print(key, 'installed')
    raise SystemExit(int(failed))
