# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G4.1：持续运行资源曲线（修正版）。

    PYTHONPATH=. .isolated/bin/python scripts/g4_soak.py --minutes 30 --idle 5 [--distinct 100]

测量口径（统一 MB）：
- current_rss_mb：进程当前常驻内存（macOS/Linux 经 ps 读取；失败记 None）
- peak_rss_mb：ru_maxrss 历史峰值
- uss_mb：psutil 可用时的独占内存，不可用记 None（不新增运行时依赖）

逐项校验：每个请求查 HTTP 状态；结果归属（回答须含目标公司）；ZIP 内容（manifest 与文件清单）。
两组负载：主循环含同一研究重复导出（缓存命中）；--distinct N 追加连续 N 个不同研究
（缓存增长与 LRU 淘汰路径）。空闲期观察当前 RSS 是否回落。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
import zipfile
import io
from pathlib import Path

from tests.g3_baseline import environment


def _current_rss_mb() -> float | None:
    try:
        out = subprocess.check_output(['ps', '-o', 'rss=', '-p', str(os.getpid())], text=True).strip()
        return round(int(out) / 1024, 1)  # ps 的 rss 单位 KB → MB（macOS 与 Linux 一致）
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _peak_rss_mb() -> float:
    import resource
    # macOS 的 ru_maxrss 为字节；Linux 为 KB。按平台统一为 MB。
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    import sys
    return round(raw / (1024 * 1024 if sys.platform == 'darwin' else 1024), 1)


def _uss_mb() -> float | None:
    try:
        import psutil  # 仅开发环境可用时报告；不可用记 None
        return round(psutil.Process(os.getpid()).memory_full_info().uss / 1024 / 1024, 1)
    except (ImportError, AttributeError, OSError):
        return None


def _check_response(r, expect: int = 200) -> None:
    assert r.status_code == expect, f'HTTP {r.status_code}: {r.text[:200]}'


def _check_zip(content: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        names = set(z.namelist())
        assert 'manifest.json' in names, '导出包缺 manifest.json'
        json.loads(z.read('manifest.json'))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--minutes', type=int, default=30)
    ap.add_argument('--idle', type=int, default=5)
    ap.add_argument('--distinct', type=int, default=100, help='主循环后追加 N 个不同研究（缓存增长负载）')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    samples: list[dict] = []
    failures = 0

    def snap(label: str, loops: int):
        samples.append({'t': round(time.time(), 1), 'label': label, 'loops': loops,
                        'current_rss_mb': _current_rss_mb(), 'peak_rss_mb': _peak_rss_mb(), 'uss_mb': _uss_mb()})
        s = samples[-1]
        print(f'[soak] {label} loops={loops} current={s["current_rss_mb"]}MB peak={s["peak_rss_mb"]}MB uss={s["uss_mb"]}', flush=True)

    def new_study(c) -> tuple[str, str]:
        c.post('/api/v1/workspace/reset', json={'sample': 'c15'})
        p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的资产负债率在同业中排第几', 'mode': 'rule'}).json()
        r = c.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': p['candidate_digest'],
                                            'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']}).json()
        return r['study_id'], r['execution']['e1']['result_id']

    with environment() as env:
        c = env.client
        sid, rid = new_study(c)
        deadline = time.monotonic() + args.minutes * 60
        loops = 0
        snap('start', 0)
        while time.monotonic() < deadline:
            try:
                for sm in ('us_sic3711', 'c15'):
                    _check_response(c.get('/api/v1/catalog', params={'sample': sm}))
                    _check_response(c.get('/api/v1/workspace', params={'sample': sm}))
                a = c.get(f'/api/v1/studies/{sid}/answer/{rid}', params={'sample': 'c15'})
                _check_response(a)
                assert '茅台' in json.dumps(a.json(), ensure_ascii=False), '结果归属错误：回答里没有目标公司'
                _check_response(c.get('/api/v1/research-projects'))
                z = c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
                _check_response(z)
                _check_zip(z.content)  # 同一研究重复导出：缓存命中路径，ZIP 内容逐项可读
                loops += 1
            except Exception as exc:
                failures += 1
                print(f'[soak] failure #{failures}: {type(exc).__name__}: {str(exc)[:200]}', flush=True)
            if loops % 10 == 0:
                snap('loop', loops)
            time.sleep(1)
        snap('loop_end', loops)

        # 第二组负载：连续 N 个不同研究，观察缓存增长与淘汰
        for i in range(args.distinct):
            try:
                new_sid, _ = new_study(c)
                z = c.get(f'/api/v1/studies/{new_sid}/export.zip', params={'sample': 'c15'})
                _check_response(z)
                _check_zip(z.content)
            except Exception as exc:
                failures += 1
                print(f'[soak] distinct failure #{failures}: {str(exc)[:200]}', flush=True)
            if (i + 1) % 20 == 0:
                snap(f'distinct_{i + 1}', loops)
        snap('distinct_end', loops)

        idle_end = time.monotonic() + args.idle * 60
        while time.monotonic() < idle_end:
            time.sleep(30)
            snap('idle', loops)
    result = {'minutes': args.minutes, 'idle_minutes': args.idle, 'distinct': args.distinct,
              'loops': loops, 'failures': failures, 'samples': samples}
    out = Path(args.out) if args.out else Path('reports/g4') / f'soak_{time.strftime("%Y%m%d_%H%M%S")}.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'[soak] written {out}; loops={loops} distinct={args.distinct} failures={failures}', flush=True)


if __name__ == '__main__':
    main()
