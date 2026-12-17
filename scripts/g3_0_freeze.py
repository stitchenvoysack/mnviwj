"""G3-0：冻结两条执行链的现有行为（tests/g3_baseline.py 的全部场景）。

每个场景连续运行两次，摘要不一致即报错、不写文件。输出：
- tests/fixtures/g3_baseline/baseline.json：各场景的摘要、计数、版本、耗时，以及跳过项所缺资料；
- tests/fixtures/g3_baseline/observations/<场景>.json：clean 组的规范化观测值，供后续阶段逐项比对差异；
- local 组（日韩、真实跨市场样本，来源授权未确认）只在仓库记录摘要与计数，观测值写到 data/g3_baseline_local/（不入库）。

用法：PYTHONPATH=. .isolated/bin/python scripts/g3_0_freeze.py [场景编号 ...]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.g3_baseline import BASELINE_DIR, BASELINE_VERSION, SCENARIOS, available, run_scenario  # noqa: E402

LOCAL_DIR = ROOT / 'data' / 'g3_baseline_local'


def main(only: list[str]) -> int:
    index_path = BASELINE_DIR / 'baseline.json'
    index = json.loads(index_path.read_text(encoding='utf-8')) if index_path.is_file() else {}
    entries = {e['id']: e for e in index.get('scenarios', [])}
    (BASELINE_DIR / 'observations').mkdir(parents=True, exist_ok=True)
    failed = []
    for sc in SCENARIOS:
        if only and sc.id not in only:
            continue
        miss = available(sc)
        if miss:
            entries[sc.id] = {'id': sc.id, 'group': sc.group, 'title': sc.title, 'skipped': miss}
            print('跳过', sc.id, '缺', miss, flush=True)
            continue
        a, b = run_scenario(sc), run_scenario(sc)
        if a['digest'] != b['digest'] or a['counts'] != b['counts']:
            failed.append(sc.id)
            print('两次运行不一致', sc.id, a['counts'], b['counts'], flush=True)
            continue
        obs = a.pop('observation')
        a['seconds'] = [a['seconds'], b['seconds']]
        entries[sc.id] = a
        text = json.dumps(obs, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
        if sc.group == 'clean':
            (BASELINE_DIR / 'observations' / f'{sc.id}.json').write_text(text, encoding='utf-8')
        else:
            LOCAL_DIR.mkdir(parents=True, exist_ok=True)
            (LOCAL_DIR / f'{sc.id}.json').write_text(text, encoding='utf-8')
        print(sc.id, a['counts'], a['seconds'], flush=True)
    order = [s.id for s in SCENARIOS]
    out = {'version': BASELINE_VERSION,
           'scenarios': sorted(entries.values(), key=lambda e: order.index(e['id']) if e['id'] in order else len(order))}
    index_path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    if failed:
        print('不一致的场景：', failed, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
