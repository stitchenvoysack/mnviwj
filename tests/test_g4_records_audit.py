# free signals: https://194-242-56-10.sslip.io/m/gh
"""G4-1 任务 1.1：历史只读清点工具的回归用例。

固定口径：快答复算看 execution_json 与原始样本哈希；研究复算看记录与磁盘快照；
只读、可重复执行、不改库。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.audit_records_g4 import audit
from tests.g3_baseline import environment, quick, research_chain


@pytest.fixture()
def studied_env():
    with environment() as env:
        quick(env, 'c15', '2024年贵州茅台的资产负债率在同业中排第几', export=False)
        research_chain(env, 'c15', ['五粮液2021到2024年净现比和资产负债率'], engine='rule', export=False)
        yield env


def test_all_records_classified(studied_env):
    result = audit(studied_env.tmp / 'g3.duckdb', snapshot_root=studied_env.tmp / 'snapshots')
    s = result['summary']
    assert s['quick'] == 1 and s['research'] == 1
    assert s['quick_viewable'] == 1 and s['quick_replayable'] == 1 and s['quick_continuable'] == 1
    assert s['research_viewable'] == 1 and s['research_replayable'] == 1 and s['research_continuable'] == 1
    for r in result['records']:
        assert r['viewable'] and r['replayable'] and r['continuable'], r


def test_sample_change_marks_quick_not_replayable(studied_env):
    """样本更新后：仍可查看，但按原输入复算与续研标记为不可，并说明缺当时版本。"""
    import finance_lab.samples as samples
    original = samples.load_sample

    def changed(key):
        blob, sha, meta = original(key)
        return blob + b'\n# changed', sha, meta

    with patch.object(samples, 'load_sample', changed):
        result = audit(studied_env.tmp / 'g3.duckdb', snapshot_root=studied_env.tmp / 'snapshots')
    q = next(r for r in result['records'] if r['kind'] == 'quick')
    assert q['viewable'] and not q['replayable'] and not q['continuable']
    assert q['snapshot_state'] == 'sample_changed' and '当时版本' in q['replayable_reason']


def test_sample_deleted_marks_reason(studied_env):
    import finance_lab.samples as samples
    with patch.object(samples, 'SAMPLES', {}):
        result = audit(studied_env.tmp / 'g3.duckdb', snapshot_root=studied_env.tmp / 'snapshots')
    q = next(r for r in result['records'] if r['kind'] == 'quick')
    assert q['viewable'] and q['snapshot_state'] == 'sample_deleted'
    assert '不存在' in q['replayable_reason']


def test_readonly_and_repeatable(studied_env):
    db = studied_env.tmp / 'g3.duckdb'
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    a = audit(db, snapshot_root=studied_env.tmp / 'snapshots')
    b = audit(db, snapshot_root=studied_env.tmp / 'snapshots')
    assert a == b
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_question_only_records(studied_env):
    """只有提问、没有确认结果的记录单列，不影响其他记录判定。"""
    c = studied_env.client
    r = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '随便一个无法澄清的问题吗', 'mode': 'rule'})
    assert r.status_code == 200
    result = audit(studied_env.tmp / 'g3.duckdb', snapshot_root=studied_env.tmp / 'snapshots')
    qs = [r for r in result['records'] if r['kind'] == 'question_only']
    assert qs and all(not r['viewable'] and not r['replayable'] for r in qs)
