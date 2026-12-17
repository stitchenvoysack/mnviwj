# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""A4 deterministic 5-task mandatory checks and replay tests."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from finance_lab.replay import verify_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StaleCandidateError, StudyService
from tests.bundle_tools import rehash_manifest


def _confirm_question(svc: StudyService, session: str, sid: str, ctx: dict, q: str) -> dict:
    parsed = svc.parse_question(session, snapshot_id=sid, dataset_key='c15', context=ctx, question=q, mode='rule')
    assert parsed['candidate']['status'].startswith('executable'), parsed
    conf = svc.confirm_and_execute(
        session,
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        candidate_digest=parsed['candidate_digest'],
        operation_id=parsed['operation_id'],
        expected_revision=parsed['expected_revision'],
    )
    return conf


def test_a4_five_task_mandatory_checks_and_replay(tmp_path):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'a4_c15.duckdb'
    svc = StudyService(DuckDBStudyStore(db))

    # 1. compare: ge 10 and ge 20 mandatory threshold sensitivity
    sid_cmp = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_a4_cmp')['snapshot_id']
    ctx_cmp = get_snapshot_coverage(db, sid_cmp, session_id='s_a4_cmp')
    c_cmp = _confirm_question(svc, 's_a4_cmp', sid_cmp, ctx_cmp, '2023年应收比营收增速快，次年ROA更容易下降吗')
    mc_cmp = svc.run_mandatory_checks('s_a4_cmp', study_id=c_cmp['study_id'], snapshot_id=sid_cmp, dataset_key='c15', context=ctx_cmp)
    assert mc_cmp['task_id'] == 'compare'
    assert mc_cmp['completed_count'] == 2 and mc_cmp['failed_count'] == 0
    assert [c['check_id'] for c in mc_cmp['checks']] == ['compare_threshold_ge_10', 'compare_threshold_ge_20']
    assert mc_cmp['primary_result_id']
    assert all(c['ref_result_id'] == mc_cmp['primary_result_id'] and c['result_id'] for c in mc_cmp['checks'])
    exp_cmp = svc.export_study('s_a4_cmp', study_id=c_cmp['study_id'])
    zp_cmp = tmp_path / 'a4_cmp.zip'
    zp_cmp.write_bytes(exp_cmp['zip_bytes'])
    assert verify_bundle(zp_cmp)['ok'] is True

    # 2. peer_compare: trim min & max (600809 山西汾酒 -> n=34) + extreme target skipped (600519 贵州茅台)
    sid_pc = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_a4_pc')['snapshot_id']
    ctx_pc = get_snapshot_coverage(db, sid_pc, session_id='s_a4_pc')
    c_pc = _confirm_question(svc, 's_a4_pc', sid_pc, ctx_pc, '2024年汾酒的毛利率在行业里排第几')
    mc_pc = svc.run_mandatory_checks('s_a4_pc', study_id=c_pc['study_id'], snapshot_id=sid_pc, dataset_key='c15', context=ctx_pc)
    assert mc_pc['completed_count'] == 1
    assert mc_pc['checks'][0]['details']['trimmed_n'] == 34
    exp_pc = svc.export_study('s_a4_pc', study_id=c_pc['study_id'])
    zp_pc = tmp_path / 'a4_pc.zip'
    zp_pc.write_bytes(exp_pc['zip_bytes'])
    assert verify_bundle(zp_pc)['ok'] is True

    sid_pc_ext = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_a4_pc_ext')['snapshot_id']
    ctx_pc_ext = get_snapshot_coverage(db, sid_pc_ext, session_id='s_a4_pc_ext')
    c_pc_ext = _confirm_question(svc, 's_a4_pc_ext', sid_pc_ext, ctx_pc_ext, '2024年茅台的毛利率在行业里排第几')
    mc_pc_ext = svc.run_mandatory_checks('s_a4_pc_ext', study_id=c_pc_ext['study_id'], snapshot_id=sid_pc_ext, dataset_key='c15', context=ctx_pc_ext)
    assert mc_pc_ext['skipped_count'] == 1
    assert '极值' in mc_pc_ext['checks'][0]['reason']

    # 3. screen: +/-10% single-condition perturbations (4 checks for 2 conditions)
    sid_sc = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_a4_sc')['snapshot_id']
    ctx_sc = get_snapshot_coverage(db, sid_sc, session_id='s_a4_sc')
    c_sc = _confirm_question(svc, 's_a4_sc', sid_sc, ctx_sc, '2024年毛利率高于60%且资产负债率低于30%的公司有哪些')
    mc_sc = svc.run_mandatory_checks('s_a4_sc', study_id=c_sc['study_id'], snapshot_id=sid_sc, dataset_key='c15', context=ctx_sc)
    assert mc_sc['completed_count'] == 4 and mc_sc['failed_count'] == 0
    assert [c['details']['new_threshold'] for c in mc_sc['checks']] == [54, 66, 33, 27]
    assert all('added_codes' in c['details'] and 'removed_codes' in c['details'] for c in mc_sc['checks'])
    exp_sc = svc.export_study('s_a4_sc', study_id=c_sc['study_id'])
    zp_sc = tmp_path / 'a4_sc.zip'
    zp_sc.write_bytes(exp_sc['zip_bytes'])
    assert verify_bundle(zp_sc)['ok'] is True

    # 4. dupont: identity check + reverse chain_order sensitivity
    sid_dp = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_a4_dp')['snapshot_id']
    ctx_dp = get_snapshot_coverage(db, sid_dp, session_id='s_a4_dp')
    c_dp = _confirm_question(svc, 's_a4_dp', sid_dp, ctx_dp, '对茅台做2023到2024年杜邦分解')
    mc_dp = svc.run_mandatory_checks('s_a4_dp', study_id=c_dp['study_id'], snapshot_id=sid_dp, dataset_key='c15', context=ctx_dp)
    assert mc_dp['completed_count'] == 2 and mc_dp['failed_count'] == 0
    assert mc_dp['checks'][0]['details']['identity_exact'] is True
    assert mc_dp['checks'][1]['details']['order_sensitive'] is False
    exp_dp = svc.export_study('s_a4_dp', study_id=c_dp['study_id'])
    zp_dp = tmp_path / 'a4_dp.zip'
    zp_dp.write_bytes(exp_dp['zip_bytes'])
    assert verify_bundle(zp_dp)['ok'] is True

    # 5. company_lookup: no sensitivity, completeness + provenance audit
    sid_cl = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_a4_cl')['snapshot_id']
    ctx_cl = get_snapshot_coverage(db, sid_cl, session_id='s_a4_cl')
    c_cl = _confirm_question(svc, 's_a4_cl', sid_cl, ctx_cl, '茅台2022到2024年毛利率怎么变的')
    mc_cl = svc.run_mandatory_checks('s_a4_cl', study_id=c_cl['study_id'], snapshot_id=sid_cl, dataset_key='c15', context=ctx_cl)
    assert mc_cl['completed_count'] == 2 and mc_cl['failed_count'] == 0
    assert mc_cl['checks'][0]['details']['sensitivity_skipped'] is True
    assert mc_cl['checks'][1]['details']['total_provenance_rows'] > 0
    exp_cl = svc.export_study('s_a4_cl', study_id=c_cl['study_id'])
    zp_cl = tmp_path / 'a4_cl.zip'
    zp_cl.write_bytes(exp_cl['zip_bytes'])
    assert verify_bundle(zp_cl)['ok'] is True

    # Cross-session authorization guard
    with pytest.raises(PermissionError):
        svc.run_mandatory_checks('other_sess', study_id=c_cmp['study_id'], snapshot_id=sid_cmp, dataset_key='c15')


def test_a4_followup_isolation_dedup_reopen_and_mandatory_tamper(tmp_path):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'a4_p1_fixes.duckdb'
    svc = StudyService(DuckDBStudyStore(db))

    # P1-1 & P2: user followup after run_mandatory_checks preserves user's primary plan & dedups repeated runs
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_p1')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_p1')
    p0 = svc.parse_question('s_p1', snapshot_id=sid, dataset_key='c15', context=ctx, question='2023年应收比营收增速快，次年ROA更容易下降吗', mode='rule')
    c0 = _confirm_question(svc, 's_p1', sid, ctx, '2023年应收比营收增速快，次年ROA更容易下降吗')
    study_id = c0['study_id']

    mc1 = svc.run_mandatory_checks('s_p1', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx)
    mc2 = svc.run_mandatory_checks('s_p1', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx)
    assert mc2['reused_existing'] is True and mc2['run_id'] == mc1['run_id']

    # Followup "这个差异显著吗" must inherit user's gt 0 plan (not ge 20)
    fu_same = svc.parse_question('s_p1', snapshot_id=sid, dataset_key='c15', context=ctx, study_id=study_id, question='这个差异显著吗', mode='rule')
    assert fu_same['candidate']['plan'] == c0['executions'][0]['plan']
    # Stale expected_revision rejected
    with pytest.raises(StaleCandidateError):
        svc.confirm_and_execute(
            's_p1',
            snapshot_id=sid,
            dataset_key='c15',
            context=ctx,
            study_id=study_id,
            candidate_digest=fu_same['candidate_digest'],
            operation_id=fu_same['operation_id'],
            expected_revision=fu_same['expected_revision'] + 99,
        )
    # Valid confirm succeeds, then threshold-change followup succeeds
    svc.confirm_and_execute(
        's_p1',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        study_id=study_id,
        candidate_digest=fu_same['candidate_digest'],
        operation_id=fu_same['operation_id'],
        expected_revision=fu_same['expected_revision'],
    )
    fu_th = svc.parse_question('s_p1', snapshot_id=sid, dataset_key='c15', context=ctx, study_id=study_id, question='把阈值改成大于10个百分点', mode='rule')
    assert fu_th['candidate']['plan']['group_by']['threshold_pp'] == 10

    # Reopen from a fresh StudyService instance (no in-memory research_session) -> mandatory_checks.json still exported & verified
    svc_reopened = StudyService(DuckDBStudyStore(db))
    exp_reopened = svc_reopened.export_study('s_p1', study_id=study_id)
    zp = tmp_path / 'reopened.zip'
    zp.write_bytes(exp_reopened['zip_bytes'])
    assert verify_bundle(zp)['ok'] is True
    assert '必跑检查清单' in exp_reopened['report_md']

    # P1-2: Qingdao Beer 2023 ar_and_notes (1, 0, 1) & Moutai 2022-2024 gross_margin_pct (3, 3, 0) + 6 requested_field_sources
    sid_qd = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_qd')['snapshot_id']
    ctx_qd = get_snapshot_coverage(db, sid_qd, session_id='s_qd')
    c_qd = _confirm_question(svc, 's_qd', sid_qd, ctx_qd, '青岛啤酒2023年应收票据及应收账款合计是多少')
    mc_qd = svc.run_mandatory_checks('s_qd', study_id=c_qd['study_id'], snapshot_id=sid_qd, dataset_key='c15', context=ctx_qd)
    d_qd = mc_qd['checks'][0]['details']
    assert (d_qd['total_cells'], d_qd['available_cells'], d_qd['missing_cells']) == (1, 0, 1)
    assert d_qd['missing_details'][0]['year'] == 2023 and d_qd['missing_details'][0]['reason']

    sid_mt = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_mt')['snapshot_id']
    ctx_mt = get_snapshot_coverage(db, sid_mt, session_id='s_mt')
    c_mt = _confirm_question(svc, 's_mt', sid_mt, ctx_mt, '茅台2022到2024年毛利率怎么变的')
    mc_mt = svc.run_mandatory_checks('s_mt', study_id=c_mt['study_id'], snapshot_id=sid_mt, dataset_key='c15', context=ctx_mt)
    d_mt0 = mc_mt['checks'][0]['details']
    d_mt1 = mc_mt['checks'][1]['details']
    assert (d_mt0['total_cells'], d_mt0['available_cells'], d_mt0['missing_cells']) == (3, 3, 0)
    assert len(d_mt1['requested_field_sources']) == 6 and d_mt1['sources']

    # P1-3: Tamper detection on mandatory_checks.json (delete check, alter count, alter available_cells)
    exp_mt = svc.export_study('s_mt', study_id=c_mt['study_id'])
    for mode_t in ('delete_check', 'tamper_count', 'tamper_cells'):
        tdir = tmp_path / f'tamper_mc_{mode_t}'
        with zipfile.ZipFile(io.BytesIO(exp_mt['zip_bytes'])) as zf:
            zf.extractall(tdir)
        mc_obj = json.loads((tdir / 'mandatory_checks.json').read_text(encoding='utf-8'))
        if mode_t == 'delete_check':
            mc_obj['runs'][0]['checks'].pop()
        elif mode_t == 'tamper_count':
            mc_obj['runs'][0]['completed_count'] = 99
        else:
            mc_obj['runs'][0]['checks'][0]['details']['available_cells'] = 0
        rehash_manifest(tdir, 'mandatory_checks.json', json.dumps(mc_obj, ensure_ascii=False, indent=2).encode('utf-8'))
        v = verify_bundle(tdir)
        assert v['ok'] is False
        assert any(m.get('file') == 'mandatory_checks.json' for m in v['semantic_mismatches'])


def test_a4_recheck_followup_parent_binding_and_target_override(tmp_path: Path) -> None:
    db = tmp_path / 'a4_recheck_followup.duckdb'
    blob, _, meta = load_sample('c15')
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_fc')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_fc')
    svc = StudyService(DuckDBStudyStore(db))

    c0 = _confirm_question(svc, 's_fc', sid, ctx, '2023年应收增长比营收快大于0个百分点，次年ROA更容易下降吗')
    study_id = c0['study_id']
    first_rid = c0['executions'][-1]['e1']['result_id']
    mc0 = svc.run_mandatory_checks('s_fc', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx)
    assert mc0['primary_result_id'] == first_rid
    assert svc.run_mandatory_checks('s_fc', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx)['run_id'] == mc0['run_id']

    svc2 = StudyService(DuckDBStudyStore(db))
    p_follow = svc2.parse_question('s_fc', snapshot_id=sid, dataset_key='c15', context=ctx, study_id=study_id, question='把阈值改成大于10个百分点', mode='rule')
    c1 = svc2.confirm_and_execute(
        's_fc',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        study_id=study_id,
        candidate_digest=p_follow['candidate_digest'],
        operation_id=p_follow['operation_id'],
        expected_revision=p_follow['expected_revision'],
    )
    follow_rid = c1['executions'][-1]['e1']['result_id']
    assert follow_rid != first_rid

    mc1 = svc2.run_mandatory_checks('s_fc', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx)
    assert mc1['primary_result_id'] == follow_rid
    assert mc1['run_id'] != mc0['run_id']
    assert mc1['checks'][0]['check_id'] == 'compare_threshold_ge_10'
    assert mc1['checks'][0]['status'] == 'completed'
    assert mc1['checks'][0]['reason_code'] == 'threshold_adjusted'
    assert mc1['completed_count'] == 2
    assert svc2.run_mandatory_checks('s_fc', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx)['run_id'] == mc1['run_id']

    mc_hist = svc2.run_mandatory_checks(
        's_fc', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx, target_result_id=first_rid
    )
    assert mc_hist['run_id'] == mc0['run_id']

    exp = svc2.export_study('s_fc', study_id=study_id)
    zp = tmp_path / 'followup_two_batches.zip'
    zp.write_bytes(exp['zip_bytes'])
    v = verify_bundle(zp)
    assert v['ok'] is True, v


def test_a4_recheck_mandatory_tamper_and_provenance_missing(tmp_path: Path) -> None:
    db = tmp_path / 'a4_recheck_tamper.duckdb'
    blob, _, meta = load_sample('c15')
    svc = StudyService(DuckDBStudyStore(db))

    def _make_bundle(session: str, question: str) -> bytes:
        sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session=session)['snapshot_id']
        ctx = get_snapshot_coverage(db, sid, session_id=session)
        conf = _confirm_question(svc, session, sid, ctx, question)
        svc.run_mandatory_checks(session, study_id=conf['study_id'], snapshot_id=sid, dataset_key='c15', context=ctx)
        return svc.export_study(session, study_id=conf['study_id'])['zip_bytes']

    cmp_zip = _make_bundle('s_t_cmp', '2023年应收比营收增速快，次年ROA更容易下降吗')
    peer_zip = _make_bundle('s_t_peer', '2024年贵州茅台的毛利率在同业中处于什么分位')
    lookup_zip = _make_bundle('s_t_lk', '茅台2022到2024年毛利率怎么变的')

    cases = [
        ('swap', cmp_zip),
        ('duplicate', cmp_zip),
        ('status', cmp_zip),
        ('reason', peer_zip),
        ('source', lookup_zip),
        ('missing_prov', lookup_zip),
    ]
    for case, zbytes in cases:
        tdir = tmp_path / f'recheck_{case}'
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            zf.extractall(tdir)
        assert verify_bundle(tdir)['ok'] is True
        if case == 'missing_prov':
            prov_obj = json.loads((tdir / 'provenance.json').read_text(encoding='utf-8'))
            for cdata in (prov_obj.get('companies') or {}).values():
                if isinstance(cdata, dict):
                    cdata.pop('field_provenance', None)
            rehash_manifest(tdir, 'provenance.json', json.dumps(prov_obj, ensure_ascii=False).encode('utf-8'))
        else:
            mc_obj = json.loads((tdir / 'mandatory_checks.json').read_text(encoding='utf-8'))
            run0 = mc_obj['runs'][0]
            chks = run0['checks']
            if case == 'swap':
                chks[0]['check_id'], chks[1]['check_id'] = chks[1]['check_id'], chks[0]['check_id']
            elif case == 'duplicate':
                chks.append(dict(chks[0]))
                run0['completed_count'] += 1
            elif case == 'status':
                chks[0]['status'] = 'bogus'
                run0['completed_count'] -= 1
            elif case == 'reason':
                chks[0]['reason'] = '预算耗尽'
            elif case == 'source':
                chks[1]['details']['sources'] = ['虚构来源']
            rehash_manifest(tdir, 'mandatory_checks.json', json.dumps(mc_obj, ensure_ascii=False).encode('utf-8'))
        v = verify_bundle(tdir)
        assert v['ok'] is False, case


def test_a4_cross_instance_export_cache_reflects_mandatory_checks(tmp_path: Path) -> None:
    db = tmp_path / 'a4_cross_instance.duckdb'
    blob, _, meta = load_sample('c15')
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_ci')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_ci')

    svc_a = StudyService(DuckDBStudyStore(db))
    conf = _confirm_question(svc_a, 's_ci', sid, ctx, '茅台2022到2024年毛利率怎么变的')
    study_id = conf['study_id']
    before = svc_a.export_study('s_ci', study_id=study_id)
    assert '必跑检查清单' not in before['report_md']

    svc_b = StudyService(DuckDBStudyStore(db))
    svc_b.run_mandatory_checks('s_ci', study_id=study_id, snapshot_id=sid, dataset_key='c15', context=ctx)
    assert '必跑检查清单' in svc_b.export_study('s_ci', study_id=study_id)['report_md']

    after = svc_a.export_study('s_ci', study_id=study_id)
    assert '必跑检查清单' in after['report_md']
    assert after['zip_bytes'] != before['zip_bytes']
    again = svc_a.export_study('s_ci', study_id=study_id)
    assert again['zip_bytes'] == after['zip_bytes']
