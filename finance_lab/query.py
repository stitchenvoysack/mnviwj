# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""A2 controlled query execution layer bridging validated DSL plans to 0.1/DuckDB engines."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

from .core import run as run_v01
from .intent import validate_plan
from .storage import (
    RULE_VERSION,
    _authorize_snapshot,
    _connect,
    load_snapshot_metadata,
    metadata_digest,
    run_from_snapshot,
)
from .tasks import get_task, has_task


def _compute_universe_digest(dataset: str, year: int, industry: str, result: dict) -> str:
    payload = {
        'dataset': dataset,
        'year': year,
        'industry': industry,
        'eligible_codes': sorted(r['code'] for r in result['records']),
        'excluded_codes': sorted(result['excluded'].keys()),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    ).hexdigest()[:16]


def _compute_group_diff_pp(result: dict, summary: str | None) -> float | None:
    params = result.get('params') or {}
    task = params.get('task')
    if isinstance(task, str) and has_task(task):
        return get_task(task).compute_group_diff_pp(result, summary)
    groups = result.get('groups') or []
    if len(groups) < 2:
        return None
    g0, g1 = groups[0], groups[1]
    if not g0.get('n') or not g1.get('n'):
        return None
    if summary == 'mean_diff':
        m0, m1 = g0.get('mean_change'), g1.get('mean_change')
        if m0 is None or m1 is None:
            return None
        return float(Fraction(str(m0)) - Fraction(str(m1)))
    if 'down' in g0 and 'down' in g1:
        r0 = Fraction(g0['down'], g0['n'])
        r1 = Fraction(g1['down'], g1['n'])
        return float(100 * (r0 - r1))
    return None


def _load_panel_from_snapshot(
    db_path: Path | str,
    snapshot_id: str,
    year: int,
    industry: str,
    years_needed: list[int],
    session_id: str | None,
    *,
    pre_excluded: dict[str, str] | None = None,
) -> tuple[str, list[tuple[str, str, dict[int, dict[str, Fraction | None]]]]]:
    with _connect(db_path, read_only=True) as con:
        info = _authorize_snapshot(con, snapshot_id, session_id=session_id)
        base_rows = con.execute(
            '''SELECT c.code, t.company_id, t.display_name, t.industry_name
               FROM financial_periods t
               JOIN companies c ON c.company_id = t.company_id
               WHERE t.snapshot_id = ? AND t.year = ?
               ORDER BY c.code''',
            [snapshot_id, year],
        ).fetchall()

        if not any(r[3] == industry for r in base_rows):
            return info['dataset_sha256'], []

        read_years = sorted(set(years_needed) | {year})
        placeholders = ','.join('?' for _ in read_years)
        period_rows = con.execute(
            f'''SELECT company_id, year
                FROM financial_periods
                WHERE snapshot_id = ? AND year IN ({placeholders})''',
            [snapshot_id, *read_years],
        ).fetchall()
        value_rows = con.execute(
            f'''SELECT company_id, year, field, amount
                FROM financial_values
                WHERE snapshot_id = ? AND year IN ({placeholders})''',
            [snapshot_id, *read_years],
        ).fetchall()

    by_comp_periods: dict[str, set[int]] = {}
    for comp_id, p_year in period_rows:
        by_comp_periods.setdefault(comp_id, set()).add(int(p_year))

    by_comp_values: dict[str, dict[int, dict[str, Fraction | None]]] = {}
    for comp_id, v_year, field, amount in value_rows:
        ymap = by_comp_values.setdefault(comp_id, {})
        frow = ymap.setdefault(int(v_year), {})
        frow[field] = Fraction(amount) if amount is not None else None

    from .dataset_reader import select_company_years
    companies = []
    for code, comp_id, display_name, sector in base_rows:
        comp_vals = by_comp_values.get(comp_id, {})
        years = {yr: dict(comp_vals.get(yr, {})) for yr in by_comp_periods.get(comp_id, ())}
        companies.append((code, display_name, sector, years))
    return info['dataset_sha256'], select_company_years(companies, year, industry, years_needed,
                                                        pre_excluded=pre_excluded)


def resolve_ops_source(db_path, snapshot_id, session_id=None) -> tuple[bytes, dict | None] | None:
    """快照对应的样本原文与口径元数据。

    样本数字没变、但报表模板或币种等口径已更新时，返回快照冻结的口径，历史研究不套用新口径。
    样本未登记或数字已变时返回 None，由兼容执行器按快照计算；冻结口径读不出来则停止。
    """
    from .samples import SAMPLES, load_sample

    with _connect(db_path, read_only=True) as con:
        info = _authorize_snapshot(con, snapshot_id, session_id=session_id)
        if info.get('sample_key') not in SAMPLES:
            return None
        raw, _, metadata = load_sample(info['sample_key'])
        if hashlib.sha256(raw).hexdigest() != info['dataset_sha256']:
            return None
        if metadata_digest(metadata) == info['metadata_sha256']:
            return raw, metadata
        frozen = load_snapshot_metadata(con, info)
    if frozen is None:
        raise ValueError('样本口径已更新，且读不到这份快照原来的口径，已停止计算')
    return raw, frozen


def execute_confirmed_plan(
    intent_result: dict,
    *,
    confirmed: bool,
    context: dict,
    blob: bytes | None = None,
    db_path: Path | str | None = None,
    snapshot_id: str | None = None,
    session_id: str | None = None,
    parent_execution: dict | None = None,
    exclude_codes: set[str] | list[str] | None = None,
    ops_source: tuple[bytes, dict | None] | None = None,
) -> dict:
    """Execute a user-confirmed, validated DSL plan and compare against parent universe if given."""
    if confirmed is not True:
        raise ValueError('方案尚未经用户确认，禁止执行查询')

    if not isinstance(intent_result, dict):
        raise ValueError('方案未通过校验，禁止执行查询')
    if intent_result.get('status') not in ('executable', 'executable_with_defaults'):
        raise ValueError('方案未通过校验，禁止执行查询')
    validation_flag = intent_result.get('validation')
    if not isinstance(validation_flag, dict) or validation_flag.get('ok') is not True:
        raise ValueError('方案未通过校验，禁止执行查询')
    plan = intent_result.get('plan')
    if not isinstance(plan, dict):
        raise ValueError('方案未通过校验，禁止执行查询')

    effective_snapshot_id = snapshot_id or context.get('snapshot_id')
    if ops_source is None and db_path is not None and effective_snapshot_id is not None:
        with _connect(db_path, read_only=True) as con:
            info = _authorize_snapshot(con, effective_snapshot_id, session_id=session_id)
            frozen_meta = load_snapshot_metadata(con, info)
        if frozen_meta is None:
            raise ValueError('无法恢复研究快照的冻结口径，已停止计算')
        context = {**context, 'statement_template': frozen_meta.get('statement_template') or 'general'}

    recheck = validate_plan(plan, context)
    if not recheck['ok']:
        raise ValueError(
            recheck.get('missing', {}).get('reason')
            or recheck.get('error')
            or '方案未通过校验，禁止执行查询'
        )
    validated_plan = recheck['plan']

    exclude_set = {str(c).strip() for c in (exclude_codes or []) if str(c).strip()}

    plugin = get_task(validated_plan['task'])
    is_v01_standard = plugin.is_v01_standard(validated_plan, exclude_set)

    saved = None
    if ops_source is not None:
        from .ops.confirmed import execute
        raw, meta = ops_source
        if db_path is not None:
            with _connect(db_path, read_only=True) as con:
                info = _authorize_snapshot(con, effective_snapshot_id, session_id=session_id)
            if hashlib.sha256(raw).hexdigest() != info['dataset_sha256']:
                raise ValueError('研究样本与已确认快照不一致')
            if metadata_digest(meta) != info['metadata_sha256']:
                raise ValueError('研究样本的口径与已确认快照不一致')
        # 报表模板只取自这份口径元数据；context 可能来自当前登记的样本
        result, saved = execute(validated_plan, plugin, raw, meta, None, RULE_VERSION,
                                standard=is_v01_standard, exclude=exclude_set)
    elif is_v01_standard:
        gb = validated_plan['group_by']
        if db_path is not None and effective_snapshot_id is not None:
            result = run_from_snapshot(
                db_path,
                effective_snapshot_id,
                year=validated_plan['year'],
                industry=validated_plan['industry'],
                op=gb['op'],
                threshold_pp=gb['threshold_pp'],
                session_id=session_id,
            )
        elif blob is not None:
            result = run_v01(
                blob,
                year=validated_plan['year'],
                industry=validated_plan['industry'],
                op=gb['op'],
                threshold_pp=gb['threshold_pp'],
            )
        else:
            raise ValueError('缺少数据源：需提供 blob 或 db_path+snapshot_id')
    else:
        from .compat import task_executor
        result = task_executor.execute_extended_dsl(
            validated_plan,
            blob=blob,
            db_path=db_path,
            snapshot_id=effective_snapshot_id,
            session_id=session_id,
            exclude_set=exclude_set,
        )

    universe_digest = _compute_universe_digest(
        result['dataset'],
        validated_plan['year'],
        validated_plan['industry'],
        result,
    )
    summary_kind = validated_plan.get('summary')
    group_diff_pp = _compute_group_diff_pp(result, summary_kind)

    moved_companies: list[dict] = []
    universe_changes = {'added': [], 'removed': []}
    sorted_excludes = sorted(exclude_set)

    if parent_execution is not None:
        parent_excludes = sorted(parent_execution.get('exclude_codes') or [])
        if intent_result.get('same_universe') is True and sorted_excludes == parent_excludes:
            if universe_digest != parent_execution.get('universe_digest'):
                raise ValueError('仅修改分组条件时母样本摘要发生意外变化')

        prev_records = {r['code']: r for r in parent_execution['result']['records']}
        curr_records = {r['code']: r for r in result['records']}
        prev_codes = set(prev_records)
        curr_codes = set(curr_records)
        universe_changes = {
            'added': sorted(curr_codes - prev_codes),
            'removed': sorted(prev_codes - curr_codes),
        }
        for code in sorted(prev_codes & curr_codes):
            if prev_records[code]['observed'] != curr_records[code]['observed']:
                moved_companies.append(
                    {
                        'code': code,
                        'name': curr_records[code]['name'],
                        'from_observed': prev_records[code]['observed'],
                        'to_observed': curr_records[code]['observed'],
                    }
                )

    return {
        **({'_ops': saved} if saved else {}),
        'plan': validated_plan,
        'parent_plan_id': intent_result.get('parent_plan_id'),
        'diff': deepcopy(intent_result.get('diff') or []),
        'same_universe': intent_result.get('same_universe'),
        'mode': intent_result.get('mode'),
        'model_version': intent_result.get('model_version'),
        'prompt_version': intent_result.get('prompt_version'),
        'confirmed': True,
        'snapshot_id': effective_snapshot_id,
        'result': result,
        'universe_digest': universe_digest,
        'moved_companies': moved_companies,
        'universe_changes': universe_changes,
        'group_diff_pp': group_diff_pp,
        'exclude_codes': sorted_excludes,
    }
