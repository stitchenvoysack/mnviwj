# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Offline restart tests. Never use the developer's data, model or data-provider keys."""
import os
import stat
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.llm_client import LLMServiceError
from finance_lab.model_preferences import COOKIE, ModelPreferences
from finance_lab.sources import credentials

URL = '/api/v1/model-config'
KEY = 'fixture-test-model-secret'
DRAFT = dict(source='custom', model='fixture', base_url='https://example.org/v1', api_key=KEY)


@pytest.fixture
def clients(tmp_path, monkeypatch):
    for name, value in [('LLM_API_KEY', 'env-fixture'), ('LLM_MODEL', 'fallback'),
                        ('LLM_BASE_URL', 'https://example.org/v1')]:
        monkeypatch.setenv(name, value)
    calls = []

    def factory(cfg):
        def fake(*args):
            calls.append((cfg.base_url, cfg.model, cfg.api_key))
            if cfg.api_key != KEY:
                raise LLMServiceError('auth_failed', 'test rejected')
            return {'choices': [{'message': {'content': '{"ok":true}'}}]}
        return fake

    def start(token=None):
        client = TestClient(create_app(tmp_path/'local.duckdb', llm_transport_factory=factory))
        if token:
            client.cookies.set(COOKIE, token, domain='testserver.local', path='/api/v1')
        return client

    with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
        yield start, calls


def test_remember_and_clear_across_fresh_sessions(clients, tmp_path):
    start, calls = clients
    c = start()
    r = c.put(URL, json=DRAFT)
    assert r.status_code == 200 and r.json()['remembered']
    assert KEY not in r.text + str(r.headers) + str(c.cookies)
    token = c.cookies[COOKIE]
    cookie = next(x for x in r.headers.get_list('set-cookie') if x.startswith(COOKIE+'='))
    assert 'HttpOnly' in cookie and 'Max-Age=' in cookie and 'samesite=strict' in cookie.lower()
    saved = next((tmp_path/'settings').rglob('*.json'))
    if os.name != 'nt':
        assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    # Simulate both process restart and loss of the transient research session.
    other = start()
    assert other.get(URL).json()['model'] == 'fallback'
    restored = start(token)
    status = restored.get(URL)
    assert KEY not in status.text and status.json()['custom_model'] == 'fixture'
    assert status.json()['custom_base_url'] == DRAFT['base_url']
    assert len(calls) == 1  # no billed probe during restore
    bad = dict(DRAFT, api_key='', base_url='https://other.example.org/v1')
    assert restored.put(URL, json=bad).status_code == 400
    assert len(calls) == 1
    assert restored.put(URL, json=dict(DRAFT, api_key='wrong')).status_code == 400
    assert restored.put(URL, json=dict(DRAFT, api_key='', model='new')).status_code == 200
    assert calls[-1] == (DRAFT['base_url'], 'new', KEY)
    assert start(token).get(URL).json()['model'] == 'new'
    assert restored.put(URL, json={'source':'env'}).json()['model'] == 'fallback'
    assert not saved.exists() and COOKIE not in restored.cookies
    assert start(token).get(URL).json()['source'] == 'env'


def test_test_only_and_session_only_do_not_persist(clients, tmp_path):
    start, _ = clients
    c = start()
    assert c.post(URL+'/test', json=DRAFT).json()['ok']
    assert COOKIE not in c.cookies
    assert c.put(URL, json=DRAFT).json()['remembered']
    token = c.cookies[COOKIE]
    new = c.put(URL, json=dict(DRAFT, api_key='', remember=False)).json()
    assert not new['remembered'] and new['model'] == 'fixture'
    assert c.get(URL).json()['source'] == 'custom'
    assert not list((tmp_path/'settings').rglob('*.json'))
    assert COOKIE not in c.cookies and start(token).get(URL).json()['model'] == 'fallback'


def test_modified_endpoint_does_not_receive_saved_key(clients, tmp_path):
    start, calls = clients
    c = start()
    c.put(URL, json=DRAFT).raise_for_status()
    p = next((tmp_path/'settings').rglob('*.json'))
    p.write_text(p.read_text().replace('example.org', 'another.example.org'))
    assert not start(c.cookies[COOKIE]).get(URL).json()['custom_configured']
    assert len(calls) == 1


def test_failed_write_keeps_last_verified_profile(clients, monkeypatch):
    start, _ = clients
    c = start()
    c.put(URL, json=DRAFT).raise_for_status()
    def fail(*args):
        raise PermissionError('do not expose ' + KEY)
    monkeypatch.setattr(ModelPreferences, 'save', fail)
    r = c.put(URL, json=dict(DRAFT, model='other'))
    assert r.status_code == 503 and KEY not in r.text
    assert start(c.cookies[COOKIE]).get(URL).json()['model'] == 'fixture'


def test_data_settings_survive_restart_without_crossing_markets(clients, tmp_path, monkeypatch):
    start, _ = clients
    monkeypatch.setenv('FINANCE_LAB_SOURCE_KEYS_PATH', str(tmp_path/'sources.json'))
    monkeypatch.setenv('FINANCE_LAB_SEC_CONTACT_PATH', str(tmp_path/'contact.json'))
    c = start()
    base = '/api/v1/source-keys/'
    keys = {'jp':'jp-fixture-only-00001', 'kr':'kr-fixture-only-00002'}
    for market, key in keys.items():
        c.put(base+market, json={'key':key}).raise_for_status()
    c.put('/api/v1/sec-contact', json={'name':'Fixture', 'email':'fixture@example.org'}).raise_for_status()
    restored = start()
    for market, key in keys.items():
        r = restored.get(base+market)
        assert r.json()['source']=='panel' and key not in r.text
        assert credentials.api_key(credentials.PANEL_SOURCES[market]) == key
    assert restored.get('/api/v1/sec-contact').json()['configured']
    restored.delete(base+'jp').raise_for_status()
    assert credentials.api_key('opendart_api') == keys['kr']


def test_clear_during_verification_cannot_restore_old_key(clients):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    start, _ = clients
    c = start()
    c.put(URL, json=DRAFT).raise_for_status()
    token = c.cookies[COOKIE]
    slow = TestClient(c.app)
    slow.cookies.update(c.cookies)
    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(10)

    with patch('finance_lab.api.test_llm_connection', delayed), ThreadPoolExecutor(1) as pool:
        request = pool.submit(slow.put, URL, json=dict(DRAFT, model='slow'))
        try:
            assert entered.wait(10)
            c.put(URL, json={'source': 'env'}).raise_for_status()
        finally:
            release.set()
        assert request.result().status_code == 409
    assert not start(token).get(URL).json()['custom_configured']
