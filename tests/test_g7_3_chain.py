# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G7-3：整条研究链路（快速回答 → 继续深入 → 连续两次追问）的计数、延续、幂等与旧结果不可变验证。"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import finance_lab.ops as ops_pkg
import finance_lab.ops.confirmed as ops_confirmed
import finance_lab.ops.engine as ops_engine
import finance_lab.ops.quick_record as ops_quick_record
import finance_lab.research as research_mod
from finance_lab.api import create_app
from finance_lab.llm_client import LLMServiceError
from finance_lab.model_preferences import ModelPreferences
from finance_lab.samples import SAMPLES
from tests.test_g1_research import FakeModel
from tests.test_g6_4b_continue_research import _agent_run_count


class OpsSpy:
    """包装 finance_lab.ops 执行入口，分别记录 run_program 调用与未复用的算子主计算次数。"""

    def __init__(self) -> None:
        self.program_calls: list[dict[str, Any]] = []
        self.op_calls: list[tuple[str, dict[str, Any]]] = []

    def mark(self) -> tuple[int, int]:
        return len(self.program_calls), len(self.op_calls)

    def delta(self, before: tuple[int, int]) -> tuple[int, int]:
        return len(self.program_calls) - before[0], len(self.op_calls) - before[1]

    def ops_since(self, before: tuple[int, int]) -> list[str]:
        return [name for name, _ in self.op_calls[before[1]:]]


def _install_ops_spy(monkeypatch: pytest.MonkeyPatch) -> OpsSpy:
    spy = OpsSpy()
    orig_run = ops_engine.run_program

    def wrapped_run_program(program, panel, *args, **kwargs):
        result = orig_run(program, panel, *args, **kwargs)
        spy.program_calls.append({
            'steps': [(s['op'], deepcopy(s['args'])) for s in program.get('steps') or []],
            'reused': deepcopy(result.get('reused') or []),
            'prior_count': len(kwargs.get('prior') or []),
        })
        return result

    for mod in (ops_engine, ops_pkg, ops_confirmed, ops_quick_record, research_mod):
        monkeypatch.setattr(mod, 'run_program', wrapped_run_program)

    for op_name in ops_engine.OP_SPECS:
        attr = f'op_{op_name}'
        if hasattr(ops_engine._Runner, attr):
            orig_op = getattr(ops_engine._Runner, attr)

            def _make_wrapper(name: str, fn):
                def _wrapped(self, a):
                    spy.op_calls.append((name, deepcopy(a)))
                    return fn(self, a)
                return _wrapped

            monkeypatch.setattr(ops_engine._Runner, attr, _make_wrapper(op_name, orig_op))
    return spy


class CountingFakeModel(FakeModel):
    """复用 FakeModel：统计模型客户端实际请求次数，并按角色返回可通过程序核对的本地假响应。"""

    def __init__(
        self,
        planner: list[Any] | None = None,
        reviewer: list[Any] | None = None,
        *,
        writer_takeaways: list[bool] | None = None,
    ) -> None:
        super().__init__(planner=planner or [], reviewer=reviewer or [])
        self.writer_takeaways = list(writer_takeaways or [])
        self.total_calls = 0
        self.calls_by_role: list[str] = []

    def reset_counts(self) -> None:
        self.total_calls = 0
        self.calls_by_role.clear()
        self.payloads.clear()

    def __call__(self, url: str, headers: dict, payload: dict, timeout: float) -> dict:
        system = payload['messages'][0]['content']
        body = json.loads(payload['messages'][1]['content'])
        if '连接测试助手' in system:
            return {'choices': [{'message': {'content': '{"ok": true}'}}]}
        self.total_calls += 1
        if '研究规划模块' in system:
            self.calls_by_role.append('planner')
            return super().__call__(url, headers, payload, timeout)
        if '研究审视模块' in system:
            self.calls_by_role.append('reviewer')
            return super().__call__(url, headers, payload, timeout)
        if '结论撰写模块' in system:
            self.calls_by_role.append('writer')
            self.payloads.append(('writer', body))
            include_takeaway = self.writer_takeaways.pop(0) if self.writer_takeaways else True
            citable = [
                c for c in body.get('citable_values') or []
                if str(c.get('ref', '')).startswith('R1:')
                and str(c.get('ref', '')).endswith('.value')
                and not str(c.get('display', '')).startswith('无法计算')
            ]
            assert citable, f'未找到可引用的 R1 数值：{body.get("citable_values")}'
            item = citable[0]
            text = f"{item['label']}为 {{{item['ref']}}}。"
            draft: dict[str, Any] = {
                'facts': [{'id': 'F1', 'text': text, 'refs': [item['ref']]}],
                'interpretations': [],
                'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': []}],
            }
            if include_takeaway:
                draft['takeaway'] = {'text': text, 'based_on': ['F1']}
            return {'choices': [{'message': {'content': json.dumps(draft, ensure_ascii=False)}}]}
        if '写总述' in system:
            self.calls_by_role.append('takeaway')
            self.payloads.append(('takeaway', body))
            first_fact = body['facts'][0]
            resp = {'text': first_fact['text'], 'based_on': [first_fact['id']]}
            return {'choices': [{'message': {'content': json.dumps(resp, ensure_ascii=False)}}]}
        raise AssertionError(f'意外的模型系统提示：{system[:60]}')


def _canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _setup_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fake: CountingFakeModel | None = None,
    db_name: str = 'chain.duckdb',
) -> tuple[TestClient, Path, OpsSpy]:
    db = tmp_path / db_name
    settings_dir = tmp_path / 'settings'
    monkeypatch.setattr('finance_lab.research_store.SNAPSHOT_ROOT', tmp_path / 'snapshots')
    monkeypatch.setenv('FINANCE_LAB_SOURCE_KEYS_PATH', str(settings_dir / 'source_keys.json'))
    monkeypatch.setenv('FINANCE_LAB_SEC_CONTACT_PATH', str(settings_dir / 'sec_contact.json'))
    for env_key in ('LLM_BASE_URL', 'LLM_API_KEY', 'LLM_MODEL', 'LLM_PROVIDER'):
        monkeypatch.delenv(env_key, raising=False)

    def _no_env_llm(cls, dotenv_path=None):
        raise LLMServiceError('missing_config', '测试环境禁用环境变量与 .env 模型配置')

    monkeypatch.setattr('finance_lab.llm_client.LLMConfig.from_env', classmethod(_no_env_llm))
    ops_spy = _install_ops_spy(monkeypatch)
    app = create_app(db, llm_transport_factory=(lambda cfg: fake) if fake is not None else None)
    client = TestClient(app)
    if fake is not None:
        with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
            configured = client.put('/api/v1/model-config', json={
                'source': 'custom',
                'base_url': 'https://example.invalid/v1',
                'api_key': 'fake-key-for-g73-chain-test',
                'model': 'fake-chain-model',
            })
        assert configured.status_code == 200, configured.text
        assert ModelPreferences(db).root.is_dir()
        fake.reset_counts()
    return client, db, ops_spy


def _quick_and_deepen(
    client: TestClient,
    ops_spy: OpsSpy,
    *,
    sample: str,
    question: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """执行快速回答（解析+确认）与继续深入，并核对继续深入不重算快答主结果。"""
    before_parse = ops_spy.mark()
    parse_resp = client.post('/api/v1/parse', json={'sample': sample, 'question': question, 'mode': 'rule'})
    assert parse_resp.status_code == 200, parse_resp.text
    parsed = parse_resp.json()
    assert parsed['candidate']['status'] in ('executable', 'executable_with_defaults')
    assert ops_spy.delta(before_parse) == (0, 0)

    before_confirm = ops_spy.mark()
    confirm_payload = {
        'sample': sample,
        'project_id': parsed['project_id'],
        'parent_entry_id': parsed['entry_id'],
        'candidate_digest': parsed['candidate_digest'],
        'operation_id': parsed['operation_id'],
        'expected_revision': parsed['expected_revision'],
    }
    confirm_resp = client.post('/api/v1/confirm', json=confirm_payload)
    assert confirm_resp.status_code == 200, confirm_resp.text
    confirmed = confirm_resp.json()
    assert ops_spy.delta(before_confirm) == (1, 1)
    result_id = confirmed['execution']['e1']['result_id']

    before_deep = ops_spy.mark()
    deep_resp = client.post(f'/api/v1/records/{result_id}/research', json={'entry_id': confirmed['entry_id']})
    assert deep_resp.status_code == 200, deep_resp.text
    deep = deep_resp.json()
    assert ops_spy.delta(before_deep) == (0, 0)  # 快答已算过的主结果，继续深入不得重算
    assert deep['status'] == 'done'
    assert deep['source_quick']['result_id'] == result_id
    assert deep['project_id'] == confirmed['project_id']
    assert deep['usage']['model_calls'] == 0 and deep['usage'].get('extra_calls', 0) == 0
    return confirm_payload, confirmed, deep


def _dir_counts(client: TestClient, project_id: str) -> tuple[int, int, int, int]:
    listed = client.get('/api/v1/research-projects').json()
    detail = client.get(f'/api/v1/research-projects/{project_id}').json()
    return listed['total'], detail['history_total'], len(detail['outcomes']), len(detail['attempts'])


def _reread_bytes(client: TestClient, run_id: str) -> tuple[bytes, bytes]:
    resp = client.get(f'/api/v1/research/{run_id}')
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return _canonical_bytes(body['results']), _canonical_bytes(body['conclusion'])


def test_rule_chain_counts_continuation_and_immutability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """规则模式整条链路：验证计数、零模型请求、分母口径与年份/指标延续、快照一致及旧结果逐字节不变。"""
    client, db, ops_spy = _setup_client(tmp_path, monkeypatch)
    _, confirmed, deep = _quick_and_deepen(
        client, ops_spy, sample='c15', question='贵州茅台2022到2024年ROE怎么变的'
    )
    project_id = deep['project_id']
    snap_id = deep['snapshot']['id']
    assert deep['snapshot']['sha256'] == confirmed['execution']['result']['dataset']
    assert deep['steps'][0]['args'] == {'company': '600519', 'metrics': ['roe'], 'years': [2022, 2023, 2024]}
    deep_ev = client.get(f"/api/v1/research/{deep['run_id']}/evidence/R1").json()
    deep_val_entries = [e for e in deep_ev['entries'] if e['ref'].endswith('.value')]
    assert len(deep_val_entries) == 3
    deep_formula = deep_val_entries[0]['formula']
    deep_definition = deep_val_entries[0]['definition']
    assert 'parent_equity' in deep_formula and '均值' in deep_definition
    deep_bytes = (_canonical_bytes(deep['results']), _canonical_bytes(deep['conclusion']))

    # 追问 1：只改年份（2022-2024 -> 2023-2024），公司、指标、样本、分母口径与快照须保持一致
    before_f1_start = ops_spy.mark()
    f1_start_resp = client.post('/api/v1/research/start', json={
        'sample': 'c15',
        'question': '换成2023到2024年',
        'parent_run_id': deep['run_id'],
        'project_id': project_id,
        'parent_entry_id': deep['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': 'tok-g73-rule-f1-start',
    })
    assert f1_start_resp.status_code == 200, f1_start_resp.text
    f1_pending = f1_start_resp.json()
    assert ops_spy.delta(before_f1_start) == (0, 0)
    assert f1_pending['status'] == 'awaiting_confirmation'
    assert f1_pending['snapshot']['id'] == snap_id

    before_f1_confirm = ops_spy.mark()
    f1_conf_resp = client.post(f"/api/v1/research/{f1_pending['run_id']}/confirm", json={
        'expected_revision': f1_pending['revision'],
        'token': 'tok-g73-rule-f1-conf',
    })
    assert f1_conf_resp.status_code == 200, f1_conf_resp.text
    f1_done = f1_conf_resp.json()
    assert ops_spy.delta(before_f1_confirm) == (1, 1)
    assert ops_spy.ops_since(before_f1_confirm) == ['series']
    assert f1_done['status'] == 'done'
    assert f1_done['sample'] == 'c15'
    assert f1_done['snapshot']['id'] == snap_id
    assert f1_done['steps'][0]['args'] == {'company': '600519', 'metrics': ['roe'], 'years': [2023, 2024]}
    assert f1_done['results'][0]['output']['comparability']['basis'] == deep['results'][0]['output']['comparability']['basis']
    f1_changes = {c['key']: c['status'] for c in f1_done['continuation']['changes']}
    assert f1_changes == {'companies': 'kept', 'years': 'changed', 'metrics': 'kept'}
    f1_ev = client.get(f"/api/v1/research/{f1_done['run_id']}/evidence/R1").json()
    f1_val_entries = [e for e in f1_ev['entries'] if e['ref'].endswith('.value')]
    assert len(f1_val_entries) == 2
    assert all(e['formula'] == deep_formula and e['definition'] == deep_definition for e in f1_val_entries)
    assert {(inp['field'], inp['year']) for inp in f1_val_entries[0]['inputs']} == {
        ('parent_equity', 2022), ('parent_equity', 2023), ('parent_profit', 2023)
    }
    f1_bytes = (_canonical_bytes(f1_done['results']), _canonical_bytes(f1_done['conclusion']))

    # 追问 2：只改指标（ROE -> 销售净利率），公司、年份、样本与快照须保持一致
    before_f2_start = ops_spy.mark()
    f2_start_resp = client.post('/api/v1/research/start', json={
        'sample': 'c15',
        'question': '换成销售净利率',
        'parent_run_id': f1_done['run_id'],
        'project_id': project_id,
        'parent_entry_id': f1_done['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': 'tok-g73-rule-f2-start',
    })
    assert f2_start_resp.status_code == 200, f2_start_resp.text
    f2_pending = f2_start_resp.json()
    assert ops_spy.delta(before_f2_start) == (0, 0)

    before_f2_confirm = ops_spy.mark()
    f2_conf_resp = client.post(f"/api/v1/research/{f2_pending['run_id']}/confirm", json={
        'expected_revision': f2_pending['revision'],
        'token': 'tok-g73-rule-f2-conf',
    })
    assert f2_conf_resp.status_code == 200, f2_conf_resp.text
    f2_done = f2_conf_resp.json()
    assert ops_spy.delta(before_f2_confirm) == (1, 1)
    assert ops_spy.ops_since(before_f2_confirm) == ['series']
    assert f2_done['status'] == 'done'
    assert f2_done['sample'] == 'c15'
    assert f2_done['snapshot']['id'] == snap_id
    assert f2_done['steps'][0]['args'] == {'company': '600519', 'metrics': ['net_margin'], 'years': [2023, 2024]}
    f2_changes = {c['key']: c['status'] for c in f2_done['continuation']['changes']}
    assert f2_changes == {'companies': 'kept', 'years': 'kept', 'metrics': 'switched'}
    assert f2_done['continuation']['chain'] == [deep['run_id'], f1_done['run_id']]

    # 规则模式全程零模型调用、零旧助手写入、同一研究目录收拢 4 个成果
    for rec in (deep, f1_done, f2_done):
        assert rec['usage']['model_calls'] == 0
        assert rec['usage'].get('extra_calls', 0) == 0
        assert rec['model_calls'] == []
    assert _agent_run_count(db) == 0
    assert _dir_counts(client, project_id) == (1, 5, 4, 0)

    # 每一步旧结果在后续追问后逐字节不变
    assert _reread_bytes(client, deep['run_id']) == deep_bytes
    assert _reread_bytes(client, f1_done['run_id']) == f1_bytes


def test_single_year_guard_rerun_and_prior_result_reuse_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """按现有设计核对重跑与复用：单年兜底参照重跑已有步骤；同参数与指标子集复用直接父结果不重算。"""
    # 场景 A：单年追问触发 guard_steps -> _execute_added 重新运行整个程序（含 R1）
    client_a, _, spy_a = _setup_client(tmp_path, monkeypatch, db_name='guard.duckdb')
    _, _, deep_a = _quick_and_deepen(client_a, spy_a, sample='c15', question='2024年贵州茅台的毛利率是多少')
    f1_a = client_a.post('/api/v1/research/start', json={
        'sample': 'c15',
        'question': '换成2023年',
        'parent_run_id': deep_a['run_id'],
        'project_id': deep_a['project_id'],
        'parent_entry_id': deep_a['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': 'tok-g73-guard-f1-start',
    }).json()
    before_guard = spy_a.mark()
    done_a = client_a.post(f"/api/v1/research/{f1_a['run_id']}/confirm", json={
        'expected_revision': f1_a['revision'],
        'token': 'tok-g73-guard-f1-conf',
    }).json()
    assert done_a['status'] == 'done'
    assert len(done_a['results']) == 3 and len(done_a['guards']) == 2
    # 第一次 _execute 跑 [R1]（1 次 op_series）；_apply_guards 追加 R2/R3 后 _execute_added 跑 [R1, R2, R3]（3 次 op）
    assert spy_a.delta(before_guard) == (2, 4)
    assert spy_a.ops_since(before_guard) == ['series', 'series', 'series', 'cross_section']

    # 场景 B：指标子集复用（0 次算子计算）与总结中直接父结果精确复用（仅算未在直接父结果中的指标）
    client_b, _, spy_b = _setup_client(tmp_path, monkeypatch, db_name='reuse.duckdb')
    _, _, deep_b = _quick_and_deepen(
        client_b, spy_b, sample='c15', question='五粮液2021到2024年净现比和资产负债率'
    )
    deep_b_bytes = (_canonical_bytes(deep_b['results']), _canonical_bytes(deep_b['conclusion']))

    # 追问 1：只取父结果已有指标之一（同公司、同多年、无 signals），直接命中 run_program 子集复用
    f1_b = client_b.post('/api/v1/research/start', json={
        'sample': 'c15',
        'question': '换成净现比',
        'parent_run_id': deep_b['run_id'],
        'project_id': deep_b['project_id'],
        'parent_entry_id': deep_b['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': 'tok-g73-reuse-f1-start',
    }).json()
    before_subset = spy_b.mark()
    f1_b_done = client_b.post(f"/api/v1/research/{f1_b['run_id']}/confirm", json={
        'expected_revision': f1_b['revision'],
        'token': 'tok-g73-reuse-f1-conf',
    }).json()
    assert f1_b_done['status'] == 'done'
    assert spy_b.delta(before_subset) == (1, 0)  # 调用 1 次 run_program，0 次 _Runner.op_* 计算
    assert f1_b_done['reused'] == [{'result_id': 'R1', 'parent_result_id': 'R1'}]
    f1_b_bytes = (_canonical_bytes(f1_b_done['results']), _canonical_bytes(f1_b_done['conclusion']))

    # 追问 2：总结刚才的发现（生成 R1=净现比、R2=资产负债率）；prior_results 仅载入直接父研究 f1_b_done
    f2_b = client_b.post('/api/v1/research/start', json={
        'sample': 'c15',
        'question': '总结刚才的发现',
        'parent_run_id': f1_b_done['run_id'],
        'project_id': deep_b['project_id'],
        'parent_entry_id': f1_b_done['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': 'tok-g73-reuse-f2-start',
    }).json()
    before_summary = spy_b.mark()
    f2_b_done = client_b.post(f"/api/v1/research/{f2_b['run_id']}/confirm", json={
        'expected_revision': f2_b['revision'],
        'token': 'tok-g73-reuse-f2-conf',
    }).json()
    assert f2_b_done['status'] == 'done'
    assert [s['args']['metrics'] for s in f2_b_done['steps']] == [['ocf_to_profit'], ['debt_to_assets']]
    assert spy_b.delta(before_summary) == (1, 1)  # R1 复用直接父结果，仅 R2 实际计算
    assert spy_b.ops_since(before_summary) == ['series']
    assert f2_b_done['reused'] == [{'result_id': 'R1', 'parent_result_id': 'R1'}]
    assert _reread_bytes(client_b, deep_b['run_id']) == deep_b_bytes
    assert _reread_bytes(client_b, f1_b_done['run_id']) == f1_b_bytes


def test_fake_model_chain_request_counts_match_usage_including_extra_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """假模型模式整条链路：实际模型请求数等于 usage['model_calls'] + usage.get('extra_calls', 0)，含不占额度的总述调用。"""
    fake = CountingFakeModel(
        planner=[{
            'status': 'plan',
            'intent': '贵州茅台 2023–2024 年销售净利率',
            'sub_questions': [{'id': 'Q1', 'text': '2023–2024 年销售净利率'}],
            'steps': [{
                'op': 'series',
                'args': {'company': '600519', 'metrics': ['net_margin'], 'years': [2023, 2024]},
                'reason': '沿用公司与年份，切换查看销售净利率',
                'sub_question': 'Q1',
            }],
        }],
        reviewer=[
            {'action': 'finish', 'reason': 'R1 已覆盖 2023–2024 年毛利率'},
            {'action': 'finish', 'reason': 'R1 已覆盖 2023–2024 年销售净利率'},
        ],
        writer_takeaways=[True, False],  # 第 1 次追问自带总述；第 2 次追问触发 off_budget 补写总述
    )
    client, _, ops_spy = _setup_client(tmp_path, monkeypatch, fake=fake)
    _, _, deep = _quick_and_deepen(
        client, ops_spy, sample='c15', question='贵州茅台2022到2024年毛利率怎么变的'
    )
    assert fake.total_calls == 0  # 快答（规则）与继续深入均不请求模型
    snap_id = deep['snapshot']['id']
    deep_bytes = (_canonical_bytes(deep['results']), _canonical_bytes(deep['conclusion']))

    # 追问 1：简单换年份走 branch 规划（0 次规划模型请求），确认后调用 reviewer + writer（含总述，extra_calls=0）
    f1_model_before = fake.total_calls
    before_f1_start = ops_spy.mark()
    f1_pending = client.post('/api/v1/research/start', json={
        'sample': 'c15',
        'question': '换成2023到2024年',
        'parent_run_id': deep['run_id'],
        'project_id': deep['project_id'],
        'parent_entry_id': deep['entry_id'],
        'engine': 'auto',
        'mode': 'confirm',
        'token': 'tok-g73-model-f1-start',
    }).json()
    assert f1_pending['status'] == 'awaiting_confirmation' and f1_pending['engine'] == 'model'
    assert ops_spy.delta(before_f1_start) == (0, 0)
    assert fake.total_calls - f1_model_before == 0

    before_f1_conf = ops_spy.mark()
    f1_done = client.post(f"/api/v1/research/{f1_pending['run_id']}/confirm", json={
        'expected_revision': f1_pending['revision'],
        'token': 'tok-g73-model-f1-conf',
    }).json()
    f1_requests = fake.total_calls - f1_model_before
    assert ops_spy.delta(before_f1_conf) == (1, 1)
    assert f1_done['status'] == 'done' and f1_done['conclusion']['source'] == 'model'
    assert f1_done['snapshot']['id'] == snap_id
    assert f1_done['usage']['model_calls'] == 2
    assert f1_done['usage'].get('extra_calls', 0) == 0
    assert f1_requests == f1_done['usage']['model_calls'] + f1_done['usage'].get('extra_calls', 0) == 2
    assert [c['role'] for c in f1_done['model_calls']] == ['reviewer', 'writer']
    f1_bytes = (_canonical_bytes(f1_done['results']), _canonical_bytes(f1_done['conclusion']))

    # 追问 2：触发模型规划（含“为什么”）+ 审视 + 撰写 + off_budget 总述补写（extra_calls=1）
    f2_model_before = fake.total_calls
    before_f2_start = ops_spy.mark()
    f2_pending = client.post('/api/v1/research/start', json={
        'sample': 'c15',
        'question': '为什么2023到2024年销售净利率有变化',
        'parent_run_id': f1_done['run_id'],
        'project_id': deep['project_id'],
        'parent_entry_id': f1_done['entry_id'],
        'engine': 'auto',
        'mode': 'confirm',
        'token': 'tok-g73-model-f2-start',
    }).json()
    assert f2_pending['status'] == 'awaiting_confirmation' and f2_pending['engine'] == 'model'
    assert ops_spy.delta(before_f2_start) == (0, 0)
    assert fake.total_calls - f2_model_before == 1
    assert f2_pending['usage']['model_calls'] == 1

    before_f2_conf = ops_spy.mark()
    f2_done = client.post(f"/api/v1/research/{f2_pending['run_id']}/confirm", json={
        'expected_revision': f2_pending['revision'],
        'token': 'tok-g73-model-f2-conf',
    }).json()
    f2_requests = fake.total_calls - f2_model_before
    assert ops_spy.delta(before_f2_conf) == (1, 1)
    assert f2_done['status'] == 'done' and f2_done['conclusion']['source'] == 'model'
    assert f2_done['conclusion']['takeaway'] is not None
    assert f2_done['snapshot']['id'] == snap_id
    assert f2_done['steps'][0]['args'] == {'company': '600519', 'metrics': ['net_margin'], 'years': [2023, 2024]}
    assert f2_done['usage']['model_calls'] == 3
    assert f2_done['usage'].get('extra_calls', 0) == 1
    assert f2_requests == f2_done['usage']['model_calls'] + f2_done['usage'].get('extra_calls', 0) == 4
    assert [c['role'] for c in f2_done['model_calls']] == ['planner', 'reviewer', 'writer', 'takeaway']
    assert fake.total_calls == sum(
        r['usage']['model_calls'] + r['usage'].get('extra_calls', 0) for r in (deep, f1_done, f2_done)
    ) == 6
    assert _reread_bytes(client, deep['run_id']) == deep_bytes
    assert _reread_bytes(client, f1_done['run_id']) == f1_bytes


@pytest.mark.parametrize(('basis', 'basis_phrase'), [('ttm', '滚动四季'), ('single', '单季')])
def test_quarterly_chain_preserves_ttm_and_single_basis_on_followups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, basis: str, basis_phrase: str
) -> None:
    """季度口径链路：只改年份保留公司、指标、样本与 TTM/单季口径，只改指标保留公司、年份与口径，快照一致。"""
    if 'us_sic3711' not in SAMPLES:
        pytest.skip('缺少 us_sic3711 样本')
    client, _, ops_spy = _setup_client(tmp_path, monkeypatch, db_name=f'quarter_{basis}.duckdb')
    _, _, deep = _quick_and_deepen(
        client, ops_spy, sample='us_sic3711', question='2025年通用汽车的营业收入是多少'
    )
    snap_id = deep['snapshot']['id']
    deep_bytes = (_canonical_bytes(deep['results']), _canonical_bytes(deep['conclusion']))

    # 追问 1：切到 2025 年各季度的 TTM 或单季口径
    before_q1_start = ops_spy.mark()
    q1_pending = client.post('/api/v1/research/start', json={
        'sample': 'us_sic3711',
        'question': f'2025年各季度{basis_phrase}营业收入',
        'parent_run_id': deep['run_id'],
        'project_id': deep['project_id'],
        'parent_entry_id': deep['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': f'tok-g73-q-{basis}-1-start',
    }).json()
    assert q1_pending['status'] == 'awaiting_confirmation' and ops_spy.delta(before_q1_start) == (0, 0)
    before_q1_conf = ops_spy.mark()
    q1_done = client.post(f"/api/v1/research/{q1_pending['run_id']}/confirm", json={
        'expected_revision': q1_pending['revision'],
        'token': f'tok-g73-q-{basis}-1-conf',
    }).json()
    assert ops_spy.delta(before_q1_conf) == (1, 1)
    assert q1_done['status'] == 'done' and q1_done['snapshot']['id'] == snap_id
    q1_args = q1_done['steps'][0]['args']
    assert q1_args['company'] == 'GM' and q1_args['metrics'] == ['revenue']
    assert q1_args['period'] == {
        'frequency': 'quarter', 'basis': basis, 'range': {'type': 'span', 'start': '2025Q1', 'end': '2025Q4'}
    }
    assert q1_done['results'][0]['output']['comparability']['basis']['basis'] == basis
    q1_bytes = (_canonical_bytes(q1_done['results']), _canonical_bytes(q1_done['conclusion']))

    # 追问 2：只改年份 -> 2024，公司、指标、样本与 TTM/单季口径保持一致
    before_q2_start = ops_spy.mark()
    q2_pending = client.post('/api/v1/research/start', json={
        'sample': 'us_sic3711',
        'question': '换成2024年',
        'parent_run_id': q1_done['run_id'],
        'project_id': deep['project_id'],
        'parent_entry_id': q1_done['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': f'tok-g73-q-{basis}-2-start',
    }).json()
    assert q2_pending['status'] == 'awaiting_confirmation' and ops_spy.delta(before_q2_start) == (0, 0)
    before_q2_conf = ops_spy.mark()
    q2_done = client.post(f"/api/v1/research/{q2_pending['run_id']}/confirm", json={
        'expected_revision': q2_pending['revision'],
        'token': f'tok-g73-q-{basis}-2-conf',
    }).json()
    assert ops_spy.delta(before_q2_conf) == (1, 1)
    assert q2_done['status'] == 'done' and q2_done['sample'] == 'us_sic3711' and q2_done['snapshot']['id'] == snap_id
    q2_args = q2_done['steps'][0]['args']
    assert q2_args['company'] == 'GM' and q2_args['metrics'] == ['revenue']
    assert q2_args['period'] == {
        'frequency': 'quarter', 'basis': basis, 'range': {'type': 'span', 'start': '2024Q1', 'end': '2024Q4'}
    }
    assert q2_done['results'][0]['output']['comparability']['basis'] == q1_done['results'][0]['output']['comparability']['basis']
    q2_bytes = (_canonical_bytes(q2_done['results']), _canonical_bytes(q2_done['conclusion']))

    # 追问 3：只改指标 -> 净利润，公司、2024 年期间范围与 TTM/单季口径保持一致
    before_q3_start = ops_spy.mark()
    q3_pending = client.post('/api/v1/research/start', json={
        'sample': 'us_sic3711',
        'question': '换成净利润',
        'parent_run_id': q2_done['run_id'],
        'project_id': deep['project_id'],
        'parent_entry_id': q2_done['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': f'tok-g73-q-{basis}-3-start',
    }).json()
    assert q3_pending['status'] == 'awaiting_confirmation' and ops_spy.delta(before_q3_start) == (0, 0)
    before_q3_conf = ops_spy.mark()
    q3_done = client.post(f"/api/v1/research/{q3_pending['run_id']}/confirm", json={
        'expected_revision': q3_pending['revision'],
        'token': f'tok-g73-q-{basis}-3-conf',
    }).json()
    assert ops_spy.delta(before_q3_conf) == (1, 1)
    assert q3_done['status'] == 'done' and q3_done['sample'] == 'us_sic3711' and q3_done['snapshot']['id'] == snap_id
    q3_args = q3_done['steps'][0]['args']
    assert q3_args['company'] == 'GM' and q3_args['metrics'] == ['profit']
    assert q3_args['period'] == q2_args['period']
    assert q3_done['results'][0]['output']['comparability']['basis'] == q2_done['results'][0]['output']['comparability']['basis']
    for rec in (deep, q1_done, q2_done, q3_done):
        assert rec['usage']['model_calls'] == 0 and rec['usage'].get('extra_calls', 0) == 0

    # 各历史步骤结果与结论在追问后逐字节不变
    assert _reread_bytes(client, deep['run_id']) == deep_bytes
    assert _reread_bytes(client, q1_done['run_id']) == q1_bytes
    assert _reread_bytes(client, q2_done['run_id']) == q2_bytes


def test_idempotent_resubmission_every_step_no_extra_compute_or_directory_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一请求编号/token 重复提交链路各步（快答确认、追问发起、追问确认、自动模式追问），不增计算也不多目录条目。"""
    client, _, ops_spy = _setup_client(tmp_path, monkeypatch)
    confirm_payload, confirmed, deep = _quick_and_deepen(
        client, ops_spy, sample='c15', question='贵州茅台2022到2024年毛利率怎么变的'
    )
    project_id = deep['project_id']

    # 1. 快答确认重复提交（同一 operation_id）：幂等重放，0 计算、0 新增目录项
    before_dup_q = ops_spy.mark()
    dir_before_q = _dir_counts(client, project_id)
    dup_confirm = client.post('/api/v1/confirm', json=confirm_payload)
    assert dup_confirm.status_code == 200, dup_confirm.text
    dup_q_body = dup_confirm.json()
    assert dup_q_body['idempotent_replay'] is True and dup_q_body['status'] == 'already_executed'
    assert dup_q_body['execution']['e1']['result_id'] == confirmed['execution']['e1']['result_id']
    assert dup_q_body['entry_id'] == confirmed['entry_id']
    assert ops_spy.delta(before_dup_q) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_q

    # 2. 追问 1 发起（confirm 模式）重复提交同一 token：返回同一 run_id，0 计算、0 新增目录项
    f1_start_payload = {
        'sample': 'c15',
        'question': '换成2023到2024年',
        'parent_run_id': deep['run_id'],
        'project_id': project_id,
        'parent_entry_id': deep['entry_id'],
        'engine': 'rule',
        'mode': 'confirm',
        'token': 'tok-g73-idem-start-01',
    }
    f1_pending = client.post('/api/v1/research/start', json=f1_start_payload).json()
    assert f1_pending['status'] == 'awaiting_confirmation'

    before_dup_f1_start = ops_spy.mark()
    dir_before_f1_start = _dir_counts(client, project_id)
    dup_f1_start = client.post('/api/v1/research/start', json=f1_start_payload)
    assert dup_f1_start.status_code == 200, dup_f1_start.text
    assert dup_f1_start.json()['run_id'] == f1_pending['run_id']
    assert dup_f1_start.json()['entry_id'] == f1_pending['entry_id']
    assert ops_spy.delta(before_dup_f1_start) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_f1_start

    # 同一 token 换不同参数必须被 409 拒绝，不增计算与目录项
    conflict_start = client.post('/api/v1/research/start', json={**f1_start_payload, 'question': '换成2022到2023年'})
    assert conflict_start.status_code == 409
    assert ops_spy.delta(before_dup_f1_start) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_f1_start

    # 3. 追问 1 确认及重复提交同一 token：重复确认被 409 拒绝，0 计算、0 新增目录项
    f1_conf_payload = {'expected_revision': f1_pending['revision'], 'token': 'tok-g73-idem-conf-01'}
    f1_done = client.post(f"/api/v1/research/{f1_pending['run_id']}/confirm", json=f1_conf_payload).json()
    assert f1_done['status'] == 'done'
    f1_bytes = (_canonical_bytes(f1_done['results']), _canonical_bytes(f1_done['conclusion']))

    before_dup_f1_conf = ops_spy.mark()
    dir_before_f1_conf = _dir_counts(client, project_id)
    dup_f1_conf_old_rev = client.post(f"/api/v1/research/{f1_pending['run_id']}/confirm", json=f1_conf_payload)
    assert dup_f1_conf_old_rev.status_code == 409
    assert dup_f1_conf_old_rev.json()['detail']['code'] == 'stale_research'
    dup_f1_conf_new_rev = client.post(
        f"/api/v1/research/{f1_pending['run_id']}/confirm",
        json={'expected_revision': f1_done['revision'], 'token': 'tok-g73-idem-conf-01'},
    )
    assert dup_f1_conf_new_rev.status_code == 409
    assert dup_f1_conf_new_rev.json()['detail']['code'] == 'not_pending'
    # 确认后再用原 start token 重放，也直接返回既有 done 记录
    dup_f1_start_after = client.post('/api/v1/research/start', json=f1_start_payload)
    assert dup_f1_start_after.status_code == 200
    assert dup_f1_start_after.json()['run_id'] == f1_done['run_id'] and dup_f1_start_after.json()['status'] == 'done'
    assert ops_spy.delta(before_dup_f1_conf) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_f1_conf
    assert _reread_bytes(client, f1_done['run_id']) == f1_bytes

    # 4. 追问 2（auto 模式：start 内即完成计算）重复提交同一 token：返回同一结果，0 额外计算、0 新增目录项
    f2_auto_payload = {
        'sample': 'c15',
        'question': '换成销售净利率',
        'parent_run_id': f1_done['run_id'],
        'project_id': project_id,
        'parent_entry_id': f1_done['entry_id'],
        'engine': 'rule',
        'mode': 'auto',
        'token': 'tok-g73-idem-auto-02',
    }
    before_f2 = ops_spy.mark()
    f2_done = client.post('/api/v1/research/start', json=f2_auto_payload).json()
    assert f2_done['status'] == 'done' and ops_spy.delta(before_f2) == (1, 1)
    f2_bytes = (_canonical_bytes(f2_done['results']), _canonical_bytes(f2_done['conclusion']))

    before_dup_f2 = ops_spy.mark()
    dir_before_f2 = _dir_counts(client, project_id)
    dup_f2 = client.post('/api/v1/research/start', json=f2_auto_payload)
    assert dup_f2.status_code == 200, dup_f2.text
    assert dup_f2.json()['run_id'] == f2_done['run_id']
    assert dup_f2.json()['entry_id'] == f2_done['entry_id']
    assert (_canonical_bytes(dup_f2.json()['results']), _canonical_bytes(dup_f2.json()['conclusion'])) == f2_bytes
    assert ops_spy.delta(before_dup_f2) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_f2
    assert _dir_counts(client, project_id) == (1, 5, 4, 0)


def test_fake_model_idempotent_resubmission_skips_model_and_compute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """假模型模式下重复提交同一 token，不新增模型请求、不新增算子计算、也不多出目录条目。"""
    fake = CountingFakeModel(
        planner=[{
            'status': 'plan',
            'intent': '贵州茅台 2023–2024 年销售净利率',
            'sub_questions': [{'id': 'Q1', 'text': '2023–2024 年销售净利率'}],
            'steps': [{
                'op': 'series',
                'args': {'company': '600519', 'metrics': ['net_margin'], 'years': [2023, 2024]},
                'reason': '沿用公司与年份查看销售净利率',
                'sub_question': 'Q1',
            }],
        }],
        reviewer=[
            {'action': 'finish', 'reason': '已足够回答'},
            {'action': 'finish', 'reason': '已足够回答多年销售净利率'},
        ],
        writer_takeaways=[True, True],
    )
    client, _, ops_spy = _setup_client(tmp_path, monkeypatch, fake=fake)
    _, _, deep = _quick_and_deepen(
        client, ops_spy, sample='c15', question='贵州茅台2022到2024年毛利率怎么变的'
    )
    project_id = deep['project_id']

    start_payload = {
        'sample': 'c15',
        'question': '为什么2023到2024年销售净利率有变化',
        'parent_run_id': deep['run_id'],
        'project_id': project_id,
        'parent_entry_id': deep['entry_id'],
        'engine': 'auto',
        'mode': 'confirm',
        'token': 'tok-g73-midem-start-01',
    }
    first = client.post('/api/v1/research/start', json=start_payload).json()
    assert first['status'] == 'awaiting_confirmation' and fake.total_calls == 1

    before_dup_start = ops_spy.mark()
    model_before_dup = fake.total_calls
    dir_before_dup = _dir_counts(client, project_id)
    second = client.post('/api/v1/research/start', json=start_payload)
    assert second.status_code == 200 and second.json()['run_id'] == first['run_id']
    assert fake.total_calls == model_before_dup
    assert ops_spy.delta(before_dup_start) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_dup

    conf_payload = {'expected_revision': first['revision'], 'token': 'tok-g73-midem-conf-01'}
    done = client.post(f"/api/v1/research/{first['run_id']}/confirm", json=conf_payload).json()
    assert done['status'] == 'done'
    assert fake.total_calls == done['usage']['model_calls'] + done['usage'].get('extra_calls', 0) == 3

    before_dup_conf = ops_spy.mark()
    model_before_conf_dup = fake.total_calls
    dir_before_conf_dup = _dir_counts(client, project_id)
    dup_conf = client.post(f"/api/v1/research/{first['run_id']}/confirm", json=conf_payload)
    assert dup_conf.status_code == 409
    assert fake.total_calls == model_before_conf_dup
    assert ops_spy.delta(before_dup_conf) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_conf_dup

    # 追问 2（auto 模式）重复提交同一 token：0 额外模型调用、0 额外算子计算、0 新增目录项
    f2_auto_payload = {
        'sample': 'c15',
        'question': '换成2022到2024年',
        'parent_run_id': done['run_id'],
        'project_id': project_id,
        'parent_entry_id': done['entry_id'],
        'engine': 'auto',
        'mode': 'auto',
        'token': 'tok-g73-midem-auto-02',
    }
    before_f2 = ops_spy.mark()
    model_before_f2 = fake.total_calls
    f2_done = client.post('/api/v1/research/start', json=f2_auto_payload).json()
    assert f2_done['status'] == 'done'
    assert ops_spy.delta(before_f2) == (1, 1)
    assert fake.total_calls - model_before_f2 == f2_done['usage']['model_calls'] + f2_done['usage'].get('extra_calls', 0) == 2

    before_dup_f2 = ops_spy.mark()
    model_before_dup_f2 = fake.total_calls
    dir_before_dup_f2 = _dir_counts(client, project_id)
    dup_f2 = client.post('/api/v1/research/start', json=f2_auto_payload)
    assert dup_f2.status_code == 200 and dup_f2.json()['run_id'] == f2_done['run_id']
    assert fake.total_calls == model_before_dup_f2
    assert ops_spy.delta(before_dup_f2) == (0, 0)
    assert _dir_counts(client, project_id) == dir_before_dup_f2
    assert _dir_counts(client, project_id) == (1, 5, 4, 0)
