# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G2-06：用户选择规则解析时，即使已配置模型，研究也不得发起任何外部模型调用。"""
from __future__ import annotations

import pytest

from tests.test_g1_research import FakeModel, _client, _start


@pytest.mark.parametrize('question', ['贵州茅台2024年赚钱能力怎么样', '茅台这几年赚钱能力是变好还是变差了？'])
@pytest.mark.parametrize('mode', ['confirm', 'auto'])
def test_rule_engine_never_calls_model(question: str, mode: str) -> None:
    fake = FakeModel(planner=[], reviewer=[])
    c = _client(fake)  # 已配置（假的）模型
    rec = _start(c, question, engine='rule', mode=mode)
    if rec['status'] == 'awaiting_confirmation':
        c.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision']})
    assert fake.payloads == []
    assert rec['engine'] == 'rule' and rec['usage']['model_calls'] == 0


def test_model_engine_is_explicit() -> None:
    fake = FakeModel(planner=[{'status': 'reject', 'reject_reason': 'x'}])
    c = _client(fake)
    rec = _start(c, '茅台这几年赚钱能力是变好还是变差了？', engine='auto')
    assert rec['engine'] == 'model' and len(fake.payloads) == 1
