# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G4-1：历史快答的样本状态标记。

数据更新/删除后旧记录保留可查看，并明确标记原样本状态；不放宽复算规则。
"""
from __future__ import annotations

from unittest.mock import patch

from finance_lab import record_index
from tests.g3_baseline import environment, quick


def _make_quick(env):
    quick(env, 'c15', '2024年贵州茅台的资产负债率在同业中排第几', export=False)


def _read_records(env):
    return record_index.records(env.tmp / 'g3.duckdb', env.client.cookies.get('fl_session_id'))


def _read_quick(env):
    return [q for q in _read_records(env) if q.get('result_id')]


def _quick(env):
    _make_quick(env)
    return _read_quick(env)


def test_current_sample_marked_current():
    with environment() as env:
        (q,) = _quick(env)
        assert q['input_state'] == 'current'


def test_sample_update_marks_changed_and_keeps_viewable():
    import finance_lab.samples as samples
    original = samples.load_sample

    def changed(key):
        blob, sha, meta = original(key)
        return blob + b'\n# updated', sha, meta

    with environment() as env:
        _make_quick(env)
        record_index._DATASET_CACHE.clear()
        with patch.object(samples, 'load_sample', changed):
            (q2,) = _read_quick(env)
            assert q2['input_state'] == 'sample_changed'
            assert q2['status'] == 'done'  # 仍可查看
            # 原结果详情仍可打开
            got = env.client.get(f"/api/v1/studies/{q2['study_id']}/answer/{q2['result_id']}", params={'sample': 'c15'})
            assert got.status_code == 200


def test_sample_delete_marks_deleted():
    with environment() as env:
        _make_quick(env)
        # 原样本不在当前可用样本中（目录已删除/未随仓库分发）
        with patch.object(record_index, '_current_datasets', lambda: ({}, set(), set())):
            (q2,) = _read_quick(env)
            assert q2['input_state'] == 'sample_deleted'
            assert q2['status'] == 'done'


def test_research_snapshot_kept_and_version_preserved():
    with environment() as env:
        _make_quick(env)
        from tests.g3_baseline import research_chain
        research_chain(env, 'c15', ['五粮液2021到2024年净现比和资产负债率'], engine='rule', export=False)
        research = [q for q in _read_records(env) if q.get('run_id')]
        # 原快照在磁盘保留：研究标记 snapshot_kept，并保留旧数据集版本标识
        assert research and all(q.get('input_state') == 'snapshot_kept' for q in research)
        assert all((q.get('dataset_version') or '').startswith('DV-') for q in research)


def test_quick_metadata_change_distinguished():
    """只改口径元数据（CSV 不变）：标 metadata_changed，与内容改变分开。"""
    import finance_lab.samples as samples
    with environment() as env:
        _make_quick(env)
        record_index._DATASET_CACHE.clear()
        from finance_lab.dataset_reader import dataset_version
        from finance_lab.import_csv import validate_metadata
        from finance_lab.storage import _canonical_json
        import hashlib
        blob, _, meta = samples.load_sample('c15')
        dv = dataset_version(blob, meta)
        changed_sha = hashlib.sha256(_canonical_json(validate_metadata({**(meta or {}), 'title': '新标题'})).encode()).hexdigest()
        current = {'c15': {**dv, 'import_meta_sha256': changed_sha}}
        with patch.object(record_index, '_current_datasets', lambda: (current, set(), {'c15'})):
            (q,) = _read_quick(env)
            assert q['input_state'] == 'metadata_changed'
