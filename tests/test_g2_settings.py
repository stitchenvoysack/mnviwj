# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""SEC 联系方式面板与常用模型接口的请求兼容性。"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError, _provider_message, request_profile
from finance_lab.sources.base import SourceError
from finance_lab.sources.edgar import contact as C


@pytest.fixture
def contact_file(tmp_path, monkeypatch):
    p = tmp_path / 'settings' / 'sec_contact.json'
    monkeypatch.setenv('FINANCE_LAB_SEC_CONTACT_PATH', str(p))
    monkeypatch.delenv('SEC_USER_AGENT', raising=False)
    monkeypatch.setattr(C, '_read_dotenv', lambda _p: {})  # 不读取本机 .env
    return p


def test_contact_save_mask_and_priority(contact_file, monkeypatch) -> None:
    assert C.contact_status() == {'configured': False, 'source': None, 'name': None, 'email_masked': None}
    assert C.resolve_user_agent() is None
    monkeypatch.setenv('SEC_USER_AGENT', 'EnvProject env.user@example.invalid')
    st = C.contact_status()
    assert st['source'] == 'env' and 'env.user@' not in st['env_preview'] and 'en***@example.invalid' in st['env_preview']
    C.save_contact('  Course   Project ', 'someone@example.invalid')
    assert C.resolve_user_agent() == 'Course Project someone@example.invalid'  # 界面填写优先
    st = C.contact_status()
    assert st == {'configured': True, 'source': 'panel', 'name': 'Course Project', 'email_masked': 'so***@example.invalid'}
    assert stat.S_IMODE(os.stat(contact_file).st_mode) == 0o600
    C.clear_contact()
    assert C.contact_status()['source'] == 'env'


@pytest.mark.parametrize('name,email', [('', 'a@example.invalid'), ('张三', 'a@example.invalid'), ('Proj', 'not-an-email'),
                                        ('a@b.cn', 'a@example.invalid'), ('Proj\x07X', 'a@example.invalid')])
def test_contact_validation(contact_file, name: str, email: str) -> None:
    with pytest.raises(SourceError) as e:
        C.save_contact(name, email)
    assert e.value.code == 'invalid_contact'
    assert not contact_file.exists()


def test_edgar_client_uses_panel_contact(contact_file, tmp_path) -> None:
    from finance_lab.sources.edgar.client import EdgarClient

    C.save_contact('Course Project', 'someone@example.invalid')
    seen = {}

    def transport(url, headers, timeout):
        seen.update(headers)
        return 200, b'{}'

    cli = EdgarClient(cache_dir=tmp_path / 'cache', offline=False, transport=transport, min_interval_s=0)
    cli.get_json('https://data.sec.gov/submissions/CIK0000000001.json')
    assert seen['User-Agent'] == 'Course Project someone@example.invalid'
    # 联系方式不写入缓存
    cached = b''.join(p.read_bytes() for p in (tmp_path / 'cache').rglob('*') if p.is_file())
    assert b'someone@example.invalid' not in cached


def test_sec_contact_api(contact_file, tmp_path) -> None:
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app

    c = TestClient(create_app(tmp_path / 'x.duckdb'))
    assert c.get('/api/v1/sec-contact').json()['configured'] is False
    bad = c.put('/api/v1/sec-contact', json={'name': 'Proj', 'email': 'nope'})
    assert bad.status_code == 400 and bad.json()['detail']['code'] == 'invalid_contact'
    r = c.put('/api/v1/sec-contact', json={'name': 'Proj', 'email': 'someone@example.invalid'})
    assert r.status_code == 200 and r.json()['email_masked'] == 'so***@example.invalid'
    assert 'someone@example.invalid' not in c.get('/api/v1/sec-contact').text
    assert json.loads(contact_file.read_text())['email'] == 'someone@example.invalid'
    assert c.delete('/api/v1/sec-contact').json()['configured'] is False


# ---------------- 模型接口兼容性 ----------------

class _Resp:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        if isinstance(self._body, str):
            raise ValueError
        return self._body


@pytest.mark.parametrize('plain_text', [False, True])
def test_echoed_key_is_hidden_before_the_message_is_cut(plain_text) -> None:
    key = 'abc+DEF/123456'  # 没有常见前缀，也可能正好落在截断处
    for pad in (0, 195, 235):
        text = 'x' * pad + key + ' abc%2BDEF%2F123456 ' + 'bad'
        resp = _Resp(500, text if plain_text else {'error': {'message': text}})
        out = _provider_message(resp, key)
        assert 'abc' not in out and 'DEF' not in out
    assert _provider_message(_Resp(400, 'ok key'), 'k') == 'ok key'


def test_provider_message_formats() -> None:
    assert _provider_message(_Resp(400, [{'error': {'code': 400, 'message': 'Please pass a valid API key'}}])) == 'Please pass a valid API key'
    assert _provider_message(_Resp(401, {'error': {'type': 'authentication_error', 'message': 'Invalid Anthropic API Key'}})) == 'Invalid Anthropic API Key'
    assert _provider_message(_Resp(400, {'base_resp': {'status_code': 2013, 'status_msg': 'invalid params'}})) == 'invalid params'
    assert 'sk-***' in _provider_message(_Resp(401, {'error': {'message': 'Incorrect API key provided: sk-abcdef123456'}}))
    assert _provider_message(_Resp(502, '<html>bad gateway</html>')) == '<html>bad gateway</html>'


def test_request_profile() -> None:
    assert request_profile('https://api.deepseek.com') == {'temperature': True, 'response_format': True}
    assert request_profile('https://api.openai.com/v1')['temperature'] is False
    assert request_profile('https://api.moonshot.cn/v1')['temperature'] is False
    assert request_profile('https://api.minimaxi.com/v1')['temperature'] is False
    assert request_profile('https://api.anthropic.com/v1') == {'temperature': True, 'response_format': False}


def _default_transport_with(monkeypatch, responses):
    import finance_lab.llm_client as L

    sent = []

    def post(url, headers=None, json=None, timeout=None, allow_redirects=None):
        sent.append(dict(json))
        return responses.pop(0)

    monkeypatch.setattr(L.requests, 'post', post)
    return sent


def test_error_mapping_shows_provider_reason(monkeypatch) -> None:
    cfg = LLMConfig(provider='custom', base_url='https://generativelanguage.googleapis.com/v1beta/openai', api_key='k', model='m')
    _default_transport_with(monkeypatch, [_Resp(400, [{'error': {'message': 'Please pass a valid API key'}}])])
    with pytest.raises(LLMServiceError) as e:
        LLMClient(cfg).complete_json('s', {}, prompt_version='t')
    assert e.value.code == 'auth_error' and 'Please pass a valid API key' in str(e.value)

    _default_transport_with(monkeypatch, [_Resp(404, {'error': {'message': 'The model `nope` does not exist'}})])
    with pytest.raises(LLMServiceError) as e:
        LLMClient(cfg).complete_json('s', {}, prompt_version='t')
    assert e.value.code == 'bad_endpoint_or_model' and 'does not exist' in str(e.value)


def test_unsupported_parameter_is_dropped_and_retried(monkeypatch) -> None:
    ok = _Resp(200, {'choices': [{'message': {'content': '```json\n{"ok": true}\n```'}}]})
    cfg = LLMConfig(provider='custom', base_url='https://api.siliconflow.cn/v1', api_key='k', model='m')
    sent = _default_transport_with(monkeypatch, [
        _Resp(400, {'error': {'message': "Unsupported value: 'temperature' does not support 0 with this model."}}), ok])
    client = LLMClient(cfg)
    out = client.complete_json('s', {}, prompt_version='t')
    assert out['parsed'] == {'ok': True}
    assert 'temperature' in sent[0] and 'temperature' not in sent[1] and 'response_format' in sent[1]
    assert client.call_logs[-1]['dropped_params'] == ['temperature']
    # OpenAI 默认不发送 temperature；Anthropic 默认不发送 response_format
    sent = _default_transport_with(monkeypatch, [ok, ok])
    LLMClient(LLMConfig(provider='custom', base_url='https://api.openai.com/v1', api_key='k', model='m')).complete_json('s', {}, prompt_version='t')
    LLMClient(LLMConfig(provider='custom', base_url='https://api.anthropic.com/v1', api_key='k', model='m')).complete_json('s', {}, prompt_version='t')
    assert 'temperature' not in sent[0] and 'response_format' in sent[0]
    assert 'response_format' not in sent[1] and sent[1]['temperature'] == 0.0
    # 与参数无关的 400 不重试
    sent = _default_transport_with(monkeypatch, [_Resp(400, {'error': {'message': 'Model not found'}})])
    with pytest.raises(LLMServiceError):
        LLMClient(cfg).complete_json('s', {}, prompt_version='t')
    assert len(sent) == 1


def test_presets_cover_common_providers(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app

    presets = TestClient(create_app(tmp_path / 'm.duckdb')).get('/api/v1/model-config').json()['presets']
    by_id = {p['id']: p for p in presets}
    assert {'deepseek', 'qwen', 'zhipu', 'kimi', 'minimax', 'siliconflow', 'openai', 'gemini', 'anthropic', 'openrouter'} <= set(by_id)
    assert by_id['minimax']['base_url'] == 'https://api.minimaxi.com/v1'
    assert all(p['base_url'].startswith('https://') and not p['base_url'].endswith('/') for p in presets)
