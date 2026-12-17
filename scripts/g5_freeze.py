# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G5-0：现版基线。规则路径跑开发题（首问+同组追问），冻结规范化结果。

    PYTHONPATH=. .isolated/bin/python scripts/g5_freeze.py [--only SC-01,PG-02]

输出 tests/fixtures/g5_eval/baseline.json：每题每轮的状态、规范化结果摘要与摘要哈希、
样本哈希与程序版本。数值由程序计算，人工核对后作为 G5 各阶段的对照基线；
本脚本只跑内置规则，不调用模型、不产生费用。留出题不运行（阶段验收时单独使用）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from tests.g3_baseline import environment, research_chain, normalize, digest

FIXTURE = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'g5_eval'
BASELINE = FIXTURE / 'baseline.json'


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--only', default=None)
    ap.add_argument('--out', default=str(BASELINE))
    args = ap.parse_args()
    cases = json.loads((FIXTURE / 'cases_dev.json').read_text(encoding='utf-8'))['cases']
    if args.only:
        keep = set(args.only.split(','))
        cases = [c for c in cases if c['id'] in keep]

    from finance_lab.samples import load_sample
    sample_hashes = {}
    out_cases = []
    for c in cases:
        t0 = time.perf_counter()
        questions = [c['question'], *c.get('followups', [])]
        try:
            with environment() as env:
                rounds = research_chain(env, c['sample'], questions, engine='rule', export=False)
            obs = normalize(rounds)
            entry = {'id': c['id'], 'category': c['category'], 'sample': c['sample'],
                     'status': [r.get('status') for r in rounds],
                     'digest': digest(obs), 'rounds': obs,
                     'seconds': round(time.perf_counter() - t0, 2)}
        except Exception as exc:
            entry = {'id': c['id'], 'category': c['category'], 'sample': c['sample'],
                     'error': f'{type(exc).__name__}: {str(exc)[:300]}'}
        out_cases.append(entry)
        print(f"[g5] {c['id']} {entry.get('status') or entry.get('error')} {entry.get('seconds', '')}s", flush=True)
        if c['sample'] not in sample_hashes:
            sample_hashes[c['sample']] = hashlib.sha256(load_sample(c['sample'])[0]).hexdigest()

    from finance_lab.ops.engine import OPS_VERSION
    result = {'version': 'g5-0-baseline-v1', 'ops_version': OPS_VERSION,
              'suite_version': 'g5-0-v1', 'group': 'dev', 'engine': 'rule',
              'sample_hashes': sample_hashes, 'cases': out_cases}
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'[g5] written {args.out}: {len(out_cases)} cases, '
          f'{sum(1 for e in out_cases if "error" in e)} errors')


if __name__ == '__main__':
    main()
