# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G7-3：研究中途换模型、密钥全表面扫描与损坏设置恢复。"""
from __future__ import annotations

import base64
import io
import json
import zipfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from finance_lab import diagnostics as diag
from finance_lab import research_store
from finance_lab.api import create_app
from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError
from finance_lab.sources import credentials as K
from finance_lab.sources.edgar import contact as C
from finance_lab.storage import _connect
from tests.test_g1_research import FakeModel, _SERIES_ONE_YEAR, _plan, _start
from tests.test_g2_settings import _Resp

MODEL_A = 'g7-model-a'
MODEL_B = 'g7-model-b'
URL_A = 'https://model-a.example.com/v1'
URL_B = 'https://model-b.example.com/v1'
KEY_A = 'g7-model-A+old/secret@example.com'
KEY_B = 'g7-model-B+new/secret@example.com'
QUESTION = '茅台的股东回报到底怎么样，值不值得关注'


class RecordingModel(FakeModel):
    """记录真实传输参数，并为撰写角色返回本地假响应。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.requests: list[dict] = []

    def __call__(self, url, headers, payload, timeout):
        system = payload['messages'][0]['content']
        if '研究规划模块' in system:
            role = 'planner'
        elif '研究审视模块' in system:
            role = 'reviewer'
        elif '结论撰写模块' in system:
            role = 'writer'
        else:
            role = 'connection'
        self.requests.append({'url': url, 'headers': deepcopy(headers), 'model': payload.get('model'), 'role': role})
        if role == 'writer':
            return {'choices': [{'message': {'content': '{"facts": []}'}}]}
        return super().__call__(url, headers, payload, timeout)


class RecordingClient(TestClient):
    def __init__(self, *args, **kwargs):
        self.api_responses = []
        super().__init__(*args, **kwargs)

    def request(self, *args, **kwargs):
        response = super().request(*args, **kwargs)
        self.api_responses.append(response)
        return response


@pytest.fixture
def local_settings(tmp_path, monkeypatch):
    source = tmp_path / 'settings' / 'source_keys.json'
    contact = tmp_path / 'settings' / 'sec_contact.json'
    monkeypatch.setenv('FINANCE_LAB_SOURCE_KEYS_PATH', str(source))
    monkeypatch.setenv('FINANCE_LAB_SEC_CONTACT_PATH', str(contact))
    monkeypatch.setattr(K, '_read_dotenv', lambda _p: {})
    monkeypatch.setattr(C, '_read_dotenv', lambda _p: {})
    monkeypatch.setattr('finance_lab.llm_client._read_dotenv', lambda _p: {})
    for name in K.KEY_ENV.values():
        monkeypatch.delenv(name, raising=False)
    for name in ('LLM_API_KEY', 'LLM_MODEL', 'LLM_BASE_URL', 'SEC_USER_AGENT'):
        monkeypatch.delenv(name, raising=False)
    return {'source': source, 'contact': contact, 'models': tmp_path / 'settings' / 'models'}


def _save_model(client, *, model=MODEL_A, base_url=URL_A, api_key=KEY_A):
    with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
        response = client.put('/api/v1/model-config', json={
            'source': 'custom', 'model': model, 'base_url': base_url, 'api_key': api_key})
    assert response.status_code == 200, response.text
    assert response.json()['model'] == model and api_key not in response.text
    return response


def _new_research_client(tmp_path, fake):
    return TestClient(create_app(tmp_path / 'research.duckdb', llm_transport_factory=lambda _cfg: fake))


def _confirm_auto(client, record):
    response = client.post(f"/api/v1/research/{record['run_id']}/confirm",
                           json={'expected_revision': record['revision'], 'auto': True})
    assert response.status_code == 200, response.text
    return response.json()


def test_confirm_after_model_switch_uses_only_new_profile(tmp_path, monkeypatch, local_settings):
    """A 规划后保存 B，确认只请求 B，历史调用记录保持不变。"""
    monkeypatch.setattr(research_store, 'SNAPSHOT_ROOT', tmp_path / 'snapshots')
    fake = RecordingModel(planner=[_plan(_SERIES_ONE_YEAR)], reviewer=[{'action': 'finish', 'reason': '证据足够'}])
    client = _new_research_client(tmp_path, fake)
    _save_model(client)
    planned = _start(client, QUESTION)
    assert planned['status'] == 'awaiting_confirmation'
    original_calls = deepcopy(planned['model_calls'])
    assert [(c['role'], c['model']) for c in original_calls] == [('planner', MODEL_A)]

    switch_at = len(fake.requests)
    _save_model(client, model=MODEL_B, base_url=URL_B, api_key=KEY_B)
    done = _confirm_auto(client, planned)
    after = fake.requests[switch_at:]
    assert [r['role'] for r in after] == ['connection', 'reviewer', 'writer']
    assert all(r['url'] == URL_B + '/chat/completions' for r in after)
    assert all(r['headers']['Authorization'] == f'Bearer {KEY_B}' for r in after)
    assert all(r['model'] == MODEL_B for r in after)
    assert all(KEY_A not in json.dumps(r) for r in after)
    assert done['status'] == 'done'
    assert done['model_calls'][:len(original_calls)] == original_calls
    new_calls = done['model_calls'][len(original_calls):]
    assert [(c['role'], c['model']) for c in new_calls] == [('reviewer', MODEL_B), ('writer', MODEL_B)]
    assert KEY_A not in json.dumps(done) and KEY_B not in json.dumps(done)


def test_confirm_after_model_clear_has_explicit_rule_result(tmp_path, monkeypatch, local_settings):
    """规划后清除模型，确认给出规则结论且不再使用旧地址或密钥。"""
    monkeypatch.setattr(research_store, 'SNAPSHOT_ROOT', tmp_path / 'snapshots')
    fake = RecordingModel(planner=[_plan(_SERIES_ONE_YEAR)], reviewer=[{'action': 'finish', 'reason': '证据足够'}])
    client = _new_research_client(tmp_path, fake)
    _save_model(client)
    planned = _start(client, QUESTION)
    original_calls = deepcopy(planned['model_calls'])
    before = len(fake.requests)

    cleared = client.put('/api/v1/model-config', json={'source': 'env'})
    assert cleared.status_code == 200 and cleared.json()['configured'] is False
    assert not list(local_settings['models'].rglob('*.json'))
    done = _confirm_auto(client, planned)
    assert done['status'] == 'done' and done['conclusion']['source'] == 'rule'
    assert done['model_calls'] == original_calls
    assert len(fake.requests) == before
    assert KEY_A not in json.dumps(done)


def _provider_error(api_key, message):
    config = LLMConfig(provider='custom', base_url=URL_A, api_key=api_key, model=MODEL_A)
    with patch('finance_lab.llm_client.requests.post', return_value=_Resp(500, {'error': {'message': message}})):
        with pytest.raises(LLMServiceError) as caught:
            LLMClient(config).complete_json('s', {}, prompt_version='t')
    return caught.value


def _secret_forms(value):
    encoded = value.encode()
    return {
        'plain': value,
        'url': quote(value, safe=''),
        'base64': base64.b64encode(encoded).decode(),
        'base64url': base64.urlsafe_b64encode(encoded).decode(),
    }


def test_research_outputs_never_contain_plain_or_encoded_secrets(
        tmp_path, monkeypatch, local_settings, caplog, capsys):
    """一次含失败的研究后，扫描响应、记录、报告、ZIP、日志与研究表。"""
    secrets = {
        'model': KEY_A,
        'edinet': 'jp_G7_fixture_secret_000001',
        'opendart': 'kr_G7_fixture_secret_000002',
        'companies_house': 'ch_G7_fixture_secret_000003',
        'jquants': 'jq_G7_fixture_secret_000004',
        'sec_email': 'g7-secret-contact@example.com',
    }
    for source, env_name in K.KEY_ENV.items():
        label = {'edinet_api': 'edinet', 'opendart_api': 'opendart',
                 'companies_house_api': 'companies_house', 'jquants_api': 'jquants'}[source]
        monkeypatch.setenv(env_name, secrets[label])
    monkeypatch.setenv('FINANCE_LAB_DIAG', '1')
    monkeypatch.setenv('FINANCE_LAB_DIAG_DIR', str(tmp_path / 'diagnostics'))
    monkeypatch.setattr(diag, '_logger', None)
    monkeypatch.setattr(diag, '_logger_dir', None)
    monkeypatch.setattr(research_store, 'SNAPSHOT_ROOT', tmp_path / 'snapshots')
    caplog.set_level('INFO')

    forms = {label: _secret_forms(value) for label, value in secrets.items()}
    # 服务商把收到的密钥原样回显；经过真实的请求层得到报错，其他数据源的密钥不会发给模型服务
    echoed = 'Invalid credential ' + ' '.join(forms['model'].values())
    fake = RecordingModel(
        planner=[_plan(_SERIES_ONE_YEAR)],
        reviewer=[_provider_error(KEY_A, echoed)],
    )
    client = RecordingClient(create_app(tmp_path / 'research.duckdb', llm_transport_factory=lambda _cfg: fake))
    _save_model(client)
    for market, label in (('jp', 'edinet'), ('kr', 'opendart')):
        response = client.put(f'/api/v1/source-keys/{market}', json={'key': secrets[label]})
        assert response.status_code == 200 and response.json()['source'] == 'panel'
    contact = client.put('/api/v1/sec-contact', json={'name': 'G7 Fixture', 'email': secrets['sec_email']})
    assert contact.status_code == 200 and contact.json()['source'] == 'panel'

    record = _start(client, QUESTION, mode='auto')
    assert record['status'] == 'done'
    assert record['usage']['failures'] == 1
    assert [c['role'] for c in record['model_calls']] == ['planner', 'reviewer', 'writer']
    assert sum(not c['ok'] for c in record['model_calls']) == 1
    run_id = record['run_id']
    assert client.get(f'/api/v1/research/{run_id}').status_code == 200
    markdown = client.get(f'/api/v1/research/{run_id}/report.md')
    assert markdown.status_code == 200 and markdown.text.startswith('#')

    surfaces = {
        'api_responses': '\n'.join(r.text + str(r.headers) for r in client.api_responses),
        'markdown_report': markdown.text,
    }
    for variant in ('share', 'audit'):
        exported = client.get(f'/api/v1/research/{run_id}/export.zip', params={'variant': variant})
        assert exported.status_code == 200
        with zipfile.ZipFile(io.BytesIO(exported.content)) as bundle:
            assert len(bundle.namelist()) >= 4
            for name in bundle.namelist():
                surfaces[f'{variant}_zip/{name}'] = bundle.read(name).decode('utf-8', 'ignore')
    db_path = tmp_path / 'research.duckdb'
    with _connect(db_path, read_only=True) as con:
        rows = con.execute('SELECT record_json FROM research_runs').fetchall()
    assert len(rows) == 1
    surfaces['database_research_runs'] = '\n'.join(row[0] for row in rows)
    for handler in logging_handlers('finance_lab.g4diag'):
        handler.flush()
    diagnostic_files = [p for p in (tmp_path / 'diagnostics').rglob('*') if p.is_file()]
    assert diagnostic_files
    for path in diagnostic_files:
        surfaces[f'diagnostics/{path.name}'] = path.read_text(encoding='utf-8')
    captured = capsys.readouterr()
    surfaces['caplog'] = caplog.text
    surfaces['capsys_stdout'] = captured.out
    surfaces['capsys_stderr'] = captured.err

    saved_sources = json.loads(local_settings['source'].read_text())
    assert saved_sources['edinet_api'] == secrets['edinet']
    assert saved_sources['opendart_api'] == secrets['opendart']
    assert json.loads(local_settings['contact'].read_text())['email'] == secrets['sec_email']
    assert any(KEY_A in p.read_text() for p in local_settings['models'].rglob('*.json'))

    leaks = {}
    for surface, text in surfaces.items():
        found = [f'{label}:{form}' for label, variants in forms.items()
                 for form, value in variants.items() if value in text]
        if found:
            leaks[surface] = sorted(set(found))
    assert not leaks, f'发现未脱敏内容：{leaks}'


def logging_handlers(name):
    import logging
    return logging.getLogger(name).handlers


def _response_status(response):
    try:
        body = response.json()
    except ValueError:
        body = response.text
    return response.status_code, body


@pytest.mark.parametrize('target,corruption', [
    ('model', 'invalid_json'), ('model', 'empty'), ('model', 'array'), ('model', 'wrong_types'), ('model', 'unreadable'),
    ('source', 'invalid_json'), ('source', 'empty'), ('source', 'array'), ('source', 'wrong_types'), ('source', 'unreadable'),
    ('sec_contact', 'invalid_json'), ('sec_contact', 'empty'),
    ('sec_contact', 'array'), ('sec_contact', 'wrong_types'), ('sec_contact', 'unreadable'),
])
def test_corrupt_settings_start_fall_back_and_recover(target, corruption, tmp_path, monkeypatch, local_settings):
    """损坏设置不阻断启动，按设计回退，重存恢复且不影响另一类设置。"""
    monkeypatch.setenv('EDINET_API_KEY', 'env_jp_G7_fallback_00001')
    monkeypatch.setenv('OPENDART_API_KEY', 'env_kr_G7_fallback_00002')
    monkeypatch.setenv('SEC_USER_AGENT', 'Env Fixture env-contact@example.com')
    monkeypatch.setenv('LLM_API_KEY', 'env-model-fallback-key')
    monkeypatch.setenv('LLM_BASE_URL', 'https://env-model.example.com/v1')
    monkeypatch.setenv('LLM_MODEL', 'env-model')
    fake = FakeModel(planner=[])
    initial = TestClient(create_app(tmp_path / 'settings.duckdb', llm_transport_factory=lambda _cfg: fake))
    _save_model(initial)
    for market, key in (('jp', 'panel_jp_G7_before_0001'), ('kr', 'panel_kr_G7_before_0002')):
        assert initial.put(f'/api/v1/source-keys/{market}', json={'key': key}).status_code == 200
    assert initial.put('/api/v1/sec-contact', json={
        'name': 'Panel Fixture', 'email': 'panel-contact@example.com'}).status_code == 200

    path = local_settings['models'].rglob('*.json')
    model_files = list(path)
    assert len(model_files) == 1
    paths = {'model': model_files[0], 'source': local_settings['source'], 'sec_contact': local_settings['contact']}
    damaged = paths[target]
    contents = {
        'invalid_json': '{',
        'empty': '',
        'array': '[]',
        'wrong_types': json.dumps(
            {'payload': 7, 'mac': None} if target == 'model' else
            {'edinet_api': 123, 'opendart_api': ['bad'], 'companies_house_api': None} if target == 'source' else
            {'name': ['bad'], 'email': 123}),
    }
    if corruption != 'unreadable':
        damaged.write_text(contents[corruption], encoding='utf-8')

    with monkeypatch.context() as faults:
        if corruption == 'unreadable':
            damaged.chmod(0)
            original_text, original_bytes = Path.read_text, Path.read_bytes

            def denied_text(self, *args, **kwargs):
                if self == damaged:
                    raise PermissionError('fixture denies settings read')
                return original_text(self, *args, **kwargs)

            def denied_bytes(self):
                if self == damaged:
                    raise PermissionError('fixture denies settings read')
                return original_bytes(self)

            faults.setattr(Path, 'read_text', denied_text)
            faults.setattr(Path, 'read_bytes', denied_bytes)
        client = TestClient(create_app(tmp_path / 'settings.duckdb', llm_transport_factory=lambda _cfg: fake),
                            raise_server_exceptions=False)
        client.cookies.update(initial.cookies)
        source_statuses = [_response_status(client.get(f'/api/v1/source-keys/{market}')) for market in ('jp', 'kr')]
        contact_status = _response_status(client.get('/api/v1/sec-contact'))
        model_status = _response_status(client.get('/api/v1/model-config'))
    if corruption == 'unreadable':
        damaged.chmod(0o600)

    if target == 'source':
        for market, key in (('jp', 'panel_jp_G7_recovered_1'), ('kr', 'panel_kr_G7_recovered_2')):
            recovered = client.put(f'/api/v1/source-keys/{market}', json={'key': key})
            assert recovered.status_code == 200 and recovered.json()['source'] == 'panel'
        saved = json.loads(local_settings['source'].read_text())
        assert saved['edinet_api'] == 'panel_jp_G7_recovered_1'
        assert saved['opendart_api'] == 'panel_kr_G7_recovered_2'
    elif target == 'sec_contact':
        recovered = client.put('/api/v1/sec-contact', json={
            'name': 'Recovered Fixture', 'email': 'recovered-contact@example.com'})
        assert recovered.status_code == 200 and recovered.json()['source'] == 'panel'
        assert json.loads(local_settings['contact'].read_text())['email'] == 'recovered-contact@example.com'
    else:
        _save_model(client, model=MODEL_B, base_url=URL_B, api_key=KEY_B)
        assert client.get('/api/v1/model-config').json()['model'] == MODEL_B

    expected_source = 'env' if target == 'source' else 'panel'
    assert all(status == 200 and body['source'] == expected_source and body['configured'] is True
               for status, body in source_statuses)
    expected_contact = 'env' if target == 'sec_contact' else 'panel'
    assert contact_status[0] == 200 and contact_status[1]['source'] == expected_contact
    if target == 'model' and corruption == 'unreadable':
        assert model_status[0] == 503 and model_status[1]['detail']['code'] == 'settings_read'
    elif target == 'model':
        assert model_status[0] == 200 and model_status[1]['source'] == 'env'
        assert model_status[1]['model'] == 'env-model'
    else:
        assert model_status[0] == 200 and model_status[1]['source'] == 'custom'
        assert model_status[1]['model'] == MODEL_A
