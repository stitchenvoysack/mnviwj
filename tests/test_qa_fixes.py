# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Comprehensive regression tests covering QA findings (P0, P1, P2, P3)."""
from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import requests

from finance_lab.core import DEMO, detect_industry_inconsistencies, panel, run
from finance_lab.evidence import list_study_executions
from finance_lab.import_csv import parse_and_validate_csv
from finance_lab.intent import (
    ModelIntentBackend,
    _normalize_model_candidate,
    interpret_question,
)
from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError
from finance_lab.query import execute_confirmed_plan
from finance_lab.samples import load_sample
from finance_lab.study_service import DuckDBStudyStore, StudyService
from finance_lab.storage import (
    get_snapshot_coverage,
    import_snapshot,
    init_db,
    panel_from_snapshot,
)

ROOT = Path(__file__).resolve().parents[1]


def _demo_context(session_id: str = 'qa_sess') -> dict:
    return {
        'sample': 'demo',
        'years': [2022, 2023, 2024],
        'adjacent_years': [2023],
        'industries_by_year': {2022: ['制造业'], 2023: ['制造业'], 2024: ['制造业']},
        'available_fields': [
            'ar',
            'revenue',
            'assets',
            'profit',
            'ar_growth',
            'rev_growth',
            'gap_pp',
            'roa_pct',
            'next_roa_pct',
        ],
        'session_id': session_id,
    }


def _make_typo_base_year_csv() -> tuple[bytes, dict]:
    rows = [
        'code,name,industry,year,ar,revenue,assets,profit',
        '001,甲,制造业,2022,100,1000,2000,100',
        '001,甲,制造业,2023,130,1100,2200,120',
        '001,甲,制造业,2024,140,1200,2400,110',
        '002,乙,制造业,2022,100,1000,2000,100',
        '002,乙,制造,2023,125,1100,2200,130',
        '002,乙,制造业,2024,135,1200,2400,140',
        '003,丙,制造业,2022,100,1000,2000,100',
        '003,丙,制造业,2023,105,1150,2200,120',
        '003,丙,制造业,2024,110,1250,2400,150',
        '004,丁,制造业,2022,100,1000,2000,100',
        '004,丁,制造业,2023,102,1200,2200,120',
        '004,丁,制造业,2024,105,1300,2400,135',
    ]
    meta = json.loads(DEMO.with_suffix('.json').read_text(encoding='utf-8'))
    return ('\n'.join(rows) + '\n').encode('utf-8'), meta


# --- P0-1: Typo industry exclusion consistency ---


def test_p01_industry_inconsistency_consistent_across_core_storage_query(tmp_path: Path):
    blob, meta = _make_typo_base_year_csv()
    diffs = detect_industry_inconsistencies(blob)
    assert len(diffs) == 1
    assert diffs[0]['code'] == '002'
    assert diffs[0]['by_year'][2023] == '制造'

    _, core_excl = panel(blob, 2023, '制造业')
    assert core_excl['002'] == '基准年行业为 制造，与所选 制造业 不符'

    db_path = tmp_path / 'p01.duckdb'
    snap = import_snapshot(db_path, blob, meta, owner_session='s1')
    _, stor_excl = panel_from_snapshot(db_path, snap['snapshot_id'], 2023, '制造业', session_id='s1')
    assert stor_excl['002'] == '基准年行业为 制造，与所选 制造业 不符'

    cov = get_snapshot_coverage(db_path, snap['snapshot_id'], session_id='s1')
    ctx = {**_demo_context('s1'), **cov, 'sample': cov['sample']}
    cand = interpret_question('制造业2023年应收增速超过营收增速至少10个百分点的公司，次年ROA更容易下降吗？', ctx)
    assert cand['status'] in ('executable', 'executable_with_defaults')
    exe = execute_confirmed_plan(cand, confirmed=True, context=ctx, db_path=db_path, snapshot_id=snap['snapshot_id'], session_id='s1')
    assert exe['result']['excluded']['002'] == '基准年行业为 制造，与所选 制造业 不符'


# --- P0-2: Clarify multi-turn continuation ---


def test_p02_clarify_continuation_with_pending_clarification_and_pure_chinese_options():
    ctx = _demo_context()
    q1 = '制造业2023年应收比营收至少快 20%，次年ROA更容易下降吗？'
    turn1 = interpret_question(q1, ctx)
    assert turn1['status'] == 'clarify'
    opts = turn1['clarification']['options']
    assert len(opts) == 2
    assert all('ge' not in o and 'top_pct' not in o and 'pp' not in o.lower() for o in opts)

    pending = {**turn1['clarification'], 'original_question': q1}
    turn2 = interpret_question('按百分点算', ctx, pending_clarification=pending)
    assert turn2['status'] in ('executable', 'executable_with_defaults')
    assert turn2['plan']['group_by']['op'] == 'ge'
    assert turn2['plan']['group_by']['threshold_pp'] == 20


# --- P1-1: LLM candidate normalization & automatic retry ---


def test_p11_candidate_normalization_and_validation_retry():
    raw_bad_keys = {
        'type': 'json_schema',
        'format': 'json',
        'schema': {'v': 1},
        'status': 'missing',
        'missing': {'need': 'roe'},
        'changes': {'group_by.threshold_pp': 15, 'outcome.metric': 'roe'},
    }
    cleaned, notes = _normalize_model_candidate(raw_bad_keys)
    assert cleaned['status'] == 'missing_data'
    assert 'type' not in cleaned and 'format' not in cleaned and 'schema' not in cleaned
    assert cleaned['changes'] == {'group_by': {'threshold_pp': 15}, 'outcome': {'metric': 'roe'}}
    assert any(n.startswith('dropped_harmless_key:') for n in notes)

    class _FakeLLMClient:
        def __init__(self):
            self.calls = 0
            self.call_logs = []

        def complete_json(self, system_prompt, user_payload, *, prompt_version='a1-intent-v2'):
            self.calls += 1
            if self.calls == 1:
                parsed = {
                    'status': 'executable',
                    'summary_zh': 'bad',
                    'plan': {'year': 2023},
                    'clarification': None,
                    'missing': None,
                    'rejection': None,
                }
            else:
                parsed = {
                    'status': 'executable_with_defaults',
                    'summary_zh': '制造业2023年应收增速高于营收增速（默认门槛 0 个百分点）且次年ROA下降比例比较',
                    'plan': {
                        'task': 'compare',
                        'sample': 'demo',
                        'industry': '制造业',
                        'year': 2023,
                        'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
                        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
                        'summary': 'event_rate',
                    },
                    'explanation': {'defaults_used': ['门槛默认为 0 个百分点'], 'notes': 'ok'},
                    'clarification': None,
                    'missing': None,
                    'rejection': None,
                }
            log_entry = {'model': 'fake-m', 'prompt_version': prompt_version, 'raw_text': json.dumps(parsed, ensure_ascii=False)}
            self.call_logs.append(log_entry)
            return {'parsed': parsed, 'meta': dict(log_entry)}

    backend = ModelIntentBackend(_FakeLLMClient())
    res = interpret_question('制造业里应收比营收涨得快的公司，次年ROA更容易下降吗？', _demo_context(), backend=backend)
    assert res['status'] == 'executable_with_defaults'
    assert backend.client.calls == 2


# --- P1-2: Friendly Chinese validation errors (GBK, %, thousand sep, NA, header, CLI) ---


def test_p12_friendly_csv_errors_and_cli_no_traceback(tmp_path: Path):
    base_csv = DEMO.read_text(encoding='utf-8')
    meta = json.loads(DEMO.with_suffix('.json').read_text(encoding='utf-8'))
    gbk_bytes = base_csv.encode('gbk')
    with pytest.raises(ValueError, match='GBK|UTF-8'):
        parse_and_validate_csv(gbk_bytes, meta)

    pct_csv = base_csv.replace(',100,', ',10%,', 1).encode('utf-8')
    with pytest.raises(ValueError, match='百分号|数字'):
        parse_and_validate_csv(pct_csv, meta)

    comma_csv = base_csv.replace(',1000,', ',"1,000",', 1).encode('utf-8')
    with pytest.raises(ValueError, match='千分位|数字'):
        parse_and_validate_csv(comma_csv, meta)

    na_csv = base_csv.replace(',1000,', ',NA,', 1).encode('utf-8')
    with pytest.raises(ValueError, match='格式非法|数字'):
        parse_and_validate_csv(na_csv, meta)

    bad_hdr = base_csv.replace('code,name,', 'bad,name,', 1).encode('utf-8')
    with pytest.raises(ValueError, match='表头|code'):
        parse_and_validate_csv(bad_hdr, meta)

    bad_file = tmp_path / 'bad_pct.csv'
    bad_file.write_bytes(pct_csv)
    proc = subprocess.run(
        [sys.executable, '-m', 'finance_lab.import_csv', str(bad_file), str(DEMO.with_suffix('.json')), '2023', '制造业', '--db', str(tmp_path / 'cli.duckdb')],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 1
    assert 'Traceback' not in proc.stderr


# --- P1-4: LLMConfig key masking, nan timeout, network retry ---


def test_p14_llm_config_repr_nan_timeout_and_retry(monkeypatch):
    cfg = LLMConfig(provider='openai_compatible', base_url='https://example.com/v1', api_key='sk-secret-key-999', model='test-m')
    assert 'sk-secret-key-999' not in repr(cfg)

    monkeypatch.setenv('LLM_BASE_URL', 'https://example.com/v1')
    monkeypatch.setenv('LLM_API_KEY', 'sk-test')
    monkeypatch.setenv('LLM_MODEL', 'test-m')
    monkeypatch.setenv('LLM_TIMEOUT_SECONDS', 'nan')
    with pytest.raises(LLMServiceError, match='有限正数'):
        LLMConfig.from_env()

    monkeypatch.setenv('LLM_TIMEOUT_SECONDS', '5')
    client = LLMClient(LLMConfig.from_env())
    calls = {'n': 0}

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                'model': 'test-m',
                'choices': [{'message': {'content': '{"ok": true}'}}],
                'usage': {},
            }

    def _fake_post(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise requests.Timeout('first attempt timed out')
        return _FakeResp()

    monkeypatch.setattr('finance_lab.llm_client.requests.post', _fake_post)
    monkeypatch.setattr('finance_lab.llm_client.time.sleep', lambda _s: None)
    out = client.complete_json('sys', {'q': 'hi'}, prompt_version='v1')
    assert out['parsed'] == {'ok': True}
    assert calls['n'] == 2


# --- P2-2: Concurrent import_snapshot lock ---


def test_p22_concurrent_import_snapshot(tmp_path: Path):
    db_path = tmp_path / 'concurrent.duckdb'
    init_db(db_path)
    blob, _, meta = load_sample('demo')

    def _worker(i: int) -> str:
        return import_snapshot(db_path, blob, meta, sample_key=None, owner_session=f'sess_{i}')['snapshot_id']

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(8)))
    assert len(results) == 8
    assert all(isinstance(r, str) and len(r) == 16 for r in results)


# --- P2-4: Single-industry auto-fill ---


def test_p24_single_industry_autofill_when_not_mentioned():
    annual_ctx = {
        'sample': 'annual',
        'years': [2022, 2023, 2024],
        'adjacent_years': [2023],
        'industries_by_year': {2022: ['白酒样本'], 2023: ['白酒样本'], 2024: ['白酒样本']},
        'available_fields': list(_demo_context()['available_fields']),
        'session_id': 's_annual',
    }
    res = interpret_question('应收比营收涨得快的公司次年ROA更容易下降吗？', annual_ctx)
    assert res['status'] in ('executable', 'executable_with_defaults')
    assert res['plan']['industry'] == '白酒样本'
    assert '白酒样本白酒样本' not in res['summary_zh']


# --- P2-5 & P2-6: Agent mandatory thresholds & clean report wording ---


def test_p25_p26_mandatory_thresholds_and_report_cleanliness(tmp_path: Path):
    db_path = tmp_path / 'p25.duckdb'
    blob, _, meta = load_sample('demo')
    snap = import_snapshot(db_path, blob, meta, sample_key='demo', owner_session='r1_s')
    cov = get_snapshot_coverage(db_path, snap['snapshot_id'], session_id='r1_s')
    ctx = {**_demo_context('r1_s'), **cov, 'sample': 'demo'}
    svc = StudyService(DuckDBStudyStore(db_path))
    question = '制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？'
    parsed = svc.parse_question('r1_s', snapshot_id=snap['snapshot_id'], dataset_key='demo', context=ctx,
                                question=question, mode='rule')
    confirmed = svc.confirm_and_execute('r1_s', snapshot_id=snap['snapshot_id'], dataset_key='demo', context=ctx,
                                        candidate_digest=parsed['candidate_digest'], operation_id=parsed['operation_id'],
                                        expected_revision=parsed['expected_revision'])
    svc.run_mandatory_checks('r1_s', study_id=confirmed['study_id'], snapshot_id=snap['snapshot_id'],
                             dataset_key='demo', context=ctx)
    execs = list_study_executions(db_path, confirmed['study_id'], session_id='r1_s')
    thresholds = [e['plan']['group_by']['threshold_pp'] for e in execs]
    assert 0 in thresholds and 10 in thresholds and 20 in thresholds

    bundle = svc.export_study('r1_s', study_id=confirmed['study_id'], raw_csv_blob=blob, raw_metadata=meta)
    md = bundle['report_md']
    assert '未核验' in md
    assert '单位：元（原始数据单位为万元' in md
    assert '不构成投资建议' in md
    assert '随机性' in md
    assert len(bundle['zip_bytes']) > 0


def test_eval_intent_model_cli_entrypoint_runs_offline():
    """评测脚本入口（参数解析与默认输出文件名）不能因缺少导入而崩溃；--help 不触发网络调用。"""
    script = Path(__file__).resolve().parents[1] / 'scripts' / 'eval_intent_model.py'
    proc = subprocess.run([sys.executable, str(script), '--help'], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert 'Traceback' not in proc.stderr
    assert '--out' in proc.stdout
