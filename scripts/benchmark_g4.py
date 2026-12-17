# free signals: https://194-242-56-10.sslip.io/m/gh
"""G4-0：可重复的性能基线测量。

用法（仓库根目录）：
    PYTHONPATH=. .isolated/bin/python scripts/benchmark_g4.py --runs 30
    PYTHONPATH=. .isolated/bin/python scripts/benchmark_g4.py --scenarios quick_c15_hot export_replay --runs 5

- 每个场景用独立临时数据库与快照目录；热路径在同一进程同一库内重复。
- 短操作先预热再测 N 次，报中位数、P95、最大值与失败数；冷启动每次新库。
- 原始 JSON 写入 reports/g4/（本机忽略目录），终端打印脱敏摘要。
- 复用 tests/g3_baseline.py 的 environment/quick/research_chain，不改冻结文件。
- --diag 1 对照诊断开关开销；诊断日志本身写 data/diagnostics/。
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from tests.g3_baseline import environment, research_chain

ROOT = Path(__file__).resolve().parents[1]
C15_Q = '2024年贵州茅台的资产负债率在同业中排第几'
US_Q = '2025年特斯拉的毛利率在同业中排第几'


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = min(len(s) - 1, max(0, round((len(s) - 1) * p)))
    return round(s[k], 1)


def stats_of(samples_ms: list[float], failures: int) -> dict[str, Any]:
    return {'n': len(samples_ms), 'failures': failures,
            'median_ms': round(statistics.median(samples_ms), 1) if samples_ms else None,
            'p95_ms': _pct(samples_ms, 0.95), 'max_ms': round(max(samples_ms), 1) if samples_ms else None}


def timed(fn: Callable[[], Any]) -> float:
    t = time.perf_counter_ns()
    fn()
    return (time.perf_counter_ns() - t) / 1e6


# ---------------------------------------------------------------- 场景
# 每个场景返回 {阶段名: [耗时 ms]} 与失败数；raise 的调用计一次失败继续。

def _quick_once(env, sample: str, question: str, *, export: bool, fresh: bool = True) -> dict[str, float]:
    """一轮完整快答。fresh=True 时先 reset 工作区（等同页面「新研究」），避免重复提问被当作追问。"""
    c = env.client
    out: dict[str, float] = {}

    def run(name, fn):
        t = time.perf_counter_ns()
        res = fn()
        out[name] = (time.perf_counter_ns() - t) / 1e6
        return res

    if fresh:
        run('reset', lambda: c.post('/api/v1/workspace/reset', json={'sample': sample}))
    p = run('parse', lambda: c.post('/api/v1/parse', json={'sample': sample, 'question': question, 'mode': 'rule'}))
    assert p.status_code == 200, p.text
    pj = p.json()
    r = run('confirm', lambda: c.post('/api/v1/confirm', json={
        'sample': sample, 'candidate_digest': pj['candidate_digest'],
        'operation_id': pj['operation_id'], 'expected_revision': pj['expected_revision']}))
    assert r.status_code == 200, r.text
    rj = r.json()
    sid, rid = rj['study_id'], (rj['execution'].get('e1') or {}).get('result_id')
    run('answer', lambda: c.get(f'/api/v1/studies/{sid}/answer/{rid}', params={'sample': sample}))
    if export:
        z = run('export', lambda: c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': sample}))
        assert z.status_code == 200, z.text
        zb = z.content

        def replay():
            pth = Path(tempfile.mkdtemp(prefix='g4_bench_zip_')) / 'b.zip'
            pth.write_bytes(zb)
            from finance_lab.replay import verify_bundle
            rep = verify_bundle(pth)
            assert rep.get('ok'), rep.get('status')
        out['replay'] = timed(replay)
        out['zip_bytes'] = len(zb)
    return out


def sc_quick_c15_cold(warmup: int, runs: int) -> dict[str, Any]:
    """新库首次快答：含样本导入、解析、确认计算。每次全新环境。"""
    phases: dict[str, list[float]] = {}
    failures = 0
    for _ in range(runs):
        try:
            with environment() as env:
                for k, v in _quick_once(env, 'c15', C15_Q, export=False).items():
                    phases.setdefault(k, []).append(v)
        except Exception:
            failures += 1
    return {'phases': {k: stats_of(v, failures) for k, v in phases.items()}}


def sc_quick_c15_hot(warmup: int, runs: int) -> dict[str, Any]:
    """同进程同库重复快答（含导出与复算分开计）。"""
    phases: dict[str, list[float]] = {}
    failures = 0
    with environment() as env:
        for i in range(warmup + runs):
            try:
                got = _quick_once(env, 'c15', C15_Q, export=False)
                if i >= warmup:
                    for k, v in got.items():
                        phases.setdefault(k, []).append(v)
            except Exception:
                failures += 1
    return {'phases': {k: stats_of(v, failures) for k, v in phases.items()}}


def sc_quick_us_peer(warmup: int, runs: int) -> dict[str, Any]:
    phases: dict[str, list[float]] = {}
    failures = 0
    with environment() as env:
        for i in range(warmup + runs):
            try:
                got = _quick_once(env, 'us_sic3711', US_Q, export=False)
                if i >= warmup:
                    for k, v in got.items():
                        phases.setdefault(k, []).append(v)
            except Exception:
                failures += 1
    return {'phases': {k: stats_of(v, failures) for k, v in phases.items()}}


def sc_sample_switch(warmup: int, runs: int) -> dict[str, Any]:
    """C15 → 美股汽车 → C15 切换：catalog/workspace 读取与样本上下文命中。"""
    phases: dict[str, list[float]] = {}
    failures = 0
    with environment() as env:
        c = env.client
        _quick_once(env, 'c15', C15_Q, export=False)
        for i in range(warmup + runs):
            try:
                got: dict[str, float] = {}
                got['switch_us_catalog'] = timed(lambda: c.get('/api/v1/catalog', params={'sample': 'us_sic3711'}))
                got['switch_us_workspace'] = timed(lambda: c.get('/api/v1/workspace', params={'sample': 'us_sic3711'}))
                got['switch_back_catalog'] = timed(lambda: c.get('/api/v1/catalog', params={'sample': 'c15'}))
                got['switch_back_workspace'] = timed(lambda: c.get('/api/v1/workspace', params={'sample': 'c15'}))
                if i >= warmup:
                    for k, v in got.items():
                        phases.setdefault(k, []).append(v)
            except Exception:
                failures += 1
    return {'phases': {k: stats_of(v, failures) for k, v in phases.items()}}


def sc_export_replay(warmup: int, runs: int) -> dict[str, Any]:
    """标准 C15 导出与离线复算：同库重复导出（缓存命中）。"""
    phases: dict[str, list[float]] = {}
    failures = 0
    with environment() as env:
        for i in range(warmup + runs):
            try:
                got = _quick_once(env, 'c15', C15_Q, export=True)
                if i >= warmup:
                    for k, v in got.items():
                        if k == 'zip_bytes':
                            phases.setdefault('zip_size_bytes', []).append(v)
                        else:
                            phases.setdefault(k, []).append(v)
            except Exception:
                failures += 1
    return {'phases': {k: stats_of(v, failures) for k, v in phases.items()}}


def sc_records_restore(warmup: int, runs: int) -> dict[str, Any]:
    """已完成研究恢复：GET 研究记录 + 快答 answer/evidence。"""
    phases: dict[str, list[float]] = {}
    failures = 0
    with environment() as env:
        c = env.client
        _quick_once(env, 'c15', C15_Q, export=False)
        # 深入研究一条，供恢复计时
        research_chain(env, 'c15', ['五粮液2021到2024年净现比和资产负债率'], engine='rule', export=False)
        runs_list = c.get('/api/v1/research').json()['runs']
        rid = runs_list[0]['run_id']
        for i in range(warmup + runs):
            try:
                got2: dict[str, float] = {}
                got2['research_get'] = timed(lambda: c.get(f'/api/v1/research/{rid}'))
                got2['research_list'] = timed(lambda: c.get('/api/v1/research'))
                if i >= warmup:
                    for k, v in got2.items():
                        phases.setdefault(k, []).append(v)
            except Exception:
                failures += 1
    return {'phases': {k: stats_of(v, failures) for k, v in phases.items()}}


def sc_research_rule(warmup: int, runs: int) -> dict[str, Any]:
    """深入研究（规则路径）：季度链五问，逐轮计时。"""
    rounds: list[float] = []
    failures = 0
    questions = ['比亚迪2024年第二季度营收', '改为上半年累计', '再加上上汽集团', '截至2024年10月31日', '切回年度']
    for _ in range(runs):
        try:
            with environment() as env:
                t = time.perf_counter_ns()
                research_chain(env, 'cn_1858ffc4', questions, engine='rule', export=False)
                rounds.append((time.perf_counter_ns() - t) / 1e6)
        except Exception:
            failures += 1
    return {'phases': {'five_round_chain': stats_of(rounds, failures)}}


def sc_export_repeat(warmup: int, runs: int) -> dict[str, Any]:
    """同一研究重复导出（预览报告 + 下载 ZIP 的真实重复操作）：缓存命中应接近零成本。"""
    phases: dict[str, list[float]] = {}
    with environment() as env:
        c = env.client
        c.post('/api/v1/workspace/reset', json={'sample': 'c15'})
        p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': C15_Q, 'mode': 'rule'}).json()
        r = c.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': p['candidate_digest'],
                                            'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']}).json()
        sid = r['study_id']
        first = timed(lambda: c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'}))
        for _ in range(runs):
            phases.setdefault('export_cached', []).append(
                timed(lambda: c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})))
            phases.setdefault('report_cached', []).append(
                timed(lambda: c.get(f'/api/v1/studies/{sid}/report.md', params={'sample': 'c15'})))
    return {'phases': {k: stats_of(v, 0) for k, v in phases.items()}, 'first_export_ms': round(first, 1)}


def sc_continue_research(warmup: int, runs: int) -> dict[str, Any]:
    """快答转为研究（继续深入），以及带五轮上文的研究重新打开。"""
    phases: dict[str, list[float]] = {}
    failures = 0
    with environment() as env:
        c = env.client
        for i in range(warmup + runs):
            try:
                c.post('/api/v1/workspace/reset', json={'sample': 'c15'})
                p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': C15_Q, 'mode': 'rule'}).json()
                r = c.post('/api/v1/confirm', json={
                    'sample': 'c15', 'candidate_digest': p['candidate_digest'], 'operation_id': p['operation_id'],
                    'expected_revision': p['expected_revision']}).json()
                t = time.perf_counter_ns()
                res = c.post(f"/api/v1/records/{r['execution']['e1']['result_id']}/research")
                elapsed = (time.perf_counter_ns() - t) / 1e6
                assert res.status_code == 200, res.text
                if i >= warmup:
                    phases.setdefault('continue', []).append(elapsed)
            except Exception:
                failures += 1
        questions = ['五粮液2021到2024年净现比', '再加上贵州茅台', '改为资产负债率', '只看2023年', '改为毛利率']
        chain = research_chain(env, 'c15', questions, engine='rule', export=False)
        assert len(chain) == len(questions) and all('http' not in x for x in chain), '五轮研究没有全部完成'
        rid = c.get('/api/v1/research').json()['runs'][0]['run_id']
        for i in range(warmup + runs):
            def reopen():
                res = c.get(f'/api/v1/research/{rid}')
                assert res.status_code == 200, res.text
            try:
                ms = timed(reopen)
                if i >= warmup:
                    phases.setdefault('reopen_long', []).append(ms)
            except Exception:
                failures += 1
    return {'phases': {k: stats_of(v, failures) for k, v in phases.items()}}


SCENARIOS: dict[str, Callable[[int, int], dict[str, Any]]] = {
    'quick_c15_cold': sc_quick_c15_cold,
    'quick_c15_hot': sc_quick_c15_hot,
    'quick_us_peer': sc_quick_us_peer,
    'sample_switch': sc_sample_switch,
    'export_replay': sc_export_replay,
    'export_repeat': sc_export_repeat,
    'records_restore': sc_records_restore,
    'continue_research': sc_continue_research,
    'research_rule': sc_research_rule,
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--scenarios', nargs='*', default=list(SCENARIOS), choices=list(SCENARIOS))
    ap.add_argument('--warmup', type=int, default=3)
    ap.add_argument('--runs', type=int, default=10)
    ap.add_argument('--diag', choices=['0', '1'], default=None, help='对照诊断开关；默认沿用环境')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()

    import os
    if args.diag is not None:
        os.environ['FINANCE_LAB_DIAG'] = args.diag

    try:
        commit = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, text=True).strip()
    except Exception:
        commit = 'unknown'
    from finance_lab.samples import SAMPLES, load_sample
    import hashlib
    sample_hashes = {}
    for k in ('c15', 'us_sic3711', 'cn_1858ffc4'):
        if k in SAMPLES:
            sample_hashes[k] = hashlib.sha256(load_sample(k)[0]).hexdigest()[:16]

    result: dict[str, Any] = {
        'at': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'commit': commit,
        'machine': {'system': platform.system(), 'machine': platform.machine(), 'python': platform.python_version()},
        'warmup': args.warmup, 'runs': args.runs, 'diag': os.getenv('FINANCE_LAB_DIAG', '0'),
        'sample_hashes': sample_hashes, 'scenarios': {},
    }
    for name in args.scenarios:
        t = time.perf_counter()
        print(f'[g4] running {name} ...', flush=True)
        result['scenarios'][name] = SCENARIOS[name](args.warmup, args.runs)
        result['scenarios'][name]['wall_s'] = round(time.perf_counter() - t, 1)
        print(f'[g4] {name}: {json.dumps(result["scenarios"][name], ensure_ascii=False)}', flush=True)

    out = Path(args.out) if args.out else ROOT / 'reports' / 'g4' / f'benchmark_{time.strftime("%Y%m%d_%H%M%S")}.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'[g4] written {out}')


if __name__ == '__main__':
    main()
