from fastapi.testclient import TestClient

from finance_lab.api import create_app


def test_legacy_agent_http_contract_is_retired(tmp_path):
    client = TestClient(create_app(tmp_path / 'retired.duckdb'))
    assert client.post('/api/v1/agent/run', json={}).status_code == 404
    assert client.post('/api/v1/agent/cancel', json={}).status_code == 404
    assert client.get('/api/v1/agent/status', params={'study_id': 'ST_old'}).status_code == 404
    paths = client.get('/openapi.json').json()['paths']
    assert not any(path.startswith('/api/v1/agent/') for path in paths)
    for path in ('/api/v1/mandatory-checks', '/api/v1/records/{result_id}/research', '/api/v1/research/start',
                 '/api/v1/research/{run_id}/confirm', '/api/v1/research/progress/{token}',
                 '/api/v1/research/progress/{token}/cancel'):
        assert path in paths
