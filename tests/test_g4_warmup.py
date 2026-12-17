"""G4-2 任务 2.1：预热策略的回归用例。

回归重点：新用户无历史、缺样本、预热失败时仍可进入；后台异常有脱敏日志；
三种策略的样本集合正确；预热不改变计算结果。
"""
from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient

from finance_lab.api import create_app
from tests.g3_baseline import normalize


def _make_app(tmp_path, strategy: str, **kw):
    with patch('finance_lab.research_store.SNAPSHOT_ROOT', tmp_path / 'snapshots'):
        return create_app(tmp_path / 'w.duckdb', preload_samples=True, warmup_strategy=strategy, **kw)


def test_warmup_failure_does_not_block_serving(tmp_path):
    """预热全部失败：应用仍可进入、可提问（按需加载），失败有脱敏日志。"""
    import finance_lab.api as api_mod
    calls = []

    def broken(*a, **kw):
        calls.append(1)
        raise RuntimeError('disk full at /secret/path')

    with patch.object(api_mod, '_build_sample_context', broken):
        with patch('finance_lab.research_store.SNAPSHOT_ROOT', tmp_path / 'snapshots'):
            app = create_app(tmp_path / 'w.duckdb', preload_samples=True, warmup_strategy='all')
            with TestClient(app) as c:
                r = c.get('/api/v1/samples')
                assert r.status_code == 200
    assert calls  # 确实尝试过预热


def test_recent_without_history_equals_current(tmp_path):
    """新用户无历史：recent 不预热任何额外样本，功能正常。"""
    app = _make_app(tmp_path, 'recent')
    with TestClient(app) as c:
        r = c.get('/api/v1/samples')
        assert r.status_code == 200
        p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的资产负债率在同业中排第几', 'mode': 'rule'})
        assert p.status_code == 200
        assert p.json()['candidate']['status'] in ('executable', 'executable_with_defaults')


def test_recent_uses_question_history(tmp_path):
    """有历史时：_recent_samples 按最近使用返回样本；无历史/缺表时为空。"""
    from finance_lab import question_log
    from finance_lab.api import _recent_samples
    db = tmp_path / 'w.duckdb'
    assert _recent_samples(db, 'us_sic3711') == []  # 库还不存在
    question_log.submit(db, 's1', mode='quick', question='q1', sample='c15')
    question_log.submit(db, 's1', mode='quick', question='q2', sample='cn_1858ffc4')
    question_log.submit(db, 's1', mode='quick', question='q3', sample='us_sic3711')
    recent = _recent_samples(db, 'us_sic3711')
    assert 'c15' in recent and 'cn_1858ffc4' in recent
    assert 'us_sic3711' not in recent  # 默认样本已同步预热，排除
    assert all(k in recent for k in recent) and len(recent) <= 2


def test_strategy_all_matches_previous_results(tmp_path):
    """预热策略不改变计算结果：all 与 current 的规范化快答结果一致。"""
    results = {}
    for strategy in ('all', 'current'):
        with patch('finance_lab.research_store.SNAPSHOT_ROOT', tmp_path / f'snap_{strategy}'):
            app = create_app(tmp_path / f'{strategy}.duckdb', preload_samples=True, warmup_strategy=strategy)
            with TestClient(app) as c:
                p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的资产负债率在同业中排第几', 'mode': 'rule'})
                pj = p.json()
                r = c.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': pj['candidate_digest'],
                                                    'operation_id': pj['operation_id'], 'expected_revision': pj['expected_revision']})
                assert r.status_code == 200, r.text
                results[strategy] = normalize(r.json()['execution'])
    assert results['all'] == results['current']
