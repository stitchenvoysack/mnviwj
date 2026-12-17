# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G5-1 E1：审视目录紧凑签名与 full/compact_review 策略开关。

- 签名含全部非 legacy 操作、参数类型与合法枚举，不丢合法操作。
- 紧凑审视目录显著小于完整目录；策略随研究固定，可独立关闭恢复 full。
- 紧凑策略下模型仍能正确规划追加与结束（语义由在线配对实验另行验证）。
"""
from __future__ import annotations

import json

from finance_lab.ops import op_catalog
from finance_lab.ops.engine import OP_SPECS, op_signatures
from tests.g3_baseline import environment, research_chain
from tests.test_g1_research import FakeModel, _plan, _SERIES_ONE_YEAR, _CROSS


def test_signatures_cover_all_non_legacy_ops():
    sigs = op_signatures()
    expected = {k for k, v in OP_SPECS.items() if not v.get('legacy')}
    assert len(sigs) == len(expected)
    for name in expected:
        line = next(s for s in sigs if s.startswith(f'{name}（'))
        spec = OP_SPECS[name]
        for k, v in (spec.get('required') or {}).items():
            assert f'{k}:{v}' in line  # 必填参数与类型（枚举/引用类型）保留
        for k in (spec.get('optional') or {}):
            assert k in line
    # 缓存：同版本重复调用内容一致
    assert op_signatures() == sigs


def test_compact_catalog_much_smaller():
    full = json.dumps(op_catalog()['ops'], ensure_ascii=False)
    compact = json.dumps(op_signatures(), ensure_ascii=False)
    assert len(compact.encode('utf-8')) < len(full.encode('utf-8')) * 0.5  # 至少减半（删长例子与重复描述）


def test_default_strategy_is_full(monkeypatch):
    monkeypatch.delenv('FINANCE_LAB_PROMPT_STRATEGY', raising=False)
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': '补同业', 'steps': [_CROSS]},
                               {'action': 'finish', 'reason': '足够'}])
    with environment(fake) as env:
        research_chain(env, 'c15', ['茅台的股东回报到底怎么样'], engine=None, export=False)
    # full：审视收到完整操作目录（dict 含 description）
    reviewer_payloads = [b for role, b in fake.payloads if role == 'reviewer']
    assert reviewer_payloads
    cat = reviewer_payloads[0]['op_catalog']
    assert isinstance(cat, dict) and 'series' in cat and 'description' in cat['series']


def test_compact_review_strategy(monkeypatch):
    monkeypatch.setenv('FINANCE_LAB_PROMPT_STRATEGY', 'compact_review')
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': '补同业', 'steps': [_CROSS]},
                               {'action': 'finish', 'reason': '足够'}])
    with environment(fake) as env:
        r = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto'})
        assert r.status_code == 200, r.text
        rec = r.json()
        assert rec['status'] in ('done', 'budget_exhausted')
        assert rec.get('prompt_strategy') == 'compact_review'
    reviewer_payloads = [b for role, b in fake.payloads if role == 'reviewer']
    for b in reviewer_payloads:
        cat = b['op_catalog']
        assert isinstance(cat, list)  # 紧凑签名列表
        assert any(s.startswith('cross_section（') for s in cat)
        assert all('description' not in s for s in cat)
    # 模型在紧凑目录下仍能追加合法操作并正常结束（无新增参数错误）
    assert rec['results'] and rec['status'] != 'failed'
