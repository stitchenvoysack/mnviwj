# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G2-02：所有模型请求经统一入口，实际请求数不超过授权上限；额度为零时使用程序结论。"""
from __future__ import annotations

import json

import pytest

from finance_lab.conclusion import build_catalog, write_conclusion
from finance_lab.llm_client import LLMServiceError
from finance_lab.model_gateway import ModelBudgetExceeded, ModelGateway, empty_usage
from finance_lab.ops import Panel, run_program
from finance_lab.research import ResearchEngine, company_names
from finance_lab.samples import load_sample


class CountingClient:
    """记录实际收到的请求；按脚本返回结果或抛出错误。"""

    def __init__(self, script):
        self.script = list(script)
        self.requests = 0
        self.transport_retries = 1

    def complete_json(self, system, payload, *, prompt_version, timeout_s=None):
        self.requests += 1
        item = self.script.pop(0) if self.script else {'facts': []}
        if isinstance(item, Exception):
            raise item
        return {'parsed': item, 'meta': {'model': 'fake', 'latency_ms': 5, 'raw_text': json.dumps(item),
                                         'usage': {'prompt_tokens': 10, 'completion_tokens': 3}}}


@pytest.fixture(scope='module')
def done_record():
    blob = load_sample('c15')[0]
    panel = Panel.from_blob(blob)
    code = next(c for c in panel.codes if '茅台' in panel.name(c))
    res = run_program({'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'target': code}}]}, panel)['results']
    return {'panel': panel, 'results': res}


def _record(done, used: int, limit: int, status='budget_exhausted') -> dict:
    return {'question': 'q', 'sub_questions': [], 'results': done['results'], 'currency': 'CNY', 'limitations': [],
            'status': status, 'budget': {'model_calls': limit, 'op_steps': 20, 'review_rounds': 3},
            'usage': {**empty_usage(), 'model_calls': used}, 'model_calls': [], 'actions': [], 'round': 1, 'conclusion': None}


def test_exhausted_budget_makes_no_request_and_uses_rule(done_record) -> None:
    client = CountingClient([])
    eng = ResearchEngine(done_record['panel'], template='general', currency='CNY', client=client)
    rec = _record(done_record, used=4, limit=4)
    eng.conclude(rec)
    assert client.requests == 0
    assert rec['usage']['model_calls'] == 4
    assert rec['conclusion']['source'] == 'rule' and rec['conclusion']['facts']
    assert '额度' in rec['conclusion']['budget_note']


def test_rewrites_and_retries_stop_at_limit(done_record) -> None:
    cat = build_catalog(done_record['results'])
    bad = {'facts': [{'id': 'F1', 'text': '贵州茅台 ROE 为 99.99%。', 'refs': ['R1:target.value']}]}
    # 第一次超时（网关重试一次）、之后反复给出错误事实；授权只剩 3 次
    client = CountingClient([LLMServiceError('timeout', 't'), bad, bad, bad, bad])
    rec = _record(done_record, used=1, limit=4, status='done')
    gw = ModelGateway(client, rec)
    assert client.transport_retries == 0  # 客户端内部重试被关闭
    out = write_conclusion(rec, gw, company_names(done_record['panel']))
    assert client.requests == 3 and rec['usage']['model_calls'] == 4
    assert rec['usage']['failures'] == 1 and rec['usage']['successes'] == 2
    assert [c['role'] for c in rec['model_calls']] == ['writer'] * 3
    assert out['source'] == 'rule'  # 模型给出的事实都没通过核对 → 程序结论
    assert cat  # 可引用清单存在


def test_gateway_reserve_and_token_accounting(done_record) -> None:
    client = CountingClient([{'a': 1}, {'b': 2}])
    rec = _record(done_record, used=0, limit=2, status='done')
    gw = ModelGateway(client, rec)
    gw.call('planner', 's', {}, 'v1', reserve=1)
    with pytest.raises(ModelBudgetExceeded):
        gw.call('reviewer', 's', {}, 'v1', reserve=1)  # 剩余 1 次留给撰写
    gw.call('writer', 's', {}, 'v1')
    with pytest.raises(ModelBudgetExceeded):
        gw.call('writer', 's', {}, 'v1')
    assert client.requests == 2
    u = rec['usage']
    assert u['model_calls'] == 2 and u['prompt_tokens'] == 20 and u['completion_tokens'] == 6 and u['tokens_known'] is True


def test_unknown_tokens_marked(done_record) -> None:
    class NoUsage(CountingClient):
        def complete_json(self, system, payload, *, prompt_version, timeout_s=None):
            self.requests += 1
            return {'parsed': {}, 'meta': {'model': 'fake', 'latency_ms': 1}}

    rec = _record(done_record, used=0, limit=1, status='done')
    ModelGateway(NoUsage([]), rec).call('writer', 's', {}, 'v')
    assert rec['usage']['tokens_known'] is False


def test_default_budget_leaves_room_for_writer_and_one_rewrite(done_record) -> None:
    """G2-13 盲读排查：默认 5 次 = 规划 1 + 审视 2 + 撰写 1 + 重写 1；审视两轮后仍为写结论留出 2 次。"""
    from finance_lab.research import DEFAULT_BUDGET, normalize_budget

    assert DEFAULT_BUDGET['model_calls'] == 5 and normalize_budget(None)['model_calls'] == 5
    eng = ResearchEngine(done_record['panel'], template='general', currency='CNY', client=CountingClient([]))
    rec = _record(done_record, used=3, limit=5, status='done')  # 规划 1 + 审视 2 已用
    assert eng._reserve(rec) == 2
    assert ModelGateway(CountingClient([]), rec).remaining() <= eng._reserve(rec)  # 不再审视，留给写结论
    # 撰写一次被拒、重写一次通过：两次请求都在额度内
    cat = build_catalog(done_record['results'])
    good_ref = next(k for k in cat if k.startswith('R1:target'))
    good = {'facts': [{'id': 'F1', 'text': f'贵州茅台 2024 年 ROE 为 {cat[good_ref]["display"]}。', 'refs': [good_ref]}]}
    bad = {'facts': [{'id': 'F1', 'text': '贵州茅台 ROE 为 99.99%。', 'refs': [good_ref]}]}
    client = CountingClient([bad, good])
    out = write_conclusion(rec, ModelGateway(client, rec), company_names(done_record['panel']))
    assert rec['usage']['model_calls'] == 5 and client.requests - rec['usage']['extra_calls'] == 2  # 单独写总述不占额度
    assert out['source'] == 'model' and len(out['attempts']) == 2
    # 授权少于 5 次时仍只预留 1 次（与原行为一致）
    assert eng._reserve(_record(done_record, used=0, limit=4)) == 1
    assert eng._reserve(_record(done_record, used=0, limit=1)) == 0
