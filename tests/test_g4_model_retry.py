# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G4-3：模型请求重试与故障恢复的离线用例（固定响应，不联网）。

- 429 尊重 Retry-After（含封顶），重发后成功；持续 429 报 rate_limited。
- 暂时性连接错误限次退避（有抖动）；认证失败不重试直接提示。
- 研究网关关闭客户端重试时，429 不在传输层重发（由网关计额度决定）。
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
import requests

from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError


def _client() -> LLMClient:
    return LLMClient(LLMConfig(provider='custom', base_url='https://example.invalid/v1', model='m', api_key='k'))


def _resp(status: int, headers: dict | None = None):
    r = requests.Response()
    r.status_code = status
    r.headers.update(headers or {})
    r._content = b'{"choices": [{"message": {"content": "{\\"ok\\": true}"}}]}' if status == 200 else b'{}'
    return r


def _run(client, post, sleeps):
    with patch('finance_lab.llm_client.requests.post', post), \
            patch('finance_lab.llm_client.time.sleep', side_effect=lambda s: sleeps.append(s)):
        return client._default_transport('https://x/chat/completions', {}, {'messages': []}, 5.0)


def test_429_respects_retry_after_then_succeeds():
    c = _client()
    seq = iter([_resp(429, {'Retry-After': '3'}), _resp(200)])
    sleeps: list[float] = []
    out = _run(c, lambda *a, **kw: next(seq), sleeps)
    assert out['choices'][0]['message']['content'] == '{"ok": true}'
    assert sleeps == [3.0]  # 按 Retry-After 等待


def test_429_retry_after_capped():
    c = _client()
    seq = iter([_resp(429, {'Retry-After': '999'}), _resp(200)])
    sleeps: list[float] = []
    _run(c, lambda *a, **kw: next(seq), sleeps)
    assert sleeps == [10.0]  # 封顶 10 秒


def test_persistent_429_raises_rate_limited():
    c = _client()
    sleeps: list[float] = []
    with pytest.raises(LLMServiceError) as ei:
        _run(c, lambda *a, **kw: _resp(429), sleeps)
    assert ei.value.code == 'rate_limited'
    assert len(sleeps) == 1  # transport_retries=1：只重发一次


def test_connection_error_retries_with_jitter_then_fails():
    c = _client()
    sleeps: list[float] = []

    def down(*a, **kw):
        raise requests.ConnectionError('down')

    with pytest.raises(LLMServiceError) as ei:
        _run(c, down, sleeps)
    assert ei.value.code == 'http_error'
    assert len(sleeps) == 1 and 0.1 <= sleeps[0] <= 0.3  # 0.2 基准 + 抖动


def test_timeout_after_retry_reports_timeout():
    c = _client()
    sleeps: list[float] = []

    def slow(*a, **kw):
        raise requests.Timeout('slow')

    with pytest.raises(LLMServiceError) as ei:
        _run(c, slow, sleeps)
    assert ei.value.code == 'timeout'


def test_auth_error_not_retried():
    c = _client()
    calls = []

    def unauthorized(*a, **kw):
        calls.append(1)
        return _resp(401)

    sleeps: list[float] = []
    with pytest.raises(LLMServiceError) as ei:
        _run(c, unauthorized, sleeps)
    assert ei.value.code == 'auth_error'
    assert len(calls) == 1 and not sleeps  # 认证失败直接提示修正配置，不重发


def test_gateway_disables_transport_retries_for_research():
    """深入研究：传输层重发关闭，429 由网关按额度决定（只发一次）。"""
    from finance_lab.model_gateway import ModelGateway
    c = _client()
    gw = ModelGateway(c, {'budget': {'model_calls': 1}})
    assert c.transport_retries == 0
    calls = []

    def limited(*a, **kw):
        calls.append(1)
        return _resp(429)

    sleeps: list[float] = []
    with pytest.raises(LLMServiceError) as ei:
        _run(c, limited, sleeps)
    assert ei.value.code == 'rate_limited'
    assert len(calls) == 1 and not sleeps
