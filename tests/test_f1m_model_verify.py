"""F1-M 第三轮复验 P1：只有最新一次、内容正确的连接测试才能让草稿生效。"""
from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import SESSION_COOKIE_NAME, create_app
from finance_lab.llm_client import LLMConfig, LLMServiceError
from finance_lab.llm_client import test_llm_connection as run_connection_test

PATH = '/api/v1/model-config'
PUBLIC_DNS = [(2, 1, 6, '', ('93.184.216.34', 443))]


def _env(monkeypatch) -> None:
    for k, v in dict(LLM_BASE_URL='https://example.org/v1', LLM_MODEL='default-test', LLM_API_KEY='dummy-only').items():
        monkeypatch.setenv(k, v)


def _draft(model: str) -> dict[str, str]:
    return dict(base_url='https://example.org/v1', model=model, api_key='mock-only')


def _reply(content: str) -> dict:
    return {'choices': [{'message': {'content': content}}]}


@pytest.mark.parametrize('content', ['{"ok": false}', '{"ok": "true"}', '{"pong": 1}', '{"ok": 1}'])
def test_connection_requires_ok_true(content: str) -> None:
    cfg = LLMConfig(provider='custom', base_url='https://example.org/v1', api_key='mock-only', model='m')
    with pytest.raises(LLMServiceError) as err:
        run_connection_test(cfg, transport=lambda *a: _reply(content))
    assert err.value.code == 'unexpected_format'
    assert run_connection_test(cfg, transport=lambda *a: _reply('{"ok": true}'))['ok'] is True


def test_fail_then_succeed_switches_only_after_success(tmp_path: Path, monkeypatch) -> None:
    _env(monkeypatch)
    state = {'fail': True}
    calls: list[str] = []

    def factory(cfg):
        def transport(*_a):
            calls.append(cfg.model)
            if cfg.model == 'new' and state['fail']:
                raise LLMServiceError('timeout', 'mock timeout')
            return _reply('{"ok": true}')
        return transport

    with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=PUBLIC_DNS):
        c = TestClient(create_app(tmp_path / 'v.db', llm_transport_factory=factory))
        assert c.post(PATH + '/test', json=_draft('new')).json()['ok'] is False
        assert c.get(PATH).json()['model'] == 'default-test'

        state['fail'] = False
        assert c.post(PATH + '/test', json=_draft('new')).json()['ok'] is True
        assert c.get(PATH).json()['model'] == 'default-test'  # 测试本身不切换
        n = len(calls)
        saved = c.put(PATH, json=dict(source='custom', **_draft('new')))
        assert saved.status_code == 200 and saved.json()['model'] == 'new'
        assert len(calls) == n  # 刚通过的测试可直接复用，不重复调用

        # 已生效配置保留到新草稿验证成功为止
        state['fail'] = True
        assert c.post(PATH + '/test', json=_draft('new2')).json()['ok'] is True
        assert c.post(PATH + '/test', json=_draft('new')).json()['ok'] is False
        assert c.get(PATH).json()['model'] == 'new'
        # new2 的成功记录已被后一次失败测试作废，保存时须重新验证（new2 可用，因而成功）
        n = len(calls)
        assert c.put(PATH, json=dict(source='custom', **_draft('new2'))).status_code == 200
        assert calls[n:] == ['new2']
        assert c.get(PATH).json()['model'] == 'new2'

        # 恢复环境变量
        assert c.put(PATH, json=dict(source='env', base_url='', model='', api_key='')).json()['model'] == 'default-test'


def test_late_stale_success_cannot_mark_newer_draft(tmp_path: Path, monkeypatch) -> None:
    _env(monkeypatch)
    release = threading.Event()
    entered = threading.Event()
    calls: list[str] = []

    def factory(cfg):
        def transport(*_a):
            calls.append(cfg.model)
            if cfg.model == 'slow':
                if calls.count('slow') == 1:
                    entered.set()
                    assert release.wait(10)
                    return _reply('{"ok": true}')
                raise LLMServiceError('timeout', 'mock timeout')
            raise LLMServiceError('auth_failed', 'mock auth')
        return transport

    with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=PUBLIC_DNS):
        app = create_app(tmp_path / 'v.db', llm_transport_factory=factory)
        c1 = TestClient(app)
        c1.get(PATH)
        sid = c1.cookies.get(SESSION_COOKIE_NAME)
        c2 = TestClient(app)
        c2.cookies.set(SESSION_COOKIE_NAME, sid)

        result: dict = {}
        t = threading.Thread(target=lambda: result.setdefault('slow', c1.post(PATH + '/test', json=_draft('slow')).json()))
        t.start()
        assert entered.wait(10)
        assert c2.post(PATH + '/test', json=_draft('bad')).json()['ok'] is False
        release.set()
        t.join(10)
        assert result['slow']['ok'] is True  # 旧请求本身返回成功……

        # ……但它晚于更新的测试返回，不能把草稿标为已验证：保存必须重新测试
        saved = c2.put(PATH, json=dict(source='custom', **_draft('slow')))
        assert saved.status_code == 400
        assert calls.count('slow') == 2
        assert c2.get(PATH).json()['model'] == 'default-test'
