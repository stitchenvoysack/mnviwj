"""A4 deterministic per-task mandatory checks dispatcher (page-independent)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from fractions import Fraction
import json
from pathlib import Path
from typing import Any, Callable
import uuid

from .dictionary import canonical_metric_id, get_metric
from .storage import _connect, get_field_provenance, init_db, run_db_write
from .tasks.base import metric_window_years
from .tools import ToolRunner

MANDATORY_CHECKS_VERSION = 'a4-mandatory-v1'
VALID_CHECK_STATUSES = frozenset({'completed', 'skipped', 'failed'})


def _norm_num(val: Fraction) -> int | float:
    return int(val) if val.denominator == 1 else float(val)


def _check_entry(
    *,
    check_id: str,
    task_id: str,
    check_type: str,
    status: str,
    ref_result_id: str,
    plan_id: str | None = None,
    result_id: str | None = None,
    reason_code: str = '',
    reason: str = '',
    summary_zh: str = '',
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        'check_id': check_id,
        'task_id': task_id,
        'check_type': check_type,
        'status': status,
        'ref_result_id': ref_result_id,
        'plan_id': plan_id,
        'result_id': result_id,
        'reason_code': reason_code,
        'reason': reason,
        'summary_zh': summary_zh,
        'details': details or {},
    }


def summarize_company_provenance(
    primary_plan: dict,
    primary_result: dict,
    prov_rows: list[dict[str, Any]],
    code: str | None = None,
) -> dict[str, Any]:
    """Deterministically summarize provenance rows for a company_lookup result.

    G2-12：多家公司对比时用 ``code`` 指定公司（默认第一家，单公司行为不变）。
    """
    g0 = (primary_result.get('groups') or [{}])[0]
    records = primary_result.get('records') or []
    company_code = code or str(primary_plan.get('company_code') or g0.get('company_code') or '').strip()
    rec0 = next((r for r in records if isinstance(r, dict) and str(r.get('code')) == company_code), None) if code else (records[0] if records else None)
    metrics_dict: dict[str, dict[str, Any]] = (
        rec0.get('metrics')
        if isinstance(rec0, dict) and isinstance(rec0.get('metrics'), dict)
        else {}
    )
    target_field_years: set[tuple[str, int]] = set()
    for m_id, m_obj in metrics_dict.items():
        if not isinstance(m_obj, dict):
            continue
        deps = [str(f) for f in (m_obj.get('depends_on') or [])]
        series = m_obj.get('series')
        if not isinstance(series, list):
            continue
        for pt in series:
            if not isinstance(pt, dict):
                continue
            yr = int(pt['year'])
            win_years = metric_window_years(str(m_id), yr)
            for dep_f in deps:
                for wy in win_years:
                    target_field_years.add((dep_f, int(wy)))

    status_counts: dict[str, int] = {}
    api_missing_count = 0
    company_sources: set[str] = set()
    requested_field_sources: list[dict[str, Any]] = []
    req_sources_set: set[str] = set()

    for pr in prov_rows:
        if not isinstance(pr, dict):
            continue
        st = str(pr.get('verify_status') or 'unknown')
        status_counts[st] = status_counts.get(st, 0) + 1
        if pr.get('verify_status_zh') == '接口缺失，未核对原文':
            api_missing_count += 1
        loc = str(pr.get('location') or '').strip()
        stype = str(pr.get('source_type') or '').strip()
        src_label = f'{stype}:{loc}' if (stype and loc) else (loc or stype)
        if src_label:
            company_sources.add(src_label)
        pr_key = (str(pr.get('field') or ''), int(pr['year']))
        if pr_key in target_field_years:
            if src_label:
                req_sources_set.add(src_label)
            requested_field_sources.append(
                {
                    'field': pr_key[0],
                    'year': pr_key[1],
                    'verify_status': st,
                    'verify_status_zh': pr.get('verify_status_zh'),
                    'source_type': stype or None,
                    'location': loc or None,
                    'source': src_label or None,
                }
            )

    sources_out = sorted(req_sources_set) if req_sources_set else sorted(company_sources)
    return {
        'company_code': company_code,
        'total_provenance_rows': len(prov_rows),
        'verify_status_counts': status_counts,
        'api_missing_count': api_missing_count,
        'sources': sources_out,
        'requested_field_sources': sorted(
            requested_field_sources,
            key=lambda x: (x['year'], x['field']),
        ),
        'company_coverage': {
            'total_rows': len(prov_rows),
            'verify_status_counts': status_counts,
            'api_missing_count': api_missing_count,
            'sources': sorted(company_sources),
        },
    }


def build_expected_mandatory_specs(primary_plan: dict, primary_result: dict) -> list[dict[str, Any]]:
    """Derive deterministic expected mandatory check specs from a primary plan and result."""
    task_id = str(primary_plan.get('task') or 'compare')
    specs: list[dict[str, Any]] = []

    if task_id == 'compare':
        groups = primary_result.get('groups') or []
        records = primary_result.get('records') or []
        has_empty = len(groups) < 2 or any((g.get('n') or 0) == 0 for g in groups[:2])
        gb = primary_plan.get('group_by') or {}
        for th in (10, 20):
            cid = f'compare_threshold_ge_{th}'
            if has_empty:
                det_skip = ('primary_empty_group', '主分析存在空组，无法进行门槛敏感性对比')
            elif len(records) <= 2:
                det_skip = ('insufficient_sample', f'有效样本仅 {len(records)} 家（<=2），跳过门槛敏感性检查')
            elif gb.get('op') == 'ge' and gb.get('threshold_pp') == th:
                det_skip = ('same_threshold_as_primary', f'主分析已采用门槛 ge {th}')
            else:
                det_skip = None
            alt_plan = deepcopy(primary_plan)
            if 'metric' in gb:
                alt_plan['group_by'] = {'metric': gb['metric'], 'op': 'ge', 'threshold_pp': th}
            specs.append(
                {
                    'check_id': cid,
                    'check_type': 'mandatory_threshold_sensitivity',
                    'same_as_primary': False,
                    'deterministic_skip': det_skip,
                    'budget_skip_reason': '工具调用预算不足，跳过该档门槛敏感性检查',
                    'expected_alt_plan': alt_plan,
                    'expected_exclude_codes': [],
                    'threshold_pp': th,
                }
            )
    elif task_id == 'peer_compare':
        g0 = (primary_result.get('groups') or [{}])[0]
        records = primary_result.get('records') or []
        cid = 'peer_compare_trim_extremes'
        if not g0.get('target_available') or len(records) < 3:
            specs.append(
                {
                    'check_id': cid,
                    'check_type': 'mandatory_trim_extremes',
                    'same_as_primary': False,
                    'deterministic_skip': (
                        'insufficient_sample_or_target_missing',
                        '同业有效样本不足 3 家（或目标企业缺失），剔除极值后无法形成有效对照',
                    ),
                    'budget_skip_reason': '工具调用预算不足，跳过去极值复算',
                    'expected_alt_plan': deepcopy(primary_plan),
                    'expected_exclude_codes': [],
                }
            )
        else:
            scored = sorted(
                records,
                key=lambda r: (Fraction(str(r['metric_fraction'])), str(r['code'])),
            )
            min_code = str(scored[0]['code'])
            max_code = str(scored[-1]['code'])
            extreme_codes = sorted({min_code, max_code})
            target_code = str(primary_plan.get('company_code') or '').strip()
            if target_code in extreme_codes:
                role = '最大值' if target_code == max_code else '最小值'
                det_skip = (
                    'target_is_extreme',
                    f'目标企业 {target_code} 本身位于同业极值（{role}），剔除极值会移除目标企业自身',
                )
            else:
                det_skip = None
            specs.append(
                {
                    'check_id': cid,
                    'check_type': 'mandatory_trim_extremes',
                    'same_as_primary': False,
                    'deterministic_skip': det_skip,
                    'budget_skip_reason': '工具调用预算不足，跳过去极值复算',
                    'expected_alt_plan': deepcopy(primary_plan),
                    'expected_exclude_codes': extreme_codes,
                    'extreme_codes': extreme_codes,
                    'min_code': min_code,
                    'max_code': max_code,
                }
            )
    elif task_id == 'screen':
        is_multi = bool(primary_plan.get('conditions'))
        gb = primary_plan.get('group_by') or {}
        conds = (
            list(primary_plan['conditions'])
            if is_multi
            else [{'metric': gb.get('metric'), 'op': gb.get('op'), 'threshold': gb.get('threshold_pp')}]
        )
        for idx, cond in enumerate(conds):
            raw_th = cond.get('threshold') if 'threshold' in cond else cond.get('threshold_pp')
            th_frac = Fraction(str(raw_th))
            op = str(cond['op'])
            metric = str(cond['metric'])
            if th_frac == 0:
                for dir_tag, dir_zh in (('relax', '放宽'), ('tighten', '收紧')):
                    specs.append(
                        {
                            'check_id': f'screen_cond_{idx}_{dir_tag}_10pct',
                            'check_type': 'mandatory_condition_sensitivity',
                            'same_as_primary': False,
                            'deterministic_skip': (
                                'zero_threshold_no_change',
                                f'第 {idx + 1} 个条件（{metric}）门槛为 0，按 ±10% 比例{dir_zh}无变化',
                            ),
                            'budget_skip_reason': '工具调用预算不足，跳过该条件敏感性检查',
                            'expected_alt_plan': deepcopy(primary_plan),
                            'expected_exclude_codes': [],
                            'condition_index': idx,
                            'metric': metric,
                            'op': op,
                            'direction': dir_tag,
                            'old_threshold': raw_th,
                            'new_threshold': raw_th,
                        }
                    )
                continue

            step = abs(th_frac) * Fraction(1, 10)
            if op in ('gt', 'ge'):
                relax_val = _norm_num(th_frac - step)
                tighten_val = _norm_num(th_frac + step)
            else:
                relax_val = _norm_num(th_frac + step)
                tighten_val = _norm_num(th_frac - step)

            for dir_tag, new_val in (('relax', relax_val), ('tighten', tighten_val)):
                alt_plan = deepcopy(primary_plan)
                if is_multi:
                    alt_plan['conditions'][idx]['threshold'] = new_val
                else:
                    alt_plan['group_by']['threshold_pp'] = new_val
                specs.append(
                    {
                        'check_id': f'screen_cond_{idx}_{dir_tag}_10pct',
                        'check_type': 'mandatory_condition_sensitivity',
                        'same_as_primary': False,
                        'deterministic_skip': None,
                        'budget_skip_reason': '工具调用预算不足，跳过该条件敏感性检查',
                        'expected_alt_plan': alt_plan,
                        'expected_exclude_codes': [],
                        'condition_index': idx,
                        'metric': metric,
                        'op': op,
                        'direction': dir_tag,
                        'old_threshold': raw_th,
                        'new_threshold': new_val,
                    }
                )
    elif task_id == 'dupont':
        g0 = (primary_result.get('groups') or [{}])[0]
        recs = primary_result.get('records') or []
        if not g0.get('available') or not recs:
            for cid, ctype, same_p in (
                ('dupont_identity_check', 'mandatory_identity_check', True),
                ('dupont_reverse_order_sensitivity', 'mandatory_order_sensitivity', False),
            ):
                specs.append(
                    {
                        'check_id': cid,
                        'check_type': ctype,
                        'same_as_primary': same_p,
                        'deterministic_skip': ('primary_unavailable', '主分析杜邦分解不可用，跳过必跑检查'),
                        'budget_skip_reason': '工具调用预算不足，跳过逆序敏感性检查',
                        'expected_alt_plan': deepcopy(primary_plan),
                        'expected_exclude_codes': [],
                    }
                )
        else:
            fwd_order = list(recs[0].get('chain_order') or primary_plan.get('chain_order') or [])
            rev_order = list(reversed(fwd_order))
            rev_plan = deepcopy(primary_plan)
            rev_plan['chain_order'] = rev_order
            specs.append(
                {
                    'check_id': 'dupont_identity_check',
                    'check_type': 'mandatory_identity_check',
                    'same_as_primary': True,
                    'deterministic_skip': None,
                    'budget_skip_reason': '',
                    'expected_alt_plan': deepcopy(primary_plan),
                    'expected_exclude_codes': [],
                }
            )
            specs.append(
                {
                    'check_id': 'dupont_reverse_order_sensitivity',
                    'check_type': 'mandatory_order_sensitivity',
                    'same_as_primary': False,
                    'deterministic_skip': None,
                    'budget_skip_reason': '工具调用预算不足，跳过逆序敏感性检查',
                    'expected_alt_plan': rev_plan,
                    'expected_exclude_codes': [],
                    'forward_order': fwd_order,
                    'reverse_order': rev_order,
                }
            )
    elif task_id == 'company_lookup':
        records = primary_result.get('records') or []
        has_metrics = bool(records and isinstance(records[0], dict) and isinstance(records[0].get('metrics'), dict))
        for cid, ctype in (
            ('company_lookup_completeness', 'mandatory_completeness_check'),
            ('company_lookup_provenance_audit', 'mandatory_provenance_audit'),
        ):
            specs.append(
                {
                    'check_id': cid,
                    'check_type': ctype,
                    'same_as_primary': True,
                    'deterministic_skip': None,
                    'budget_skip_reason': '',
                    'expected_alt_plan': deepcopy(primary_plan),
                    'expected_exclude_codes': [],
                    'has_metrics': has_metrics,
                }
            )

    return specs


def _run_compare_mandatory(
    *,
    primary_plan_id: str,
    primary_result_id: str,
    primary_plan: dict,
    primary_result: dict,
    runner: ToolRunner,
    round_no: int,
    max_calls_remaining: Callable[[], int] | None,
) -> tuple[list[dict[str, Any]], int]:
    checks: list[dict[str, Any]] = []
    groups = primary_result.get('groups') or []
    records = primary_result.get('records') or []
    has_empty = len(groups) < 2 or any((g.get('n') or 0) == 0 for g in groups[:2])
    gb = primary_plan.get('group_by') or {}

    for idx, th in enumerate((10, 20), start=1):
        cid = f'compare_threshold_ge_{th}'
        if has_empty:
            checks.append(
                _check_entry(
                    check_id=cid,
                    task_id='compare',
                    check_type='mandatory_threshold_sensitivity',
                    status='skipped',
                    ref_result_id=primary_result_id,
                    reason_code='primary_empty_group',
                    reason='主分析存在空组，无法进行门槛敏感性对比',
                    summary_zh=f'跳过门槛 ≥ {th} 检查：主分析存在空组。',
                )
            )
            continue
        if len(records) <= 2:
            checks.append(
                _check_entry(
                    check_id=cid,
                    task_id='compare',
                    check_type='mandatory_threshold_sensitivity',
                    status='skipped',
                    ref_result_id=primary_result_id,
                    reason_code='insufficient_sample',
                    reason=f'有效样本仅 {len(records)} 家（<=2），跳过门槛敏感性检查',
                    summary_zh=f'跳过门槛 ≥ {th} 检查：有效样本不足。',
                )
            )
            continue
        if gb.get('op') == 'ge' and gb.get('threshold_pp') == th:
            checks.append(
                _check_entry(
                    check_id=cid,
                    task_id='compare',
                    check_type='mandatory_threshold_sensitivity',
                    status='skipped',
                    ref_result_id=primary_result_id,
                    reason_code='same_threshold_as_primary',
                    reason=f'主分析已采用门槛 ge {th}',
                    summary_zh=f'跳过门槛 ≥ {th} 检查：主分析已采用该门槛。',
                )
            )
            continue
        if max_calls_remaining is not None and max_calls_remaining() < 1:
            checks.append(
                _check_entry(
                    check_id=cid,
                    task_id='compare',
                    check_type='mandatory_threshold_sensitivity',
                    status='skipped',
                    ref_result_id=primary_result_id,
                    reason_code='budget_exhausted',
                    reason='工具调用预算不足，跳过该档门槛敏感性检查',
                    summary_zh=f'跳过门槛 ≥ {th} 检查：预算不足。',
                )
            )
            continue

        alt_plan = deepcopy(primary_plan)
        alt_plan['group_by'] = {'metric': gb['metric'], 'op': 'ge', 'threshold_pp': th}
        res = runner.call(
            'group_compare',
            {'plan': alt_plan, 'is_primary': False, 'parent_plan_id': primary_plan_id, 'exclude_codes': []},
            round_no=round_no,
        )
        round_no += 1
        if not res.get('ok'):
            checks.append(
                _check_entry(
                    check_id=cid,
                    task_id='compare',
                    check_type='mandatory_threshold_sensitivity',
                    status='failed',
                    ref_result_id=primary_result_id,
                    reason_code='execution_failed',
                    reason=str(res.get('error') or '执行门槛敏感性检查失败'),
                    summary_zh=f'门槛 ≥ {th} 检查失败：{res.get("error")}',
                    details={'error_code': res.get('error_code')},
                )
            )
            continue

        comp_status = 'not_compared'
        if max_calls_remaining is None or max_calls_remaining() >= 1:
            cmp_res = runner.call(
                'compare_results',
                {'base_result_id': primary_result_id, 'compare_result_id': res['result_id']},
                round_no=round_no - 1,
            )
            if cmp_res.get('ok'):
                comp_status = 'compared'

        gdiff = res.get('group_diff_pp')
        emp = bool(res.get('empty_group'))
        moved = res.get('moved_companies') or []
        checks.append(
            _check_entry(
                check_id=cid,
                task_id='compare',
                check_type='mandatory_threshold_sensitivity',
                status='completed',
                ref_result_id=primary_result_id,
                plan_id=res['plan_id'],
                result_id=res['result_id'],
                reason_code='threshold_adjusted',
                reason=f'门槛调整为 >= {th}',
                summary_zh=(
                    f'门槛 ≥ {th}：存在空组（不可估计）'
                    if emp
                    else f'门槛 ≥ {th}：组间差 {gdiff:+.2f} pp，换组 {len(moved)} 家'
                ),
                details={
                    'threshold_pp': th,
                    'group_diff_pp': gdiff,
                    'empty_group': emp,
                    'moved_companies': moved,
                    'comparison_status': comp_status,
                },
            )
        )
    return checks, round_no


def _run_peer_compare_mandatory(
    *,
    primary_plan_id: str,
    primary_result_id: str,
    primary_plan: dict,
    primary_result: dict,
    runner: ToolRunner,
    round_no: int,
    max_calls_remaining: Callable[[], int] | None,
) -> tuple[list[dict[str, Any]], int]:
    g0 = (primary_result.get('groups') or [{}])[0]
    records = primary_result.get('records') or []
    cid = 'peer_compare_trim_extremes'

    if not g0.get('target_available') or len(records) < 3:
        return [
            _check_entry(
                check_id=cid,
                task_id='peer_compare',
                check_type='mandatory_trim_extremes',
                status='skipped',
                ref_result_id=primary_result_id,
                reason_code='insufficient_sample_or_target_missing',
                reason='同业有效样本不足 3 家（或目标企业缺失），剔除极值后无法形成有效对照',
                summary_zh='跳过去极值复算：有效样本不足 3 家。',
            )
        ], round_no

    scored = sorted(
        records,
        key=lambda r: (Fraction(str(r['metric_fraction'])), str(r['code'])),
    )
    min_code = str(scored[0]['code'])
    max_code = str(scored[-1]['code'])
    extreme_codes = sorted({min_code, max_code})
    target_code = str(primary_plan['company_code']).strip()

    if target_code in extreme_codes:
        role = '最大值' if target_code == max_code else '最小值'
        return [
            _check_entry(
                check_id=cid,
                task_id='peer_compare',
                check_type='mandatory_trim_extremes',
                status='skipped',
                ref_result_id=primary_result_id,
                reason_code='target_is_extreme',
                reason=f'目标企业 {target_code} 本身位于同业极值（{role}），剔除极值会移除目标企业自身',
                summary_zh=f'跳过去极值复算：目标企业 {target_code} 为同业{role}。',
                details={'extreme_codes': extreme_codes, 'min_code': min_code, 'max_code': max_code},
            )
        ], round_no

    if max_calls_remaining is not None and max_calls_remaining() < 1:
        return [
            _check_entry(
                check_id=cid,
                task_id='peer_compare',
                check_type='mandatory_trim_extremes',
                status='skipped',
                ref_result_id=primary_result_id,
                reason_code='budget_exhausted',
                reason='工具调用预算不足，跳过去极值复算',
                summary_zh='跳过去极值复算：预算不足。',
            )
        ], round_no

    res = runner.call(
        'group_compare',
        {
            'plan': deepcopy(primary_plan),
            'is_primary': False,
            'parent_plan_id': primary_plan_id,
            'exclude_codes': extreme_codes,
        },
        round_no=round_no,
    )
    round_no += 1
    if not res.get('ok'):
        return [
            _check_entry(
                check_id=cid,
                task_id='peer_compare',
                check_type='mandatory_trim_extremes',
                status='failed',
                ref_result_id=primary_result_id,
                reason_code='execution_failed',
                reason=str(res.get('error') or '去极值复算失败'),
                summary_zh=f'去极值复算失败：{res.get("error")}',
            )
        ], round_no

    new_g0 = (res['result'].get('groups') or [{}])[0]
    old_pct = Fraction(str(g0['percentile_fraction']))
    new_pct = Fraction(str(new_g0['percentile_fraction']))
    changed = old_pct != new_pct
    delta_pp = float(new_pct - old_pct)
    return [
        _check_entry(
            check_id=cid,
            task_id='peer_compare',
            check_type='mandatory_trim_extremes',
            status='completed',
            ref_result_id=primary_result_id,
            plan_id=res['plan_id'],
            result_id=res['result_id'],
            reason_code='trimmed_extremes',
            reason=f'剔除极值企业 {extreme_codes}',
            summary_zh=(
                f"剔除极值（{','.join(extreme_codes)}）后样本 n={new_g0['n']}，排名第 {new_g0['rank']}，"
                f"分位 {float(old_pct):.2f}% → {float(new_pct):.2f}%（{'有变化' if changed else '未改变'}）"
            ),
            details={
                'extreme_codes': extreme_codes,
                'min_code': min_code,
                'max_code': max_code,
                'base_n': g0['n'],
                'trimmed_n': new_g0['n'],
                'base_rank': g0['rank'],
                'trimmed_rank': new_g0['rank'],
                'base_percentile_fraction': g0['percentile_fraction'],
                'trimmed_percentile_fraction': new_g0['percentile_fraction'],
                'percentile_changed': changed,
                'delta_percentile_pp': delta_pp,
            },
        )
    ], round_no


def _run_screen_mandatory(
    *,
    primary_plan_id: str,
    primary_result_id: str,
    primary_plan: dict,
    primary_result: dict,
    runner: ToolRunner,
    round_no: int,
    max_calls_remaining: Callable[[], int] | None,
) -> tuple[list[dict[str, Any]], int]:
    checks: list[dict[str, Any]] = []
    base_matched = sorted(str(r['code']) for r in (primary_result.get('records') or []) if r.get('observed'))
    base_set = set(base_matched)

    is_multi = bool(primary_plan.get('conditions'))
    conds = (
        list(primary_plan['conditions'])
        if is_multi
        else [
            {
                'metric': (primary_plan.get('group_by') or {})['metric'],
                'op': (primary_plan.get('group_by') or {})['op'],
                'threshold': (primary_plan.get('group_by') or {})['threshold_pp'],
            }
        ]
    )

    for idx, cond in enumerate(conds):
        raw_th = cond.get('threshold') if 'threshold' in cond else cond.get('threshold_pp')
        th_frac = Fraction(str(raw_th))
        op = str(cond['op'])
        metric = str(cond['metric'])

        if th_frac == 0:
            for dir_tag, dir_zh in (('relax', '放宽'), ('tighten', '收紧')):
                checks.append(
                    _check_entry(
                        check_id=f'screen_cond_{idx}_{dir_tag}_10pct',
                        task_id='screen',
                        check_type='mandatory_condition_sensitivity',
                        status='skipped',
                        ref_result_id=primary_result_id,
                        reason_code='zero_threshold_no_change',
                        reason=f'第 {idx + 1} 个条件（{metric}）门槛为 0，按 ±10% 比例{dir_zh}无变化',
                        summary_zh=f'跳过条件 {idx + 1} {dir_zh} 10%：门槛为 0。',
                    )
                )
            continue

        step = abs(th_frac) * Fraction(1, 10)
        if op in ('gt', 'ge'):
            relax_val = _norm_num(th_frac - step)
            tighten_val = _norm_num(th_frac + step)
        else:
            relax_val = _norm_num(th_frac + step)
            tighten_val = _norm_num(th_frac - step)

        for dir_tag, dir_zh, new_val in (
            ('relax', '放宽', relax_val),
            ('tighten', '收紧', tighten_val),
        ):
            cid = f'screen_cond_{idx}_{dir_tag}_10pct'
            if max_calls_remaining is not None and max_calls_remaining() < 1:
                checks.append(
                    _check_entry(
                        check_id=cid,
                        task_id='screen',
                        check_type='mandatory_condition_sensitivity',
                        status='skipped',
                        ref_result_id=primary_result_id,
                        reason_code='budget_exhausted',
                        reason='工具调用预算不足，跳过该条件敏感性检查',
                        summary_zh=f'跳过条件 {idx + 1} {dir_zh} 10%：预算不足。',
                    )
                )
                continue

            alt_plan = deepcopy(primary_plan)
            if is_multi:
                alt_plan['conditions'][idx]['threshold'] = new_val
            else:
                alt_plan['group_by']['threshold_pp'] = new_val

            res = runner.call(
                'group_compare',
                {'plan': alt_plan, 'is_primary': False, 'parent_plan_id': primary_plan_id, 'exclude_codes': []},
                round_no=round_no,
            )
            round_no += 1
            if not res.get('ok'):
                checks.append(
                    _check_entry(
                        check_id=cid,
                        task_id='screen',
                        check_type='mandatory_condition_sensitivity',
                        status='failed',
                        ref_result_id=primary_result_id,
                        reason_code='execution_failed',
                        reason=str(res.get('error') or '执行筛选条件敏感性检查失败'),
                        summary_zh=f'条件 {idx + 1} {dir_zh} 10% 检查失败：{res.get("error")}',
                    )
                )
                continue

            new_matched = sorted(str(r['code']) for r in (res['result'].get('records') or []) if r.get('observed'))
            new_set = set(new_matched)
            added = sorted(new_set - base_set)
            removed = sorted(base_set - new_set)
            _op_sym = {'gt': '>', 'ge': '≥', 'lt': '<', 'le': '≤'}.get(op, op)
            try:
                _m_zh = get_metric(canonical_metric_id(metric))['zh_name']
            except KeyError:
                _m_zh = metric
            checks.append(
                _check_entry(
                    check_id=cid,
                    task_id='screen',
                    check_type='mandatory_condition_sensitivity',
                    status='completed',
                    ref_result_id=primary_result_id,
                    plan_id=res['plan_id'],
                    result_id=res['result_id'],
                    reason_code='condition_perturbed',
                    reason=f'仅将条件 {idx + 1}（{_m_zh}）由 {raw_th} {dir_zh} 10% 至 {new_val}',
                    summary_zh=(
                        f'条件 {idx + 1}（{_m_zh} {_op_sym} {raw_th} → {new_val}，{dir_zh}10%）：'
                        f'命中 {len(base_matched)} → {len(new_matched)} 家（新增 {len(added)} 家，移出 {len(removed)} 家）'
                    ),
                    details={
                        'condition_index': idx,
                        'metric': metric,
                        'op': op,
                        'direction': dir_tag,
                        'old_threshold': raw_th,
                        'new_threshold': new_val,
                        'base_count': len(base_matched),
                        'new_count': len(new_matched),
                        'added_codes': added,
                        'removed_codes': removed,
                        'roster_changed': bool(added or removed),
                    },
                )
            )
    return checks, round_no


def _run_dupont_mandatory(
    *,
    primary_plan_id: str,
    primary_result_id: str,
    primary_plan: dict,
    primary_result: dict,
    runner: ToolRunner,
    round_no: int,
    max_calls_remaining: Callable[[], int] | None,
) -> tuple[list[dict[str, Any]], int]:
    checks: list[dict[str, Any]] = []
    g0 = (primary_result.get('groups') or [{}])[0]
    recs = primary_result.get('records') or []

    if not g0.get('available') or not recs:
        for cid, ctype, desc in (
            ('dupont_identity_check', 'mandatory_identity_check', '杜邦恒等式校验'),
            ('dupont_reverse_order_sensitivity', 'mandatory_order_sensitivity', '杜邦逆序敏感性检查'),
        ):
            checks.append(
                _check_entry(
                    check_id=cid,
                    task_id='dupont',
                    check_type=ctype,
                    status='skipped',
                    ref_result_id=primary_result_id,
                    reason_code='primary_unavailable',
                    reason='主分析杜邦分解不可用，跳过必跑检查',
                    summary_zh=f'跳过{desc}：主结果不可用。',
                )
            )
        return checks, round_no

    rec0 = recs[0]
    contrib_sum = sum(
        (Fraction(str(v)) for v in (rec0.get('contributions_fraction') or {}).values()),
        Fraction(0, 1),
    )
    delta_roe = Fraction(str(rec0['delta_roe_fraction']))
    exact_ok = bool(rec0.get('identity_exact')) and (contrib_sum == delta_roe)
    checks.append(
        _check_entry(
            check_id='dupont_identity_check',
            task_id='dupont',
            check_type='mandatory_identity_check',
            status='completed' if exact_ok else 'failed',
            ref_result_id=primary_result_id,
            plan_id=primary_plan_id,
            result_id=primary_result_id,
            reason_code='identity_verified' if exact_ok else 'identity_mismatch',
            reason='精确有理数核验三因子连环替代加和恒等式',
            summary_zh=f'杜邦三因子恒等式校验{"通过" if exact_ok else "失败"}（加和={float(contrib_sum):.2f} 个百分点，ΔROE={float(delta_roe):.2f} 个百分点）。',
            details={
                'identity_exact': exact_ok,
                'contributions_sum_fraction': f'{contrib_sum.numerator}/{contrib_sum.denominator}',
                'delta_roe_fraction': rec0['delta_roe_fraction'],
            },
        )
    )

    if max_calls_remaining is not None and max_calls_remaining() < 1:
        checks.append(
            _check_entry(
                check_id='dupont_reverse_order_sensitivity',
                task_id='dupont',
                check_type='mandatory_order_sensitivity',
                status='skipped',
                ref_result_id=primary_result_id,
                reason_code='budget_exhausted',
                reason='工具调用预算不足，跳过逆序敏感性检查',
                summary_zh='跳过逆序敏感性检查：预算不足。',
            )
        )
        return checks, round_no

    fwd_order = list(rec0.get('chain_order') or primary_plan.get('chain_order') or [])
    rev_plan = deepcopy(primary_plan)
    rev_plan['chain_order'] = list(reversed(fwd_order))
    res = runner.call(
        'group_compare',
        {'plan': rev_plan, 'is_primary': False, 'parent_plan_id': primary_plan_id, 'exclude_codes': []},
        round_no=round_no,
    )
    round_no += 1
    if not res.get('ok'):
        checks.append(
            _check_entry(
                check_id='dupont_reverse_order_sensitivity',
                task_id='dupont',
                check_type='mandatory_order_sensitivity',
                status='failed',
                ref_result_id=primary_result_id,
                reason_code='execution_failed',
                reason=str(res.get('error') or '逆序杜邦分解执行失败'),
                summary_zh=f'逆序敏感性检查失败：{res.get("error")}',
            )
        )
        return checks, round_no

    rev_rec0 = (res['result'].get('records') or [{}])[0]
    fwd_c = rec0.get('contributions_pp') or {}
    rev_c = rev_rec0.get('contributions_pp') or {}
    factor_diffs = {k: float(rev_c.get(k, 0.0)) - float(fwd_c.get(k, 0.0)) for k in fwd_order}
    fwd_dom = list(rec0.get('dominant_factors') or [])
    rev_dom = list(rev_rec0.get('dominant_factors') or [])
    sensitive = set(fwd_dom) != set(rev_dom)
    _factor_zh = {
        'net_profit_margin_parent': '归母净利率',
        'asset_turnover': '总资产周转率',
        'equity_multiplier': '权益乘数',
    }
    fwd_dom_zh = '、'.join(_factor_zh.get(f, f) for f in fwd_dom) or '无'
    rev_dom_zh = '、'.join(_factor_zh.get(f, f) for f in rev_dom) or '无'
    checks.append(
        _check_entry(
            check_id='dupont_reverse_order_sensitivity',
            task_id='dupont',
            check_type='mandatory_order_sensitivity',
            status='completed',
            ref_result_id=primary_result_id,
            plan_id=res['plan_id'],
            result_id=res['result_id'],
            reason_code='reverse_order_compared',
            reason=f'对比正序 {fwd_order} 与逆序 {rev_plan["chain_order"]} 各因子贡献差异',
            summary_zh=(
                f'逆序替代敏感性：{"替代顺序敏感" if sensitive else "顺序稳健"}（正序主导：{fwd_dom_zh}；逆序主导：{rev_dom_zh}）'
            ),
            details={
                'forward_order': fwd_order,
                'reverse_order': rev_plan['chain_order'],
                'forward_dominant': fwd_dom,
                'reverse_dominant': rev_dom,
                'order_sensitive': sensitive,
                'factor_diffs_pp': factor_diffs,
            },
        )
    )
    return checks, round_no


def _run_company_lookup_mandatory(
    db_path: Path | str,
    *,
    session_id: str,
    snapshot_id: str,
    primary_plan_id: str,
    primary_result_id: str,
    primary_plan: dict,
    primary_result: dict,
) -> list[dict[str, Any]]:
    g0 = (primary_result.get('groups') or [{}])[0]
    records = primary_result.get('records') or []
    company_code = str(primary_plan.get('company_code') or g0.get('company_code') or '').strip()

    if not records or not isinstance(records[0], dict) or not isinstance(records[0].get('metrics'), dict):
        return [
            _check_entry(
                check_id='company_lookup_completeness',
                task_id='company_lookup',
                check_type='mandatory_completeness_check',
                status='failed',
                ref_result_id=primary_result_id,
                plan_id=primary_plan_id,
                result_id=primary_result_id,
                reason_code='missing_metrics_structure',
                reason='单公司查询结果缺少可识别的 metrics 结构，无法统计完整性',
                summary_zh='数据完整性核对失败：未找到 records[0].metrics。',
            ),
            _check_entry(
                check_id='company_lookup_provenance_audit',
                task_id='company_lookup',
                check_type='mandatory_provenance_audit',
                status='failed',
                ref_result_id=primary_result_id,
                plan_id=primary_plan_id,
                result_id=primary_result_id,
                reason_code='missing_metrics_structure',
                reason='单公司查询结果缺少可识别的 metrics 结构，无法核对字段出处',
                summary_zh='来源核验失败：未找到 records[0].metrics。',
            ),
        ]

    multi = len(records) > 1
    total_cells = 0
    missing_cells = 0
    missing_details: list[dict[str, Any]] = []

    for rec in records:
        metrics_dict: dict[str, dict[str, Any]] = rec.get('metrics') if isinstance(rec, dict) and isinstance(rec.get('metrics'), dict) else {}
        for m_id, m_obj in metrics_dict.items():
            if not isinstance(m_obj, dict):
                continue
            series = m_obj.get('series')
            if not isinstance(series, list):
                continue
            for pt in series:
                if not isinstance(pt, dict):
                    continue
                yr = int(pt['year'])
                total_cells += 1
                if not bool(pt.get('available')):
                    missing_cells += 1
                    item = {
                        'year': yr,
                        'metric_id': m_id,
                        'reason': str(pt.get('reason') or '数据缺失'),
                    }
                    if multi:
                        item['company_code'] = str(rec.get('code'))
                    missing_details.append(item)

    c1 = _check_entry(
        check_id='company_lookup_completeness',
        task_id='company_lookup',
        check_type='mandatory_completeness_check',
        status='completed',
        ref_result_id=primary_result_id,
        plan_id=primary_plan_id,
        result_id=primary_result_id,
        reason_code='completeness_checked',
        reason=('多家公司对比' if multi else '单公司查询') + '不做敏感性分析，仅核对年度与指标完整性',
        summary_zh=(
            f'数据完整性核对：共 {total_cells} 个单元格，可用 {total_cells - missing_cells} 个，'
            f'缺失 {missing_cells} 个（按规则跳过敏感性分析）。'
        ),
        details={
            **({'company_codes': [str(r.get('code')) for r in records]} if multi else {'company_code': company_code}),
            'total_cells': total_cells,
            'available_cells': total_cells - missing_cells,
            'missing_cells': missing_cells,
            'missing_details': missing_details,
            'sensitivity_skipped': True,
            'sensitivity_skip_reason': ('多家公司对比' if multi else '单公司查询') + '不做敏感性分析，只检查数据完整性与核验状态',
        },
    )

    if multi:
        # G2-12：多家公司对比——逐家汇总字段出处
        per_company: dict[str, Any] = {}
        status_counts: dict[str, int] = {}
        api_missing_count = 0
        n_fields = 0
        n_rows = 0
        for rec in records:
            code_i = str(rec.get('code'))
            rows_i = get_field_provenance(db_path, snapshot_id, code=code_i, session_id=session_id)
            sm = summarize_company_provenance(primary_plan, primary_result, rows_i, code=code_i)
            per_company[code_i] = sm
            for k, v in sm['verify_status_counts'].items():
                status_counts[k] = status_counts.get(k, 0) + v
            api_missing_count += sm['api_missing_count']
            n_fields += len(sm['requested_field_sources'])
            n_rows += len(rows_i)
        _status_zh = {'auto_verified': '程序核验', 'verified': '人工核验', 'declared': '接口申报', 'missing': '缺失'}
        status_zh_str = '、'.join(f'{_status_zh.get(k, k)} {v} 条' for k, v in status_counts.items()) or '无'
        c2 = _check_entry(
            check_id='company_lookup_provenance_audit',
            task_id='company_lookup',
            check_type='mandatory_provenance_audit',
            status='completed',
            ref_result_id=primary_result_id,
            plan_id=primary_plan_id,
            result_id=primary_result_id,
            reason_code='provenance_audited',
            reason='逐家核对本次对比指标对应底层字段及各公司覆盖来源状态',
            summary_zh=(
                f'来源核验状态：{len(records)} 家公司共涉及 {n_fields} 个底层字段年度组合（各公司合计 {n_rows} 条），'
                f'状态分布：{status_zh_str}'
                + (f'（其中接口缺失 {api_missing_count} 条）' if api_missing_count else '')
            ),
            details={'company_codes': [str(r.get('code')) for r in records], 'per_company': per_company},
        )
        return [c1, c2]

    prov_rows = get_field_provenance(db_path, snapshot_id, code=company_code, session_id=session_id)
    prov_summary = summarize_company_provenance(primary_plan, primary_result, prov_rows)
    status_counts = prov_summary['verify_status_counts']
    _status_zh = {'auto_verified': '程序核验', 'verified': '人工核验', 'declared': '接口申报', 'missing': '缺失'}
    status_zh_str = '、'.join(f'{_status_zh.get(k, k)} {v} 条' for k, v in status_counts.items()) or '无'
    api_missing_count = prov_summary['api_missing_count']
    c2 = _check_entry(
        check_id='company_lookup_provenance_audit',
        task_id='company_lookup',
        check_type='mandatory_provenance_audit',
        status='completed',
        ref_result_id=primary_result_id,
        plan_id=primary_plan_id,
        result_id=primary_result_id,
        reason_code='provenance_audited',
        reason='核对目标企业本次查询指标对应底层字段及全公司覆盖来源状态',
        summary_zh=(
            f"来源核验状态：涉及 {len(prov_summary['requested_field_sources'])} 个底层字段年度组合（全公司共 {len(prov_rows)} 条），"
            f'状态分布：{status_zh_str}'
            + (f'（其中接口缺失 {api_missing_count} 条）' if api_missing_count else '')
        ),
        details=prov_summary,
    )
    return [c1, c2]


def run_task_mandatory_checks(
    db_path: Path | str,
    *,
    session_id: str,
    snapshot_id: str,
    study_id: str,
    primary_plan_id: str,
    primary_result_id: str,
    primary_plan: dict,
    primary_result: dict,
    runner: ToolRunner,
    start_round_no: int = 2,
    max_calls_remaining: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Execute deterministic per-task mandatory checks without delegating selection to the LLM."""
    task_id = str(primary_plan.get('task') or 'compare')
    round_no = int(start_round_no)

    if task_id == 'compare':
        checks, round_no = _run_compare_mandatory(
            primary_plan_id=primary_plan_id,
            primary_result_id=primary_result_id,
            primary_plan=primary_plan,
            primary_result=primary_result,
            runner=runner,
            round_no=round_no,
            max_calls_remaining=max_calls_remaining,
        )
    elif task_id == 'peer_compare':
        checks, round_no = _run_peer_compare_mandatory(
            primary_plan_id=primary_plan_id,
            primary_result_id=primary_result_id,
            primary_plan=primary_plan,
            primary_result=primary_result,
            runner=runner,
            round_no=round_no,
            max_calls_remaining=max_calls_remaining,
        )
    elif task_id == 'screen':
        checks, round_no = _run_screen_mandatory(
            primary_plan_id=primary_plan_id,
            primary_result_id=primary_result_id,
            primary_plan=primary_plan,
            primary_result=primary_result,
            runner=runner,
            round_no=round_no,
            max_calls_remaining=max_calls_remaining,
        )
    elif task_id == 'dupont':
        checks, round_no = _run_dupont_mandatory(
            primary_plan_id=primary_plan_id,
            primary_result_id=primary_result_id,
            primary_plan=primary_plan,
            primary_result=primary_result,
            runner=runner,
            round_no=round_no,
            max_calls_remaining=max_calls_remaining,
        )
    elif task_id == 'company_lookup':
        checks = _run_company_lookup_mandatory(
            db_path,
            session_id=session_id,
            snapshot_id=snapshot_id,
            primary_plan_id=primary_plan_id,
            primary_result_id=primary_result_id,
            primary_plan=primary_plan,
            primary_result=primary_result,
        )
    else:
        checks = [
            _check_entry(
                check_id=f'{task_id}_unsupported',
                task_id=task_id,
                check_type='mandatory_unsupported',
                status='skipped',
                ref_result_id=primary_result_id,
                reason=f'任务类型 {task_id} 暂无必跑检查规则',
                summary_zh=f'跳过必跑检查：未知任务类型 {task_id}。',
            )
        ]

    return {
        'checks_version': MANDATORY_CHECKS_VERSION,
        'task_id': task_id,
        'primary_plan_id': primary_plan_id,
        'primary_result_id': primary_result_id,
        'checks': checks,
        'completed_count': sum(1 for c in checks if c['status'] == 'completed'),
        'skipped_count': sum(1 for c in checks if c['status'] == 'skipped'),
        'failed_count': sum(1 for c in checks if c['status'] == 'failed'),
        'next_round_no': round_no,
    }


def _canonical_options_json(options: dict[str, Any] | None) -> str:
    return json.dumps(options or {}, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def find_existing_mandatory_run(
    db_path: Path | str,
    *,
    study_id: str,
    primary_result_id: str,
    checks_version: str = MANDATORY_CHECKS_VERSION,
    options: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return an existing persisted mandatory checks run for deduplication."""
    init_db(db_path)
    opt_json = _canonical_options_json(options)
    with _connect(db_path, read_only=True) as con:
        row = con.execute(
            '''SELECT run_id, batch_no, payload_json
               FROM mandatory_checks_runs
               WHERE study_id = ? AND primary_result_id = ? AND checks_version = ? AND options_json = ?
               ORDER BY batch_no DESC, created_at DESC
               LIMIT 1''',
            [study_id, primary_result_id, checks_version, opt_json],
        ).fetchone()
    if row is None:
        return None
    payload = json.loads(row[2])
    payload['run_id'] = row[0]
    payload['batch_no'] = int(row[1])
    payload['reused_existing'] = True
    return payload


def save_mandatory_checks_run(
    db_path: Path | str,
    *,
    study_id: str,
    snapshot_id: str,
    primary_plan_id: str,
    primary_result_id: str,
    task_id: str,
    checks_version: str = MANDATORY_CHECKS_VERSION,
    options: dict[str, Any] | None = None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Persist a versioned mandatory checks run into DuckDB."""
    init_db(db_path)
    opt_json = _canonical_options_json(options)
    run_id = f'MC_{uuid.uuid4().hex[:12]}'
    now_ts = datetime.now(timezone.utc)

    def _write() -> dict[str, Any]:
        with _connect(db_path) as con:
            max_row = con.execute(
                'SELECT COALESCE(MAX(batch_no), 0) FROM mandatory_checks_runs WHERE study_id = ?',
                [study_id],
            ).fetchone()
            batch_no = int((max_row[0] if max_row else 0) or 0) + 1
            stored_payload = deepcopy(payload)
            stored_payload['run_id'] = run_id
            stored_payload['batch_no'] = batch_no
            stored_payload['checks_version'] = checks_version
            stored_payload['reused_existing'] = False
            con.execute(
                '''INSERT INTO mandatory_checks_runs(
                       run_id, study_id, snapshot_id, primary_plan_id, primary_result_id,
                       task_id, checks_version, options_json, batch_no, payload_json, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                [
                    run_id,
                    study_id,
                    snapshot_id,
                    primary_plan_id,
                    primary_result_id,
                    task_id,
                    checks_version,
                    opt_json,
                    batch_no,
                    json.dumps(stored_payload, ensure_ascii=False, sort_keys=True),
                    now_ts,
                ],
            )
        return stored_payload

    return run_db_write(db_path, _write)


def load_study_mandatory_checks(
    db_path: Path | str,
    study_id: str,
    *,
    session_id: str,
) -> list[dict[str, Any]]:
    """Load all persisted mandatory check batches for a study after enforcing session ownership."""
    init_db(db_path)
    with _connect(db_path, read_only=True) as con:
        study_row = con.execute(
            'SELECT session_id FROM studies WHERE study_id = ?',
            [study_id],
        ).fetchone()
        if study_row is None:
            raise KeyError(f'研究记录不存在: {study_id}')
        if study_row[0] != session_id:
            raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
        rows = con.execute(
            '''SELECT run_id, batch_no, checks_version, payload_json
               FROM mandatory_checks_runs
               WHERE study_id = ?
               ORDER BY batch_no ASC, created_at ASC''',
            [study_id],
        ).fetchall()
    out: list[dict[str, Any]] = []
    for run_id, batch_no, ver, payload_json in rows:
        obj = json.loads(payload_json)
        obj['run_id'] = run_id
        obj['batch_no'] = int(batch_no)
        obj['checks_version'] = ver
        out.append(obj)
    return out
