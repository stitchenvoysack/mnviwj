# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G5-1 B1/B3：预算协议与调度。

- model_calls 正整数严格校验，移除写死 10 次上限；部署上限明确报错。
- 未指定 review_rounds 时按实时余额推导，每轮新证据可超过旧 3 轮默认与 5 轮上限。
- 1 次预算：规划后余额耗尽，保留已算结果并给出部分结论。
"""
from __future__ import annotations

import pytest

from finance_lab.research import normalize_budget
from tests.g3_baseline import environment, research_chain
from tests.test_g1_research import FakeModel, _plan, _SERIES_ONE_YEAR


def test_default_budget_unchanged():
    b = normalize_budget(None)
    assert b['model_calls'] == 5 and b['op_steps'] == 20
    assert b['review_rounds'] is None  # B3：未指定时由实时余额决定


@pytest.mark.parametrize('v', [True, False, 0, -1, 2.5, '5'])
def test_invalid_model_calls_rejected(v):
    with pytest.raises(ValueError):
        normalize_budget({'model_calls': v})


def test_explicit_values_beyond_old_cap_allowed():
    assert normalize_budget({'model_calls': 30})['model_calls'] == 30
    assert normalize_budget({'model_calls': 1})['model_calls'] == 1
    assert normalize_budget({'review_rounds': 12})['review_rounds'] == 12


def test_deploy_cap_reports_reason(monkeypatch):
    monkeypatch.setenv('FINANCE_LAB_MAX_MODEL_CALLS', '10')
    with pytest.raises(ValueError, match='上限为 10'):
        normalize_budget({'model_calls': 30})
    assert normalize_budget({'model_calls': 10})['model_calls'] == 10


def _series(year: int) -> dict:
    return {'op': 'series', 'args': {'company': '600519', 'metrics': ['roe'], 'years': [year]},
            'reason': f'补 {year} 年证据', 'sub_question': 'Q1'}


def _series(year: int) -> dict:
    return {'op': 'series', 'args': {'company': '600519', 'metrics': ['roe'], 'years': [year]},
            'reason': f'补 {year} 年证据', 'sub_question': 'Q1'}


def _series_metric(metric: str) -> dict:
    return {'op': 'series', 'args': {'company': '600519', 'metrics': [metric], 'years': [2024]},
            'reason': f'补 {metric} 证据', 'sub_question': 'Q1'}


def test_review_can_exceed_legacy_round_cap_with_fresh_evidence():
    """每轮都有新证据（逐指标补充）：8 轮审视 + 规划 + 写作，超过旧 3 轮默认与 5 轮上限。"""
    metrics = ['roa', 'net_margin', 'asset_turnover', 'ar_turnover_days',
               'revenue_growth_pct', 'profit_growth_pct', 'assets_growth_pct', 'ar_growth_pct']
    reviewer = [{'action': 'add_steps', 'reason': f'补 {m}', 'steps': [_series_metric(m)]} for m in metrics]
    reviewer.append({'action': 'finish', 'reason': '证据充分'})
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)], reviewer=reviewer)
    with environment(fake) as env:
        r = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样，值不值得关注', 'mode': 'auto',
            'budget': {'model_calls': 30}})
        assert r.status_code == 200, r.text
        rec = r.json()
    assert rec['status'] == 'done'
    assert len(rec['results']) >= 8  # 8 轮各补一个指标：超过旧 3 轮默认与 5 轮上限
    assert rec['usage']['model_calls'] > 10  # 旧写死 10 次上限已移除


def test_budget_one_keeps_computed_results():
    """1 次预算：规划用掉唯一一次，保留已确认计算结果并说明预算耗尽。"""
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    with environment(fake) as env2:
        r = env2.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto', 'budget': {'model_calls': 1}})
        assert r.status_code == 200, r.text
        rec2 = r.json()
        assert rec2['status'] == 'budget_exhausted'
        assert rec2['results']  # 已算结果保留
        assert rec2['usage']['model_calls'] == 1


# ---------------------------------------------------------------- G5-1 B4 追加与恢复

def _exhausted(env):
    r = env.client.post('/api/v1/research/start', json={
        'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto', 'budget': {'model_calls': 1}})
    assert r.status_code == 200, r.text
    return r.json()


def test_extend_budget_and_resume():
    """耗尽 → 追加 4 次 → 确认后恢复审视；用量沿用不重置，已完成步骤不重跑。"""
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'finish', 'reason': '证据足够'}])
    with environment(fake) as env:
        rec = _exhausted(env)
        rid = rec['run_id']
        assert rec['status'] == 'budget_exhausted'
        r = env.client.post(f'/api/v1/research/{rid}/extend-budget', json={
            'additional_calls': 4, 'expected_revision': rec['revision'], 'token': 'extend-000001'})
        assert r.status_code == 200, r.text
        ext = r.json()
        assert ext['budget']['model_calls'] == 5  # 原 1 + 追加 4
        assert ext['usage']['model_calls'] == 1  # 用量不重置
        assert ext['status'] == 'awaiting_confirmation'
        n_results = len(ext['results'])
        conf = env.client.post(f'/api/v1/research/{rid}/confirm', json={'expected_revision': ext['revision']})
        assert conf.status_code == 200, conf.text
        out = conf.json()
        assert out['status'] == 'done'  # 恢复审视后正常结束
        assert len(out['results']) >= n_results  # 已完成步骤保留
        assert out['usage']['model_calls'] >= 2  # 恢复后确实又调用了模型（审视/写作）


def test_extend_budget_idempotent_by_token():
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    with environment(fake) as env:
        rec = _exhausted(env)
        rid = rec['run_id']
        r1 = env.client.post(f'/api/v1/research/{rid}/extend-budget', json={
            'additional_calls': 4, 'expected_revision': rec['revision'], 'token': 'extend-000002'})
        assert r1.status_code == 200
        ext = r1.json()
        # 同一幂等号重复提交：不重复追加，直接返回当前记录
        r2 = env.client.post(f'/api/v1/research/{rid}/extend-budget', json={
            'additional_calls': 4, 'expected_revision': ext['revision'], 'token': 'extend-000002'})
        assert r2.status_code == 200
        assert r2.json()['budget']['model_calls'] == 5


def test_extend_budget_rejects_stale_and_invalid():
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    with environment(fake) as env:
        rec = _exhausted(env)
        rid = rec['run_id']
        # 修订号过期 → 409
        r = env.client.post(f'/api/v1/research/{rid}/extend-budget', json={
            'additional_calls': 4, 'expected_revision': rec['revision'] + 99, 'token': 'extend-000003'})
        assert r.status_code == 409
        # 非法追加量 → 明确拒绝（业务 400 或框架参数校验 422）
        for bad in (0, -2, 2.5, True):
            r = env.client.post(f'/api/v1/research/{rid}/extend-budget', json={
                'additional_calls': bad, 'expected_revision': rec['revision'], 'token': 'extend-000004'})
            assert r.status_code in (400, 422), bad
        # 缺幂等号 → 400
        r = env.client.post(f'/api/v1/research/{rid}/extend-budget', json={
            'additional_calls': 4, 'expected_revision': rec['revision']})
        assert r.status_code == 400


def test_extend_budget_requires_exhausted_state():
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    with environment(fake) as env:
        r = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto'})
        rec = r.json()
        assert rec['status'] == 'done'  # 默认 5 次足够完成
        r = env.client.post(f"/api/v1/research/{rec['run_id']}/extend-budget", json={
            'additional_calls': 4, 'expected_revision': rec['revision'], 'token': 'extend-000005'})
        assert r.status_code == 409  # 未耗尽不可追加
