# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""A0 baseline lock: golden 3-dataset baseline, ZIP/single-file replay, and eval CLI checks."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile
from fractions import Fraction
from pathlib import Path

import pytest

from finance_lab.core import DEMO, run as core_run
from finance_lab.evidence import create_study, register_execution
from finance_lab.intent import interpret_question
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import verify_bundle, verify_single_result
from finance_lab.report import build_report_bundle_zip, generate_study_report
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from scripts import eval_intent_model

ROOT = Path(__file__).resolve().parents[1]


def _setup_ctx(db_path: Path, blob: bytes, meta: dict, *, sample_key: str | None, owner_session: str | None, session_id: str) -> tuple[str, dict]:
    snap = import_snapshot(db_path, blob, meta, sample_key=sample_key, owner_session=owner_session)
    cov = get_snapshot_coverage(db_path, snap['snapshot_id'], session_id=session_id)
    ctx = {
        **cov,
        'sample': cov.get('sample') or sample_key or snap['snapshot_id'],
        'session_id': session_id,
    }
    return snap['snapshot_id'], ctx


def test_a0_golden_baseline_three_datasets_and_offline_replay(tmp_path: Path):
    # 1. Six-company demo sample (0.1 + R1 bundle + replay)
    demo_blob, demo_ind, demo_meta = load_sample('demo')
    r_gt0 = core_run(demo_blob, 2023, demo_ind, 'gt', 0)
    r_ge10 = core_run(demo_blob, 2023, demo_ind, 'ge', 10)
    assert r_gt0['id'] == 'ea6adbd58d620bf1'
    assert r_ge10['id'] == 'bd5fbc9266b3ae57'
    assert Fraction(r_gt0['groups'][0]['down'], r_gt0['groups'][0]['n']) == Fraction(2, 3)
    assert Fraction(r_gt0['groups'][1]['down'], r_gt0['groups'][1]['n']) == Fraction(1, 3)
    assert verify_single_result(r_gt0, blob=demo_blob)['ok'] is True
    assert verify_single_result(r_ge10, blob=demo_blob)['ok'] is True

    demo_db = tmp_path / 'a0_demo.duckdb'
    sid_demo, ctx_demo = _setup_ctx(demo_db, demo_blob, demo_meta, sample_key='demo', owner_session=None, session_id='a0_demo')
    cand_demo = interpret_question('制造业2023年应收增速超过营收增速的公司，次年ROA更容易下降吗？', ctx_demo)
    exec_demo = execute_confirmed_plan(
        cand_demo,
        confirmed=True,
        context=ctx_demo,
        db_path=demo_db,
        snapshot_id=sid_demo,
        session_id='a0_demo',
    )
    assert exec_demo['result']['id'] == 'ea6adbd58d620bf1'
    study_demo = create_study(
        demo_db,
        session_id='a0_demo',
        question='制造业2023年主分析',
        snapshot_id=sid_demo,
        model_version=cand_demo.get('model_version'),
        prompt_version=cand_demo.get('prompt_version'),
    )
    register_execution(
        demo_db,
        study_id=study_demo,
        session_id='a0_demo',
        execution=exec_demo,
        parent_plan_id=None,
        round_no=1,
        is_primary=True,
    )
    bundle_demo = generate_study_report(
        demo_db,
        study_id=study_demo,
        session_id='a0_demo',
        raw_csv_blob=demo_blob,
        raw_metadata=demo_meta,
    )
    assert bundle_demo['manifest']['data_packaging']['shareable'] is True
    zip_demo = tmp_path / 'demo_bundle.zip'
    zip_demo.write_bytes(build_report_bundle_zip(bundle_demo))
    assert verify_bundle(zip_demo)['ok'] is True

    # 2. Two-company annual sample (0.1 + R1 bundle + replay)
    ann_blob, ann_ind, ann_meta = load_sample('annual')
    r_ann = core_run(ann_blob, 2023, ann_ind, 'gt', 0)
    assert r_ann['id'] == 'bbaea5a9811bed40'
    assert verify_single_result(r_ann, blob=ann_blob)['ok'] is True

    ann_db = tmp_path / 'a0_annual.duckdb'
    sid_ann, ctx_ann = _setup_ctx(ann_db, ann_blob, ann_meta, sample_key='annual', owner_session=None, session_id='a0_ann')
    cand_ann = interpret_question('应收比营收涨得快的公司，次年ROA更容易下降吗？', ctx_ann)
    exec_ann = execute_confirmed_plan(
        cand_ann,
        confirmed=True,
        context=ctx_ann,
        db_path=ann_db,
        snapshot_id=sid_ann,
        session_id='a0_ann',
    )
    assert exec_ann['result']['id'] == 'bbaea5a9811bed40'
    study_ann = create_study(ann_db, session_id='a0_ann', question='白酒样本对比', snapshot_id=sid_ann)
    register_execution(ann_db, study_id=study_ann, session_id='a0_ann', execution=exec_ann, parent_plan_id=None, round_no=1, is_primary=True)
    zip_ann = tmp_path / 'annual_bundle.zip'
    zip_ann.write_bytes(build_report_bundle_zip(generate_study_report(ann_db, study_id=study_ann, session_id='a0_ann', raw_csv_blob=ann_blob, raw_metadata=ann_meta)))
    assert verify_bundle(zip_ann)['ok'] is True

    # 3. Private upload sample (shareable=False -> requires external --csv for replay)
    priv_meta = {**json.loads(DEMO.with_suffix('.json').read_text(encoding='utf-8')), 'source': 'A0 私有测试口径', 'license_scope': 'private'}
    priv_blob = demo_blob.replace(b'001,', b'901,', 1).replace(b'001,', b'901,')
    priv_csv_file = tmp_path / 'private.csv'
    priv_csv_file.write_bytes(priv_blob)

    priv_db = tmp_path / 'a0_private.duckdb'
    sid_priv, ctx_priv = _setup_ctx(priv_db, priv_blob, priv_meta, sample_key=None, owner_session='priv_owner', session_id='priv_owner')
    cand_priv = interpret_question('制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？', ctx_priv)
    exec_priv = execute_confirmed_plan(
        cand_priv,
        confirmed=True,
        context=ctx_priv,
        db_path=priv_db,
        snapshot_id=sid_priv,
        session_id='priv_owner',
    )
    study_priv = create_study(priv_db, session_id='priv_owner', question='私有样本分析', snapshot_id=sid_priv)
    register_execution(priv_db, study_id=study_priv, session_id='priv_owner', execution=exec_priv, parent_plan_id=None, round_no=1, is_primary=True)

    with pytest.raises(PermissionError):
        generate_study_report(priv_db, study_id=study_priv, session_id='other_user')

    bundle_priv = generate_study_report(priv_db, study_id=study_priv, session_id='priv_owner')
    assert bundle_priv['manifest']['data_packaging']['shareable'] is False
    zip_priv = tmp_path / 'private_bundle.zip'
    zip_priv.write_bytes(build_report_bundle_zip(bundle_priv))
    with zipfile.ZipFile(zip_priv) as zf:
        assert 'dataset.csv' not in zf.namelist()
    assert verify_bundle(zip_priv, csv_path=priv_csv_file)['ok'] is True


def test_a0_eval_intent_script_entrypoints_and_exit_codes(monkeypatch, tmp_path: Path):
    # 1. Subprocess --help and missing env exit code 2
    help_proc = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'eval_intent_model.py'), '--help'],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert help_proc.returncode == 0
    assert '--out' in help_proc.stdout

    monkeypatch.setattr(eval_intent_model, 'ROOT', tmp_path)
    monkeypatch.setenv('FINANCE_LAB_DB', str(tmp_path / 'eval_cli.duckdb'))
    (tmp_path / 'tests' / 'fixtures').mkdir(parents=True)
    for fname in ('intent_benchmark_20.json', 'intent_special_4.json'):
        (tmp_path / 'tests' / 'fixtures' / fname).write_text(
            (ROOT / 'tests' / 'fixtures' / fname).read_text(encoding='utf-8'),
            encoding='utf-8',
        )

    # Missing config -> exit code 2
    monkeypatch.delenv('LLM_BASE_URL', raising=False)
    monkeypatch.delenv('LLM_API_KEY', raising=False)
    monkeypatch.delenv('LLM_MODEL', raising=False)
    monkeypatch.setattr(eval_intent_model.LLMConfig, 'from_env', classmethod(lambda cls: (_ for _ in ()).throw(eval_intent_model.LLMServiceError('missing_config', 'missing env'))))
    assert eval_intent_model.evaluate(tmp_path / 'reports' / 'never.json') == 2

    # 2. Mocked LLM config + client writing default timestamped file and explicit --out
    class _FakeConfig:
        model = 'fake-eval-model'
        provider = 'openai_compatible'

    monkeypatch.setattr(eval_intent_model.LLMConfig, 'from_env', classmethod(lambda cls: _FakeConfig()))

    class _FakeClient:
        def __init__(self, cfg):
            self.call_logs = []

    class _FakeBackend:
        prompt_version = 'a1-intent-v2'

        def __init__(self, client):
            self.client = client

        def parse(self, question, context, parent_plan=None, parent_plan_id=None, **kwargs):
            # Delegate structurally to rule parser while logging synthetic live calls
            from finance_lab.intent import RuleIntentBackend

            self.client.call_logs.append({'live_call': True, 'model': 'fake-eval-model'})
            res = RuleIntentBackend().parse(question, context, parent_plan=parent_plan, parent_plan_id=parent_plan_id)
            res['mode'] = 'model'
            res['model_version'] = 'fake-eval-model'
            res['prompt_version'] = self.prompt_version
            return res

    monkeypatch.setattr(eval_intent_model, 'LLMClient', _FakeClient)
    monkeypatch.setattr(eval_intent_model, 'ModelIntentBackend', _FakeBackend)

    monkeypatch.setattr(sys, 'argv', ['eval_intent_model.py'])
    rc_default = eval_intent_model.main()
    assert rc_default in (0, 1)
    generated = list((tmp_path / 'reports').glob('a1b_model_eval_*.json'))
    assert len(generated) == 1
    assert re.match(r'^a1b_model_eval_\d{8}T\d{6}Z\.json$', generated[0].name)

    explicit_out = tmp_path / 'custom_eval.json'
    monkeypatch.setattr(sys, 'argv', ['eval_intent_model.py', '--out', str(explicit_out)])
    rc_explicit = eval_intent_model.main()
    payload = json.loads(explicit_out.read_text(encoding='utf-8'))
    assert 'benchmark_20' in payload and 'special_4' in payload
    assert rc_explicit == (0 if payload['overall_passed'] else 1)

    # Explicit pass/fail return code mapping via run_evaluation mock
    monkeypatch.setattr(
        eval_intent_model,
        'run_evaluation',
        lambda *a, **kw: {
            'completion_status': 'complete',
            'benchmark_20': {'passed': 20},
            'program_oob_4': {'passed': 4},
            'model_16': {'passed': 16},
            'special_4': {'passed': 4},
            'overall_passed': True,
        },
    )
    assert eval_intent_model.evaluate(tmp_path / 'pass.json') == 0

    monkeypatch.setattr(
        eval_intent_model,
        'run_evaluation',
        lambda *a, **kw: {
            'completion_status': 'complete',
            'benchmark_20': {'passed': 17},
            'program_oob_4': {'passed': 4},
            'model_16': {'passed': 13},
            'special_4': {'passed': 4},
            'overall_passed': False,
        },
    )
    assert eval_intent_model.evaluate(tmp_path / 'fail.json') == 1
