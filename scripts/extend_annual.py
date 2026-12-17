# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Rebuild a fixed EDGAR roster for 2016–2025 under reports/; --install replaces the
installed panel only when every overlapping cell matches and no member was dropped."""
import argparse
import shutil
import csv
import hashlib
import json
from decimal import Decimal
from pathlib import Path

from finance_lab.sources.edgar.build import SAMPLES_ROOT, extend_frozen_sample, sample_dir
from finance_lab.sources.edgar.client import EdgarClient


def rows(directory):
    with (directory / 'panel.csv').open(encoding='utf-8-sig') as stream:
        return {(r['code'], int(r['year'])): r for r in csv.DictReader(stream)}


def build(sic, start, end, root, offline=True):
    src = sample_dir(sic)
    dst = Path(root) / sic
    meta = json.loads((src / 'panel.json').read_text())
    result = extend_frozen_sample(meta, tuple(range(start, end + 1)), client=EdgarClient(offline=offline), out_dir=dst)
    old, new = rows(src), rows(dst)
    diffs = []
    checked = 0
    for k, before in old.items():
        if not start <= k[1] <= end:
            continue
        if k not in new:
            diffs.append([*k, 'missing_row'])
            continue
        for field in meta['fields']:
            a, b = before[field], new[k][field]
            checked += 1
            if a != b and (not a or not b or Decimal(a) != Decimal(b)):
                diffs.append([*k, field, a, b])
    result.update(checked_cells=checked, differences=diffs,
                  original_sha256=hashlib.sha256((src / 'panel.csv').read_bytes()).hexdigest(),
                  extended_sha256=hashlib.sha256((dst / 'panel.csv').read_bytes()).hexdigest(),
                  by_year={y: sum(k[1] == y for k in new) for y in range(start, end+1)})
    (dst / 'comparison.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    installed = sorted(p.name.removeprefix('us_sic') for p in SAMPLES_ROOT.glob('us_sic*') if (p / 'panel.json').exists())
    parser.add_argument('--sic', nargs='+', default=installed, choices=installed)
    parser.add_argument('--start', type=int, default=2016)
    parser.add_argument('--end', type=int, default=2025)
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--install', action='store_true', help='通过核对后替换 samples/edgar 下的已安装样本')
    args = parser.parse_args()
    failed = False
    for sic in args.sic:
        report = build(sic, args.start, args.end, 'reports/g2_13b', not args.online)
        bad = bool(report['differences'] or report['excluded'])
        failed |= bad
        print(sic, report['by_year'], report['checked_cells'], 'differences', len(report['differences']),
              'excluded', len(report['excluded']))
        if args.install and not bad:
            src = Path('reports/g2_13b') / sic
            for name in ('panel.csv', 'panel.json', 'provenance.json'):
                shutil.copyfile(src / name, sample_dir(sic) / name)
            print(sic, 'installed')
    raise SystemExit(int(failed))
