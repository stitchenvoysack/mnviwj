# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""D-01 回填：从已构建美股样本的 provenance.json 补写 panel.json 的期末日期与 10-K 申报日期（不联网、不改 CSV）。

新构建的样本由 build.py 直接写入 periods；本脚本只用于此前构建、缓存已不完整的样本。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def backfill(sample_dir: Path) -> int:
    meta_p, prov_p = sample_dir / 'panel.json', sample_dir / 'provenance.json'
    meta = json.loads(meta_p.read_text(encoding='utf-8'))
    prov = json.loads(prov_p.read_text(encoding='utf-8'))['values']
    periods: dict[str, dict[str, dict]] = {}
    for code, years in prov.items():
        for y, fields in years.items():
            filing = fields.get('_filing') or {}
            accn = filing.get('accn')
            # 申报日期：取与该年原始 10-K 申报编号一致的任一数值的申报日期
            filed = next((v.get('filed') for k, v in fields.items()
                          if k != '_filing' and isinstance(v, dict) and v.get('accn') == accn and v.get('filed')), None)
            periods.setdefault(code.split('.')[0], {})[y] = {'period_end': filing.get('period_end'), 'filed': filed, 'accn': accn}
    meta['periods'] = periods
    meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
    return sum(len(v) for v in periods.values())


if __name__ == '__main__':
    roots = [Path(a) for a in sys.argv[1:]] or sorted((ROOT / 'samples/edgar').glob('us_sic*'))
    for d in roots:
        if (d / 'provenance.json').is_file():
            print(d.name, backfill(d), '个公司年度')
