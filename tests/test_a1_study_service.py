# free signals: https://194-242-56-10.sslip.io/m/gh
"""Comprehensive A1 tests for StudyService across InMemoryStudyStore and DuckDBStudyStore."""
from __future__ import annotations

import ast
from pathlib import Path

import duckdb
import pytest

from finance_lab.replay import verify_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import (
    DuckDBStudyStore,
    InMemoryStudyStore,
    StaleCandidateError,
    StudyService,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_context(sample_key: str, *, session_id: str, snapshot_id: str) -> tuple[dict, bytes, dict]:
    blob, _, meta = load_sample(sample_key)
    ind = '制造业' if sample_key == 'demo' else '白酒样本'
    ctx = {
        'sample': sample_key,
        'snapshot_id': snapshot_id,
        'years': [2022, 2023, 2024],
        'adjacent_years': [2023],
        'industries_by_year': {2022: [ind], 2023: [ind], 2024: [ind]},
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
    return ctx, blob, meta


def _build_service(store_kind: str, tmp_path: Path, session_id: str = 'sess_a1') -> tuple[StudyService, str, dict, str, dict, bytes, dict]:
    demo_blob, _, demo_meta = load_sample('demo')
    ann_blob, _, ann_meta = load_sample('annual')
    if store_kind == 'memory':
        sid_demo = 'SNP_MEM_DEMO'
        sid_ann = 'SNP_MEM_ANN'
        store = InMemoryStudyStore(blobs_by_snapshot={sid_demo: demo_blob, sid_ann: ann_blob})
        ctx_demo, _, _ = _make_context('demo', session_id=session_id, snapshot_id=sid_demo)
        ctx_ann, _, _ = _make_context('annual', session_id=session_id, snapshot_id=sid_ann)
        return StudyService(store), sid_demo, ctx_demo, sid_ann, ctx_ann, demo_blob, demo_meta

    db_path = tmp_path / 'a1_service.duckdb'
    sid_demo = import_snapshot(db_path, demo_blob, demo_meta, sample_key='demo')['snapshot_id']
    sid_ann = import_snapshot(db_path, ann_blob, ann_meta, sample_key='annual')['snapshot_id']
    cov_demo = get_snapshot_coverage(db_path, sid_demo, session_id=session_id)
    cov_ann = get_snapshot_coverage(db_path, sid_ann, session_id=session_id)
    ctx_demo = {**cov_demo, 'sample': 'demo', 'session_id': session_id}
    ctx_ann = {**cov_ann, 'sample': 'annual', 'session_id': session_id}
    return StudyService(DuckDBStudyStore(db_path)), sid_demo, ctx_demo, sid_ann, ctx_ann, demo_blob, demo_meta


def test_a1_study_service_has_zero_streamlit_imports():
    src = (ROOT / 'finance_lab' / 'study_service.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    imported_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.append(node.module)
    assert all(not mod.startswith('streamlit') for mod in imported_modules)


@pytest.mark.parametrize('store_kind', ['memory', 'duckdb'])
def test_a1_full_lifecycle_clarify_followup_failure_and_sample_switch(store_kind: str, tmp_path: Path):
    svc, sid_demo, ctx_demo, sid_ann, ctx_ann, _, _ = _build_service(store_kind, tmp_path, session_id='s_life')
    dk_demo = 'demo|2023|制造业'
    dk_ann = 'annual|2023|白酒样本'

    # 1. Ambiguous short question -> clarify -> answer "按百分点算" -> confirm
    q_clar = '制造业2023年应收比营收至少快 10%，次年ROA更容易下降吗？'
    p1 = svc.parse_question('s_life', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question=q_clar)
    assert p1['candidate']['status'] == 'clarify'
    assert p1['pending_clarification'] is not None

    # Cancel clears pending clarify cleanly
    svc.cancel_candidate('s_life', snapshot_id=sid_demo, dataset_key=dk_demo)
    ws_canceled = svc.open_workspace('s_life', snapshot_id=sid_demo, dataset_key=dk_demo)
    assert ws_canceled['pending_candidate'] is None
    assert ws_canceled['pending_clarification'] is None

    # Parse again and resolve clarification
    p1_b = svc.parse_question('s_life', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question=q_clar)
    p1_c = svc.parse_question('s_life', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='按百分点算')
    assert p1_c['candidate']['status'] in ('executable', 'executable_with_defaults')
    assert p1_c['candidate']['plan']['group_by']['op'] == 'ge'
    assert p1_c['candidate']['plan']['group_by']['threshold_pp'] == 10

    # Edited-question stale confirm rejected
    with pytest.raises(StaleCandidateError):
        svc.confirm_and_execute(
            's_life',
            snapshot_id=sid_demo,
            dataset_key=dk_demo,
            context=ctx_demo,
            candidate_digest=p1_c['candidate_digest'],
            operation_id=p1_c['operation_id'],
            expected_revision=p1_c['expected_revision'],
            question='问题被我改掉了',
            mode='rule',
        )

    # Confirm executes round 1 cleanly
    c1 = svc.confirm_and_execute(
        's_life',
        snapshot_id=sid_demo,
        dataset_key=dk_demo,
        context=ctx_demo,
        candidate_digest=p1_c['candidate_digest'],
        operation_id=p1_c['operation_id'],
        expected_revision=p1_c['expected_revision'],
        question='按百分点算',
        mode='rule',
    )
    assert c1['status'] == 'executed'
    assert c1['revision'] == 1
    assert c1['execution']['result']['id'] == 'bd5fbc9266b3ae57'
    study_id = c1['study_id']

    # Double-click idempotency (same operation_id)
    c1_dup = svc.confirm_and_execute(
        's_life',
        snapshot_id=sid_demo,
        dataset_key=dk_demo,
        context=ctx_demo,
        candidate_digest=p1_c['candidate_digest'],
        operation_id=p1_c['operation_id'],
        expected_revision=p1_c['expected_revision'],
        question='按百分点算',
        mode='rule',
    )
    assert c1_dup['idempotent_replay'] is True
    assert c1_dup['status'] == 'already_executed'
    assert len(c1_dup['executions']) == 1

    # Export before follow-up
    exp1 = svc.export_study('s_life', study_id=study_id)
    assert exp1['revision'] == 1
    assert len(exp1['result_ids']) == 1

    # 2. Valid follow-up preserving universe
    p2 = svc.parse_question('s_life', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='把门槛改成至少20个百分点')
    assert p2['candidate']['same_universe'] is True
    c2 = svc.confirm_and_execute(
        's_life',
        snapshot_id=sid_demo,
        dataset_key=dk_demo,
        context=ctx_demo,
        candidate_digest=p2['candidate_digest'],
        operation_id=p2['operation_id'],
        expected_revision=p2['expected_revision'],
        question='把门槛改成至少20个百分点',
        mode='rule',
    )
    assert c2['revision'] == 2
    assert len(c2['executions']) == 2
    assert c2['execution']['universe_digest'] == c1['execution']['universe_digest']
    assert [m['name'] for m in c2['execution']['moved_companies']] == ['乙']

    # Prior export is automatically superseded when new result arrives
    exp2 = svc.export_study('s_life', study_id=study_id)
    assert exp2['revision'] == 2
    assert len(exp2['result_ids']) == 2
    assert exp2['zip_bytes'] != exp1['zip_bytes']

    # 3. Failed follow-up preserves previous successful state
    p3_bad = svc.parse_question('s_life', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='年份改成2019年')
    assert p3_bad['candidate']['status'] == 'missing_data'
    ws_after_fail = svc.open_workspace('s_life', snapshot_id=sid_demo, dataset_key=dk_demo)
    assert ws_after_fail['revision'] == 2
    assert len(ws_after_fail['executions']) == 2

    # 4. Switch to annual sample & switch back -> demo history preserved
    p_ann = svc.parse_question('s_life', snapshot_id=sid_ann, dataset_key=dk_ann, context=ctx_ann, question='应收比营收涨得快的公司，次年ROA更容易下降吗？')
    c_ann = svc.confirm_and_execute(
        's_life',
        snapshot_id=sid_ann,
        dataset_key=dk_ann,
        context=ctx_ann,
        candidate_digest=p_ann['candidate_digest'],
        operation_id=p_ann['operation_id'],
        expected_revision=p_ann['expected_revision'],
        question='应收比营收涨得快的公司，次年ROA更容易下降吗？',
        mode='rule',
    )
    assert c_ann['study_id'] != study_id
    assert len(c_ann['executions']) == 1

    ws_demo_back = svc.open_workspace('s_life', snapshot_id=sid_demo, dataset_key=dk_demo)
    assert ws_demo_back['study_id'] == study_id
    assert ws_demo_back['revision'] == 2
    assert len(ws_demo_back['executions']) == 2


@pytest.mark.parametrize('store_kind', ['memory', 'duckdb'])
def test_a1_two_tab_stale_confirm_and_cross_session_isolation(store_kind: str, tmp_path: Path):
    svc, sid_demo, ctx_demo, _, _, _, _ = _build_service(store_kind, tmp_path, session_id='s_owner')
    dk = 'demo|2023|制造业'

    # Two tabs open at revision 0; Tab A parses and keeps digest_a/op_a, then Tab B parses digest_b/op_b
    tab_a = svc.parse_question('s_owner', snapshot_id=sid_demo, dataset_key=dk, context=ctx_demo, question='制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？')
    # Tab A executes before Tab B parses or after Tab B parses at rev 0
    res_a = svc.confirm_and_execute(
        's_owner',
        snapshot_id=sid_demo,
        dataset_key=dk,
        context=ctx_demo,
        candidate_digest=tab_a['candidate_digest'],
        operation_id=tab_a['operation_id'],
        expected_revision=0,
    )
    assert res_a['revision'] == 1

    # Stale Tab B from revision 0 is rejected cleanly
    with pytest.raises(StaleCandidateError):
        svc.confirm_and_execute(
            's_owner',
            snapshot_id=sid_demo,
            dataset_key=dk,
            context=ctx_demo,
            candidate_digest=tab_a['candidate_digest'],
            operation_id='OP_stale_other_tab',
            expected_revision=0,
        )

    # Cross-session workspace restore, export, trace, and operation replay all denied
    other_ctx = {**ctx_demo, 'session_id': 's_attacker'}
    with pytest.raises(PermissionError):
        svc.open_workspace('s_attacker', snapshot_id=sid_demo, dataset_key=dk, study_id=res_a['study_id'])
    with pytest.raises(PermissionError):
        svc.export_study('s_attacker', study_id=res_a['study_id'])
    with pytest.raises(PermissionError):
        svc.trace_result('s_attacker', result_id=res_a['execution']['e1']['result_id'])
    with pytest.raises(PermissionError):
        svc.confirm_and_execute(
            's_attacker',
            snapshot_id=sid_demo,
            dataset_key=dk,
            context=other_ctx,
            candidate_digest=tab_a['candidate_digest'],
            operation_id=tab_a['operation_id'],
            expected_revision=0,
        )


def test_a1_duckdb_restart_recovery_idempotency_and_offline_replay(tmp_path: Path):
    svc1, sid_demo, ctx_demo, _, _, demo_blob, demo_meta = _build_service('duckdb', tmp_path, session_id='s_restart')
    db_path = tmp_path / 'a1_service.duckdb'
    dk = 'demo|2023|制造业'

    p1 = svc1.parse_question('s_restart', snapshot_id=sid_demo, dataset_key=dk, context=ctx_demo, question='制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？')
    c1 = svc1.confirm_and_execute(
        's_restart',
        snapshot_id=sid_demo,
        dataset_key=dk,
        context=ctx_demo,
        candidate_digest=p1['candidate_digest'],
        operation_id=p1['operation_id'],
        expected_revision=p1['expected_revision'],
    )
    study_id = c1['study_id']

    # Start clarify mid-session before "process restart"
    svc1.parse_question('s_restart', snapshot_id=sid_demo, dataset_key=dk, context=ctx_demo, question='把门槛改成至少 10%')

    # Brand new StudyService + DuckDBStudyStore simulates process restart
    svc2 = StudyService(DuckDBStudyStore(db_path))
    ws_restored = svc2.open_workspace('s_restart', snapshot_id=sid_demo, dataset_key=dk)
    assert ws_restored['study_id'] == study_id
    assert ws_restored['revision'] == 1
    assert len(ws_restored['executions']) == 1
    assert ws_restored['pending_clarification'] is not None

    # Duplicate confirm after restart with same operation_id is idempotent
    dup_after_restart = svc2.confirm_and_execute(
        's_restart',
        snapshot_id=sid_demo,
        dataset_key=dk,
        context=ctx_demo,
        candidate_digest=p1['candidate_digest'],
        operation_id=p1['operation_id'],
        expected_revision=p1['expected_revision'],
    )
    assert dup_after_restart['idempotent_replay'] is True
    assert len(dup_after_restart['executions']) == 1

    # Verify DB only holds 1 plan & 1 result
    with duckdb.connect(str(db_path), read_only=True) as con:
        plan_cnt = con.execute('SELECT COUNT(*) FROM plans WHERE study_id = ?', [study_id]).fetchone()[0]
        res_cnt = con.execute(
            'SELECT COUNT(*) FROM results r JOIN calls c ON c.call_id = r.call_id JOIN plans p ON p.plan_id = c.plan_id WHERE p.study_id = ?',
            [study_id],
        ).fetchone()[0]
    assert plan_cnt == 1 and res_cnt == 1

    # Finish pending clarification after restart & export replayable bundle
    p2_resolved = svc2.parse_question('s_restart', snapshot_id=sid_demo, dataset_key=dk, context=ctx_demo, question='按百分点算')
    assert p2_resolved['candidate']['plan']['group_by']['threshold_pp'] == 10
    c2 = svc2.confirm_and_execute(
        's_restart',
        snapshot_id=sid_demo,
        dataset_key=dk,
        context=ctx_demo,
        candidate_digest=p2_resolved['candidate_digest'],
        operation_id=p2_resolved['operation_id'],
        expected_revision=p2_resolved['expected_revision'],
    )
    assert c2['revision'] == 2

    bundle = svc2.export_study('s_restart', study_id=study_id, raw_csv_blob=demo_blob, raw_metadata=demo_meta)
    zpath = tmp_path / 'restarted_export.zip'
    zpath.write_bytes(bundle['zip_bytes'])
    replay_out = verify_bundle(zpath)
    assert replay_out['ok'] is True
