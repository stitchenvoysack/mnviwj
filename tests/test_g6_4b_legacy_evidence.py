import json
import zipfile
from pathlib import Path

import pytest

from finance_lab.replay import verify_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import _connect, get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StudyService

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'g6_legacy_agent'


def _fixture(name):
    return json.loads((FIXTURES / f'{name}.json').read_text(encoding='utf-8'))


def test_frozen_legacy_modes_and_report_replay():
    manifest = _fixture('manifest')
    mandatory = _fixture('mandatory_only')
    cancelled = _fixture('cancelled')
    degraded = _fixture('degraded')
    model = _fixture('model')
    assert mandatory['run_mode'] == 'mandatory_only' and mandatory['stop_reason'] == 'mandatory_checks_completed'
    assert cancelled['stop_reason'] == 'cancelled_by_user' and cancelled['budget']['used_calls'] == 0
    assert degraded['degraded_mode'] is True and str(degraded['service_error']).startswith('service_down:')
    assert model['run_mode'] == 'model' and model['model_version'] == 'mock-agent-model'
    assert model['prompt_version'] == 'c2-agent-v3'
    assert model['supporting_evidence'] or model['contrary_evidence'] or model['alternative_perspective_evidence']
    verdict = verify_bundle(FIXTURES / 'legacy_report.zip')
    assert verdict['ok'] is True, verdict
    with zipfile.ZipFile(FIXTURES / 'legacy_report.zip') as bundle:
        assert json.loads(bundle.read('manifest.json'))['agent_prompt_version'] == 'c2-agent-v3'
        assert 'c2-agent-v3' in bundle.read('report.md').decode()


def test_frozen_report_rejects_report_tampering(tmp_path):
    target = tmp_path / 'tampered.zip'
    with zipfile.ZipFile(FIXTURES / 'legacy_report.zip') as source, zipfile.ZipFile(target, 'w') as out:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == 'report.md':
                data += b'\nTampered conclusion.\n'
            out.writestr(item, data)
    verdict = verify_bundle(target)
    assert not verdict['ok']


def test_historical_agent_run_is_read_only_and_session_scoped(tmp_path):
    db = tmp_path / 'history.duckdb'
    blob, _, meta = load_sample('demo')
    sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='s')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s')
    svc = StudyService(DuckDBStudyStore(db))
    question = '2023年制造业里，应收账款增速减营收增速大于0个百分点的公司，次年ROA更容易下降吗？'
    parsed = svc.parse_question('s', snapshot_id=sid, dataset_key='demo', context=ctx, question=question, mode='rule')
    confirmed = svc.confirm_and_execute('s', snapshot_id=sid, dataset_key='demo', context=ctx,
                                        candidate_digest=parsed['candidate_digest'], operation_id=parsed['operation_id'],
                                        expected_revision=parsed['expected_revision'])
    study_id = confirmed['study_id']
    primary = confirmed['executions'][-1]['e1']
    quick_export = svc.export_study('s', study_id=study_id)
    repeated_export = StudyService(DuckDBStudyStore(db)).export_study('s', study_id=study_id)
    assert quick_export['manifest']['agent_prompt_version'] is None
    assert 'c2-agent-v3' not in quick_export['report_md']
    assert quick_export['report_md'] == repeated_export['report_md']
    first_manifest = dict(quick_export['manifest'])
    second_manifest = dict(repeated_export['manifest'])
    first_manifest.pop('generated_at')
    second_manifest.pop('generated_at')
    assert first_manifest == second_manifest
    payload = _fixture('model')
    payload.update(study_id=study_id, session_id='s', snapshot_id=sid,
                   primary_plan_id=primary['plan_id'], primary_result_id=primary['result_id'])
    with _connect(db) as con:
        con.execute('''INSERT INTO agent_runs(run_id, study_id, snapshot_id, primary_plan_id, primary_result_id,
                       run_mode, stop_reason, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    ['AR_frozen', study_id, sid, primary['plan_id'], primary['result_id'], 'model', 'done',
                     json.dumps(payload, ensure_ascii=False), '2026-01-01T00:00:00'])
    loaded = StudyService(DuckDBStudyStore(db)).get_latest_agent_run('s', study_id=study_id)
    assert loaded['run_id'] == 'AR_frozen' and loaded['prompt_version'] == 'c2-agent-v3'
    with pytest.raises(PermissionError):
        svc.get_latest_agent_run('other', study_id=study_id)
