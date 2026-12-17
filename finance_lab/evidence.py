"""E1 read-only evidence registration, claim verification, and source provenance tracing."""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

from .dictionary import DICT_VERSION
from .storage import _authorize_snapshot, _connect, get_field_provenance, init_db, run_db_write
from .tasks import LEGACY_DEFAULT_TASK_VERSIONS, get_task, has_task

_DISALLOWED_WORDING = (
    '显著',
    '统计显著',
    'p<',
    'p <',
    '导致',
    '引起',
    '因果关系',
    '证明因果',
    '因果',
)

_RATE_FIELD_MAP = {
    'observed.down_rate': ('observed', 'decrease'),
    'control.down_rate': ('control', 'decrease'),
    'observed.up_rate': ('observed', 'increase'),
    'control.up_rate': ('control', 'increase'),
}


def _now_ts() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(prefix: str) -> str:
    return f'{prefix}_{uuid.uuid4().hex[:12]}'


def _check_wording(statement_text: str | None) -> list[str]:
    if not statement_text:
        return []
    low = statement_text.lower()
    return [tok for tok in _DISALLOWED_WORDING if tok in low]


def _canonical_params_view(params: dict | None, *, task_version: str | None = None) -> dict:
    """Normalize 0.1 flat params and any registered or unregistered task DSL plans consistently."""
    if not isinstance(params, dict):
        return {}
    raw_task = params.get('task')
    if isinstance(raw_task, str) and raw_task.strip():
        task_id = raw_task.strip()
        if has_task(task_id, version=task_version):
            return get_task(task_id, version=task_version).canonical_params_view(params)
        if task_version is None and has_task(task_id):
            return get_task(task_id).canonical_params_view(params)
        view = {
            'task': task_id,
            'year': int(params['year']) if params.get('year') is not None else None,
            'industry': params.get('industry'),
        }
        known = {'task', 'sample', 'year', 'industry'}
        extra = {k: v for k, v in params.items() if k not in known}
        if extra:
            view['_extra'] = extra
        return view

    if 'group_by' in params:
        return get_task('compare').canonical_params_view(params)

    threshold = params.get('threshold_pp')
    norm_th = float(Fraction(str(threshold))) if threshold is not None else None
    return {
        'task': 'compare',
        'year': int(params['year']) if params.get('year') is not None else None,
        'industry': params.get('industry'),
        'group_by': {
            'metric': 'ar_minus_revenue_growth_pp',
            'op': params.get('op'),
            'threshold_pp': norm_th,
        },
        'outcome': {
            'metric': 'roa',
            'horizon': 1,
            'event': 'decrease',
        },
        'summary': 'event_rate',
    }


def _create_study_in_con(
    con,
    *,
    session_id: str,
    question: str,
    snapshot_id: str,
    dict_version: str = DICT_VERSION,
    model_version: str | None = None,
    prompt_version: str | None = None,
) -> str:
    """Insert a study row on an existing DuckDB connection without managing transactions."""
    if not session_id or not isinstance(session_id, str):
        raise ValueError('必须提供有效的 session_id')
    study_id = _new_id('ST')
    _authorize_snapshot(con, snapshot_id, session_id=session_id)
    con.execute(
        '''INSERT INTO studies(
            study_id, session_id, question, snapshot_id, dict_version,
            model_version, prompt_version, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        [
            study_id,
            session_id,
            question,
            snapshot_id,
            dict_version,
            model_version,
            prompt_version,
            'active',
            _now_ts(),
        ],
    )
    return study_id


def create_study(
    db_path: Path | str,
    *,
    session_id: str,
    question: str,
    snapshot_id: str,
    dict_version: str = DICT_VERSION,
    model_version: str | None = None,
    prompt_version: str | None = None,
) -> str:
    """Create a study record bound to an authorized snapshot and session."""
    if not session_id or not isinstance(session_id, str):
        raise ValueError('必须提供有效的 session_id')
    init_db(db_path)

    def _create() -> str:
        with _connect(db_path) as con:
            return _create_study_in_con(
                con,
                session_id=session_id,
                question=question,
                snapshot_id=snapshot_id,
                dict_version=dict_version,
                model_version=model_version,
                prompt_version=prompt_version,
            )

    return run_db_write(db_path, _create)


def _register_execution_in_con(
    con,
    *,
    study_id: str,
    session_id: str,
    execution: dict,
    parent_plan_id: str | None = None,
    round_no: int = 1,
    tool_name: str = 'group_compare',
    is_primary: bool = True,
    retry_no: int = 0,
    request_id: str | None = None,
    deadline: float | None = None,
) -> dict:
    """Persist plan, members, call, and result on an existing connection/transaction."""
    if execution.get('confirmed') is not True:
        raise ValueError('仅允许登记已确认的执行结果')

    plan = execution['plan']
    result = execution['result']
    snapshot_id = execution.get('snapshot_id') or ''
    if not snapshot_id:
        raise ValueError('执行结果缺少 snapshot_id')

    study_row = con.execute(
        'SELECT session_id, snapshot_id FROM studies WHERE study_id = ?',
        [study_id],
    ).fetchone()
    if study_row is None:
        raise KeyError(f'研究记录不存在: {study_id}')
    if study_row[0] != session_id:
        raise PermissionError(f'无权向其他会话的研究写入结果: {study_id}')
    if study_row[1] != snapshot_id:
        raise ValueError(f'执行快照 {snapshot_id} 与研究快照 {study_row[1]} 不一致')

    _authorize_snapshot(con, snapshot_id, session_id=session_id)

    if parent_plan_id is not None:
        parent_row = con.execute(
            '''SELECT p.study_id, s.session_id
               FROM plans p
               JOIN studies s ON s.study_id = p.study_id
               WHERE p.plan_id = ?''',
            [parent_plan_id],
        ).fetchone()
        if parent_row is None:
            raise KeyError(f'父方案不存在: {parent_plan_id}')
        if parent_row[1] != session_id:
            raise PermissionError(f'跨会话禁止引用父方案: {parent_plan_id}')
        if parent_row[0] != study_id:
            raise ValueError(f'父方案 {parent_plan_id} 不属于当前研究 {study_id}')

    comp_rows = con.execute(
        '''SELECT c.code, f.company_id
           FROM financials f
           JOIN companies c ON c.company_id = f.company_id
           WHERE f.snapshot_id = ? AND f.year = ?''',
        [snapshot_id, int(plan['year'])],
    ).fetchall()
    code_to_company = {r[0]: r[1] for r in comp_rows}

    groups = result.get('groups') or []
    obs_group = groups[0] if groups else {}
    obs_count = obs_group.get('event_count') if 'event_count' in obs_group else obs_group.get('down')
    numerator = float(obs_count) if obs_count is not None else None
    denominator = float(obs_group['n']) if obs_group.get('n') is not None else None
    value = execution.get('group_diff_pp')
    if value is None and obs_group.get('rate') is not None:
        value = float(obs_group['rate'])

    unit = 'percentage_point' if plan.get('task') == 'compare' else 'ratio'
    summary_payload = {
        'result_id_v01': result.get('id'),
        'dataset': result.get('dataset'),
        'snapshot_id': snapshot_id,
        'version': result.get('version'),
        'params': result.get('params'),
        'groups': result.get('groups'),
        'records': result.get('records'),
        'excluded': result.get('excluded'),
        'group_diff_pp': execution.get('group_diff_pp'),
    }
    if result.get('stat_test') is not None:
        summary_payload['stat_test'] = result['stat_test']

    plan_id = _new_id('PL')
    call_id = _new_id('CL')
    result_id = _new_id('RS')
    now_ts = _now_ts()

    task_id = str(plan.get('task') or 'compare')
    task_version = get_task(task_id).task_version if has_task(task_id) else None
    con.execute(
        '''INSERT INTO plans(
            plan_id, study_id, parent_plan_id, params_json,
            changes_json, assumptions_json, is_primary, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        [
            plan_id,
            study_id,
            parent_plan_id,
            json.dumps(plan, sort_keys=True, ensure_ascii=False),
            json.dumps(execution.get('diff') or [], ensure_ascii=False),
            json.dumps(
                {
                    'mode': execution.get('mode'),
                    'universe_digest': execution.get('universe_digest'),
                    'exclude_codes': execution.get('exclude_codes') or [],
                    'task_id': task_id,
                    'task_version': task_version,
                },
                ensure_ascii=False,
            ),
            is_primary,
            now_ts,
        ],
    )

    member_count = 0
    for rec in result.get('records') or []:
        code = rec['code']
        company_id = code_to_company.get(code, f'SIM:{code}')
        metric_val = rec.get('gap_pp') if 'gap_pp' in rec else rec.get('metric_value')
        next_out = rec.get('next_roa_pct') if 'next_roa_pct' in rec else rec.get('next_outcome_pct')
        con.execute(
            '''INSERT INTO members(
                plan_id, company_id, year, eligible, exclude_reason,
                group_name, metric_value, next_outcome
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
            [
                plan_id,
                company_id,
                int(plan['year']),
                True,
                None,
                'observed' if rec.get('observed') else 'control',
                float(metric_val) if metric_val is not None else None,
                float(next_out) if next_out is not None else None,
            ],
        )
        member_count += 1

    for code, reason in (result.get('excluded') or {}).items():
        company_id = code_to_company.get(code, f'SIM:{code}')
        con.execute(
            '''INSERT INTO members(
                plan_id, company_id, year, eligible, exclude_reason,
                group_name, metric_value, next_outcome
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
            [
                plan_id,
                company_id,
                int(plan['year']),
                False,
                str(reason),
                None,
                None,
                None,
            ],
        )
        member_count += 1

    con.execute(
        '''INSERT INTO calls(
            call_id, plan_id, round_no, tool_name, params_json,
            input_summary, started_at, ended_at, error, retry_no
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        [
            call_id,
            plan_id,
            int(round_no),
            tool_name,
            json.dumps(plan, sort_keys=True, ensure_ascii=False),
            f"snapshot={snapshot_id}; universe={execution.get('universe_digest')}"
            + (f'; req={request_id}' if request_id else ''),
            now_ts,
            now_ts,
            None,
            int(retry_no),
        ],
    )

    con.execute(
        '''INSERT INTO results(
            result_id, call_id, member_summary_json, numerator,
            denominator, value, unit, chart_path, summary_text
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        [
            result_id,
            call_id,
            json.dumps(summary_payload, sort_keys=True, ensure_ascii=False),
            numerator,
            denominator,
            float(value) if value is not None else None,
            unit,
            None,
            f"{len(result.get('records') or [])} 家合格企业",
        ],
    )
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError('执行结果提交前已超时，事务已回滚')

    return {
        'study_id': study_id,
        'plan_id': plan_id,
        'call_id': call_id,
        'result_id': result_id,
        'member_count': member_count,
    }


def register_execution(
    db_path: Path | str,
    *,
    study_id: str,
    session_id: str,
    execution: dict,
    parent_plan_id: str | None = None,
    round_no: int = 1,
    tool_name: str = 'group_compare',
    is_primary: bool = True,
    retry_no: int = 0,
    request_id: str | None = None,
    deadline: float | None = None,
) -> dict:
    """Persist an A2 execution result (plan, members, call, result) in a single transaction."""
    if execution.get('confirmed') is not True:
        raise ValueError('仅允许登记已确认的执行结果')
    snapshot_id = execution.get('snapshot_id') or ''
    if not snapshot_id:
        raise ValueError('执行结果缺少 snapshot_id')

    def _persist_exec() -> dict:
        with _connect(db_path) as con:
            con.execute('BEGIN TRANSACTION')
            try:
                out = _register_execution_in_con(
                    con,
                    study_id=study_id,
                    session_id=session_id,
                    execution=execution,
                    parent_plan_id=parent_plan_id,
                    round_no=round_no,
                    tool_name=tool_name,
                    is_primary=is_primary,
                    retry_no=retry_no,
                    request_id=request_id,
                    deadline=deadline,
                )
                con.execute('COMMIT')
                return out
            except Exception:
                con.execute('ROLLBACK')
                raise

    return run_db_write(db_path, _persist_exec)


def _load_result_bundle(con, result_id: str, *, session_id: str) -> dict:
    row = con.execute(
        '''SELECT r.result_id, r.call_id, r.member_summary_json, r.unit,
                  c.plan_id, c.params_json, p.study_id, p.params_json,
                  s.session_id, s.snapshot_id, sn.dataset_sha256,
                  p.assumptions_json
           FROM results r
           JOIN calls c ON c.call_id = r.call_id
           JOIN plans p ON p.plan_id = c.plan_id
           JOIN studies s ON s.study_id = p.study_id
           JOIN snapshots sn ON sn.snapshot_id = s.snapshot_id
           WHERE r.result_id = ?''',
        [result_id],
    ).fetchone()
    if row is None:
        raise KeyError(f'未知结果编号: {result_id}')
    if row[8] != session_id:
        raise PermissionError(f'跨会话禁止访问结果编号: {result_id}')

    members_rows = con.execute(
        '''SELECT m.company_id, co.code, co.name, m.year, m.eligible,
                  m.exclude_reason, m.group_name, m.metric_value, m.next_outcome
           FROM members m
           LEFT JOIN companies co ON co.company_id = m.company_id
           WHERE m.plan_id = ?
           ORDER BY m.company_id''',
        [row[4]],
    ).fetchall()

    members = [
        {
            'company_id': mr[0],
            'code': mr[1] or mr[0].split(':')[-1],
            'name': mr[2],
            'year': int(mr[3]),
            'eligible': bool(mr[4]),
            'exclude_reason': mr[5],
            'group_name': mr[6],
            'metric_value': mr[7],
            'next_outcome': mr[8],
        }
        for mr in members_rows
    ]

    params = json.loads(row[7])
    assumptions = json.loads(row[11]) if row[11] else {}
    task_id = str(params.get('task') or assumptions.get('task_id') or 'compare').strip() or 'compare'
    task_version = assumptions.get('task_version')

    return {
        'result_id': row[0],
        'call_id': row[1],
        'summary': json.loads(row[2]),
        'unit': row[3],
        'plan_id': row[4],
        'call_params': json.loads(row[5]),
        'study_id': row[6],
        'params': params,
        'assumptions': assumptions,
        'task_id': task_id,
        'task_version': task_version,
        'session_id': row[8],
        'snapshot_id': row[9],
        'snapshot_dataset_sha256': row[10],
        'members': members,
    }


def get_result_record(db_path: Path | str, result_id: str, *, session_id: str) -> dict:
    """Retrieve a read-only persisted result record after enforcing session ownership."""
    with _connect(db_path, read_only=True) as con:
        return _load_result_bundle(con, result_id, session_id=session_id)


def _recompute_and_validate_bundle(bundle: dict) -> dict:
    """Recompute group counts and exact Fraction rates from members and cross-check plans/calls/summary."""
    summary = bundle['summary']
    members = bundle['members']
    failed: list[str] = []

    if summary.get('dataset') != bundle['snapshot_dataset_sha256']:
        failed.append('dataset')
    if summary.get('snapshot_id') != bundle['snapshot_id']:
        failed.append('snapshot_id')

    assumptions = bundle.get('assumptions') or {}
    raw_task_id = str(bundle.get('task_id') or (bundle.get('params') or {}).get('task') or assumptions.get('task_id') or 'compare').strip() or 'compare'
    raw_ver = bundle.get('task_version') or assumptions.get('task_version')
    resolved_ver = str(raw_ver).strip() if isinstance(raw_ver, str) and raw_ver.strip() else LEGACY_DEFAULT_TASK_VERSIONS.get(raw_task_id)

    canon_plan = _canonical_params_view(bundle['params'], task_version=resolved_ver)
    canon_call = _canonical_params_view(bundle['call_params'], task_version=resolved_ver)
    canon_summary = _canonical_params_view(summary.get('params'), task_version=resolved_ver)
    if not (canon_plan == canon_call == canon_summary):
        failed.append('plan_params')

    records = summary.get('records') or []
    excluded = summary.get('excluded') or {}
    groups = summary.get('groups') or []

    eligible_members = [m for m in members if m['eligible']]
    excluded_members = [m for m in members if not m['eligible']]

    obs_member_codes = {m['code'] for m in eligible_members if m['group_name'] == 'observed'}
    ctrl_member_codes = {m['code'] for m in eligible_members if m['group_name'] == 'control'}
    invalid_group_members = [m for m in eligible_members if m['group_name'] not in ('observed', 'control')]
    if invalid_group_members or (obs_member_codes & ctrl_member_codes):
        failed.append('members')

    rec_by_code = {r['code']: r for r in records}
    obs_rec_codes = {r['code'] for r in records if r.get('observed') is True}
    ctrl_rec_codes = {r['code'] for r in records if r.get('observed') is False}

    if obs_member_codes != obs_rec_codes or ctrl_member_codes != ctrl_rec_codes:
        failed.append('members')
    if {m['code'] for m in excluded_members} != set(excluded.keys()):
        failed.append('excluded')

    for m in eligible_members:
        rec = rec_by_code.get(m['code'])
        if rec is None:
            failed.append('members')
            break
        expected_next = rec.get('next_roa_pct') if 'next_roa_pct' in rec else rec.get('next_outcome_pct')
        if expected_next is not None and m['next_outcome'] is not None:
            if abs(float(expected_next) - float(m['next_outcome'])) > 1e-9:
                failed.append('members')
                break

    task_id = str(canon_plan.get('task') or raw_task_id or 'compare')
    if resolved_ver is None:
        failed.append('task_version')
    if resolved_ver is not None and has_task(task_id, version=resolved_ver):
        plugin = get_task(task_id, version=resolved_ver)
        task_v = plugin.validate_result_bundle(
            summary=summary,
            canon_plan=canon_plan,
            records=records,
            groups=groups,
        )
        failed.extend(task_v['failed_fields'])
        plan_event = task_v['plan_event']
        obs_info = task_v['observed']
        ctrl_info = task_v['control']
        obs_n, obs_count, obs_rate, obs_records = obs_info['n'], obs_info['count'], obs_info['rate'], obs_info['records']
        ctrl_n, ctrl_count, ctrl_rate, ctrl_records = ctrl_info['n'], ctrl_info['count'], ctrl_info['rate'], ctrl_info['records']
        exact_diff_pp = task_v['exact_diff_pp']
        recomputed_diff_pp = task_v['diff_pp']
        stat_test = task_v.get('stat_test')
        task_record = task_v.get('record')
    else:
        if resolved_ver is not None:
            failed.append('task_version' if has_task(task_id) else 'task')
        elif not has_task(task_id):
            failed.append('task')
        plan_event = 'decrease'
        obs_records = [r for r in records if r.get('observed') is True]
        ctrl_records = [r for r in records if r.get('observed') is False]
        obs_n, obs_count, obs_rate = len(obs_records), 0, None
        ctrl_n, ctrl_count, ctrl_rate = len(ctrl_records), 0, None
        exact_diff_pp = None
        recomputed_diff_pp = None
        stat_test = None
        task_record = None

    stored_diff = summary.get('group_diff_pp')
    if recomputed_diff_pp is None:
        if stored_diff is not None:
            failed.append('group_diff_pp')
    else:
        if stored_diff is None or type(stored_diff) not in (int, float):
            failed.append('group_diff_pp')
        elif abs(float(stored_diff) - recomputed_diff_pp) > 1e-6:
            failed.append('group_diff_pp')

    return {
        'ok': not failed,
        'failed_fields': sorted(set(failed)),
        'task_id': task_id,
        'task_version': resolved_ver,
        'canon_plan': canon_plan,
        'plan_event': plan_event,
        'observed': {'n': obs_n, 'count': obs_count, 'rate': obs_rate, 'records': obs_records},
        'control': {'n': ctrl_n, 'count': ctrl_count, 'rate': ctrl_rate, 'records': ctrl_records},
        'exact_diff_pp': exact_diff_pp,
        'diff_pp': recomputed_diff_pp,
        'stat_test': stat_test,
        'record': task_record,
    }


def _fail_claim(claim_id: str, error_code: str, failed_fields: list[str], reason: str) -> dict:
    return {
        'ok': False,
        'claim_id': claim_id,
        'verify_status': 'rejected',
        'error_code': error_code,
        'failed_fields': failed_fields,
        'reason': reason,
        'recomputed': None,
        'rendered_text': None,
    }


def verify_claim(db_path: Path | str, claim: dict, *, session_id: str) -> dict:
    """Verify a structured claim against read-only persisted results, plans, and members."""
    if not isinstance(claim, dict):
        return _fail_claim('UNKNOWN', 'invalid_claim', ['claim'], '声明必须为 JSON 对象')

    claim_id = str(claim.get('claim_id') or '').strip()
    kind = claim.get('kind')
    result_id = str(claim.get('result_id') or '').strip()
    if not claim_id or not result_id or kind not in ('group_comparison', 'cross_plan_comparison', 'group_rate', 'task_claim'):
        return _fail_claim(claim_id or 'UNKNOWN', 'invalid_claim', ['claim'], '声明缺少 claim_id、result_id 或非法 kind')

    wording_hits = _check_wording(claim.get('statement_text'))
    if wording_hits:
        return _fail_claim(
            claim_id,
            'disallowed_wording',
            ['statement_text'],
            f"首版仅支持描述性比较，禁止使用显著性或因果措辞: {', '.join(wording_hits)}",
        )

    try:
        with _connect(db_path, read_only=True) as con:
            bundle = _load_result_bundle(con, result_id, session_id=session_id)
            compare_bundle = None
            if kind == 'cross_plan_comparison':
                compare_id = str(claim.get('compare_result_id') or '').strip()
                if not compare_id:
                    return _fail_claim(claim_id, 'invalid_claim', ['compare_result_id'], '跨方案声明缺少 compare_result_id')
                if compare_id == result_id:
                    return _fail_claim(
                        claim_id,
                        'same_result_comparison',
                        ['compare_result_id'],
                        '跨方案对比必须引用两个不同的结果编号',
                    )
                compare_bundle = _load_result_bundle(con, compare_id, session_id=session_id)
    except KeyError as exc:
        missing_id = result_id if result_id in str(exc) else str(claim.get('compare_result_id') or result_id)
        return _fail_claim(claim_id, 'unknown_result_id', ['result_id'], f'找不到结果编号: {missing_id}')
    except PermissionError as exc:
        return _fail_claim(claim_id, 'cross_session_forbidden', ['session_id'], str(exc))

    recomp = _recompute_and_validate_bundle(bundle)
    if not recomp['ok']:
        return _fail_claim(
            claim_id,
            'evidence_mismatch',
            recomp['failed_fields'],
            f"结果 {result_id} 方案或成员核验不一致: {', '.join(recomp['failed_fields'])}",
        )

    canon_plan = recomp['canon_plan']
    plan_event = recomp['plan_event']

    if kind == 'task_claim':
        task_id = str(canon_plan.get('task') or 'compare')
        task_version = recomp.get('task_version')
        if not has_task(task_id, version=task_version):
            return _fail_claim(claim_id, 'unsupported_task', ['task'], f'未知任务类型或版本: {task_id}@{task_version}')
        tv = get_task(task_id, version=task_version).verify_task_claim(claim, stats=recomp, result=bundle['summary'])
        if not tv.get('ok'):
            return _fail_claim(
                claim_id,
                tv.get('error_code') or 'task_claim_mismatch',
                tv.get('failed_fields') or ['claim'],
                tv.get('reason') or '自定义任务声明核验失败',
            )
        return {
            'ok': True,
            'claim_id': claim_id,
            'verify_status': 'verified',
            'error_code': None,
            'failed_fields': [],
            'reason': None,
            'recomputed': tv.get('recomputed'),
            'rendered_text': tv.get('rendered_text'),
            '_result_ids': [result_id],
        }

    if kind == 'group_rate':
        if canon_plan.get('task') != 'compare' or canon_plan.get('summary') != 'event_rate':
            return _fail_claim(claim_id, 'unsupported_summary', ['summary'], 'group_rate 仅支持比例比较结果')
        grp_key = claim.get('group')
        if grp_key not in ('observed', 'control'):
            return _fail_claim(claim_id, 'invalid_claim', ['group'], f'未知组别: {grp_key!r}')
        expected_event = claim.get('event', 'decrease')
        if expected_event != plan_event:
            return _fail_claim(
                claim_id,
                'event_mismatch',
                ['event'],
                f"声明事件 {expected_event} 与执行结果事件 {plan_event} 不一致",
            )
        grp = recomp[grp_key]
        if grp['n'] == 0:
            return _fail_claim(claim_id, 'empty_group', ['empty_group'], f'{grp_key} 为空组（无样本），禁止生成比率声明')
        count_val = claim.get('up') if expected_event == 'increase' else claim.get('down')
        if count_val != grp['count'] or claim.get('n') != grp['n']:
            return _fail_claim(
                claim_id,
                'count_mismatch',
                ['down', 'n'],
                f"声明比率 {count_val}/{claim.get('n')} 与实际 {grp['count']}/{grp['n']} 不符",
            )
        grp_zh = '观察组' if grp_key == 'observed' else '对照组'
        ev_zh = '上升' if expected_event == 'increase' else '下降'
        rendered = f"{grp_zh}{ev_zh} {grp['count']}/{grp['n']}（{float(grp['rate']):.1%}）"
        return {
            'ok': True,
            'claim_id': claim_id,
            'verify_status': 'verified',
            'error_code': None,
            'failed_fields': [],
            'reason': None,
            'recomputed': {'down': grp['count'], 'count': grp['count'], 'n': grp['n'], 'rate': float(grp['rate'])},
            'rendered_text': rendered,
            '_result_ids': [result_id],
        }

    if kind == 'group_comparison':
        if canon_plan.get('task') != 'compare' or canon_plan.get('summary') != 'event_rate':
            return _fail_claim(
                claim_id,
                'unsupported_summary',
                ['summary'],
                'group_comparison 仅支持两组发生率（event_rate）比较',
            )
        left_field = claim.get('left')
        right_field = claim.get('right')
        direction = claim.get('direction')
        if left_field not in _RATE_FIELD_MAP or right_field not in _RATE_FIELD_MAP:
            return _fail_claim(
                claim_id,
                'invalid_claim',
                ['left', 'right'],
                '左右比较字段仅支持 observed/control 的 down_rate 或 up_rate',
            )
        left_group, left_event = _RATE_FIELD_MAP[left_field]
        right_group, right_event = _RATE_FIELD_MAP[right_field]
        if left_group == right_group:
            return _fail_claim(
                claim_id,
                'same_group_comparison',
                ['left', 'right'],
                '组间比较的左右两侧必须来自不同组（观察组与对照组）',
            )
        if left_event != right_event or left_event != plan_event:
            return _fail_claim(
                claim_id,
                'event_mismatch',
                ['left', 'right', 'event'],
                f"声明事件类型（{left_event}/{right_event}）与计划结果事件（{plan_event}）不一致",
            )
        if claim.get('unit') != 'percentage_point':
            return _fail_claim(
                claim_id,
                'unit_mismatch',
                ['unit'],
                f"group_comparison 单位必须为 percentage_point，得到 {claim.get('unit')!r}",
            )
        if direction not in ('higher', 'lower', 'equal'):
            return _fail_claim(claim_id, 'invalid_claim', ['direction'], f'不支持的方向: {direction!r}')

        left_grp = recomp[left_group]
        right_grp = recomp[right_group]
        if left_grp['n'] == 0 or right_grp['n'] == 0:
            return _fail_claim(claim_id, 'empty_group', ['empty_group'], '存在空组（无样本），禁止执行组间比率比较')

        l_rate = left_grp['rate']
        r_rate = right_grp['rate']
        dir_ok = (
            (direction == 'higher' and l_rate > r_rate)
            or (direction == 'lower' and l_rate < r_rate)
            or (direction == 'equal' and l_rate == r_rate)
        )
        if not dir_ok:
            return _fail_claim(
                claim_id,
                'direction_mismatch',
                ['direction'],
                f"声明方向 {direction} 与重算比例 {float(l_rate):.4f} vs {float(r_rate):.4f} 矛盾",
            )

        diff_pp = float(100 * (l_rate - r_rate))
        left_zh = '观察组' if left_group == 'observed' else '对照组'
        right_zh = '观察组' if right_group == 'observed' else '对照组'
        ev_zh = '上升' if plan_event == 'increase' else '下降'
        dir_zh = {'higher': '高于', 'lower': '低于', 'equal': '等于'}[direction]
        rendered = (
            f"{left_zh}{ev_zh} {left_grp['count']}/{left_grp['n']}（{float(l_rate):.1%}），"
            f"{dir_zh}{right_zh} {right_grp['count']}/{right_grp['n']}（{float(r_rate):.1%}），"
            f"组间差约 {diff_pp:.2f} 个百分点。"
        )
        return {
            'ok': True,
            'claim_id': claim_id,
            'verify_status': 'verified',
            'error_code': None,
            'failed_fields': [],
            'reason': None,
            'recomputed': {
                'left': {'group': left_group, 'down': left_grp['count'], 'count': left_grp['count'], 'n': left_grp['n'], 'rate': float(l_rate)},
                'right': {'group': right_group, 'down': right_grp['count'], 'count': right_grp['count'], 'n': right_grp['n'], 'rate': float(r_rate)},
                'diff_pp': diff_pp,
                'event': plan_event,
                'unit': 'percentage_point',
            },
            'rendered_text': rendered,
            '_result_ids': [result_id],
        }

    # cross_plan_comparison
    assert compare_bundle is not None
    if compare_bundle['study_id'] != bundle['study_id'] or compare_bundle['snapshot_id'] != bundle['snapshot_id']:
        return _fail_claim(claim_id, 'cross_study_mismatch', ['compare_result_id'], '两次结果不属于同一研究或数据快照')
    if compare_bundle['plan_id'] == bundle['plan_id']:
        return _fail_claim(
            claim_id,
            'same_plan_comparison',
            ['compare_result_id'],
            '跨方案对比必须引用两个不同的方案',
        )

    recomp2 = _recompute_and_validate_bundle(compare_bundle)
    if not recomp2['ok']:
        return _fail_claim(
            claim_id,
            'evidence_mismatch',
            recomp2['failed_fields'],
            f"对比结果 {compare_bundle['result_id']} 核验失败: {', '.join(recomp2['failed_fields'])}",
        )
    if recomp['canon_plan'] == recomp2['canon_plan']:
        return _fail_claim(
            claim_id,
            'identical_plans',
            ['compare_result_id'],
            '跨方案对比的两个方案参数完全相同，未发生条件变化',
        )

    prev_obs = {r['code']: r for r in bundle['summary']['records']}
    curr_obs = {r['code']: r for r in compare_bundle['summary']['records']}
    moved_names = [
        curr_obs[code]['name']
        for code in sorted(set(prev_obs) & set(curr_obs))
        if prev_obs[code]['observed'] != curr_obs[code]['observed']
    ]
    if 'expected_moved' in claim and list(claim['expected_moved']) != moved_names:
        return _fail_claim(
            claim_id,
            'moved_mismatch',
            ['expected_moved'],
            f"声明换组企业 {claim['expected_moved']} 与重算 {moved_names} 不一致",
        )

    rendered = (
        f"对比 {result_id} 与 {compare_bundle['result_id']}："
        f"换组企业为 {'、'.join(moved_names) or '无'}。"
    )
    return {
        'ok': True,
        'claim_id': claim_id,
        'verify_status': 'verified',
        'error_code': None,
        'failed_fields': [],
        'reason': None,
        'recomputed': {
            'base': {'observed_rate': float(recomp['observed']['rate']) if recomp['observed']['rate'] is not None else None},
            'compare': {'observed_rate': float(recomp2['observed']['rate']) if recomp2['observed']['rate'] is not None else None},
            'moved_names': moved_names,
        },
        'rendered_text': rendered,
        '_result_ids': [result_id, compare_bundle['result_id']],
    }


def _record_claim_attempt(con, *, claim_id: str, session_id: str, result_id: str | None, verdict: dict) -> None:
    con.execute(
        '''INSERT INTO claim_attempts(
            attempt_id, claim_id, session_id, result_id,
            verify_status, error_code, reason, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        [
            _new_id('AT'),
            claim_id,
            session_id,
            result_id or None,
            verdict['verify_status'],
            verdict.get('error_code'),
            verdict.get('reason') or verdict.get('rendered_text'),
            _now_ts(),
        ],
    )


def register_claim(db_path: Path | str, claim: dict, *, session_id: str) -> dict:
    """Verify and persist a claim; never allow another session, study, or conflicting attempt to erase prior claims."""
    init_db(db_path)
    claim_id = str((claim or {}).get('claim_id') or '').strip() or 'UNKNOWN'
    result_id = str((claim or {}).get('result_id') or '').strip()

    def _check_owner_and_record() -> dict | None:
        with _connect(db_path) as con:
            owner_rows = con.execute(
                '''SELECT DISTINCT s.session_id
                   FROM claim_refs cr
                   JOIN results r ON r.result_id = cr.result_id
                   JOIN calls c ON c.call_id = r.call_id
                   JOIN plans p ON p.plan_id = c.plan_id
                   JOIN studies s ON s.study_id = p.study_id
                   WHERE cr.claim_id = ?''',
                [claim_id],
            ).fetchall()
            existing_owners = {r[0] for r in owner_rows}
            if existing_owners and session_id not in existing_owners:
                verdict_fail = _fail_claim(
                    claim_id,
                    'cross_session_forbidden',
                    ['session_id'],
                    f'声明编号 {claim_id} 已归属其他会话，禁止跨会话覆盖或删除',
                )
                _record_claim_attempt(
                    con,
                    claim_id=claim_id,
                    session_id=session_id,
                    result_id=result_id,
                    verdict=verdict_fail,
                )
                return verdict_fail
        return None

    blocked = run_db_write(db_path, _check_owner_and_record)
    if blocked is not None:
        return blocked

    verdict = verify_claim(db_path, claim, session_id=session_id)
    ref_ids = verdict.pop('_result_ids', None)

    def _persist_claim() -> dict:
        nonlocal verdict
        with _connect(db_path) as con:
            con.execute('BEGIN TRANSACTION')
            try:
                # Only write claims & claim_refs when verification passes and claim_id does not conflict
                if verdict['ok'] and ref_ids:
                    target_studies: set[str] = set()
                    target_valid = True
                    for rid in ref_ids:
                        r_owner = con.execute(
                            '''SELECT p.study_id, s.session_id
                               FROM results r
                               JOIN calls c ON c.call_id = r.call_id
                               JOIN plans p ON p.plan_id = c.plan_id
                               JOIN studies s ON s.study_id = p.study_id
                               WHERE r.result_id = ?''',
                            [rid],
                        ).fetchone()
                        if r_owner is None:
                            verdict = _fail_claim(
                                claim_id,
                                'unknown_result_id',
                                ['result_id'],
                                f'找不到结果编号: {rid}',
                            )
                            target_valid = False
                            break
                        if r_owner[1] != session_id:
                            verdict = _fail_claim(
                                claim_id,
                                'cross_session_forbidden',
                                ['session_id'],
                                f'跨会话禁止引用结果编号: {rid}',
                            )
                            target_valid = False
                            break
                        target_studies.add(r_owner[0])

                    if target_valid:
                        existing_rows = con.execute(
                            '''SELECT s.session_id, p.study_id, cr.result_id, cr.field
                               FROM claim_refs cr
                               JOIN results r ON r.result_id = cr.result_id
                               JOIN calls c ON c.call_id = r.call_id
                               JOIN plans p ON p.plan_id = c.plan_id
                               JOIN studies s ON s.study_id = p.study_id
                               WHERE cr.claim_id = ?''',
                            [claim_id],
                        ).fetchall()
                        existing_sessions = {r[0] for r in existing_rows}
                        existing_studies = {r[1] for r in existing_rows}
                        existing_refs = {(r[2], r[3]) for r in existing_rows}

                        existing_claim_row = con.execute(
                            'SELECT claim_type, template, evidence_field FROM claims WHERE claim_id = ?',
                            [claim_id],
                        ).fetchone()

                        owned_refs: list[tuple[str, str]] = []
                        if len(ref_ids) == 1:
                            owned_refs.append((ref_ids[0], str(claim.get('left') or claim.get('group') or 'groups')))
                        else:
                            owned_refs.append((ref_ids[0], 'base'))
                            owned_refs.append((ref_ids[1], 'compare'))

                        claim_type = str(claim.get('kind') or 'unknown')
                        template_val = verdict.get('rendered_text') or claim.get('statement_text')
                        evidence_field = str(claim.get('left') or claim.get('group') or 'groups')
                        desired_claim_sig = (claim_type, template_val, evidence_field)

                        if existing_sessions and session_id not in existing_sessions:
                            verdict = _fail_claim(
                                claim_id,
                                'cross_session_forbidden',
                                ['session_id'],
                                f'声明编号 {claim_id} 已归属其他会话，禁止跨会话覆盖或删除',
                            )
                        elif existing_studies and existing_studies != target_studies:
                            verdict = _fail_claim(
                                claim_id,
                                'claim_id_conflict',
                                ['claim_id'],
                                f'声明编号 {claim_id} 已归属其他研究（{", ".join(sorted(existing_studies))}），禁止跨研究覆盖',
                            )
                        elif existing_rows:
                            if existing_refs != set(owned_refs) or existing_claim_row != desired_claim_sig:
                                verdict = _fail_claim(
                                    claim_id,
                                    'claim_id_conflict',
                                    ['claim_id'],
                                    f'声明编号 {claim_id} 已绑定其他结果或声明内容，禁止覆盖，请使用新的声明编号',
                                )
                            # Exact idempotent re-registration: keep claims & claim_refs intact
                        elif existing_claim_row is not None:
                            verdict = _fail_claim(
                                claim_id,
                                'claim_id_conflict',
                                ['claim_id'],
                                f'声明编号 {claim_id} 已存在，禁止覆盖',
                            )
                        else:
                            con.execute(
                                '''INSERT INTO claims(
                                    claim_id, claim_type, template, scope_text, evidence_field, verify_status
                                ) VALUES (?, ?, ?, ?, ?, ?)''',
                                [
                                    claim_id,
                                    claim_type,
                                    template_val,
                                    verdict.get('reason'),
                                    evidence_field,
                                    'verified',
                                ],
                            )
                            for rid, field_name in owned_refs:
                                con.execute(
                                    'INSERT INTO claim_refs(claim_id, result_id, field) VALUES (?, ?, ?)',
                                    [claim_id, rid, field_name],
                                )

                _record_claim_attempt(con, claim_id=claim_id, session_id=session_id, result_id=result_id, verdict=verdict)
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise
        return verdict

    return run_db_write(db_path, _persist_claim)


def trace_claim_to_sources(db_path: Path | str, claim_id: str, *, session_id: str) -> dict:
    """Trace a verified claim back through results and members to source documents and pages."""
    with _connect(db_path, read_only=True) as con:
        claim_row = con.execute(
            '''SELECT claim_id, claim_type, template, scope_text, evidence_field, verify_status
               FROM claims WHERE claim_id = ?''',
            [claim_id],
        ).fetchone()
        if claim_row is None:
            raise KeyError(f'声明不存在: {claim_id}')

        ref_rows = con.execute(
            'SELECT result_id, field FROM claim_refs WHERE claim_id = ? ORDER BY result_id',
            [claim_id],
        ).fetchall()
        if not ref_rows:
            raise ValueError(f'声明 {claim_id} 未绑定任何可执行结果')

        bundles = [_load_result_bundle(con, rid, session_id=session_id) for rid, _ in ref_rows]

    traced_results = []
    for bundle in bundles:
        snapshot_id = bundle['snapshot_id']
        summary = bundle['summary']
        observed_members = []
        control_members = []
        for rec in summary.get('records') or []:
            prov = get_field_provenance(db_path, snapshot_id, rec['code'], session_id=session_id)
            item = {
                'code': rec['code'],
                'name': rec['name'],
                'down': bool(rec.get('down')),
                'event_hit': bool(rec.get('event_hit', rec.get('down'))),
                'observed': bool(rec.get('observed')),
                'provenance': prov,
            }
            if item['observed']:
                observed_members.append(item)
            else:
                control_members.append(item)
        traced_results.append(
            {
                'result_id': bundle['result_id'],
                'snapshot_id': snapshot_id,
                'params': bundle['params'],
                'groups': summary.get('groups'),
                'observed_members': observed_members,
                'control_members': control_members,
            }
        )

    return {
        'claim': {
            'claim_id': claim_row[0],
            'claim_type': claim_row[1],
            'template': claim_row[2],
            'scope_text': claim_row[3],
            'evidence_field': claim_row[4],
            'verify_status': claim_row[5],
        },
        'results': traced_results,
    }


def make_scoped_claim_id(study_id: str, label: str = 'K01') -> str:
    """Build a study-scoped unique claim_id while keeping a readable per-study display label."""
    if not isinstance(study_id, str) or not study_id.strip():
        raise ValueError('必须提供有效的 study_id')
    if not isinstance(label, str) or not label.strip():
        raise ValueError('必须提供有效的声明展示编号 label')
    return f'{study_id.strip()}:{label.strip()}'


def list_study_executions(db_path: Path | str, study_id: str, *, session_id: str) -> list[dict]:
    """List persisted executions for a study in round order after enforcing session ownership."""
    with _connect(db_path, read_only=True) as con:
        study_row = con.execute(
            'SELECT session_id, snapshot_id, question, model_version, prompt_version FROM studies WHERE study_id = ?',
            [study_id],
        ).fetchone()
        if study_row is None:
            raise KeyError(f'研究记录不存在: {study_id}')
        if study_row[0] != session_id:
            raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')

        rows = con.execute(
            '''SELECT p.plan_id, p.parent_plan_id, p.params_json, p.changes_json,
                      p.assumptions_json, p.is_primary,
                      c.call_id, c.round_no,
                      r.result_id, r.member_summary_json, r.chart_path
               FROM plans p
               JOIN calls c ON c.plan_id = p.plan_id
               JOIN results r ON r.call_id = c.call_id
               WHERE p.study_id = ?
               ORDER BY c.round_no ASC, p.created_at ASC, r.result_id ASC''',
            [study_id],
        ).fetchall()

    items: list[dict] = []
    for row in rows:
        summary = json.loads(row[9])
        assumptions = json.loads(row[4]) if row[4] else {}
        diff = json.loads(row[3]) if row[3] else []
        plan = json.loads(row[2])
        result_obj = {
            'id': summary.get('result_id_v01'),
            'dataset': summary.get('dataset'),
            'version': summary.get('version'),
            'params': summary.get('params'),
            'groups': summary.get('groups'),
            'records': summary.get('records'),
            'excluded': summary.get('excluded'),
        }
        items.append(
            {
                'study_id': study_id,
                'snapshot_id': study_row[1],
                'question': study_row[2],
                'model_version': study_row[3],
                'prompt_version': study_row[4],
                'plan_id': row[0],
                'parent_plan_id': row[1],
                'plan': plan,
                'diff': diff,
                'assumptions': assumptions,
                'mode': assumptions.get('mode'),
                'universe_digest': assumptions.get('universe_digest'),
                'exclude_codes': assumptions.get('exclude_codes') or [],
                'is_primary': bool(row[5]),
                'call_id': row[6],
                'round_no': int(row[7]),
                'result_id': row[8],
                'group_diff_pp': summary.get('group_diff_pp'),
                'result': result_obj,
                'chart_path': row[10],
            }
        )
    return items


def get_execution_by_plan_id(
    db_path: Path | str,
    plan_id: str,
    *,
    study_id: str,
    session_id: str,
    snapshot_id: str,
) -> dict:
    """Restore a validated persisted execution by plan_id for follow-up parent comparisons."""
    with _connect(db_path, read_only=True) as con:
        plan_row = con.execute(
            '''SELECT p.study_id, s.session_id, s.snapshot_id, p.params_json, p.assumptions_json
               FROM plans p
               JOIN studies s ON s.study_id = p.study_id
               WHERE p.plan_id = ?''',
            [plan_id],
        ).fetchone()
        if plan_row is None:
            raise KeyError(f'父方案不存在: {plan_id}')
        if plan_row[1] != session_id:
            raise PermissionError(f'跨会话禁止引用父方案: {plan_id}')
        if plan_row[0] != study_id:
            raise ValueError(f'父方案 {plan_id} 不属于当前研究 {study_id}')
        if plan_row[2] != snapshot_id:
            raise ValueError(f'父方案 {plan_id} 快照 {plan_row[2]} 与当前快照 {snapshot_id} 不一致')

        res_row = con.execute(
            '''SELECT r.result_id
               FROM calls c
               JOIN results r ON r.call_id = c.call_id
               WHERE c.plan_id = ?
               ORDER BY c.round_no DESC, r.result_id DESC
               LIMIT 1''',
            [plan_id],
        ).fetchone()
        if res_row is None:
            raise ValueError(f'父方案 {plan_id} 缺少已登记结果，无法恢复对比')

        bundle = _load_result_bundle(con, res_row[0], session_id=session_id)

    recomp = _recompute_and_validate_bundle(bundle)
    if not recomp['ok']:
        raise ValueError(f"父方案 {plan_id} 证据核验失败: {', '.join(recomp['failed_fields'])}")

    summary = bundle['summary']
    assumptions = json.loads(plan_row[4]) if plan_row[4] else {}
    return {
        'study_id': study_id,
        'snapshot_id': snapshot_id,
        'plan_id': plan_id,
        'result_id': bundle['result_id'],
        'plan': bundle['params'],
        'universe_digest': assumptions.get('universe_digest'),
        'exclude_codes': assumptions.get('exclude_codes') or [],
        'group_diff_pp': recomp['diff_pp'],
        'result': {
            'id': summary.get('result_id_v01'),
            'dataset': summary.get('dataset'),
            'version': summary.get('version'),
            'params': summary.get('params'),
            'groups': summary.get('groups'),
            'records': summary.get('records'),
            'excluded': summary.get('excluded'),
        },
    }
