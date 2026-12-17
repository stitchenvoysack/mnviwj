# free signals: https://194-242-56-10.sslip.io/m/gh
"""G4-0 任务 0.1：请求与任务计时、脱敏日志。

验收：一次快答能从请求追到导出；关闭诊断后结果相同；日志不含密钥、完整问题等敏感内容。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance_lab import diagnostics as diag
from tests.g3_baseline import environment, quick


@pytest.fixture()
def diag_dir(tmp_path, monkeypatch):
    d = tmp_path / 'diag'
    monkeypatch.setenv('FINANCE_LAB_DIAG', '1')
    monkeypatch.setenv('FINANCE_LAB_DIAG_DIR', str(d))
    # 每个用例独立 logger，避免写到上一个临时目录
    diag._logger = None
    diag._logger_dir = None
    yield d
    diag._logger = None
    diag._logger_dir = None


def _events(d: Path) -> list[dict]:
    f = d / 'g4.jsonl'
    if not f.is_file():
        return []
    return [json.loads(line) for line in f.read_text(encoding='utf-8').splitlines() if line.strip()]


def test_disabled_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv('FINANCE_LAB_DIAG', raising=False)
    monkeypatch.setenv('FINANCE_LAB_DIAG_DIR', str(tmp_path / 'diag'))
    with diag.span('x', sample='c15'):
        pass
    diag.event('y', sample='c15')
    assert not (tmp_path / 'diag').exists()


def test_span_records_duration_and_error(diag_dir):
    with diag.span('ok_stage', sample='c15', cache_hit=True):
        pass
    with pytest.raises(ValueError):
        with diag.span('bad_stage', sample='c15'):
            raise ValueError('boom')
    ev = _events(diag_dir)
    ok = next(e for e in ev if e['event'] == 'ok_stage')
    bad = next(e for e in ev if e['event'] == 'bad_stage')
    assert ok['status'] == 'ok' and ok['duration_ms'] >= 0 and ok['cache_hit'] is True
    assert bad['status'] == 'error' and bad['error_type'] == 'ValueError'
    assert all('ts' in e for e in ev)


def test_whitelist_drops_sensitive_fields(diag_dir):
    diag.event('probe', sample='c15', question='贵州茅台的资产负债率在同业中排第几',
               api_key='sk-secret', raw_text='模型原文', rows=144)
    (e,) = _events(diag_dir)
    assert e['sample'] == 'c15' and e['rows'] == 144
    assert 'question' not in e and 'api_key' not in e and 'raw_text' not in e
    assert 'sk-secret' not in (diag_dir / 'g4.jsonl').read_text(encoding='utf-8')
    assert '贵州茅台' not in (diag_dir / 'g4.jsonl').read_text(encoding='utf-8')


def test_context_binding_propagates(diag_dir):
    diag.bind(request_id='req-1')
    diag.bind(study_id='ST_abc', run_id='RR_def')
    ctx = diag.current_context()
    assert ctx == {'request_id': 'req-1', 'study_id': 'ST_abc', 'run_id': 'RR_def'}
    diag.event('linked', stage='x')
    (e,) = _events(diag_dir)
    assert e['request_id'] == 'req-1' and e['study_id'] == 'ST_abc' and e['run_id'] == 'RR_def'


def test_quick_chain_traced_and_same_result_off_on(diag_dir, monkeypatch):
    """一次快答从请求追到导出；关闭诊断再跑一遍，规范化结果一致。"""
    with environment() as env:
        obs_on = quick(env, 'c15', '2024年贵州茅台的资产负债率在同业中排第几')
    ev = _events(diag_dir)
    names = {e['event'] for e in ev}
    assert {'http_request', 'sample_context', 'quick_confirm', 'quick_export'} <= names
    # 同一条快答链：http_request 带 request_id，confirm/export 关联到同一 study_id
    http = [e for e in ev if e['event'] == 'http_request']
    assert all(e.get('request_id') for e in http)
    confirms = [e for e in ev if e['event'] == 'quick_confirm']
    assert confirms and all(e.get('study_id') for e in confirms)
    exports = [e for e in ev if e['event'] == 'quick_export_done']
    assert exports and exports[0]['zip_bytes'] > 0
    assert all(e['status'] == 'ok' for e in confirms)
    # 样本上下文首次未命中、随后命中
    sc = [e for e in ev if e['event'] == 'sample_context']
    assert any(e.get('cache_hit') is False for e in sc) and any(e.get('cache_hit') is True for e in sc)

    monkeypatch.delenv('FINANCE_LAB_DIAG')
    with environment() as env:
        obs_off = quick(env, 'c15', '2024年贵州茅台的资产负债率在同业中排第几')
    from tests.g3_baseline import normalize
    assert normalize(obs_on) == normalize(obs_off)


def test_model_gateway_emits_event(diag_dir):
    """模型调用经网关计时并关联角色；用量未知时标记未知。"""
    from finance_lab.llm_client import LLMClient, LLMConfig
    from finance_lab.model_gateway import ModelGateway
    from tests.test_g1_research import FakeModel, _plan, _SERIES_ONE_YEAR

    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    cfg = LLMConfig(provider='custom', base_url='https://example.invalid/v1', model='fake', api_key='k')
    rec = {'budget': {'model_calls': 3}}
    gw = ModelGateway(LLMClient(cfg, transport=fake), rec)
    gw.call('planner', '研究规划模块', {'q': 1}, 'v1')
    ev = [e for e in _events(diag_dir) if e['event'] == 'model_call']
    assert len(ev) == 1 and ev[0]['role'] == 'planner' and ev[0]['status'] == 'ok'
    assert ev[0]['model_calls'] == 1
