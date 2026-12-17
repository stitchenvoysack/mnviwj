# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G4-2：冷导入、已有库重复导入与导出的细分剖析。

    PYTHONPATH=. .isolated/bin/python scripts/g4_profile_paths.py

输出：新库导入、已有库重复导入、快答导出各阶段耗时与 cProfile 热点（前 20）。
"""
from __future__ import annotations

import cProfile
import io
import json
import pstats
import tempfile
import time
from pathlib import Path

from finance_lab.samples import load_sample
from finance_lab.storage import import_snapshot


def _time(fn):
    t = time.perf_counter_ns()
    r = fn()
    return r, (time.perf_counter_ns() - t) / 1e6


def main() -> None:
    blob, _, meta = load_sample('c15')
    tmp = Path(tempfile.mkdtemp(prefix='g4_prof_'))
    db = tmp / 'p.duckdb'

    _, cold = _time(lambda: import_snapshot(db, blob, meta, sample_key='c15'))
    _, warm = _time(lambda: import_snapshot(db, blob, meta, sample_key='c15'))
    print(f'c15 import: cold={cold:.0f}ms repeat_same_db={warm:.0f}ms')

    pr = cProfile.Profile()
    pr.enable()
    import_snapshot(tmp / 'p2.duckdb', blob, meta, sample_key='c15')
    pr.disable()
    s = io.StringIO()
    pstats.Stats(pr, stream=s).sort_stats('cumulative').print_stats(18)
    print('== cold import profile ==')
    print(s.getvalue())

    # 导出分测
    from tests.g3_baseline import environment, quick
    with environment() as env:
        c = env.client
        p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的资产负债率在同业中排第几', 'mode': 'rule'}).json()
        r = c.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': p['candidate_digest'],
                                            'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']}).json()
        sid = r['study_id']
        _, first = _time(lambda: c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'}))
        _, second = _time(lambda: c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'}))
        print(f'export: first={first:.0f}ms repeat={second:.0f}ms')
        pr = cProfile.Profile()
        pr.enable()
        c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
        pr.disable()
        s = io.StringIO()
        pstats.Stats(pr, stream=s).sort_stats('cumulative').print_stats(18)
        print('== export profile ==')
        print(s.getvalue())


if __name__ == '__main__':
    main()
