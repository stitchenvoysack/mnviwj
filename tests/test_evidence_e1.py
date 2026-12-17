import json

import duckdb
import pytest

from finance_lab.evidence import (
    create_study,
    get_result_record,
    register_claim,
    register_execution,
    trace_claim_to_sources,
    verify_claim,
)
from finance_lab.intent import interpret_question
from finance_lab.query import execute_confirmed_plan
from finance_lab.samples import load_sample
from finance_lab.storage import apply_crosscheck_verification, get_snapshot_coverage, import_snapshot


def _prepare_demo_executions(tmp_path):
    db = tmp_path / 'evidence.duckdb'
    blob, _, meta = load_sample('demo')
    snap = import_snapshot(db, blob, meta, sample_key='demo', owner_session='sess_a')
    sid = snap['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='sess_a')
    study_id = create_study(
        db,
        session_id='sess_a',
        question='应收比营收涨得快，次年盈利能力是否更容易下降？',
        snapshot_id=sid,
    )

    q1 = interpret_question('制造业里，应收账款比营收涨得快的公司，第二年盈利能力更容易下降吗？', ctx)
    ex1 = execute_confirmed_plan(q1, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='sess_a')
    reg1 = register_execution(db, study_id=study_id, session_id='sess_a', execution=ex1, round_no=1, is_primary=True)

    q2 = interpret_question('至少快十个百分点呢？', ctx, parent_plan=ex1['plan'], parent_plan_id=ex1['result']['id'])
    ex2 = execute_confirmed_plan(
        q2, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='sess_a', parent_execution=ex1
    )
    reg2 = register_execution(
        db, study_id=study_id, session_id='sess_a', execution=ex2, parent_plan_id=reg1['plan_id'], round_no=2, is_primary=False
    )
    return db, sid, study_id, reg1['result_id'], reg2['result_id']


def test_claim_verification_and_swapped_result_rejection(tmp_path):
    db, _, _, r01, r02 = _prepare_demo_executions(tmp_path)

    # K01 bound to R01 (2/3 vs 1/3) passes
    k01 = {
        'claim_id': 'K01',
        'kind': 'group_comparison',
        'result_id': r01,
        'left': 'observed.down_rate',
        'right': 'control.down_rate',
        'direction': 'higher',
        'unit': 'percentage_point',
    }
    res_ok = register_claim(db, k01, session_id='sess_a')
    assert res_ok['ok'] is True and res_ok['verify_status'] == 'verified'
    assert res_ok['recomputed']['diff_pp'] == pytest.approx(100 / 3)

    # Replacing R01 with R02 (1/2 vs 2/4 = 50% vs 50%) must fail direction check
    k01_swapped = {**k01, 'result_id': r02}
    res_swapped = register_claim(db, k01_swapped, session_id='sess_a')
    assert res_swapped['ok'] is False and res_swapped['verify_status'] == 'rejected'
    assert res_swapped['error_code'] == 'direction_mismatch'
    assert 'direction' in res_swapped['failed_fields']

    # Unknown result_id rejected
    res_unknown = register_claim(db, {**k01, 'claim_id': 'K_UNK', 'result_id': 'R_NOT_EXISTS'}, session_id='sess_a')
    assert res_unknown['ok'] is False
    assert res_unknown['error_code'] == 'unknown_result_id'
    assert 'result_id' in res_unknown['failed_fields']

    # Cross-plan comparison linking R01 & R02 passes and confirms 丙 moved
    k_cross = {
        'claim_id': 'K_CROSS',
        'kind': 'cross_plan_comparison',
        'result_id': r01,
        'compare_result_id': r02,
        'expected_moved': ['丙'],
    }
    res_cross = register_claim(db, k_cross, session_id='sess_a')
    assert res_cross['ok'] is True and res_cross['recomputed']['moved_names'] == ['丙']


def test_tampered_denominator_and_members_and_cross_session_blocked(tmp_path):
    db, _, _, r01, _ = _prepare_demo_executions(tmp_path)

    # Cross-session read and claim blocked
    with pytest.raises(PermissionError):
        get_result_record(db, r01, session_id='sess_b')

    cross_claim = verify_claim(
        db,
        {
            'claim_id': 'K_CROSS_SESS',
            'kind': 'group_comparison',
            'result_id': r01,
            'left': 'observed.down_rate',
            'right': 'control.down_rate',
            'direction': 'higher',
            'unit': 'percentage_point',
        },
        session_id='sess_b',
    )
    assert cross_claim['ok'] is False
    assert cross_claim['error_code'] == 'cross_session_forbidden'

    # Tamper denominator in results.member_summary_json
    with duckdb.connect(str(db)) as con:
        raw_json = con.execute('SELECT member_summary_json FROM results WHERE result_id = ?', [r01]).fetchone()[0]
        tampered = json.loads(raw_json)
        tampered['groups'][0]['n'] = 99
        con.execute(
            'UPDATE results SET member_summary_json = ? WHERE result_id = ?',
            [json.dumps(tampered, ensure_ascii=False), r01],
        )

    tamper_den = register_claim(
        db,
        {
            'claim_id': 'K_TAMPER_DEN',
            'kind': 'group_comparison',
            'result_id': r01,
            'left': 'observed.down_rate',
            'right': 'control.down_rate',
            'direction': 'higher',
            'unit': 'percentage_point',
        },
        session_id='sess_a',
    )
    assert tamper_den['ok'] is False
    assert 'denominator' in tamper_den['failed_fields']


def test_tampered_members_table_detected(tmp_path):
    db, _, _, r01, _ = _prepare_demo_executions(tmp_path)

    with duckdb.connect(str(db)) as con:
        con.execute("UPDATE members SET group_name = 'control' WHERE company_id = 'SIM:001'")

    verdict = verify_claim(
        db,
        {
            'claim_id': 'K_TAMPER_MEM',
            'kind': 'group_rate',
            'result_id': r01,
            'group': 'observed',
            'down': 2,
            'n': 3,
        },
        session_id='sess_a',
    )
    assert verdict['ok'] is False
    assert 'members' in verdict['failed_fields']


def test_empty_group_and_disallowed_wording_blocked(tmp_path):
    db = tmp_path / 'annual_e1.duckdb'
    blob, _, meta = load_sample('annual')
    snap = import_snapshot(db, blob, meta, sample_key='annual', owner_session='sess_a')
    sid = snap['snapshot_id']
    apply_crosscheck_verification(db, sid, 'docs/annual_crosscheck.json', session_id='sess_a')
    ctx = get_snapshot_coverage(db, sid, session_id='sess_a')
    study_id = create_study(db, session_id='sess_a', question='白酒样本对比', snapshot_id=sid)

    q_empty = interpret_question('2023年白酒样本中，应收增速减营收增速至少170个百分点的企业，次年ROA更容易下降吗？', ctx)
    ex_empty = execute_confirmed_plan(q_empty, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='sess_a')
    reg_empty = register_execution(db, study_id=study_id, session_id='sess_a', execution=ex_empty, round_no=1)

    empty_claim = register_claim(
        db,
        {
            'claim_id': 'K_EMPTY',
            'kind': 'group_comparison',
            'result_id': reg_empty['result_id'],
            'left': 'observed.down_rate',
            'right': 'control.down_rate',
            'direction': 'higher',
            'unit': 'percentage_point',
        },
        session_id='sess_a',
    )
    assert empty_claim['ok'] is False
    assert empty_claim['error_code'] == 'empty_group'

    # Normal annual execution for wording check + source tracing
    q_norm = interpret_question('2023年白酒样本中，应收增速减营收增速大于0个百分点的企业，次年ROA更容易下降吗？', ctx)
    ex_norm = execute_confirmed_plan(q_norm, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='sess_a')
    reg_norm = register_execution(db, study_id=study_id, session_id='sess_a', execution=ex_norm, round_no=2, is_primary=False)

    for bad_text in ('观察组盈利显著高于对照组', '应收增长导致次年ROA下降'):
        bad_wording = verify_claim(
            db,
            {
                'claim_id': 'K_WORDING',
                'kind': 'group_comparison',
                'result_id': reg_norm['result_id'],
                'left': 'observed.down_rate',
                'right': 'control.down_rate',
                'direction': 'lower',
                'unit': 'percentage_point',
                'statement_text': bad_text,
            },
            session_id='sess_a',
        )
        assert bad_wording['ok'] is False
        assert bad_wording['error_code'] == 'disallowed_wording'

    good_annual = register_claim(
        db,
        {
            'claim_id': 'K_ANNUAL_OK',
            'kind': 'group_comparison',
            'result_id': reg_norm['result_id'],
            'left': 'observed.down_rate',
            'right': 'control.down_rate',
            'direction': 'lower',
            'unit': 'percentage_point',
        },
        session_id='sess_a',
    )
    assert good_annual['ok'] is True

    traced = trace_claim_to_sources(db, 'K_ANNUAL_OK', session_id='sess_a')
    obs_codes = [m['code'] for m in traced['results'][0]['observed_members']]
    ctrl_codes = [m['code'] for m in traced['results'][0]['control_members']]
    assert obs_codes == ['600519']
    assert ctrl_codes == ['600809']
    moutai_prov_2023 = {
        p['field']: p for p in traced['results'][0]['observed_members'][0]['provenance'] if p['year'] == 2023
    }
    assert moutai_prov_2023['ar']['pages'] == '59–60'
    assert moutai_prov_2023['ar']['verify_status'] == 'verified'


def test_e1_semantics_ownership_and_session_preservation(tmp_path):
    db, sid, study_id, r01, _ = _prepare_demo_executions(tmp_path)
    ctx = get_snapshot_coverage(db, sid, session_id='sess_a')

    # 1. Session A registers K01; Session B trying same claim_id cannot overwrite or delete A's claim_refs
    k01 = {
        'claim_id': 'K01',
        'kind': 'group_comparison',
        'result_id': r01,
        'left': 'observed.down_rate',
        'right': 'control.down_rate',
        'direction': 'higher',
        'unit': 'percentage_point',
    }
    assert register_claim(db, k01, session_id='sess_a')['ok'] is True
    before = trace_claim_to_sources(db, 'K01', session_id='sess_a')

    b_attempt = register_claim(db, k01, session_id='sess_b')
    assert b_attempt['ok'] is False and b_attempt['error_code'] == 'cross_session_forbidden'
    assert trace_claim_to_sources(db, 'K01', session_id='sess_a') == before

    # 2. Reverse left/right renders actual labels; same group or invalid unit is rejected
    rev = verify_claim(
        db,
        {
            'claim_id': 'K_REV',
            'kind': 'group_comparison',
            'result_id': r01,
            'left': 'control.down_rate',
            'right': 'observed.down_rate',
            'direction': 'lower',
            'unit': 'percentage_point',
        },
        session_id='sess_a',
    )
    assert rev['ok'] is True and '对照组下降 1/3' in rev['rendered_text']

    same_grp = verify_claim(
        db,
        {
            'claim_id': 'K_SAME_GRP',
            'kind': 'group_comparison',
            'result_id': r01,
            'left': 'observed.down_rate',
            'right': 'observed.down_rate',
            'direction': 'equal',
            'unit': 'percentage_point',
        },
        session_id='sess_a',
    )
    assert same_grp['ok'] is False and same_grp['error_code'] == 'same_group_comparison'

    bad_unit = verify_claim(db, {**k01, 'unit': 'yuan'}, session_id='sess_a')
    assert bad_unit['ok'] is False and bad_unit['error_code'] == 'unit_mismatch'

    # 3. Cross-plan comparison cannot cite the same result_id twice
    same_cross = verify_claim(
        db,
        {'claim_id': 'K_SELF', 'kind': 'cross_plan_comparison', 'result_id': r01, 'compare_result_id': r01},
        session_id='sess_a',
    )
    assert same_cross['ok'] is False and same_cross['error_code'] == 'same_result_comparison'

    # 4. Increase outcome event cannot be certified as down_rate
    q_base = interpret_question('制造业里，应收账款比营收涨得快的公司，第二年盈利能力更容易下降吗？', ctx)
    q_inc = interpret_question('改看次年ROA更容易上升吗？', ctx, parent_plan=q_base['plan'], parent_plan_id='P01')
    ex_inc = execute_confirmed_plan(q_inc, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='sess_a')
    reg_inc = register_execution(db, study_id=study_id, session_id='sess_a', execution=ex_inc, round_no=3, is_primary=False)

    wrong_ev = verify_claim(db, {**k01, 'result_id': reg_inc['result_id'], 'direction': 'equal'}, session_id='sess_a')
    assert wrong_ev['ok'] is False and wrong_ev['error_code'] == 'event_mismatch'

    right_ev = verify_claim(
        db,
        {
            'claim_id': 'K_INC_OK',
            'kind': 'group_comparison',
            'result_id': reg_inc['result_id'],
            'left': 'observed.up_rate',
            'right': 'control.up_rate',
            'direction': 'equal',
            'unit': 'percentage_point',
        },
        session_id='sess_a',
    )
    assert right_ev['ok'] is True and '观察组上升 1/3' in right_ev['rendered_text']

    # 5. Tampering plans.params_json is caught by plan-call-result binding check
    with duckdb.connect(str(db)) as con:
        plan_id, raw_params = con.execute(
            '''SELECT p.plan_id, p.params_json
               FROM plans p
               JOIN calls c ON c.plan_id = p.plan_id
               JOIN results r ON r.call_id = c.call_id
               WHERE r.result_id = ?''',
            [r01],
        ).fetchone()
        tampered_plan = json.loads(raw_params)
        tampered_plan['group_by']['threshold_pp'] = 100
        con.execute('UPDATE plans SET params_json = ? WHERE plan_id = ?', [json.dumps(tampered_plan), plan_id])

    tampered_verdict = verify_claim(db, k01, session_id='sess_a')
    assert tampered_verdict['ok'] is False and 'plan_params' in tampered_verdict['failed_fields']


def test_same_session_multi_study_and_same_study_claim_id_conflict(tmp_path):
    db, sid, study_1, r01, r02 = _prepare_demo_executions(tmp_path)
    ctx = get_snapshot_coverage(db, sid, session_id='sess_a')

    # Second study in the same session & snapshot
    study_2 = create_study(db, session_id='sess_a', question='另一项同会话研究', snapshot_id=sid)
    assert study_2 != study_1

    q_s2 = interpret_question('制造业里，应收账款比营收涨得快的公司，第二年盈利能力更容易下降吗？', ctx)
    ex_s2 = execute_confirmed_plan(q_s2, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='sess_a')
    reg_s2 = register_execution(db, study_id=study_2, session_id='sess_a', execution=ex_s2, round_no=1, is_primary=True)

    # Study 1 registers K01 on r01
    k01_s1 = {
        'claim_id': 'K01',
        'kind': 'group_comparison',
        'result_id': r01,
        'left': 'observed.down_rate',
        'right': 'control.down_rate',
        'direction': 'higher',
        'unit': 'percentage_point',
    }
    res1 = register_claim(db, k01_s1, session_id='sess_a')
    assert res1['ok'] is True
    before = trace_claim_to_sources(db, 'K01', session_id='sess_a')

    # Study 2 trying to reuse K01 must be rejected without touching K01's original provenance
    k01_s2 = {**k01_s1, 'result_id': reg_s2['result_id']}
    conflict_s2 = register_claim(db, k01_s2, session_id='sess_a')
    assert conflict_s2['ok'] is False
    assert conflict_s2['error_code'] == 'claim_id_conflict'
    assert 'claim_id' in conflict_s2['failed_fields']
    assert trace_claim_to_sources(db, 'K01', session_id='sess_a') == before

    with duckdb.connect(str(db), read_only=True) as con:
        attempt = con.execute(
            '''SELECT verify_status, error_code
               FROM claim_attempts
               WHERE claim_id = 'K01' AND result_id = ?''',
            [reg_s2['result_id']],
        ).fetchone()
    assert attempt == ('rejected', 'claim_id_conflict')

    # Using a distinct claim_id K02 in study 2 succeeds cleanly
    k02_s2 = {**k01_s2, 'claim_id': 'K02'}
    res2 = register_claim(db, k02_s2, session_id='sess_a')
    assert res2['ok'] is True
    assert trace_claim_to_sources(db, 'K01', session_id='sess_a')['results'][0]['result_id'] == r01
    assert trace_claim_to_sources(db, 'K02', session_id='sess_a')['results'][0]['result_id'] == reg_s2['result_id']

    # Idempotent re-registration of exact same K01 in study 1 succeeds cleanly
    idem = register_claim(db, k01_s1, session_id='sess_a')
    assert idem['ok'] is True
    assert trace_claim_to_sources(db, 'K01', session_id='sess_a') == before

    # Reusing K01 inside study 1 on follow-up result r02 (valid direction='equal') is also rejected
    conflict_same_study = register_claim(
        db,
        {**k01_s1, 'result_id': r02, 'direction': 'equal'},
        session_id='sess_a',
    )
    assert conflict_same_study['ok'] is False
    assert conflict_same_study['error_code'] == 'claim_id_conflict'
    assert trace_claim_to_sources(db, 'K01', session_id='sess_a') == before

    # parent_plan_id belonging to another study must be rejected by register_execution
    with duckdb.connect(str(db), read_only=True) as con:
        plan_1_id = con.execute(
            '''SELECT c.plan_id
               FROM results r
               JOIN calls c ON c.call_id = r.call_id
               WHERE r.result_id = ?''',
            [r01],
        ).fetchone()[0]
    with pytest.raises(ValueError, match='不属于当前研究'):
        register_execution(
            db,
            study_id=study_2,
            session_id='sess_a',
            execution=ex_s2,
            parent_plan_id=plan_1_id,
            round_no=2,
            is_primary=False,
        )
