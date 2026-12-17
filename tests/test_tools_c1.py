import json
from pathlib import Path

import duckdb
import pytest

from finance_lab.evidence import (
    create_study,
    make_scoped_claim_id,
    register_claim,
    trace_claim_to_sources,
    verify_claim,
)
from finance_lab.samples import load_sample
from finance_lab.storage import import_snapshot
from finance_lab.tools import ALLOWED_TOOLS, ToolRunner, TransientToolError, get_tool_schemas


def _setup_study(tmp_path, sample_key: str = 'demo', session_id: str = 'sess_c1'):
    db = tmp_path / f'{sample_key}_c1.duckdb'
    blob, _, meta = load_sample(sample_key)
    snap = import_snapshot(db, blob, meta, sample_key=sample_key, owner_session=session_id)
    sid = snap['snapshot_id']
    study_id = create_study(db, session_id=session_id, question=f'{sample_key} 受控研究', snapshot_id=sid)
    return db, sid, study_id


def test_c1_tools_determinism_offline_without_model(tmp_path):
    db, sid, study_1 = _setup_study(tmp_path, 'demo', 'sess_c1')
    study_2 = create_study(db, session_id='sess_c1', question='复现对比研究', snapshot_id=sid)

    r1 = ToolRunner(db, study_id=study_1, session_id='sess_c1', snapshot_id=sid, chart_dir=tmp_path / 'charts_1')
    r2 = ToolRunner(db, study_id=study_2, session_id='sess_c1', snapshot_id=sid, chart_dir=tmp_path / 'charts_2')

    ins1 = r1.call('inspect_dataset', {})
    ins2 = r2.call('inspect_dataset', {})
    assert ins1['ok'] and ins2['ok']
    assert ins1['coverage']['years'] == ins2['coverage']['years'] == [2022, 2023, 2024]
    assert ins1['field_missing_rates'] == ins2['field_missing_rates']

    desc1 = r1.call('describe', {'year': 2023, 'industry': '制造业', 'metric': 'ar_minus_revenue_growth_pp'})
    desc2 = r2.call('describe', {'year': 2023, 'industry': '制造业', 'metric': 'ar_minus_revenue_growth_pp'})
    assert desc1['ok'] and desc1['stats'] == desc2['stats'] and desc1['values'] == desc2['values']

    q_prev = r1.call('query_data', {'year': 2023, 'industry': '制造业', 'fields': ['ar', 'revenue'], 'limit': 2})
    assert q_prev['ok'] and q_prev['total_rows'] == 6 and q_prev['returned_rows'] == 2 and q_prev['truncated'] is True

    gc1 = r1.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0})
    gc2 = r2.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0})
    assert gc1['ok'] and gc2['ok']
    assert gc1['result']['id'] == gc2['result']['id'] == 'ea6adbd58d620bf1'
    assert gc1['result']['groups'] == gc2['result']['groups']

    p1 = r1.call('plot', {'result_id': gc1['result_id'], 'chart_type': 'group_rate_bar'})
    p2 = r2.call('plot', {'result_id': gc2['result_id'], 'chart_type': 'group_rate_bar'})
    assert p1['ok'] and p2['ok']
    assert p1['table_sha256'] == p2['table_sha256']
    # Table rows come strictly from persisted results; SVG binds deterministic content
    assert p1['table_rows'] == p2['table_rows']
    assert Path(p1['chart_path']).exists() and Path(p1['table_path']).exists()

    # Same runner plotting identical result+type is deterministic down to svg_sha256
    p1_dup = ToolRunner(db, study_id=study_1, session_id='sess_c1', snapshot_id=sid).call(
        'plot', {'result_id': gc1['result_id'], 'chart_type': 'group_rate_bar'}
    )
    assert p1_dup['svg_sha256'] == p1['svg_sha256']
    assert p1_dup['table_sha256'] == p1['table_sha256']


def test_c1_security_boundaries_disallowed_tools_params_and_cross_session(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid)

    for bad_tool, bad_params in (
        ('web_fetch', {'url': 'https://example.com'}),
        ('read_file', {'path': '/etc/passwd'}),
        ('run_sql', {'sql': 'SELECT * FROM financials'}),
        ('exec_python', {'code': 'import os'}),
    ):
        res = runner.call(bad_tool, bad_params)
        assert res['ok'] is False and res['error_code'] == 'disallowed_tool'

    # Allowed tool with disallowed SQL/path keys or cross-session/wrong snapshot
    for bad_params, expected_code in (
        ({'year': 2023, 'industry': '制造业', 'sql': 'DROP TABLE financials'}, 'disallowed_param'),
        ({'year': 2023, 'industry': '制造业', 'nested': {'file_path': '/etc/passwd'}}, 'disallowed_param'),
        ({'snapshot_id': 'SNAP_FAKE'}, 'snapshot_mismatch'),
        ({'session_id': 'sess_other'}, 'cross_session_forbidden'),
        ({'year': 2023, 'industry': '制造业', 'limit': 999}, 'invalid_params'),
    ):
        tool = 'inspect_dataset' if set(bad_params) <= {'snapshot_id', 'session_id'} else 'query_data'
        res = runner.call(tool, bad_params)
        assert res['ok'] is False and res['error_code'] == expected_code

    # Other session cannot initialize a ToolRunner on sess_c1's study
    with pytest.raises(PermissionError):
        ToolRunner(db, study_id=study_id, session_id='sess_other', snapshot_id=sid)

    # All rejections were audited in calls table with zero plans/results created
    with duckdb.connect(str(db), read_only=True) as con:
        audit_cnt = con.execute('SELECT COUNT(*) FROM calls WHERE error IS NOT NULL').fetchone()[0]
        plan_cnt = con.execute('SELECT COUNT(*) FROM plans').fetchone()[0]
        res_cnt = con.execute('SELECT COUNT(*) FROM results').fetchone()[0]
    assert audit_cnt >= 9 and plan_cnt == 0 and res_cnt == 0


def test_c1_budget_retry_cache_and_cancel(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')

    attempts_seen: list[int] = []

    def flaky_once(tool_name: str, _params: dict, attempt: int):
        if tool_name == 'describe':
            attempts_seen.append(attempt)
            if attempt == 0:
                raise TransientToolError('临时抖动')

    runner = ToolRunner(
        db,
        study_id=study_id,
        session_id='sess_c1',
        snapshot_id=sid,
        max_calls=4,
        max_retries=1,
        fault_injector=flaky_once,
    )

    # 1. Transient error on attempt 0 -> automatically retries once and succeeds (consumes 2 budget units)
    res1 = runner.call('describe', {'year': 2023, 'industry': '制造业', 'metric': 'roa'})
    assert res1['ok'] is True and res1['retry_no'] == 1
    assert attempts_seen == [0, 1]
    assert runner.budget_status()['used_calls'] == 2
    assert runner.budget_status()['retry_count'] == 1

    # 2. Identical call hits cache (does NOT consume budget or increment retry_count)
    res1_cached = runner.call('describe', {'year': 2023, 'industry': '制造业', 'metric': 'roa'})
    assert res1_cached['ok'] is True and res1_cached['cached'] is True and res1_cached['duplicate_reused'] is True
    assert runner.budget_status()['used_calls'] == 2

    # 3. Persistent failure is not cached and exhausts remaining budget (max_calls=4)
    def always_fail(_tool: str, _params: dict, _attempt: int):
        raise TransientToolError('持续超时')

    runner2 = ToolRunner(
        db,
        study_id=study_id,
        session_id='sess_c1',
        snapshot_id=sid,
        max_calls=2,
        max_retries=1,
        fault_injector=always_fail,
    )
    failed = runner2.call('inspect_dataset', {})
    assert failed['ok'] is False and failed['error_code'] == 'transient_error'
    assert runner2.budget_status()['used_calls'] == 2
    exhausted = runner2.call('inspect_dataset', {})
    assert exhausted['ok'] is False and exhausted['status'] == 'budget_exhausted'

    # 4. Cancelled runner refuses new calls immediately
    runner.cancel('用户手动停止')
    aborted = runner.call('inspect_dataset', {})
    assert aborted['ok'] is False and aborted['status'] == 'cancelled'


def test_c1_group_compare_compare_results_plot_and_empty_group(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid, chart_dir=tmp_path / 'charts')

    base = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0})
    assert base['ok'] is True and base['empty_group'] is False

    follow = runner.call(
        'group_compare',
        {
            'year': 2023,
            'industry': '制造业',
            'op': 'ge',
            'threshold_pp': 10,
            'parent_plan_id': base['plan_id'],
            'is_primary': False,
        },
    )
    assert follow['ok'] is True
    assert [m['name'] for m in follow['moved_companies']] == ['丙']

    comp = runner.call(
        'compare_results',
        {'base_result_id': base['result_id'], 'compare_result_id': follow['result_id']},
    )
    assert comp['ok'] is True
    assert [m['name'] for m in comp['moved_companies']] == ['丙']
    assert comp['diff_disappeared'] is True

    for ctype in ('company_scatter', 'sensitivity_compare'):
        params = {'result_id': base['result_id'], 'chart_type': ctype}
        if ctype == 'sensitivity_compare':
            params['compare_result_id'] = follow['result_id']
        plt = runner.call('plot', params)
        assert plt['ok'] is True
        assert Path(plt['chart_path']).exists()
        assert '<svg' in plt['svg'] and '</svg>' in plt['svg']

    with duckdb.connect(str(db), read_only=True) as con:
        chart_path_db = con.execute('SELECT chart_path FROM results WHERE result_id = ?', [base['result_id']]).fetchone()[0]
    assert chart_path_db is not None and chart_path_db.endswith('.svg')

    # Empty group on annual sample (threshold 170) reports empty_group=True and does not coerce rate to 0
    db_a, sid_a, study_a = _setup_study(tmp_path, 'annual', 'sess_c1')
    runner_a = ToolRunner(db_a, study_id=study_a, session_id='sess_c1', snapshot_id=sid_a)
    empty_res = runner_a.call('group_compare', {'year': 2023, 'industry': '白酒样本', 'op': 'ge', 'threshold_pp': 170})
    assert empty_res['ok'] is True and empty_res['empty_group'] is True
    assert empty_res['result']['groups'][0]['rate'] is None
    assert empty_res['group_diff_pp'] is None
    assert empty_res['modification_hints']


def test_c1_construct_variable_safety_and_precision(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid)

    # 1. sub(yoy(ar), yoy(revenue)) matches ar_minus_revenue_growth_pp exactly
    expr_gap = {
        'op': 'sub',
        'left': {'op': 'yoy', 'arg': {'op': 'field', 'field': 'ar'}},
        'right': {'op': 'yoy', 'arg': {'op': 'field', 'field': 'revenue'}},
    }
    res_gap = runner.call(
        'construct_variable',
        {'year': 2023, 'industry': '制造业', 'role': 'group', 'name': 'custom_gap', 'expr': expr_gap},
    )
    assert res_gap['ok'] is True and res_gap['unit'] == 'pp'
    assert [v['value'] for v in res_gap['values']] == [20.0, 15.0, 5.0, 0.0, -5.0, -10.0]

    # 2. Lookahead leakage blocked for role='group' (lag=-1 -> t+1)
    res_leak = runner.call(
        'construct_variable',
        {
            'year': 2023,
            'industry': '制造业',
            'role': 'group',
            'expr': {'op': 'lag', 'k': -1, 'arg': {'op': 'field', 'field': 'profit'}},
        },
    )
    assert res_leak['ok'] is False and res_leak['error_code'] == 'lookahead_leakage'

    # Lookahead is allowed for role='outcome'
    res_outcome = runner.call(
        'construct_variable',
        {
            'year': 2023,
            'industry': '制造业',
            'role': 'outcome',
            'expr': {'op': 'lag', 'k': -1, 'arg': {'op': 'field', 'field': 'profit'}},
        },
    )
    assert res_outcome['ok'] is True and res_outcome['unit'] == 'yuan'

    # 3. Unit mismatch blocked (yuan - pct)
    res_unit = runner.call(
        'construct_variable',
        {
            'year': 2023,
            'industry': '制造业',
            'role': 'group',
            'expr': {
                'op': 'sub',
                'left': {'op': 'field', 'field': 'ar'},
                'right': {'op': 'yoy', 'arg': {'op': 'field', 'field': 'revenue'}},
            },
        },
    )
    assert res_unit['ok'] is False and res_unit['error_code'] == 'unit_mismatch'

    # 4. Depth limit enforced
    deep = {'op': 'field', 'field': 'revenue'}
    for _ in range(5):
        deep = {'op': 'lag', 'k': 0, 'arg': deep}
    res_deep = runner.call(
        'construct_variable',
        {'year': 2023, 'industry': '制造业', 'role': 'group', 'expr': deep},
    )
    assert res_deep['ok'] is False and res_deep['error_code'] == 'expression_too_deep'

    # 5. Cyclic AST rejected cleanly without RecursionError
    cyclic: dict = {'op': 'lag', 'k': 1}
    cyclic['arg'] = cyclic
    res_cycle = runner.call(
        'construct_variable',
        {'year': 2023, 'industry': '制造业', 'role': 'group', 'expr': cyclic},
    )
    assert res_cycle['ok'] is False and res_cycle['error_code'] == 'expression_cycle'

    # 6. 3-year consecutive growth on 3-year panel returns structured missing_years
    res_3y = runner.call(
        'construct_variable',
        {
            'year': 2023,
            'industry': '制造业',
            'role': 'group',
            'expr': {'op': 'consecutive_growth', 'field': 'revenue', 'years': 3},
        },
    )
    assert res_3y['ok'] is False and res_3y['error_code'] == 'missing_years'
    assert res_3y['missing_years'] == [2020, 2021]


def test_scoped_claim_id_supports_per_study_k01_display(tmp_path):
    db, sid, study_1 = _setup_study(tmp_path, 'demo', 'sess_c1')
    study_2 = create_study(db, session_id='sess_c1', question='第二份独立研究', snapshot_id=sid)

    r1 = ToolRunner(db, study_id=study_1, session_id='sess_c1', snapshot_id=sid).call(
        'group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0}
    )
    r2 = ToolRunner(db, study_id=study_2, session_id='sess_c1', snapshot_id=sid).call(
        'group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0}
    )

    cid_1 = make_scoped_claim_id(study_1, 'K01')
    cid_2 = make_scoped_claim_id(study_2, 'K01')
    assert cid_1 != cid_2

    v1 = register_claim(
        db,
        {
            'claim_id': cid_1,
            'kind': 'group_comparison',
            'result_id': r1['result_id'],
            'left': 'observed.down_rate',
            'right': 'control.down_rate',
            'direction': 'higher',
            'unit': 'percentage_point',
        },
        session_id='sess_c1',
    )
    v2 = register_claim(
        db,
        {
            'claim_id': cid_2,
            'kind': 'group_comparison',
            'result_id': r2['result_id'],
            'left': 'observed.down_rate',
            'right': 'control.down_rate',
            'direction': 'higher',
            'unit': 'percentage_point',
        },
        session_id='sess_c1',
    )
    assert v1['ok'] and v2['ok']
    assert trace_claim_to_sources(db, cid_1, session_id='sess_c1')['results'][0]['result_id'] == r1['result_id']
    assert trace_claim_to_sources(db, cid_2, session_id='sess_c1')['results'][0]['result_id'] == r2['result_id']


def test_c1_tampered_group_diff_pp_rejected_by_compare_and_verify(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid)

    r_base = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0})
    r_follow = runner.call(
        'group_compare',
        {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 10, 'parent_plan_id': r_base['plan_id']},
    )
    assert r_base['ok'] and r_follow['ok']

    # Tamper only group_diff_pp in member_summary_json (0 -> -88)
    with duckdb.connect(str(db)) as con:
        raw = con.execute(
            'SELECT member_summary_json FROM results WHERE result_id = ?',
            [r_follow['result_id']],
        ).fetchone()[0]
        payload = json.loads(raw)
        payload['group_diff_pp'] = -88
        con.execute(
            'UPDATE results SET member_summary_json = ? WHERE result_id = ?',
            [json.dumps(payload, ensure_ascii=False), r_follow['result_id']],
        )

    comp = runner.call(
        'compare_results',
        {'base_result_id': r_base['result_id'], 'compare_result_id': r_follow['result_id']},
    )
    assert comp['ok'] is False

    verdict = verify_claim(
        db,
        {
            'claim_id': 'K_TAMPER_DIFF',
            'kind': 'group_comparison',
            'result_id': r_follow['result_id'],
            'left': 'observed.down_rate',
            'right': 'control.down_rate',
            'direction': 'equal',
            'unit': 'percentage_point',
        },
        session_id='sess_c1',
    )
    assert verdict['ok'] is False and 'group_diff_pp' in verdict['failed_fields']


def test_c1_timeout_rollback_and_request_id_retry_binding(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(
        db,
        study_id=study_id,
        session_id='sess_c1',
        snapshot_id=sid,
        timeout_sec=0.000001,
        max_retries=1,
    )
    res = runner.call('group_compare', {'year': 2023, 'industry': '制造业'})
    assert res['ok'] is False and res['error_code'] == 'timeout'
    assert runner.retry_count == 1
    req_id = res['request_id']

    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute('SELECT COUNT(*) FROM plans').fetchone()[0] == 0
        assert con.execute('SELECT COUNT(*) FROM members').fetchone()[0] == 0
        assert con.execute('SELECT COUNT(*) FROM results').fetchone()[0] == 0
        call_rows = con.execute(
            'SELECT retry_no, input_summary, error FROM calls ORDER BY retry_no ASC'
        ).fetchall()
    assert len(call_rows) == 2
    assert [r[0] for r in call_rows] == [0, 1]
    assert all(f'req={req_id}' in r[1] and r[2] and r[2].startswith('timeout:') for r in call_rows)


def test_c1_group_compare_rejects_typo_and_conflicting_params(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid)

    typo = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'threshold_pct': 10})
    assert typo['ok'] is False and typo['error_code'] == 'invalid_params'

    conflict = runner.call(
        'group_compare',
        {
            'plan': {
                'task': 'compare',
                'year': 2023,
                'industry': '制造业',
                'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
                'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
                'summary': 'event_rate',
            },
            'threshold_pp': 10,
        },
    )
    assert conflict['ok'] is False and conflict['error_code'] == 'invalid_params'

    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute('SELECT COUNT(*) FROM results').fetchone()[0] == 0


def test_c1_after_restart_restores_parent_moved_companies_or_fails_explicitly(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner1 = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid)
    base = runner1.call('group_compare', {'year': 2023, 'industry': '制造业'})
    assert base['ok'] is True

    # New runner simulates process restart without in-memory execution cache
    runner2 = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid)
    follow = runner2.call(
        'group_compare',
        {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 10, 'parent_plan_id': base['plan_id']},
    )
    assert follow['ok'] is True
    assert [m['name'] for m in follow['moved_companies']] == ['丙']

    delta = runner2.call(
        'compare_results',
        {'base_result_id': base['result_id'], 'compare_result_id': follow['result_id']},
    )
    assert delta['ok'] is True and follow['moved_companies'] == delta['moved_companies']

    missing_parent = runner2.call(
        'group_compare',
        {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 10, 'parent_plan_id': 'PL_NOT_EXISTS'},
    )
    assert missing_parent['ok'] is False and missing_parent['error_code'] == 'invalid_params'


def test_c1_independent_chart_files_do_not_overwrite(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid, chart_dir=tmp_path / 'figs')

    r0 = runner.call('group_compare', {'year': 2023, 'industry': '制造业'})
    r10 = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 10})
    r5 = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 5})

    p1 = runner.call(
        'plot',
        {'chart_type': 'sensitivity_compare', 'result_id': r0['result_id'], 'compare_result_id': r10['result_id']},
    )
    p2 = runner.call(
        'plot',
        {'chart_type': 'sensitivity_compare', 'result_id': r0['result_id'], 'compare_result_id': r5['result_id']},
    )
    assert p1['ok'] and p2['ok']
    assert p1['chart_path'] != p2['chart_path']
    assert p1['table_path'] != p2['table_path']
    assert Path(p1['chart_path']).read_text(encoding='utf-8') == p1['svg']
    assert json.loads(Path(p1['table_path']).read_text(encoding='utf-8')) == p1['table_rows']
    assert Path(p2['chart_path']).read_text(encoding='utf-8') == p2['svg']
    assert json.loads(Path(p2['table_path']).read_text(encoding='utf-8')) == p2['table_rows']


def test_c1_compare_results_estimand_comparability_guard(tmp_path):
    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid, max_calls=20)

    base = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0})
    r10 = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 10})
    r200 = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 200})
    r_mean = runner.call(
        'group_compare',
        {
            'year': 2023,
            'industry': '制造业',
            'op': 'gt',
            'threshold_pp': 0,
            'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'change_magnitude'},
            'summary': 'mean_diff',
        },
    )
    r_up = runner.call(
        'group_compare',
        {
            'year': 2023,
            'industry': '制造业',
            'op': 'gt',
            'threshold_pp': 0,
            'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'increase'},
            'summary': 'event_rate',
        },
    )
    r_nm = runner.call(
        'group_compare',
        {
            'year': 2023,
            'industry': '制造业',
            'op': 'gt',
            'threshold_pp': 0,
            'outcome': {'metric': 'net_margin', 'horizon': 1, 'event': 'decrease'},
            'summary': 'event_rate',
        },
    )
    assert all(res['ok'] for res in (base, r10, r200, r_mean, r_up, r_nm))

    # 1. Same estimand, threshold 10 -> comparable and diff disappeared
    c10 = runner.call('compare_results', {'base_result_id': base['result_id'], 'compare_result_id': r10['result_id']})
    assert c10['ok'] and c10['comparable'] is True and c10['comparability_reason'] is None
    assert c10['diff_disappeared'] is True and c10['direction_reversed'] is False
    assert c10['group_diff_change_pp'] == pytest.approx(-100 / 3)

    # 2. Same estimand, threshold 200 -> empty group preserves None without reversal/disappearance
    c200 = runner.call('compare_results', {'base_result_id': base['result_id'], 'compare_result_id': r200['result_id']})
    assert c200['ok'] and c200['comparable'] is True
    assert c200['group_diff_change_pp'] is None
    assert c200['direction_reversed'] is False and c200['diff_disappeared'] is False

    # 3. Down rate vs mean_diff magnitude -> not comparable, no false reversal
    c_mean = runner.call(
        'compare_results',
        {'base_result_id': base['result_id'], 'compare_result_id': r_mean['result_id']},
    )
    assert c_mean['ok'] and c_mean['comparable'] is False and c_mean['comparability_reason']
    diff_fields_mean = {d['field'] for d in c_mean['estimand_differences']}
    assert {'outcome.event', 'summary'} <= diff_fields_mean
    assert c_mean['group_diff_change_pp'] is None
    assert c_mean['direction_reversed'] is False and c_mean['diff_disappeared'] is False
    assert c_mean['base_group_diff_pp'] == pytest.approx(100 / 3)
    assert c_mean['compare_group_diff_pp'] is not None

    # 4. Down rate vs up rate -> not comparable, no false disappearance
    c_up = runner.call('compare_results', {'base_result_id': base['result_id'], 'compare_result_id': r_up['result_id']})
    assert c_up['ok'] and c_up['comparable'] is False
    assert {d['field'] for d in c_up['estimand_differences']} == {'outcome.event'}
    assert c_up['group_diff_change_pp'] is None
    assert c_up['direction_reversed'] is False and c_up['diff_disappeared'] is False

    # 5. ROA vs net_margin -> not comparable
    c_nm = runner.call('compare_results', {'base_result_id': base['result_id'], 'compare_result_id': r_nm['result_id']})
    assert c_nm['ok'] and c_nm['comparable'] is False
    assert {d['field'] for d in c_nm['estimand_differences']} == {'outcome.metric'}
    assert c_nm['group_diff_change_pp'] is None
    assert c_nm['direction_reversed'] is False and c_nm['diff_disappeared'] is False

    # 6. Screen vs compare -> valid screen result is not flagged as tampered, cleanly marked incomparable by task
    r_screen = runner.call('group_compare', {'task': 'screen', 'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0})
    assert r_screen['ok']
    c_scr = runner.call(
        'compare_results',
        {'base_result_id': base['result_id'], 'compare_result_id': r_screen['result_id']},
    )
    assert c_scr['ok'] and c_scr['comparable'] is False
    assert 'task' in {d['field'] for d in c_scr['estimand_differences']}
    assert c_scr['group_diff_change_pp'] is None
    assert c_scr['direction_reversed'] is False and c_scr['diff_disappeared'] is False


def test_c1_tool_schemas_and_exact_zero_gap_flags(tmp_path):
    schemas = get_tool_schemas()
    assert set(schemas) == set(ALLOWED_TOOLS)
    assert schemas['group_compare']['allowed_params'] == ['plan', 'exclude_codes']
    assert 'sample' not in schemas['group_compare']['canonical_format']
    assert 'sample' in schemas['group_compare']['canonical_format']['plan']

    db, sid, study_id = _setup_study(tmp_path, 'demo', 'sess_c1')
    runner = ToolRunner(db, study_id=study_id, session_id='sess_c1', snapshot_id=sid)

    # Zero baseline (ge 10 -> 1/2 vs 2/4 = 0pp), followed by zero comparison (ge 11 -> 1/2 vs 2/4 = 0pp) and nonzero (gt 0 -> +33.33pp)
    r_z1 = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'ge', 'threshold_pp': 10})
    r_z2 = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 10})
    r_pos = runner.call('group_compare', {'year': 2023, 'industry': '制造业', 'op': 'gt', 'threshold_pp': 0})
    assert r_z1['ok'] and r_z2['ok'] and r_pos['ok']

    both_zero = runner.call(
        'compare_results',
        {'base_result_id': r_z1['result_id'], 'compare_result_id': r_z2['result_id']},
    )
    assert both_zero['ok'] and both_zero['base_is_zero'] is True and both_zero['compare_is_zero'] is True
    assert both_zero['both_zero'] is True and both_zero['diff_emerged'] is False
    assert both_zero['compare_direction'] == 'zero'

    emerged = runner.call(
        'compare_results',
        {'base_result_id': r_z1['result_id'], 'compare_result_id': r_pos['result_id']},
    )
    assert emerged['ok'] and emerged['base_is_zero'] is True and emerged['compare_is_zero'] is False
    assert emerged['diff_emerged'] is True and emerged['both_zero'] is False
    assert emerged['compare_direction'] == 'positive'
