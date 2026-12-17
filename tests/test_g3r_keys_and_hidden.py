# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G3R：日本、韩国来源密钥的填写入口，以及随仓库与内置样本的隐藏。"""
from __future__ import annotations

import io
import json
import os
import stat
import urllib.error

import pytest
from fastapi.testclient import TestClient

from finance_lab.sources import credentials as K
from finance_lab.sources.base import SourceError
from finance_lab.sources.jobs import safe_error

PANEL_KEY, ENV_KEY = 'panel-key-0123456789abcdef', 'env-key-0123456789abcdef00'


@pytest.fixture
def key_file(tmp_path, monkeypatch):
    p = tmp_path / 'settings/source_keys.json'
    monkeypatch.setenv('FINANCE_LAB_SOURCE_KEYS_PATH', str(p))
    monkeypatch.setattr(K, '_read_dotenv', lambda _p: {})
    for name in K.KEY_ENV.values():
        monkeypatch.delenv(name, raising=False)
    return p


@pytest.fixture
def client(tmp_path, key_file):
    from finance_lab.api import create_app
    return TestClient(create_app(tmp_path / 'a.duckdb'))


def test_key_api_saves_locally_and_never_returns_the_key(client, key_file, monkeypatch):
    url = '/api/v1/source-keys/jp'
    assert client.get(url).json() == {'market': 'jp', 'configured': False, 'source': None, 'env_name': 'EDINET_API_KEY'}
    assert not client.get('/api/v1/industries', params={'market': 'jp'}).json()['preflight']['ready']
    r = client.put(url, json={'key': f'  {PANEL_KEY} '})
    assert r.json()['source'] == 'panel' and PANEL_KEY not in r.text
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600 and K.api_key('edinet_api') == PANEL_KEY
    listing = client.get('/api/v1/industries', params={'market': 'jp'})
    assert listing.json()['preflight']['ready'] and PANEL_KEY not in listing.text
    assert not client.get('/api/v1/source-keys/kr').json()['configured']  # 两个来源互不影响
    client.put('/api/v1/source-keys/kr', json={'key': PANEL_KEY + 'kr'})
    monkeypatch.setenv('EDINET_API_KEY', ENV_KEY)
    assert K.api_key('edinet_api') == PANEL_KEY  # 界面填写优先
    err = json.dumps(safe_error(RuntimeError(f'{PANEL_KEY} {ENV_KEY}')))
    assert PANEL_KEY not in err and ENV_KEY not in err
    assert client.delete(url).json()['source'] == 'env' and K.api_key('opendart_api') == PANEL_KEY + 'kr'
    client.delete('/api/v1/source-keys/kr')
    assert not key_file.exists()


@pytest.mark.parametrize('bad', ['', 'short', 'has space in the middle 12345', '密钥密钥密钥密钥密钥密钥密钥密钥', 'x' * 129, 'abc\ndefghijklmnopqrst'])
def test_bad_key_input_is_rejected_without_echo(client, key_file, bad):
    r = client.put('/api/v1/source-keys/kr', json={'key': bad})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'invalid_key' and not key_file.exists()
    assert not bad or bad not in r.text
    assert client.put('/api/v1/source-keys/us', json={'key': PANEL_KEY}).status_code == 422


def test_rejected_key_is_reported_and_not_treated_as_missing_reports(tmp_path, key_file, monkeypatch):
    from finance_lab.sources.jp.build import build_jp_sample
    from finance_lab.sources.jp.client import EdinetClient
    from finance_lab.sources.kr.client import DartClient
    monkeypatch.setenv('EDINET_API_KEY', ENV_KEY)
    monkeypatch.setenv('OPENDART_API_KEY', ENV_KEY)

    class R(io.BytesIO):
        headers = {'Content-Type': 'application/json'}
    body = b'{"StatusCode": 401, "message": "Access denied due to invalid subscription key."}'
    calls = []

    def ok_status(url, timeout=None):
        calls.append(1)
        return R(body)

    def http_401(url, timeout=None):
        calls.append(1)
        raise urllib.error.HTTPError(url, 401, 'denied', {}, None)
    cand = [{'edinet_code': 'E1', 'sec_code': '10000', 'name': 'A', 'name_en': 'A', 'fy_end': '3月31日', 'industry': 'x'}]
    docs = {'E1': [{'docID': 'S1', 'periodEnd': '2024-03-31', 'submitDateTime': '2024-06-20 10:00', 'csvFlag': '1'}]}
    for opener in (ok_status, http_401):
        calls.clear()
        c = EdinetClient(tmp_path / 'ed', offline=False, min_interval_s=0, opener=opener)
        with pytest.raises(SourceError) as e:
            build_jp_sample('jp_t', {'label': 'x', 'as_of': '2026-01-01'}, cand, [], docs, years=(2023,), client=c,
                            listed_count=1, selection_rules=[], out_root=tmp_path)
        assert e.value.code == 'bad_key' and len(calls) == 1 and ENV_KEY not in str(e.value)
    xml = b'<?xml version="1.0"?><result><status>010</status><message>x</message></result>'
    with pytest.raises(SourceError) as e:
        DartClient(tmp_path / 'kr', offline=False, min_interval_s=0, opener=lambda *a, **k: R(xml)).corp_codes()
    assert e.value.code == 'bad_key'


def test_bundled_samples_are_hidden_but_still_usable(client):
    from finance_lab.samples import HIDDEN_SAMPLES, SAMPLES, active_samples, load_sample
    listed = {s['key']: s for s in client.get('/api/v1/samples').json()['samples']}
    stores = {s['key']: s for s in client.get('/api/v1/datasets').json()['items']}
    assert {k for k, s in listed.items() if s.get('hidden')} == HIDDEN_SAMPLES & set(SAMPLES)
    assert {k for k, s in stores.items() if s['hidden']} == HIDDEN_SAMPLES & set(stores)
    for k in HIDDEN_SAMPLES & set(SAMPLES):
        assert load_sample(k)[0] and k in active_samples()  # 文件还在，搜索与旧研究照常可用
    assert client.get('/api/v1/samples').json()['default_sample'] not in HIDDEN_SAMPLES
    assert 'c15' not in HIDDEN_SAMPLES
