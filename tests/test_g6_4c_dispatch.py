# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.query import execute_confirmed_plan, resolve_ops_source
from finance_lab.research_store import verify_research_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import _connect, import_snapshot


def test_snapshot_source_prefers_current_matching_metadata_then_frozen_metadata(tmp_path, monkeypatch):
    blob, _, frozen_meta = load_sample('demo')
    db = tmp_path / 'source.duckdb'
    sid = import_snapshot(db, blob, frozen_meta, sample_key='demo', owner_session='s')['snapshot_id']
    assert resolve_ops_source(db, sid, 's') == (blob, frozen_meta)

    changed_meta = {**frozen_meta, 'title': '当前标题改变，但数字不变'}

    def changed(key):
        assert key == 'demo'
        return blob, '制造业', changed_meta

    monkeypatch.setattr('finance_lab.samples.load_sample', changed)
    raw, resolved = resolve_ops_source(db, sid, 's')
    assert raw == blob and resolved == frozen_meta
    assert resolved.get('title') != changed_meta['title']
    with pytest.raises(PermissionError):
        resolve_ops_source(db, sid, 'other')


def test_changed_raw_or_broken_frozen_metadata_never_falls_through(tmp_path, monkeypatch):
    blob, _, meta = load_sample('demo')
    db = tmp_path / 'broken.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='s')['snapshot_id']
    monkeypatch.setattr('finance_lab.samples.load_sample', lambda _: (blob + b'\n# changed', '制造业', meta))
    assert resolve_ops_source(db, sid, 's') is None

    monkeypatch.setattr('finance_lab.samples.load_sample', lambda _: (blob, '制造业', {**meta, 'title': 'changed'}))
    with _connect(db) as con:
        con.execute("UPDATE sources SET metadata_json = '{}'")
    with pytest.raises(ValueError, match='停止计算'):
        resolve_ops_source(db, sid, 's')


def test_quick_check_copy_continue_export_chain_executes_primary_once(tmp_path, monkeypatch):
    from finance_lab.ops import confirmed

    calls = []
    original = confirmed.execute

    def counted(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(confirmed, 'execute', counted)
    client = TestClient(create_app(tmp_path / 'chain.duckdb'))
    parsed = client.post('/api/v1/parse', json={
        'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'mode': 'rule'}).json()
    body = {'sample': 'c15', **{k: parsed[k] for k in ('candidate_digest', 'operation_id', 'expected_revision')}}
    confirmed_result = client.post('/api/v1/confirm', json=body)
    assert confirmed_result.status_code == 200 and len(calls) == 1
    assert client.post('/api/v1/confirm', json=body).json()['status'] == 'already_executed'
    assert len(calls) == 1
    result_id = confirmed_result.json()['execution']['e1']['result_id']
    project_id = confirmed_result.json()['project_id']
    checked = client.post('/api/v1/mandatory-checks', json={'sample': 'c15', 'study_id': confirmed_result.json()['study_id']})
    assert checked.status_code == 200
    copied = client.post(f'/api/v1/research-projects/{project_id}/save-as', json={
        'entry_id': confirmed_result.json()['entry_id']}).json()
    copy_project = copied['project']['project_id']
    copy_entry = copied['selected_entry_id']
    assert client.delete('/api/v1/questions/' + parsed['question_id']).status_code == 200
    converted = client.post(f'/api/v1/records/{result_id}/research', json={'entry_id': copy_entry})
    assert converted.status_code == 200, converted.text
    record = converted.json()
    assert record['project_id'] == copy_project and record['usage']['model_calls'] == 0
    assert len(calls) == 1
    follow = client.post('/api/v1/research/start', json={
        'sample': 'c15', 'question': '换成2023年', 'parent_run_id': record['run_id'], 'project_id': copy_project,
        'parent_entry_id': record['entry_id'], 'engine': 'rule', 'mode': 'confirm', 'token': 'tok-g64c-dispatch'})
    pending = follow.json()
    assert follow.status_code == 200 and pending['status'] == 'awaiting_confirmation'
    done = client.post(f"/api/v1/research/{pending['run_id']}/confirm", json={
        'expected_revision': pending['revision'], 'token': 'tok-g64c-dispatch-done'})
    assert done.status_code == 200 and done.json()['status'] == 'done'
    bundle = client.get(f"/api/v1/research/{done.json()['run_id']}/export.zip")
    assert bundle.status_code == 200 and verify_research_bundle(bundle.content)['ok']
    assert client.get('/api/v1/research-projects/' + project_id).status_code == 404
    assert client.get('/api/v1/research-projects/' + copy_project).status_code == 200


@pytest.mark.parametrize('context_only', [False, True])
@pytest.mark.parametrize('scenario', ['registered', 'changed', 'broken', 'unregistered'])
def test_bank_template_is_enforced_or_stops_before_compat_execution(tmp_path, monkeypatch, scenario, context_only):
    from finance_lab.storage import get_snapshot_coverage

    blob, _, original_meta = load_sample('c15')
    meta = {**original_meta, 'statement_template': 'bank'}
    db = tmp_path / f'{scenario}.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15' if scenario != 'unregistered' else None,
                          owner_session='s')['snapshot_id']
    context = {**get_snapshot_coverage(db, sid, session_id='s'), 'sample': 'c15'}
    if scenario in ('changed', 'broken'):
        monkeypatch.setattr('finance_lab.samples.load_sample', lambda _: (blob + b'\n', '制造业', original_meta))
    if scenario == 'broken':
        with _connect(db) as con:
            con.execute("UPDATE sources SET metadata_json='{}'")
    ops_source = None if scenario != 'registered' else resolve_ops_source(db, sid, 's')
    plan = {'task': 'screen', 'sample': 'c15', 'year': 2024, 'industry': '酒、饮料和精制茶制造业',
            'conditions': [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 50}]}
    with _connect(db, read_only=True) as con:
        before = [con.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in ('calls', 'study_operations')]
    with pytest.raises(ValueError):
        execute_confirmed_plan({'status': 'executable', 'plan': plan, 'validation': {'ok': True}},
                               confirmed=True, context=context, db_path=db,
                               snapshot_id=None if context_only else sid, session_id='s', ops_source=ops_source)
    with _connect(db, read_only=True) as con:
        after = [con.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in ('calls', 'study_operations')]
    assert after == before
