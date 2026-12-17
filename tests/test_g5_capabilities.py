# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R4：Agent 能力发现与按需补查。

紧凑能力目录、指标↔方法↔图表映射、只读补查（上限与未知键）、
规划器接入与端到端补查轮（计额度、不生成结果编号、最多一轮）。
"""
from __future__ import annotations

import json

import pytest

from finance_lab.capabilities import (compact_capability_catalog, lookup_catalog, methods_for,
                                      views_for_method)
from tests.g3_baseline import environment
from tests.test_g1_research import FakeModel, _plan, _SERIES_ONE_YEAR


def test_compact_catalog_is_small_and_mapped():
    cat = compact_capability_catalog()
    size = len(json.dumps(cat, ensure_ascii=False).encode('utf-8'))
    assert size < 4000  # 紧凑：不含公式（公式走补查）
    topics = {t['topic'] for t in cat}
    assert '现金转换周期与营运' in topics and '同业比较与排名' in topics
    assert 'ccc' in methods_for('ccc_days')
    assert 'dupont' in methods_for('roe')
    assert 'factor_tree' in views_for_method('dupont')
    assert 'waterfall' in views_for_method('fcf_change')


def test_lookup_catalog_returns_definitions():
    out = lookup_catalog(metric_ids=['ccc_days', 'roa'], ops=['decompose'])
    m = out['metrics']['ccc_days']
    assert m['formula'] and m['depends_on'] and m['unit'] == '天'
    assert 'ccc' in m['available_methods']
    assert out['ops']['decompose']['required']['kind']
    # 不执行财务操作、不生成结果编号
    assert 'results' not in out


def test_lookup_view_contracts():
    out = lookup_catalog(views=['factor_tree', 'quantile_band'])
    assert out['views']['factor_tree']['required_output'] == ['factor_tree']
    assert out['views']['quantile_band']['min_companies'] == 1
    with pytest.raises(ValueError, match='未登记的视图'):
        lookup_catalog(views=['arbitrary_javascript'])


def test_lookup_rejects_unknown_and_over_limit():
    with pytest.raises(ValueError, match='未登记'):
        lookup_catalog(metric_ids=['not_a_metric'])
    with pytest.raises(ValueError, match='最多'):
        lookup_catalog(metric_ids=['roe'] * 13)
    with pytest.raises(ValueError, match='未登记'):
        lookup_catalog(ops=['not_an_op'])


def test_planner_receives_capability_map():
    from finance_lab.research import _context_for_model
    from finance_lab.ops import Panel
    from finance_lab.samples import load_sample
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    payload = _context_for_model('茅台 ROE 为什么高', panel, 'general', 'CNY', {'model_calls': 5})
    assert payload['capability_map'] == compact_capability_catalog()
    assert 'decompose' in payload['op_catalog']


def test_lookup_round_trip_in_research():
    """模型先补查再给计划：补查只读、计一次额外模型调用、记录动作、研究正常完成。"""
    lookup_resp = {'status': 'lookup', 'lookup_catalog': {'metric_ids': ['ccc_days'], 'ops': ['decompose']}}
    fake = FakeModel(planner=[lookup_resp, _plan(_SERIES_ONE_YEAR)])
    with environment(fake) as env:
        r = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的现金转换周期为什么变', 'mode': 'auto'})
        assert r.status_code == 200, r.text
        rec = r.json()
        assert rec['status'] in ('done', 'budget_exhausted')
        actions = rec['actions']
        assert any(a['action'] == 'lookup_catalog' for a in actions)
        # 补查后再次请求模型：规划共 2 次调用（补查 1 + 计划 1），计入额度
        assert rec['usage']['model_calls'] >= 2
        # 补查不是研究步骤、不生成 R 编号
        assert all(r0['op'] != 'lookup_catalog' for r0 in rec['results'])
        # FakeModel 收到了补查结果
        payloads = fake.payloads
        assert any('catalog_lookup_result' in (b or {}) for _, b in payloads)


def test_lookup_at_most_one_round():
    """第二次仍要求补查：不再补（最多一轮），按当前信息继续。"""
    fake = FakeModel(planner=[{'status': 'lookup', 'lookup_catalog': {'metric_ids': ['roe']}},
                              {'status': 'lookup', 'lookup_catalog': {'metric_ids': ['roe']}},
                              _plan(_SERIES_ONE_YEAR)])
    with environment(fake) as env:
        r = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报怎么样', 'mode': 'auto'})
        rec = r.json()
        assert rec['status'] in ('done', 'budget_exhausted', 'failed', 'needs_clarification')
        lookups = [a for a in rec['actions'] if a['action'] == 'lookup_catalog']
        assert len(lookups) == 1
