# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G4-2 任务 2.1：预热策略对照实验。

    PYTHONPATH=. .isolated/bin/python scripts/g4_warmup_experiment.py --runs 5

三种策略（FINANCE_LAB_WARMUP 或 create_app(warmup_strategy=...)）：
- all：默认样本同步预热 + 后台全量预热（原行为，但同步预热改为默认样本而非固定 c15）
- current：仅默认样本，无后台预热
- recent：默认样本 + 最近使用至多 2 个样本（新库无历史时等同 current）

每种策略用新库重复 N 次，测：首屏（lifespan + /samples + 默认样本首次 parse）、
首次切换到两个未预热样本的 parse、峰值 RSS、预热失败数。原始 JSON 写 reports/g4/。
"""
from __future__ import annotations

import argparse
import json
import resource
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def one_run(strategy: str) -> dict:
    from fastapi.testclient import TestClient
    from finance_lab.api import create_app
    from tests.g3_baseline import BASELINE_DIR  # noqa: F401 - 确保 tests 包可导入

    tmp = Path(tempfile.mkdtemp(prefix='g4_warm_'))
    out: dict = {'strategy': strategy}
    with patch('finance_lab.research_store.SNAPSHOT_ROOT', tmp / 'snapshots'):
        app = create_app(tmp / 'w.duckdb', preload_samples=True, warmup_strategy=strategy)
        t0 = time.perf_counter_ns()
        with TestClient(app) as c:  # 进入 lifespan：同步预热在此完成
            out['lifespan_ms'] = (time.perf_counter_ns() - t0) / 1e6
            t = time.perf_counter_ns()
            r = c.get('/api/v1/samples')
            assert r.status_code == 200
            default = r.json()['default_sample']
            out['samples_ms'] = (time.perf_counter_ns() - t) / 1e6
            out['default_sample'] = default

            def parse(sample: str, q: str) -> float:
                t = time.perf_counter_ns()
                r = c.post('/api/v1/parse', json={'sample': sample, 'question': q, 'mode': 'rule'})
                assert r.status_code == 200, r.text
                return (time.perf_counter_ns() - t) / 1e6

            out['first_question_ms'] = parse(default, '2025年特斯拉的毛利率在同业中排第几' if default.startswith('us_')
                                             else '2024年贵州茅台的资产负债率在同业中排第几')
            out['first_screen_ms'] = out['lifespan_ms'] + out['samples_ms'] + out['first_question_ms']
            # 首次切换：美股 → C15 → A 股汽车（预热策略不同，命中情况不同）
            out['switch_c15_ms'] = parse('c15', '2024年贵州茅台的资产负债率在同业中排第几')
            out['switch_cn_ms'] = parse('cn_1858ffc4', '比亚迪和长城汽车谁的毛利率更高？')
            out['rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024, 1)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--runs', type=int, default=5)
    ap.add_argument('--only', choices=['all', 'current', 'recent'], default=None,
                    help='只跑一种策略（主进程用它为每种策略起独立子进程，隔离 RSS）')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    if args.only:
        result: dict = {'runs': args.runs, 'strategies': {}}
        rows = []
        for i in range(args.runs):
            r = one_run(args.only)
            rows.append(r)
            print(f'[warmup] {args.only} #{i + 1}: {json.dumps(r)}', flush=True)
        result['strategies'][args.only] = {
            'runs': rows,
            'median': {k: round(statistics.median([r[k] for r in rows]), 1)
                       for k in ('lifespan_ms', 'first_screen_ms', 'first_question_ms', 'switch_c15_ms', 'switch_cn_ms', 'rss_mb')},
        }
        print(f'[warmup] {args.only} median: {json.dumps(result["strategies"][args.only]["median"])}', flush=True)
        out = Path(args.out) if args.out else ROOT / 'reports' / 'g4' / f'warmup_{args.only}_{time.strftime("%Y%m%d_%H%M%S")}.json'
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'[warmup] written {out}')
        return

    import subprocess
    import sys
    merged: dict = {'runs': args.runs, 'strategies': {}, 'note': '每种策略独立子进程，RSS 互不污染'}
    for strategy in ('all', 'current', 'recent'):
        out = ROOT / 'reports' / 'g4' / f'warmup_{strategy}.json'
        subprocess.run([sys.executable, str(Path(__file__).resolve()), '--only', strategy,
                        '--runs', str(args.runs), '--out', str(out)], check=True, cwd=ROOT)
        merged['strategies'][strategy] = json.loads(out.read_text(encoding='utf-8'))['strategies'][strategy]
        print(f'[warmup] {strategy} median: {json.dumps(merged["strategies"][strategy]["median"])}', flush=True)
    out = ROOT / 'reports' / 'g4' / f'warmup_{time.strftime("%Y%m%d_%H%M%S")}.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'[warmup] written {out}')


if __name__ == '__main__':
    main()
