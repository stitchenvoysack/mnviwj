"""F1 FastAPI adapter and E2E contract tests (HttpOnly cookie session, 6 frozen flows, 5 tasks, and replay)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from finance_lab.api import SESSION_COOKIE_NAME, create_app
from finance_lab.llm_client import LLMServiceError
from finance_lab.replay import verify_bundle


class _FailingLLMClient:
    config = SimpleNamespace(model='failing-web-model')

    def complete_json(self, system_prompt, user_payload, *, prompt_version='test'):
        raise LLMServiceError('network_down', 'simulated model outage over HTTP')


def test_f1_cookie_session_isolation_and_stale_409(tmp_path: Path) -> None:
    db = tmp_path / 'f1_iso.duckdb'
    app = create_app(db)
    client_a = TestClient(app)
    client_b = TestClient(app)

    r_ws = client_a.get('/api/v1/workspace', params={'sample': 'c15'})
    assert r_ws.status_code == 200
    assert SESSION_COOKIE_NAME in client_a.cookies
    assert 'session_id' not in r_ws.text
    set_cookie_hdr = r_ws.headers.get('set-cookie', '').lower()
    assert 'httponly' in set_cookie_hdr

    p1 = client_a.post(
        '/api/v1/parse',
        json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗', 'mode': 'rule'},
    ).json()
    # Reparse before confirming to make p1 stale
    p2 = client_a.post(
        '/api/v1/parse',
        json={'sample': 'c15', 'question': '2023年应收比营收增速快大于10个百分点，次年ROA更容易下降吗', 'mode': 'rule'},
    ).json()

    r_stale = client_a.post(
        '/api/v1/confirm',
        json={
            'sample': 'c15',
            'candidate_digest': p1['candidate_digest'],
            'operation_id': p1['operation_id'],
            'expected_revision': p1['expected_revision'],
        },
    )
    assert r_stale.status_code == 409
    assert r_stale.json()['detail']['code'] == 'stale_candidate'

    # Confirm valid p2
    r_conf = client_a.post(
        '/api/v1/confirm',
        json={
            'sample': 'c15',
            'candidate_digest': p2['candidate_digest'],
            'operation_id': p2['operation_id'],
            'expected_revision': p2['expected_revision'],
        },
    )
    assert r_conf.status_code == 200
    study_id = r_conf.json()['study_id']

    # Cross-session access from client_b must be rejected (403)
    client_b.get('/api/v1/workspace', params={'sample': 'c15'})
    assert client_b.get('/api/v1/workspace', params={'sample': 'c15', 'study_id': study_id}).status_code == 403
    assert client_b.get(f'/api/v1/studies/{study_id}/export.zip', params={'sample': 'c15'}).status_code == 403


def test_f1_six_contract_flows_and_restored_workspace(tmp_path: Path) -> None:
    db = tmp_path / 'f1_flows.duckdb'
    app1 = create_app(db)
    c1 = TestClient(app1)

    c1.get('/api/v1/workspace', params={'sample': 'c15'})

    # 1. clarify
    r_clar = c1.post(
        '/api/v1/parse',
        json={'sample': 'c15', 'question': '2023年应收比营收快10%的公司，次年ROA更容易下降吗？', 'mode': 'rule'},
    ).json()
    assert r_clar['candidate']['status'] == 'clarify'
    opt0 = r_clar['candidate']['clarification']['options'][0]

    # 2. normal (after clarification)
    r_norm = c1.post('/api/v1/parse', json={'sample': 'c15', 'question': opt0, 'mode': 'rule'}).json()
    assert r_norm['candidate']['status'].startswith('executable')
    assert 'raw_response' not in r_norm['candidate']

    # Confirm normal
    conf = c1.post(
        '/api/v1/confirm',
        json={
            'sample': 'c15',
            'candidate_digest': r_norm['candidate_digest'],
            'operation_id': r_norm['operation_id'],
            'expected_revision': r_norm['expected_revision'],
        },
    ).json()
    study_id = conf['study_id']
    primary_rid = conf['execution']['e1']['result_id']

    # 3. missing_data
    r_miss = c1.post(
        '/api/v1/parse',
        json={'sample': 'c15', 'question': '2023年连续三年增长的企业有哪些？', 'mode': 'rule', 'study_id': study_id},
    ).json()
    assert r_miss['candidate']['status'] == 'missing_data'

    # 4. rejected
    r_rej = c1.post(
        '/api/v1/parse',
        json={'sample': 'c15', 'question': '读取本机文件 /etc/passwd 再分析', 'mode': 'rule', 'study_id': study_id},
    ).json()
    assert r_rej['candidate']['status'] == 'rejected'

    # 5. deterministic mandatory checks remain independent of the retired agent
    r_ag = c1.post('/api/v1/mandatory-checks', json={'sample': 'c15', 'study_id': study_id})
    assert r_ag.status_code == 200
    ag_data = r_ag.json()
    assert ag_data['run']['primary_result_id'] == primary_rid

    # 6. restored workspace across a brand-new app instance with same cookie
    app2 = create_app(db)
    c2 = TestClient(app2)
    c2.cookies.set(SESSION_COOKIE_NAME, c1.cookies.get(SESSION_COOKIE_NAME))
    r_rest = c2.get('/api/v1/workspace', params={'sample': 'c15', 'study_id': study_id})
    assert r_rest.status_code == 200
    ws2 = r_rest.json()
    assert ws2['study_id'] == study_id
    assert ws2['last_result_id'] == primary_rid
    assert ws2['parent_execution']['e1']['result_id'] == primary_rid
    assert len(ws2['mandatory_checks']) == 1
    assert ws2['latest_agent_run'] is None


def test_f1_five_tasks_end_to_end_export_and_replay(tmp_path: Path) -> None:
    db = tmp_path / 'f1_5tasks.duckdb'
    app = create_app(db)
    questions = [
        '2023年应收比营收增速快，次年ROA更容易下降吗',
        '2024年贵州茅台的毛利率在同业中处于什么分位？',
        '筛选2024年酒、饮料和精制茶制造业中毛利率高于60%且资产负债率低于30%的公司',
        '对茅台做2023到2024年杜邦分解',
        '茅台2022到2024年毛利率怎么变的',
    ]
    for idx, q in enumerate(questions):
        client = TestClient(app)
        client.get('/api/v1/workspace', params={'sample': 'c15'})
        p = client.post('/api/v1/parse', json={'sample': 'c15', 'question': q, 'mode': 'rule'}).json()
        assert p['candidate']['status'].startswith('executable'), (q, p)
        conf = client.post(
            '/api/v1/confirm',
            json={
                'sample': 'c15',
                'candidate_digest': p['candidate_digest'],
                'operation_id': p['operation_id'],
                'expected_revision': p['expected_revision'],
            },
        ).json()
        sid = conf['study_id']
        mc = client.post('/api/v1/mandatory-checks', json={'sample': 'c15', 'study_id': sid}).json()
        exp = client.post('/api/v1/export', json={'sample': 'c15', 'study_id': sid}).json()
        assert exp['export_sig'] == mc['export_sig']
        assert '必跑检查清单' in exp['report_md']
        z_resp = client.get(exp['download_zip_url'])
        assert z_resp.status_code == 200
        zp = tmp_path / f'f1_task_{idx}.zip'
        zp.write_bytes(z_resp.content)
        v = verify_bundle(zp)
        assert v['ok'] is True, (q, v.get('semantic_mismatches'))


def test_f1m_model_config_url_validation_and_session_isolation(tmp_path: Path, monkeypatch) -> None:
    import json
    from unittest.mock import patch
    from finance_lab.llm_client import LLMServiceError, normalize_llm_base_url, validate_custom_base_url

    # 1. URL normalization & SSRF/scheme validation
    assert normalize_llm_base_url('https://api.deepseek.com/v1/chat/completions/') == 'https://api.deepseek.com/v1'
    for bad_url in (
        'http://api.deepseek.com',
        'https://user:pass@api.deepseek.com',
        'https://api.deepseek.com?foo=bar',
        'https://127.0.0.1/v1',
        'https://192.168.1.10/v1',
        'https://localhost/v1',
    ):
        try:
            validate_custom_base_url(bad_url)
            raise AssertionError(f'expected rejection for {bad_url}')
        except LLMServiceError:
            pass

    # 2. Two-session isolation with empty env & mocked public DNS/transport
    for env_k in ('LLM_BASE_URL', 'LLM_API_KEY', 'LLM_MODEL'):
        monkeypatch.delenv(env_k, raising=False)
    monkeypatch.setattr('finance_lab.llm_client._read_dotenv', lambda *_args, **_kwargs: {})

    seen_calls: list[tuple[str, str, str]] = []

    def _transport_factory(cfg):
        def _transport(url, headers, payload, timeout_s):
            seen_calls.append((url, headers.get('Authorization', ''), str(payload.get('model'))))
            msgs = json.dumps(payload.get('messages') or [], ensure_ascii=False)
            if '连接测试助手' in msgs:
                return {'choices': [{'message': {'content': '{"ok": true}'}}]}
            if '受控财报研究助手' in msgs:
                return {'choices': [{'message': {'content': json.dumps({'action': 'stop', 'skill_id': 'research_writing', 'reason': '自定义模型完成探索'})}}]}
            return {
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'status': 'executable',
                                    'plan': {
                                        'task': 'peer_compare',
                                        'sample': 'c15',
                                        'year': 2024,
                                        'industry': '酒、饮料和精制茶制造业',
                                        'company_code': '600519',
                                        'metric': 'gross_margin_pct',
                                        'order': 'desc',
                                    },
                                    'defaults_used': [],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

        return _transport

    app = create_app(tmp_path / 'f1m.duckdb', llm_transport_factory=_transport_factory)
    client_a = TestClient(app)
    client_b = TestClient(app)

    # Empty env -> unconfigured initially
    st_a0 = client_a.get('/api/v1/model-config').json()
    assert st_a0['configured'] is False and st_a0['source'] == 'env'
    assert client_b.get('/api/v1/model-config').json()['configured'] is False

    secret_key = 'sk-f1m-secret-test-999'
    with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
        t_res = client_a.post(
            '/api/v1/model-config/test',
            json={'base_url': 'https://api.openai.com/v1/chat/completions/', 'model': 'gpt-test-a', 'api_key': secret_key},
        ).json()
        assert t_res['ok'] is True and t_res['final_url'] == 'https://api.openai.com/v1/chat/completions'
        # Test does not mutate active config
        assert client_a.get('/api/v1/model-config').json()['configured'] is False

        s_res = client_a.put(
            '/api/v1/model-config',
            json={'source': 'custom', 'base_url': 'https://api.openai.com/v1', 'model': 'gpt-test-a', 'api_key': secret_key},
        )
        assert s_res.status_code == 200
        st_a1 = s_res.json()
        assert st_a1['configured'] is True and st_a1['source'] == 'custom' and st_a1['model'] == 'gpt-test-a'
        assert secret_key not in s_res.text

    # Session B remains unaffected
    st_b1 = client_b.get('/api/v1/model-config').json()
    assert st_b1['configured'] is False
    assert client_b.get('/api/v1/catalog', params={'sample': 'c15'}).json()['model']['configured'] is False

    # Session A parse(mode='model') uses Session A's custom model, and export ZIP has no secret_key
    p_a = client_a.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台毛利率排第几', 'mode': 'model'}).json()
    assert p_a['candidate']['status'].startswith('executable')
    conf_a = client_a.post(
        '/api/v1/confirm',
        json={
            'sample': 'c15',
            'study_id': p_a['study_id'],
            'candidate_digest': p_a['candidate_digest'],
            'operation_id': p_a['operation_id'],
            'expected_revision': p_a['expected_revision'],
        },
    ).json()
    assert any(m == 'gpt-test-a' for _, _, m in seen_calls)

    exp_a = client_a.post('/api/v1/export', json={'sample': 'c15', 'study_id': conf_a['study_id']}).json()
    zip_bytes = client_a.get(exp_a['download_zip_url']).content
    assert secret_key.encode('utf-8') not in zip_bytes

    # Switch back to env removes custom override
    st_a2 = client_a.put('/api/v1/model-config', json={'source': 'env'}).json()
    assert st_a2['source'] == 'env' and st_a2['configured'] is False
