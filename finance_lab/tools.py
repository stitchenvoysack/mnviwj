# free signals: https://194-242-56-10.sslip.io/m/gh
"""C1 controlled research tool suite with authorization, budget, retry, caching, and variable construction."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable
from xml.sax.saxutils import escape

from .dictionary import DICT_VERSION, INDICATOR_DICTIONARY, canonical_metric_id, get_metric
from .evidence import (
    _recompute_and_validate_bundle,
    get_execution_by_plan_id,
    get_result_record,
    register_execution,
)
from .intent import validate_plan
from .metrics_engine import evaluate_metric
from .query import _load_panel_from_snapshot, execute_confirmed_plan, resolve_ops_source
from .schema import ALL_REGISTERED_FIELDS, STANDARD_FIELDS, is_registered_field
from .storage import RULE_VERSION, _authorize_snapshot, _connect, get_snapshot_coverage, init_db, run_db_write
from .tasks import allowed_task_ids, get_task_contracts

ALLOWED_TOOLS = (
    'inspect_dataset',
    'query_data',
    'describe',
    'group_compare',
    'plot',
    'compare_results',
    'construct_variable',
)

DEFAULT_MAX_CALLS = 12
DEFAULT_TIMEOUT_SEC = 30.0
DEFAULT_MAX_RETRIES = 1
MAX_QUERY_PREVIEW_ROWS = 50
MAX_EXPR_DEPTH = 4

DISALLOWED_PARAM_KEYS = frozenset(
    {
        'sql',
        'raw_sql',
        'query',
        'url',
        'endpoint',
        'file_path',
        'path',
        'command',
        'shell',
        'code',
        'python',
    }
)

_DESCRIBE_METRICS = tuple(ALL_REGISTERED_FIELDS) + tuple(
    mid
    for mid, spec in INDICATOR_DICTIONARY.items()
    if spec.get('kind') != 'raw' and spec.get('expr_spec')
)

_ALLOWED_CHART_TYPES = ('group_rate_bar', 'company_scatter', 'sensitivity_compare')


class TransientToolError(RuntimeError):
    """Temporary recoverable error triggered during tool execution (eligible for one retry)."""


def _now_ts() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_call_id() -> str:
    return f'CL_{uuid.uuid4().hex[:12]}'


def _find_disallowed_keys(obj: Any, seen: set[int] | None = None) -> list[str]:
    """Recursively scan dicts/lists for forbidden parameter keys while guarding against cycles."""
    if seen is None:
        seen = set()
    hits: list[str] = []
    if isinstance(obj, (dict, list, tuple)):
        obj_id = id(obj)
        if obj_id in seen:
            return hits
        seen.add(obj_id)
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_str = str(k).strip().lower()
            if key_str in DISALLOWED_PARAM_KEYS:
                hits.append(str(k))
            hits.extend(_find_disallowed_keys(v, seen))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            hits.extend(_find_disallowed_keys(item, seen))
    return hits


def _safe_params_json(params: Any) -> str:
    """Serialize tool params safely, falling back cleanly if a cyclic reference is present."""
    try:
        return json.dumps(params, sort_keys=True, ensure_ascii=False, default=str)
    except ValueError:
        return json.dumps({'_unserializable': 'circular_or_invalid'}, ensure_ascii=False)


def _canonical_json_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()[:16]


def _extract_estimand_signature(canon_plan: dict, unit: str | None) -> dict:
    """Extract comparable outcome estimand dimensions from a canonicalized plan and result unit."""
    outcome = canon_plan.get('outcome') or {}
    return {
        'task': canon_plan.get('task'),
        'outcome.metric': outcome.get('metric'),
        'outcome.horizon': outcome.get('horizon'),
        'outcome.event': outcome.get('event'),
        'summary': canon_plan.get('summary'),
        'unit': unit,
    }


def _median_fraction(values: list[Fraction]) -> Fraction:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def build_chart_table_and_svg(
    chart_type: str,
    bundle: dict,
    compare_bundle: dict | None = None,
) -> tuple[list[dict], str]:
    """Deterministically build chart underlying table rows and SVG markup from validated result bundles."""
    if chart_type not in _ALLOWED_CHART_TYPES:
        raise ValueError(f'不支持的图表类型: {chart_type}')

    summary = bundle['summary']
    groups = summary.get('groups') or []
    records = summary.get('records') or []
    plan = bundle['params']
    metric_id = (plan.get('group_by') or {}).get('metric', 'ar_minus_revenue_growth_pp')

    if chart_type == 'group_rate_bar':
        table_rows = []
        for label, grp in zip(('观察组', '对照组'), groups[:2]):
            n = int(grp.get('n') or 0)
            cnt = grp.get('event_count') if 'event_count' in grp else grp.get('down', 0)
            rate = grp.get('rate')
            table_rows.append(
                {
                    'group': label,
                    'count': int(cnt or 0),
                    'n': n,
                    'rate_pct': round(100.0 * float(rate), 2) if rate is not None else None,
                }
            )
        bars = []
        for idx, row in enumerate(table_rows):
            x = 120 + idx * 200
            pct = row['rate_pct'] if row['rate_pct'] is not None else 0.0
            bar_h = max(0.0, min(180.0, pct * 1.8))
            y = 240.0 - bar_h
            val_txt = f"{row['count']}/{row['n']} ({pct:.1f}%)" if row['n'] else '无样本'
            color = '#1f77b4' if idx == 0 else '#ff7f0e'
            bars.append(
                f'<rect x="{x}" y="{y:.1f}" width="90" height="{bar_h:.1f}" fill="{color}" />'
                f'<text x="{x + 45}" y="262" text-anchor="middle" font-size="13">{escape(row["group"])}</text>'
                f'<text x="{x + 45}" y="{max(52.0, y - 6):.1f}" text-anchor="middle" font-size="12">{escape(val_txt)}</text>'
            )
        title = f"分组事件比例图 · {bundle['result_id']}"
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="520" height="300" viewBox="0 0 520 300">'
            '<rect width="520" height="300" fill="#ffffff" />'
            f'<text x="260" y="28" text-anchor="middle" font-size="15" font-weight="bold">{escape(title)}</text>'
            '<line x1="70" y1="240" x2="460" y2="240" stroke="#333333" stroke-width="1.5" />'
            + ''.join(bars)
            + '</svg>'
        )
        return table_rows, svg

    if chart_type == 'company_scatter':
        table_rows = []
        for rec in records:
            x_val = rec.get('gap_pp') if 'gap_pp' in rec else rec.get('metric_value')
            y_val = rec.get('change_pct')
            if y_val is None and 'next_roa_pct' in rec and 'roa_pct' in rec:
                y_val = float(Fraction(str(rec['next_roa_pct'])) - Fraction(str(rec['roa_pct'])))
            table_rows.append(
                {
                    'code': rec['code'],
                    'name': rec['name'],
                    'observed': bool(rec.get('observed')),
                    'x_metric': float(x_val) if x_val is not None else 0.0,
                    'y_outcome_change': float(y_val) if y_val is not None else 0.0,
                    'event_hit': bool(rec.get('event_hit', rec.get('down'))),
                }
            )
        xs = [r['x_metric'] for r in table_rows] or [0.0]
        ys = [r['y_outcome_change'] for r in table_rows] or [0.0]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = (max_x - min_x) or 1.0
        span_y = (max_y - min_y) or 1.0
        dots = []
        for row in table_rows:
            px = 80.0 + ((row['x_metric'] - min_x) / span_x) * 360.0
            py = 240.0 - ((row['y_outcome_change'] - min_y) / span_y) * 170.0
            color = '#1f77b4' if row['observed'] else '#7f7f7f'
            dots.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="5" fill="{color}" />'
                f'<text x="{px + 7:.1f}" y="{py + 3:.1f}" font-size="11">{escape(row["name"])}</text>'
            )
        title = f"企业分布散点图 ({metric_id}) · {bundle['result_id']}"
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="520" height="300" viewBox="0 0 520 300">'
            '<rect width="520" height="300" fill="#ffffff" />'
            f'<text x="260" y="28" text-anchor="middle" font-size="15" font-weight="bold">{escape(title)}</text>'
            '<line x1="70" y1="250" x2="470" y2="250" stroke="#333333" stroke-width="1" />'
            '<line x1="70" y1="55" x2="70" y2="250" stroke="#333333" stroke-width="1" />'
            + ''.join(dots)
            + '</svg>'
        )
        return table_rows, svg

    # sensitivity_compare
    if compare_bundle is None:
        raise ValueError('sensitivity_compare 图表需要提供 compare_result_id')
    bundles = [('基准方案', bundle), ('对照方案', compare_bundle)]
    table_rows = []
    bars = []
    for b_idx, (scheme_label, bdl) in enumerate(bundles):
        b_groups = bdl['summary'].get('groups') or []
        for g_idx, g_label in enumerate(('观察组', '对照组')):
            grp = b_groups[g_idx] if g_idx < len(b_groups) else {'n': 0, 'rate': None}
            n = int(grp.get('n') or 0)
            cnt = grp.get('event_count') if 'event_count' in grp else grp.get('down', 0)
            rate = grp.get('rate')
            pct = round(100.0 * float(rate), 2) if rate is not None else None
            table_rows.append(
                {
                    'scheme': scheme_label,
                    'result_id': bdl['result_id'],
                    'group': g_label,
                    'count': int(cnt or 0),
                    'n': n,
                    'rate_pct': pct,
                }
            )
            x = 90 + b_idx * 220 + g_idx * 85
            val_h = max(0.0, min(170.0, (pct or 0.0) * 1.7))
            y = 240.0 - val_h
            color = '#1f77b4' if g_idx == 0 else '#ff7f0e'
            lbl = f'{scheme_label}-{g_label}'
            val_txt = f'{cnt}/{n}' if n else '空'
            bars.append(
                f'<rect x="{x}" y="{y:.1f}" width="60" height="{val_h:.1f}" fill="{color}" />'
                f'<text x="{x + 30}" y="262" text-anchor="middle" font-size="10">{escape(lbl)}</text>'
                f'<text x="{x + 30}" y="{max(52.0, y - 5):.1f}" text-anchor="middle" font-size="11">{escape(val_txt)}</text>'
            )
    title = f"敏感性对比图 · {bundle['result_id']} vs {compare_bundle['result_id']}"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="520" height="300" viewBox="0 0 520 300">'
        '<rect width="520" height="300" fill="#ffffff" />'
        f'<text x="260" y="28" text-anchor="middle" font-size="14" font-weight="bold">{escape(title)}</text>'
        '<line x1="60" y1="240" x2="480" y2="240" stroke="#333333" stroke-width="1.5" />'
        + ''.join(bars)
        + '</svg>'
    )
    return table_rows, svg


def compare_recomputed_bundles(
    base_bundle: dict,
    base_recomp: dict,
    comp_bundle: dict,
    comp_recomp: dict,
) -> dict:
    """Compare two recomputed result bundles purely offline without database access."""
    base_id = str(base_bundle.get('result_id') or base_bundle.get('summary', {}).get('id') or '')
    comp_id = str(comp_bundle.get('result_id') or comp_bundle.get('summary', {}).get('id') or '')

    prev_recs = {r['code']: r for r in (base_bundle.get('summary') or {}).get('records') or []}
    curr_recs = {r['code']: r for r in (comp_bundle.get('summary') or {}).get('records') or []}
    prev_codes = set(prev_recs)
    curr_codes = set(curr_recs)

    moved = [
        {
            'code': code,
            'name': curr_recs[code]['name'],
            'from_observed': bool(prev_recs[code]['observed']),
            'to_observed': bool(curr_recs[code]['observed']),
        }
        for code in sorted(prev_codes & curr_codes)
        if bool(prev_recs[code]['observed']) != bool(curr_recs[code]['observed'])
    ]

    base_estimand = _extract_estimand_signature(base_recomp['canon_plan'], base_bundle.get('unit'))
    compare_estimand = _extract_estimand_signature(comp_recomp['canon_plan'], comp_bundle.get('unit'))
    estimand_differences = [
        {'field': field, 'base': base_estimand[field], 'compare': compare_estimand[field]}
        for field in ('task', 'outcome.metric', 'outcome.horizon', 'outcome.event', 'summary', 'unit')
        if base_estimand[field] != compare_estimand[field]
    ]
    comparable = (
        base_estimand['task'] == 'compare'
        and compare_estimand['task'] == 'compare'
        and not estimand_differences
    )

    ex1 = base_recomp.get('exact_diff_pp')
    ex2 = comp_recomp.get('exact_diff_pp')
    diff1 = base_recomp['diff_pp']
    diff2 = comp_recomp['diff_pp']
    base_is_zero = (ex1 == 0) if ex1 is not None else None
    compare_is_zero = (ex2 == 0) if ex2 is not None else None

    if not comparable:
        diff_change = None
        dir_reversed = False
        diff_disappeared = False
        diff_emerged = False
        both_zero = False
        compare_direction = None
        diff_fields = '、'.join(d['field'] for d in estimand_differences) or 'task'
        comparability_reason = (
            f'两次方案口径不一致（{diff_fields}），不可直接计算差值变化或判定方向反转/差异消失'
        )
    elif ex1 is not None and ex2 is not None:
        diff_change = float(ex2 - ex1)
        dir_reversed = bool((ex1 > 0 and ex2 < 0) or (ex1 < 0 and ex2 > 0))
        diff_disappeared = bool(ex1 != 0 and ex2 == 0)
        diff_emerged = bool(ex1 == 0 and ex2 != 0)
        both_zero = bool(ex1 == 0 and ex2 == 0)
        compare_direction = 'positive' if ex2 > 0 else ('negative' if ex2 < 0 else 'zero')
        comparability_reason = None
    else:
        diff_change = None
        dir_reversed = False
        diff_disappeared = False
        diff_emerged = False
        both_zero = False
        compare_direction = None
        comparability_reason = None

    return {
        'ok': True,
        'base_result_id': base_id,
        'compare_result_id': comp_id,
        'comparable': comparable,
        'comparability_reason': comparability_reason,
        'estimand_differences': estimand_differences,
        'base_estimand': base_estimand,
        'compare_estimand': compare_estimand,
        'moved_companies': moved,
        'added_codes': sorted(curr_codes - prev_codes),
        'removed_codes': sorted(prev_codes - curr_codes),
        'base_exact_diff_pp': ex1,
        'compare_exact_diff_pp': ex2,
        'base_group_diff_pp': diff1,
        'compare_group_diff_pp': diff2,
        'base_is_zero': base_is_zero,
        'compare_is_zero': compare_is_zero,
        'group_diff_change_pp': diff_change,
        'direction_reversed': dir_reversed,
        'diff_disappeared': diff_disappeared,
        'diff_emerged': diff_emerged,
        'both_zero': both_zero,
        'compare_direction': compare_direction,
    }


def classify_comparison_evidence(
    comp_res: dict,
    *,
    empty_group: bool = False,
    requested_exclude_codes: list[str] | None = None,
    narrowing_ratio: float = 0.6,
) -> tuple[str, dict]:
    """Deterministically classify a verified comparison outcome without trusting external notes."""
    removed_codes = comp_res.get('removed_codes') or []
    base_diff = comp_res.get('base_group_diff_pp')
    comp_diff = comp_res.get('compare_group_diff_pp')

    fields: dict[str, Any] = {
        'comparable': bool(comp_res.get('comparable')),
        'comparability_reason': comp_res.get('comparability_reason'),
        'base_group_diff_pp': base_diff,
        'compare_group_diff_pp': comp_diff,
        'base_is_zero': comp_res.get('base_is_zero'),
        'compare_is_zero': comp_res.get('compare_is_zero'),
        'group_diff_change_pp': comp_res.get('group_diff_change_pp'),
        'direction_reversed': bool(comp_res.get('direction_reversed')),
        'diff_disappeared': bool(comp_res.get('diff_disappeared')),
        'diff_emerged': bool(comp_res.get('diff_emerged')),
        'both_zero': bool(comp_res.get('both_zero')),
        'compare_direction': comp_res.get('compare_direction'),
        'moved_companies': comp_res.get('moved_companies') or [],
        'added_codes': comp_res.get('added_codes') or [],
        'removed_codes': removed_codes,
        'inconclusive_reason': None,
        'sensitivity_flag': None,
        'program_note': '',
    }

    if not fields['comparable']:
        fields['program_note'] = (
            f"与主分析估计对象不同（{fields['comparability_reason'] or '口径不一致'}），仅作替代视角参考，不直接对比差值或作为主分析反证。"
        )
        return 'alternative_perspective', fields

    if requested_exclude_codes and not removed_codes:
        reason = '请求排除指定企业但实际未移除任何有效样本，不可计入支持证据。'
        fields['inconclusive_reason'] = reason
        fields['program_note'] = reason
        return 'inconclusive', fields

    if empty_group or comp_diff is None or base_diff is None:
        reason = '当前条件下存在空组（无样本）或缺少有效差值，无法估计组间差异，禁止计入支持或反对证据。'
        fields['inconclusive_reason'] = reason
        fields['program_note'] = reason
        return 'inconclusive', fields

    if fields['diff_emerged']:
        dir_label = '正值（观察组高于对照组）' if fields['compare_direction'] == 'positive' else '负值（观察组低于对照组）'
        fields['sensitivity_flag'] = 'gap_emerged_from_zero'
        fields['program_note'] = (
            f'原样本主分析差值为 0.00 pp，调整条件或移除样本后出现 {dir_label}（{comp_diff:+.2f} pp），反映对样本或门槛敏感。'
        )
        return 'contrary', fields

    if fields['both_zero']:
        reason = '主分析与本次检查差值均为 0.00 pp，仅说明当前条件下未观察到组间差异，不作为独立支持佐证。'
        fields['inconclusive_reason'] = reason
        fields['program_note'] = reason
        return 'inconclusive', fields

    if fields['direction_reversed']:
        fields['program_note'] = (
            f'方向反转：主分析差值 {base_diff:+.2f} pp，当前检查差值 {comp_diff:+.2f} pp。'
        )
        return 'contrary', fields

    if fields['diff_disappeared']:
        fields['program_note'] = (
            f'组间差值消失（归零）：主分析差值 {base_diff:+.2f} pp，当前检查差值 0.00 pp。'
        )
        return 'contrary', fields

    if base_diff != 0 and abs(comp_diff) < abs(base_diff) * narrowing_ratio:
        fields['sensitivity_flag'] = 'gap_narrowed_below_60pct'
        fields['program_note'] = (
            f'方向与主分析一致，但组间差由 {base_diff:+.2f} pp 收窄至 {comp_diff:+.2f} pp（低于基准 60%），提示对条件较敏感。'
        )
        return 'supporting', fields

    fields['program_note'] = (
        f'方向与主分析一致：主分析差值 {base_diff:+.2f} pp，当前检查差值 {comp_diff:+.2f} pp。'
    )
    return 'supporting', fields


_GROUP_COMPARE_CONTROL_KEYS = frozenset(
    {
        'snapshot_id',
        'session_id',
        'parent_plan_id',
        'parent_result_id',
        'exclude_codes',
        'is_primary',
    }
)
_GROUP_COMPARE_FULL_PLAN_KEYS = frozenset({'plan'})
_GROUP_COMPARE_FLAT_PLAN_KEYS = frozenset(
    {
        'task',
        'year',
        'industry',
        'metric',
        'op',
        'threshold_pp',
        'outcome',
        'summary',
        'group_by',
    }
)
_GROUP_COMPARE_ALLOWED_KEYS = (
    _GROUP_COMPARE_CONTROL_KEYS | _GROUP_COMPARE_FULL_PLAN_KEYS | _GROUP_COMPARE_FLAT_PLAN_KEYS
)


def validate_group_compare_params(params: Any, cov: dict) -> dict:
    """Side-effect-free validation and canonicalization of group_compare parameters shared by C1 and C2."""
    if not isinstance(params, dict):
        return {
            'ok': False,
            'status': 'rejected',
            'error_code': 'invalid_params',
            'error': 'group_compare 参数必须为 JSON 对象',
        }

    def _invalid(msg: str) -> dict:
        return {
            'ok': False,
            'status': 'rejected',
            'failure_kind': 'request_error',
            'error_code': 'invalid_params',
            'error': msg,
            'allowed_fields': ['plan', 'exclude_codes'],
        }

    unknown = set(params) - _GROUP_COMPARE_ALLOWED_KEYS
    if unknown:
        return _invalid(f'group_compare 包含未知或拼写错误的参数: {sorted(unknown)}')

    if 'plan' in params and params['plan'] is not None and (set(params) & _GROUP_COMPARE_FLAT_PLAN_KEYS):
        return _invalid('group_compare 不能同时传入完整 plan 与平铺方案参数')
    if 'group_by' in params and ({'metric', 'op', 'threshold_pp'} & set(params)):
        return _invalid('group_compare 不能同时传入 group_by 与 metric/op/threshold_pp')

    parent_plan_id = params.get('parent_plan_id')
    if parent_plan_id is not None and (not isinstance(parent_plan_id, str) or not parent_plan_id.strip()):
        return _invalid('parent_plan_id 必须为非空字符串')
    parent_plan_id = parent_plan_id.strip() if isinstance(parent_plan_id, str) else None

    parent_result_id = params.get('parent_result_id')
    if parent_result_id is not None and (not isinstance(parent_result_id, str) or not parent_result_id.strip()):
        return _invalid('parent_result_id 必须为非空字符串')
    parent_result_id = parent_result_id.strip() if isinstance(parent_result_id, str) else None

    exclude_codes = params.get('exclude_codes')
    if exclude_codes is not None:
        if not isinstance(exclude_codes, list) or not all(isinstance(c, str) and c.strip() for c in exclude_codes):
            return _invalid('exclude_codes 必须为非空字符串列表')
        norm_excludes = sorted({c.strip() for c in exclude_codes})
    else:
        norm_excludes = []

    if 'is_primary' in params and type(params['is_primary']) is not bool:
        return _invalid('is_primary 必须为布尔值')

    if 'plan' in params and params['plan'] is not None:
        if not isinstance(params['plan'], dict):
            return _invalid('plan 必须为 JSON 对象')
        plan = deepcopy(params['plan'])
        plan.setdefault('sample', cov.get('sample'))
    else:
        year = params.get('year')
        industry = params.get('industry')
        task = params.get('task', 'compare')
        if 'group_by' in params:
            if not isinstance(params['group_by'], dict):
                return _invalid('group_by 必须为 JSON 对象')
            group_by = deepcopy(params['group_by'])
        else:
            group_by = {
                'metric': params.get('metric', 'ar_minus_revenue_growth_pp'),
                'op': params.get('op', 'gt'),
                'threshold_pp': params.get('threshold_pp', 0),
            }
        plan = {
            'task': task,
            'sample': cov.get('sample'),
            'year': year,
            'industry': industry,
            'group_by': group_by,
            'summary': params.get('summary', 'event_rate'),
        }
        if 'outcome' in params and params['outcome'] is not None and not isinstance(params['outcome'], dict):
            return _invalid('outcome 必须为 JSON 对象')
        if task == 'compare':
            plan['outcome'] = deepcopy(
                params.get('outcome') or {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}
            )
        elif 'outcome' in params and params['outcome'] is not None:
            plan['outcome'] = deepcopy(params['outcome'])

    check = validate_plan(plan, cov)
    if not check['ok']:
        reason = check.get('missing', {}).get('reason') or check.get('error') or '参数未通过校验'
        return {
            'ok': False,
            'status': check.get('status', 'invalid_plan'),
            'failure_kind': 'request_error',
            'error_code': check.get('status', 'invalid_plan'),
            'error': reason,
            'allowed_fields': ['plan', 'exclude_codes'],
            'missing': check.get('missing'),
            'alternatives': check.get('alternatives'),
        }

    return {
        'ok': True,
        'plan': check['plan'],
        'parent_plan_id': parent_plan_id,
        'parent_result_id': parent_result_id,
        'exclude_codes': norm_excludes,
        'is_primary': params.get('is_primary'),
    }


def get_tool_schemas() -> dict[str, dict]:
    """Generate compact, canonical tool schemas from C1 shared constants for agent prompts."""
    return {
        'inspect_dataset': {
            'tool_name': 'inspect_dataset',
            'allowed_params': [],
            'canonical_format': {},
            'description': '查看当前授权快照的年份覆盖、样本量、字段缺失率与可用指标。',
        },
        'describe': {
            'tool_name': 'describe',
            'allowed_params': ['year', 'industry', 'metric', 'exclude_codes'],
            'metrics': list(_DESCRIBE_METRICS),
            'canonical_format': {
                'year': 2023,
                'industry': '制造业',
                'metric': 'ar_minus_revenue_growth_pp',
            },
            'description': '计算单一分组或原始指标的分位数/均值/极值企业与排除情况。',
        },
        'query_data': {
            'tool_name': 'query_data',
            'allowed_params': ['year', 'industry', 'codes', 'fields', 'limit'],
            'fields': list(ALL_REGISTERED_FIELDS),
            'max_limit': MAX_QUERY_PREVIEW_ROWS,
            'canonical_format': {
                'year': 2023,
                'industry': '制造业',
                'fields': list(STANDARD_FIELDS),
                'limit': 20,
            },
            'description': f'参数化预览当前授权快照行数据（单次最多 {MAX_QUERY_PREVIEW_ROWS} 条）。',
        },
        'group_compare': {
            'tool_name': 'group_compare',
            'allowed_params': ['plan', 'exclude_codes'],
            'supported_tasks': list(allowed_task_ids()),
            'task_contracts': get_task_contracts(),
            'canonical_format': {
                'plan': {
                    'task': 'compare',
                    'sample': '<沿用 primary_plan.sample>',
                    'year': '<integer>',
                    'industry': '<string>',
                    'group_by': {
                        'metric': 'ar_minus_revenue_growth_pp | revenue_growth_pct | ar_growth_pct',
                        'op': 'gt | ge | lt | le',
                        'threshold_pp': '<number>',
                    },
                    'outcome': {
                        'metric': 'roa | net_margin',
                        'horizon': 1,
                        'event': 'decrease | increase | change_magnitude',
                    },
                    'summary': 'event_rate | mean_diff',
                },
                'exclude_codes': [],
            },
            'rules': [
                '仅使用上述单一格式：plan（完整方案副本按需改条件）和可选 exclude_codes（要移除的企业 code 列表）。',
                'sample 只能写在 plan 内部，禁止将 sample、exploratory、is_primary 或 parent_plan_id 放在 params 顶层。',
                'observed=true 表示观察组，observed=false 表示对照组；父方案绑定、探索标记与数据权限均由程序自动管理。',
            ],
            'description': '按规范 plan 执行受控分组比较或企业筛选并自动持久化结果。',
        },
        'compare_results': {
            'tool_name': 'compare_results',
            'allowed_params': ['base_result_id', 'compare_result_id'],
            'canonical_format': {
                'base_result_id': '<RS_...>',
                'compare_result_id': '<RS_...>',
            },
            'description': '只读核对两份结果的同口径可比性、精确差值变化与换组/移除名单。',
        },
        'plot': {
            'tool_name': 'plot',
            'allowed_params': ['result_id', 'chart_type', 'compare_result_id'],
            'chart_types': list(_ALLOWED_CHART_TYPES),
            'canonical_format': {
                'result_id': '<RS_...>',
                'chart_type': 'group_rate_bar',
            },
            'description': '依据持久化结果生成确定性 SVG 图表与核验底表。',
        },
        'construct_variable': {
            'tool_name': 'construct_variable',
            'allowed_params': ['year', 'industry', 'role', 'name', 'expr', 'max_depth'],
            'max_depth': MAX_EXPR_DEPTH,
            'canonical_format': {
                'year': 2023,
                'industry': '制造业',
                'role': 'group | outcome',
                'name': 'custom_metric',
                'expr': {'op': 'field', 'field': 'ar'},
            },
            'description': '受控 AST 衍生变量计算（role=group 禁止使用未来年份，强制检查量纲与深度）。',
        },
    }


class ToolRunner:
    """Controlled tool dispatcher enforcing permissions, budgets, retries, caching, and DB tracing."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        study_id: str,
        session_id: str,
        snapshot_id: str,
        max_calls: int = DEFAULT_MAX_CALLS,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        max_retries: int = DEFAULT_MAX_RETRIES,
        chart_dir: Path | str | None = None,
        fault_injector: Callable[[str, dict, int], None] | None = None,
    ) -> None:
        if not session_id or not isinstance(session_id, str):
            raise ValueError('必须提供有效的 session_id')
        if not study_id or not isinstance(study_id, str):
            raise ValueError('必须提供有效的 study_id')
        if not snapshot_id or not isinstance(snapshot_id, str):
            raise ValueError('必须提供有效的 snapshot_id')
        if max_calls <= 0:
            raise ValueError('max_calls 必须为正整数')
        if timeout_sec <= 0:
            raise ValueError('timeout_sec 必须大于 0')
        if max_retries < 0:
            raise ValueError('max_retries 不能为负数')

        self.db_path = Path(db_path)
        self.study_id = study_id
        self.session_id = session_id
        self.snapshot_id = snapshot_id
        self.max_calls = int(max_calls)
        self.timeout_sec = float(timeout_sec)
        self.max_retries = int(max_retries)
        self.chart_dir = Path(chart_dir) if chart_dir is not None else None
        self.fault_injector = fault_injector

        init_db(self.db_path)
        with _connect(self.db_path, read_only=True) as con:
            study_row = con.execute(
                'SELECT session_id, snapshot_id FROM studies WHERE study_id = ?',
                [self.study_id],
            ).fetchone()
            if study_row is None:
                raise KeyError(f'研究记录不存在: {self.study_id}')
            if study_row[0] != self.session_id:
                raise PermissionError(f'无权在其他会话的研究上运行工具: {self.study_id}')
            if study_row[1] != self.snapshot_id:
                raise ValueError(f'研究快照 {study_row[1]} 与工具绑定快照 {self.snapshot_id} 不一致')
            _authorize_snapshot(con, self.snapshot_id, session_id=self.session_id)

        self.used_calls = 0
        self.retry_count = 0
        self.cache_hits = 0
        self.cancelled = False
        self.cancel_reason: str | None = None
        self.call_history: list[dict] = []
        self._cache: dict[str, dict] = {}
        self._executions_by_plan_id: dict[str, dict] = {}
        self._executions_by_result_id: dict[str, dict] = {}
        self._round_counter = 0

    def cancel(self, reason: str = '用户中止') -> None:
        """Abort further tool calls in this runner."""
        self.cancelled = True
        self.cancel_reason = str(reason or '用户中止')

    def budget_status(self) -> dict:
        """Return current call budget and retry counters."""
        return {
            'used_calls': self.used_calls,
            'max_calls': self.max_calls,
            'remaining_calls': max(0, self.max_calls - self.used_calls),
            'retry_count': self.retry_count,
            'cache_hits': self.cache_hits,
            'cancelled': self.cancelled,
            'cancel_reason': self.cancel_reason,
        }

    def _log_call_to_db(
        self,
        *,
        plan_id: str,
        round_no: int,
        tool_name: str,
        params_json: str,
        started_at: datetime,
        ended_at: datetime,
        error: str | None,
        retry_no: int,
        request_id: str | None = None,
    ) -> str:
        call_id = _new_call_id()
        input_summary = f'snapshot={self.snapshot_id}; study={self.study_id}'
        if request_id:
            input_summary = f'{input_summary}; req={request_id}'
        def _write_call() -> None:
            with _connect(self.db_path) as con:
                con.execute(
                    '''INSERT INTO calls(
                        call_id, plan_id, round_no, tool_name, params_json,
                        input_summary, started_at, ended_at, error, retry_no
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    [
                        call_id,
                        plan_id,
                        int(round_no),
                        str(tool_name),
                        params_json,
                        input_summary,
                        started_at,
                        ended_at,
                        error,
                        int(retry_no),
                    ],
                )

        run_db_write(self.db_path, _write_call)
        return call_id

    def _make_cache_key(self, tool_name: str, params: dict) -> str | None:
        try:
            payload = {
                'snapshot_id': self.snapshot_id,
                'dict_version': DICT_VERSION,
                'rule_version': RULE_VERSION,
                'tool_name': tool_name,
                'params': params,
            }
            return _canonical_json_sha256(payload)
        except (TypeError, ValueError):
            return None

    def _reject(
        self,
        *,
        tool_name: str,
        round_no: int,
        params_json: str,
        status: str,
        error_code: str,
        reason: str,
        retry_no: int = 0,
        started_at: datetime | None = None,
        record_db: bool = True,
        request_id: str | None = None,
    ) -> dict:
        now = _now_ts()
        t0 = started_at or now
        call_id = None
        if record_db:
            call_id = self._log_call_to_db(
                plan_id=f'AUDIT:{self.study_id}',
                round_no=round_no,
                tool_name=tool_name,
                params_json=params_json,
                started_at=t0,
                ended_at=now,
                error=f'{error_code}: {reason}',
                retry_no=retry_no,
                request_id=request_id,
            )
        resp = {
            'ok': False,
            'status': status,
            'error_code': error_code,
            'error': reason,
            'tool_name': tool_name,
            'call_id': call_id,
            'snapshot_id': self.snapshot_id,
            'study_id': self.study_id,
            'cached': False,
            'duplicate_reused': False,
            'retry_no': retry_no,
            'budget': self.budget_status(),
        }
        self.call_history.append(deepcopy(resp))
        return resp

    def call(self, tool_name: str, params: dict | None = None, *, round_no: int | None = None) -> dict:
        """Dispatch a controlled tool call with validation, authorization, budget, retry, and caching."""
        self._round_counter += 1
        eff_round = int(round_no if round_no is not None else self._round_counter)
        raw_params = {} if params is None else params
        params_json = _safe_params_json(raw_params)
        request_id = f'REQ_{uuid.uuid4().hex[:12]}'

        if self.cancelled:
            return self._reject(
                tool_name=str(tool_name),
                round_no=eff_round,
                params_json=params_json,
                status='cancelled',
                error_code='cancelled',
                reason=f'研究工具调用已中止: {self.cancel_reason}',
                request_id=request_id,
            )

        if tool_name not in ALLOWED_TOOLS:
            return self._reject(
                tool_name=str(tool_name),
                round_no=eff_round,
                params_json=params_json,
                status='rejected',
                error_code='disallowed_tool',
                reason=f'未开放或禁止调用的工具: {tool_name}',
                request_id=request_id,
            )

        if not isinstance(raw_params, dict):
            return self._reject(
                tool_name=tool_name,
                round_no=eff_round,
                params_json=params_json,
                status='rejected',
                error_code='invalid_params',
                reason='工具参数必须为 JSON 对象',
                request_id=request_id,
            )

        bad_keys = _find_disallowed_keys(raw_params)
        if bad_keys:
            return self._reject(
                tool_name=tool_name,
                round_no=eff_round,
                params_json=params_json,
                status='rejected',
                error_code='disallowed_param',
                reason=f"包含越权参数键: {', '.join(sorted(set(bad_keys)))}",
                request_id=request_id,
            )

        if 'session_id' in raw_params and raw_params['session_id'] != self.session_id:
            return self._reject(
                tool_name=tool_name,
                round_no=eff_round,
                params_json=params_json,
                status='rejected',
                error_code='cross_session_forbidden',
                reason='禁止覆盖工具绑定的会话编号',
                request_id=request_id,
            )

        if 'snapshot_id' in raw_params and raw_params['snapshot_id'] != self.snapshot_id:
            return self._reject(
                tool_name=tool_name,
                round_no=eff_round,
                params_json=params_json,
                status='rejected',
                error_code='snapshot_mismatch',
                reason=f"仅可访问当前授权快照 {self.snapshot_id}，拒绝 {raw_params['snapshot_id']}",
                request_id=request_id,
            )

        cache_key = self._make_cache_key(tool_name, raw_params)
        if cache_key and cache_key in self._cache:
            with _connect(self.db_path, read_only=True) as con:
                _authorize_snapshot(con, self.snapshot_id, session_id=self.session_id)
            self.cache_hits += 1
            cached_resp = deepcopy(self._cache[cache_key])
            cached_resp['cached'] = True
            cached_resp['duplicate_reused'] = True
            cached_resp['budget'] = self.budget_status()
            self.call_history.append(deepcopy(cached_resp))
            return cached_resp

        attempt = 0
        while True:
            if self.used_calls >= self.max_calls:
                return self._reject(
                    tool_name=tool_name,
                    round_no=eff_round,
                    params_json=params_json,
                    status='budget_exhausted',
                    error_code='budget_exhausted',
                    reason=f'已达到工具调用上限（{self.used_calls}/{self.max_calls}）',
                    retry_no=attempt,
                    request_id=request_id,
                )

            self.used_calls += 1
            t0 = _now_ts()
            mono_start = time.monotonic()
            deadline = mono_start + self.timeout_sec
            try:
                if self.fault_injector is not None:
                    self.fault_injector(tool_name, raw_params, attempt)

                outcome = self._dispatch_tool(
                    tool_name,
                    raw_params,
                    eff_round,
                    deadline=deadline,
                    retry_no=attempt,
                    request_id=request_id,
                )

                # Tools that persist/write (group_compare, plot) verify deadline atomically right before commit/write.
                if tool_name not in ('group_compare', 'plot') and time.monotonic() > deadline:
                    elapsed = time.monotonic() - mono_start
                    raise TimeoutError(f'工具执行耗时 {elapsed:.2f}s 超过上限 {self.timeout_sec:.2f}s')

                t1 = _now_ts()
                if outcome.get('ok', True):
                    # group_compare already persists its plan/call/result atomically inside register_execution
                    if outcome.get('_already_logged_call_id'):
                        call_id = outcome.pop('_already_logged_call_id')
                    else:
                        call_id = self._log_call_to_db(
                            plan_id=outcome.get('plan_id') or f'TOOL:{self.study_id}',
                            round_no=eff_round,
                            tool_name=tool_name,
                            params_json=params_json,
                            started_at=t0,
                            ended_at=t1,
                            error=None,
                            retry_no=attempt,
                            request_id=request_id,
                        )
                    resp = {
                        'ok': True,
                        'status': outcome.get('status', 'ok'),
                        'error_code': None,
                        'error': None,
                        'tool_name': tool_name,
                        'call_id': call_id,
                        'request_id': request_id,
                        'snapshot_id': self.snapshot_id,
                        'study_id': self.study_id,
                        'cached': False,
                        'duplicate_reused': False,
                        'retry_no': attempt,
                        'budget': self.budget_status(),
                        **outcome,
                    }
                    if cache_key:
                        self._cache[cache_key] = deepcopy(resp)
                    self.call_history.append(deepcopy(resp))
                    return resp

                # Controlled non-retryable tool outcome (e.g., missing_years, lookahead_leakage)
                err_code = outcome.get('error_code') or 'tool_error'
                err_msg = outcome.get('error') or '工具返回失败状态'
                call_id = self._log_call_to_db(
                    plan_id=f'AUDIT:{self.study_id}',
                    round_no=eff_round,
                    tool_name=tool_name,
                    params_json=params_json,
                    started_at=t0,
                    ended_at=t1,
                    error=f'{err_code}: {err_msg}',
                    retry_no=attempt,
                    request_id=request_id,
                )
                resp = {
                    'ok': False,
                    'tool_name': tool_name,
                    'call_id': call_id,
                    'request_id': request_id,
                    'snapshot_id': self.snapshot_id,
                    'study_id': self.study_id,
                    'cached': False,
                    'duplicate_reused': False,
                    'retry_no': attempt,
                    'budget': self.budget_status(),
                    **outcome,
                }
                self.call_history.append(deepcopy(resp))
                return resp

            except (TimeoutError, TransientToolError) as exc:
                is_timeout = isinstance(exc, TimeoutError)
                err_code = 'timeout' if is_timeout else 'transient_error'
                t1 = _now_ts()
                self._log_call_to_db(
                    plan_id=f'AUDIT:{self.study_id}',
                    round_no=eff_round,
                    tool_name=tool_name,
                    params_json=params_json,
                    started_at=t0,
                    ended_at=t1,
                    error=f'{err_code}: {exc}',
                    retry_no=attempt,
                    request_id=request_id,
                )
                if attempt < self.max_retries:
                    attempt += 1
                    self.retry_count += 1
                    continue
                resp = {
                    'ok': False,
                    'status': 'failed',
                    'error_code': err_code,
                    'error': str(exc),
                    'tool_name': tool_name,
                    'call_id': None,
                    'request_id': request_id,
                    'snapshot_id': self.snapshot_id,
                    'study_id': self.study_id,
                    'cached': False,
                    'duplicate_reused': False,
                    'retry_no': attempt,
                    'budget': self.budget_status(),
                }
                self.call_history.append(deepcopy(resp))
                return resp

            except PermissionError as exc:
                return self._reject(
                    tool_name=tool_name,
                    round_no=eff_round,
                    params_json=params_json,
                    status='rejected',
                    error_code='cross_session_forbidden',
                    reason=str(exc),
                    retry_no=attempt,
                    started_at=t0,
                    request_id=request_id,
                )

            except (ValueError, KeyError) as exc:
                return self._reject(
                    tool_name=tool_name,
                    round_no=eff_round,
                    params_json=params_json,
                    status='rejected',
                    error_code='invalid_params',
                    reason=str(exc),
                    retry_no=attempt,
                    started_at=t0,
                    request_id=request_id,
                )

    def _dispatch_tool(
        self,
        tool_name: str,
        params: dict,
        round_no: int,
        *,
        deadline: float | None = None,
        retry_no: int = 0,
        request_id: str | None = None,
    ) -> dict:
        if tool_name == 'inspect_dataset':
            return self._tool_inspect_dataset(params)
        if tool_name == 'query_data':
            return self._tool_query_data(params)
        if tool_name == 'describe':
            return self._tool_describe(params)
        if tool_name == 'group_compare':
            return self._tool_group_compare(
                params,
                round_no=round_no,
                deadline=deadline,
                retry_no=retry_no,
                request_id=request_id,
            )
        if tool_name == 'compare_results':
            return self._tool_compare_results(params)
        if tool_name == 'plot':
            return self._tool_plot(params, deadline=deadline)
        if tool_name == 'construct_variable':
            return self._tool_construct_variable(params)
        raise ValueError(f'未知工具: {tool_name}')

    def _tool_inspect_dataset(self, params: dict) -> dict:
        allowed_keys = {'snapshot_id', 'session_id'}
        unknown = set(params) - allowed_keys
        if unknown:
            raise ValueError(f'inspect_dataset 包含未支持参数: {sorted(unknown)}')

        cov = get_snapshot_coverage(self.db_path, self.snapshot_id, session_id=self.session_id)
        with _connect(self.db_path, read_only=True) as con:
            total_rows = int(
                con.execute(
                    'SELECT COUNT(*) FROM financial_periods WHERE snapshot_id = ?',
                    [self.snapshot_id],
                ).fetchone()[0]
                or 0
            )
            field_counts = con.execute(
                '''SELECT field, COUNT(CASE WHEN amount IS NOT NULL THEN 1 ELSE NULL END)
                   FROM financial_values
                   WHERE snapshot_id = ?
                   GROUP BY field''',
                [self.snapshot_id],
            ).fetchall()

        counts_map = {str(f): int(cnt or 0) for f, cnt in field_counts}
        fields_in_snap = [f for f in ALL_REGISTERED_FIELDS if f in counts_map] or list(STANDARD_FIELDS)
        missing_rates = {
            field: (float(Fraction(max(0, total_rows - counts_map.get(field, 0)), total_rows)) if total_rows else 1.0)
            for field in fields_in_snap
        }
        available_fields_set = set(cov.get('available_fields') or ())
        available_metrics = [
            entry['metric_id']
            for entry in INDICATOR_DICTIONARY.values()
            if entry.get('kind') != 'raw'
            and entry.get('expr_spec')
            and all(dep in available_fields_set for dep in entry.get('depends_on', ()))
        ]
        return {
            'ok': True,
            'coverage': cov,
            'total_panel_rows': total_rows,
            'field_missing_rates': missing_rates,
            'available_metrics': sorted(available_metrics),
        }

    def _tool_query_data(self, params: dict) -> dict:
        allowed_keys = {'snapshot_id', 'session_id', 'year', 'industry', 'codes', 'fields', 'limit'}
        unknown = set(params) - allowed_keys
        if unknown:
            raise ValueError(f'query_data 包含未支持参数: {sorted(unknown)}')

        limit = params.get('limit', 20)
        if type(limit) is not int or limit <= 0:
            raise ValueError('limit 必须为正整数')
        if limit > MAX_QUERY_PREVIEW_ROWS:
            raise ValueError(f'query_data 单次返回条数上限为 {MAX_QUERY_PREVIEW_ROWS}，请求了 {limit}')

        req_fields = params.get('fields') or list(STANDARD_FIELDS)
        if not isinstance(req_fields, list) or not req_fields:
            raise ValueError('fields 必须为非空字段列表')
        for f in req_fields:
            if not is_registered_field(f):
                raise ValueError(f'不支持或未开放的查询字段: {f}')

        clauses = ['f.snapshot_id = ?']
        args: list[Any] = [self.snapshot_id]
        if params.get('year') is not None:
            if type(params['year']) is not int:
                raise ValueError('year 必须为整数')
            clauses.append('f.year = ?')
            args.append(params['year'])
        if params.get('industry') is not None:
            ind = str(params['industry']).strip()
            if not ind:
                raise ValueError('industry 不能为空字符串')
            clauses.append('f.industry_name = ?')
            args.append(ind)
        codes = params.get('codes')
        if codes is not None:
            if not isinstance(codes, list) or not all(isinstance(c, str) and c.strip() for c in codes):
                raise ValueError('codes 必须为非空字符串列表')
            if not codes:
                raise ValueError('codes 列表不能为空')
            placeholders = ','.join('?' for _ in codes)
            clauses.append(f'c.code IN ({placeholders})')
            args.extend([c.strip() for c in codes])

        where_sql = ' AND '.join(clauses)
        field_placeholders = ','.join('?' for _ in req_fields)
        with _connect(self.db_path, read_only=True) as con:
            _authorize_snapshot(con, self.snapshot_id, session_id=self.session_id)
            total_rows = int(
                con.execute(
                    f'SELECT COUNT(*) FROM financial_periods f JOIN companies c ON c.company_id = f.company_id WHERE {where_sql}',
                    args,
                ).fetchone()[0]
            )
            fetched = con.execute(
                f'''SELECT f.company_id, c.code, f.display_name, f.industry_name, f.year, f.report_date
                    FROM financial_periods f
                    JOIN companies c ON c.company_id = f.company_id
                    WHERE {where_sql}
                    ORDER BY c.code, f.year
                    LIMIT ?''',
                [*args, limit],
            ).fetchall()

            val_map: dict[tuple[str, int, str], Any] = {}
            if fetched:
                comp_ids = sorted({rec[0] for rec in fetched})
                yrs = sorted({int(rec[4]) for rec in fetched})
                comp_ph = ','.join('?' for _ in comp_ids)
                yr_ph = ','.join('?' for _ in yrs)
                val_rows = con.execute(
                    f'''SELECT company_id, year, field, amount
                        FROM financial_values
                        WHERE snapshot_id = ?
                          AND company_id IN ({comp_ph})
                          AND year IN ({yr_ph})
                          AND field IN ({field_placeholders})''',
                    [self.snapshot_id, *comp_ids, *yrs, *req_fields],
                ).fetchall()
                for cid, vyr, vfield, amt in val_rows:
                    val_map[(cid, int(vyr), vfield)] = amt

        rows = []
        for comp_id, r_code, r_name, r_ind, r_year, r_date in fetched:
            yr_int = int(r_year)
            row_dict = {
                'code': r_code,
                'name': r_name,
                'industry': r_ind,
                'year': yr_int,
                'report_date': str(r_date),
            }
            for f in req_fields:
                val = val_map.get((comp_id, yr_int, f))
                row_dict[f] = float(Fraction(val)) if val is not None else None
            rows.append(row_dict)

        return {
            'ok': True,
            'total_rows': total_rows,
            'returned_rows': len(rows),
            'truncated': total_rows > len(rows),
            'fields': list(req_fields),
            'rows': rows,
        }

    def _tool_describe(self, params: dict) -> dict:
        allowed_keys = {'snapshot_id', 'session_id', 'year', 'industry', 'metric', 'exclude_codes'}
        unknown = set(params) - allowed_keys
        if unknown:
            raise ValueError(f'describe 包含未支持参数: {sorted(unknown)}')

        year = params.get('year')
        industry = params.get('industry')
        raw_metric = params.get('metric', 'ar_minus_revenue_growth_pp')
        metric = canonical_metric_id(str(raw_metric)) if isinstance(raw_metric, str) else raw_metric
        if type(year) is not int:
            raise ValueError('describe 需要整数 year')
        if not isinstance(industry, str) or not industry.strip():
            raise ValueError('describe 需要有效 industry')
        if metric not in _DESCRIBE_METRICS:
            raise ValueError(f'describe 暂不支持指标: {raw_metric}')

        exclude_set = {str(c).strip() for c in (params.get('exclude_codes') or []) if str(c).strip()}
        offsets = get_metric(metric).get('window_offsets') or [0]
        years_needed = sorted({year - 1, year, *(year + int(off) for off in offsets)})
        _, selected = _load_panel_from_snapshot(
            self.db_path, self.snapshot_id, year, industry.strip(), years_needed, self.session_id
        )
        if not selected:
            raise ValueError('基准年或行业无数据')

        values: list[dict] = []
        excluded: dict[str, str] = {}
        raw_fracs: list[tuple[Fraction, dict]] = []

        for code, name, ymap in selected:
            if code in exclude_set:
                excluded[code] = '已按指定条件移除'
                continue
            if is_registered_field(metric):
                curr = ymap.get(year)
                val = curr.get(metric) if curr else None
                if val is None:
                    excluded[code] = f'缺少当年 {metric}'
                    continue
            else:
                val, err = evaluate_metric(metric, ymap, year)
                if err is not None or val is None:
                    excluded[code] = err or '缺少必要字段'
                    continue
            fval = float(val)
            item = {'code': code, 'name': name, 'value': fval}
            values.append(item)
            raw_fracs.append((val, item))

        if not raw_fracs:
            stats = None
            extremes = None
        else:
            frac_only = [f for f, _ in raw_fracs]
            min_pair = min(raw_fracs, key=lambda x: x[0])
            max_pair = max(raw_fracs, key=lambda x: x[0])
            stats = {
                'min': float(min_pair[0]),
                'median': float(_median_fraction(frac_only)),
                'mean': float(sum(frac_only, Fraction(0)) / len(frac_only)),
                'max': float(max_pair[0]),
            }
            extremes = {
                'min_company': min_pair[1],
                'max_company': max_pair[1],
            }

        metric_meta = get_metric(metric)
        return {
            'ok': True,
            'metric': metric,
            'unit': metric_meta['unit'],
            'year': year,
            'industry': industry.strip(),
            'valid_n': len(values),
            'excluded_n': len(excluded),
            'excluded': excluded,
            'stats': stats,
            'extremes': extremes,
            'values': values,
        }

    def _tool_group_compare(
        self,
        params: dict,
        *,
        round_no: int,
        deadline: float | None = None,
        retry_no: int = 0,
        request_id: str | None = None,
    ) -> dict:
        cov = get_snapshot_coverage(self.db_path, self.snapshot_id, session_id=self.session_id)
        v_res = validate_group_compare_params(params, cov)
        if not v_res['ok']:
            if v_res['error_code'] == 'invalid_params':
                raise ValueError(v_res['error'])
            return v_res

        parent_plan_id = v_res['parent_plan_id']
        parent_result_id = v_res['parent_result_id']
        exclude_codes = v_res['exclude_codes']
        check = {'plan': v_res['plan']}

        parent_exec: dict | None = None
        if parent_plan_id is not None:
            parent_exec = self._executions_by_plan_id.get(parent_plan_id)
            if parent_exec is None:
                parent_exec = get_execution_by_plan_id(
                    self.db_path,
                    parent_plan_id,
                    study_id=self.study_id,
                    session_id=self.session_id,
                    snapshot_id=self.snapshot_id,
                )
                self._executions_by_plan_id[parent_plan_id] = parent_exec
                self._executions_by_result_id[parent_exec['result_id']] = parent_exec
            if parent_result_id is not None and parent_exec.get('result_id') != parent_result_id:
                raise ValueError(
                    f"parent_result_id ({parent_result_id}) 与 parent_plan_id ({parent_plan_id}) 对应的结果不一致"
                )
        elif parent_result_id is not None:
            parent_exec = self._executions_by_result_id.get(parent_result_id)
            if parent_exec is None:
                bundle = get_result_record(self.db_path, parent_result_id, session_id=self.session_id)
                if bundle['study_id'] != self.study_id or bundle['snapshot_id'] != self.snapshot_id:
                    raise ValueError('父结果不属于当前研究或快照')
                parent_plan_id = bundle['plan_id']
                parent_exec = get_execution_by_plan_id(
                    self.db_path,
                    parent_plan_id,
                    study_id=self.study_id,
                    session_id=self.session_id,
                    snapshot_id=self.snapshot_id,
                )
                self._executions_by_plan_id[parent_plan_id] = parent_exec
                self._executions_by_result_id[parent_result_id] = parent_exec
            else:
                parent_plan_id = parent_exec.get('plan_id')

        same_universe = None
        if parent_exec is not None:
            prev_p = parent_exec['plan']
            curr_p = check['plan']
            same_universe = (
                curr_p.get('task') == prev_p.get('task')
                and curr_p.get('year') == prev_p.get('year')
                and curr_p.get('industry') == prev_p.get('industry')
                and curr_p.get('outcome') == prev_p.get('outcome')
            )

        is_primary = bool(params.get('is_primary', parent_plan_id is None))

        candidate = {
            'status': 'executable',
            'mode': 'tool',
            'plan': check['plan'],
            'parent_plan_id': parent_plan_id,
            'diff': [],
            'same_universe': same_universe,
            'requires_confirmation': True,
            'confirmed': False,
            'validation': {'ok': True},
        }
        execution = execute_confirmed_plan(
            candidate,
            confirmed=True,
            context=cov,
            db_path=self.db_path,
            snapshot_id=self.snapshot_id,
            session_id=self.session_id,
            parent_execution=parent_exec,
            exclude_codes=exclude_codes,
            ops_source=resolve_ops_source(self.db_path, self.snapshot_id, self.session_id),
        )
        execution.pop('_ops', None)  # 检查步骤的操作记录按需重建，不占用快答的 quick_ops

        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError('group_compare 在提交前已超时，未写入结果')

        reg = register_execution(
            self.db_path,
            study_id=self.study_id,
            session_id=self.session_id,
            execution=execution,
            parent_plan_id=parent_plan_id,
            round_no=round_no,
            tool_name='group_compare',
            is_primary=is_primary,
            retry_no=retry_no,
            request_id=request_id,
            deadline=deadline,
        )

        stored_exec = {**execution, 'plan_id': reg['plan_id'], 'result_id': reg['result_id']}
        self._executions_by_plan_id[reg['plan_id']] = stored_exec
        self._executions_by_result_id[reg['result_id']] = stored_exec

        groups = execution['result'].get('groups') or []
        labels = ('observed', 'control')
        empty_groups = [labels[idx] for idx, grp in enumerate(groups[:2]) if grp.get('n') == 0]
        hints = (
            ['存在空组（无样本），已禁止生成组间比例推断，可降低阈值或调整样本/行业条件。']
            if empty_groups
            else []
        )

        return {
            'ok': True,
            'status': 'ok',
            'study_id': self.study_id,
            'plan_id': reg['plan_id'],
            'result_id': reg['result_id'],
            '_already_logged_call_id': reg['call_id'],
            'member_count': reg['member_count'],
            'universe_digest': execution['universe_digest'],
            'moved_companies': execution['moved_companies'],
            'universe_changes': execution['universe_changes'],
            'group_diff_pp': execution['group_diff_pp'],
            'empty_group': bool(empty_groups),
            'empty_groups': empty_groups,
            'modification_hints': hints,
            'result': execution['result'],
        }

    def _tool_compare_results(self, params: dict) -> dict:
        allowed_keys = {'snapshot_id', 'session_id', 'base_result_id', 'compare_result_id'}
        unknown = set(params) - allowed_keys
        if unknown:
            raise ValueError(f'compare_results 包含未支持参数: {sorted(unknown)}')

        base_id = str(params.get('base_result_id') or '').strip()
        comp_id = str(params.get('compare_result_id') or '').strip()
        if not base_id or not comp_id:
            raise ValueError('compare_results 需要 base_result_id 和 compare_result_id')
        if base_id == comp_id:
            raise ValueError('compare_results 必须比较两个不同的结果编号')

        b1 = get_result_record(self.db_path, base_id, session_id=self.session_id)
        b2 = get_result_record(self.db_path, comp_id, session_id=self.session_id)
        recomps = []
        for bundle in (b1, b2):
            if bundle['study_id'] != self.study_id or bundle['snapshot_id'] != self.snapshot_id:
                raise ValueError('compare_results 仅支持对比同一研究与同一快照下的结果')
            recomp = _recompute_and_validate_bundle(bundle)
            if not recomp['ok']:
                raise ValueError(f"结果 {bundle['result_id']} 证据核验失败: {recomp['failed_fields']}")
            recomps.append(recomp)

        if b1['plan_id'] == b2['plan_id']:
            raise ValueError('两个结果对应同一个方案编号，未发生方案变化')

        out = compare_recomputed_bundles(b1, recomps[0], b2, recomps[1])
        out.pop('base_exact_diff_pp', None)
        out.pop('compare_exact_diff_pp', None)
        return out

    def _build_chart_table_and_svg(
        self,
        chart_type: str,
        bundle: dict,
        compare_bundle: dict | None,
    ) -> tuple[list[dict], str]:
        return build_chart_table_and_svg(chart_type, bundle, compare_bundle)

    def _tool_plot(self, params: dict, *, deadline: float | None = None) -> dict:
        allowed_keys = {'snapshot_id', 'session_id', 'result_id', 'compare_result_id', 'chart_type'}
        unknown = set(params) - allowed_keys
        if unknown:
            raise ValueError(f'plot 包含未支持参数: {sorted(unknown)}')

        result_id = str(params.get('result_id') or '').strip()
        chart_type = str(params.get('chart_type') or 'group_rate_bar').strip()
        if not result_id:
            raise ValueError('plot 需要提供 result_id')
        if chart_type not in _ALLOWED_CHART_TYPES:
            raise ValueError(f'不支持的图表类型: {chart_type}')

        bundle = get_result_record(self.db_path, result_id, session_id=self.session_id)
        if bundle['study_id'] != self.study_id or bundle['snapshot_id'] != self.snapshot_id:
            raise ValueError('仅支持为当前研究与快照下的结果生成图表')
        recomp = _recompute_and_validate_bundle(bundle)
        if not recomp['ok']:
            raise ValueError(f"结果 {result_id} 核验不一致: {recomp['failed_fields']}")

        compare_bundle = None
        if params.get('compare_result_id'):
            comp_id = str(params['compare_result_id']).strip()
            compare_bundle = get_result_record(self.db_path, comp_id, session_id=self.session_id)
            if compare_bundle['study_id'] != self.study_id or compare_bundle['snapshot_id'] != self.snapshot_id:
                raise ValueError('对照结果不属于当前研究或快照')
            recomp2 = _recompute_and_validate_bundle(compare_bundle)
            if not recomp2['ok']:
                raise ValueError(f"对照结果 {comp_id} 核验不一致: {recomp2['failed_fields']}")

        table_rows, svg_text = self._build_chart_table_and_svg(chart_type, bundle, compare_bundle)
        table_sha256 = _canonical_json_sha256(table_rows)
        svg_sha256 = hashlib.sha256(svg_text.encode('utf-8')).hexdigest()[:16]

        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError('plot 在落盘前已超时，未写入文件')

        chart_path: str | None = None
        table_path: str | None = None
        if self.chart_dir is not None:
            self.chart_dir.mkdir(parents=True, exist_ok=True)
            stem = (
                f"{result_id}_vs_{compare_bundle['result_id']}_{chart_type}_{table_sha256}"
                if compare_bundle is not None
                else f'{result_id}_{chart_type}_{table_sha256}'
            )
            svg_file = self.chart_dir / f'{stem}.svg'
            tbl_file = self.chart_dir / f'{stem}.table.json'
            svg_file.write_text(svg_text, encoding='utf-8')
            tbl_file.write_text(json.dumps(table_rows, ensure_ascii=False, indent=2), encoding='utf-8')
            chart_path = str(svg_file)
            table_path = str(tbl_file)
            def _update_chart() -> None:
                with _connect(self.db_path) as con:
                    con.execute('UPDATE results SET chart_path = ? WHERE result_id = ?', [chart_path, result_id])

            run_db_write(self.db_path, _update_chart)

        return {
            'ok': True,
            'plan_id': bundle['plan_id'],
            'result_id': result_id,
            'chart_type': chart_type,
            'table_rows': table_rows,
            'table_sha256': table_sha256,
            'svg': svg_text,
            'svg_sha256': svg_sha256,
            'chart_path': chart_path,
            'table_path': table_path,
        }

    def _analyze_expr_ast(
        self,
        node: Any,
        *,
        depth: int,
        max_depth: int,
        active_ids: set[int],
        shift: int,
    ) -> tuple[str, set[int], int]:
        """Validate AST structure, cycles, depth, lookahead, and infer (unit, required_offsets, max_offset)."""
        if depth > max_depth:
            raise _ExprError('expression_too_deep', f'表达式嵌套深度超过上限 {max_depth}')
        if not isinstance(node, dict):
            raise ValueError('表达式节点必须为对象')

        node_id = id(node)
        if node_id in active_ids:
            raise _ExprError('expression_cycle', '表达式存在循环引用')

        next_active = active_ids | {node_id}
        op = node.get('op')
        if not isinstance(op, str):
            raise ValueError('表达式节点缺少字符串 op')

        if op == 'field':
            field = node.get('field')
            if not is_registered_field(field):
                raise ValueError(f'未知或未开放基础字段: {field!r}')
            lag = node.get('lag', 0)
            offset = node.get('offset')
            if offset is not None:
                if type(offset) is not int:
                    raise ValueError('field.offset 必须为整数')
                local_offset = offset
            else:
                if type(lag) is not int:
                    raise ValueError('field.lag 必须为整数')
                local_offset = -lag
            eff_offset = shift + local_offset
            return 'yuan', {eff_offset}, eff_offset

        if op == 'lag':
            k = node.get('k', node.get('lag', 1))
            if type(k) is not int:
                raise ValueError('lag 参数 k 必须为整数')
            arg = node.get('arg')
            unit, offsets, max_off = self._analyze_expr_ast(
                arg,
                depth=depth + 1,
                max_depth=max_depth,
                active_ids=next_active,
                shift=shift - k,
            )
            return unit, offsets, max_off

        if op == 'yoy':
            arg = node.get('arg')
            u_t, offs_t, max_t = self._analyze_expr_ast(
                arg, depth=depth + 1, max_depth=max_depth, active_ids=next_active, shift=shift
            )
            _, offs_prev, max_prev = self._analyze_expr_ast(
                arg, depth=depth + 1, max_depth=max_depth, active_ids=next_active, shift=shift - 1
            )
            if u_t not in ('yuan', 'ratio'):
                raise _ExprError('unit_mismatch', f'yoy 不支持输入量纲 {u_t}')
            return 'pct', (offs_t | offs_prev), max(max_t, max_prev)

        if op in ('sub', 'add'):
            args = node.get('args')
            if isinstance(args, list) and len(args) == 2:
                left_node, right_node = args[0], args[1]
            else:
                left_node, right_node = node.get('left'), node.get('right')
            u_l, o_l, m_l = self._analyze_expr_ast(
                left_node, depth=depth + 1, max_depth=max_depth, active_ids=next_active, shift=shift
            )
            u_r, o_r, m_r = self._analyze_expr_ast(
                right_node, depth=depth + 1, max_depth=max_depth, active_ids=next_active, shift=shift
            )
            if u_l != u_r or u_l == 'bool':
                raise _ExprError('unit_mismatch', f'运算 {op} 量纲不一致或不支持: {u_l} vs {u_r}')
            out_unit = 'pp' if (op == 'sub' and u_l in ('pct', 'pp')) else u_l
            return out_unit, (o_l | o_r), max(m_l, m_r)

        if op == 'mean':
            args = node.get('args')
            if not isinstance(args, list) or len(args) < 2:
                raise ValueError('mean 需要至少两个表达式参数')
            units: set[str] = set()
            all_offs: set[int] = set()
            max_off = -10**9
            for item in args:
                u_i, o_i, m_i = self._analyze_expr_ast(
                    item, depth=depth + 1, max_depth=max_depth, active_ids=next_active, shift=shift
                )
                units.add(u_i)
                all_offs |= o_i
                max_off = max(max_off, m_i)
            if len(units) != 1 or 'bool' in units:
                raise _ExprError('unit_mismatch', f'mean 输入量纲不一致或不支持: {sorted(units)}')
            return next(iter(units)), all_offs, max_off

        if op == 'div':
            left_node, right_node = node.get('left'), node.get('right')
            u_l, o_l, m_l = self._analyze_expr_ast(
                left_node, depth=depth + 1, max_depth=max_depth, active_ids=next_active, shift=shift
            )
            u_r, o_r, m_r = self._analyze_expr_ast(
                right_node, depth=depth + 1, max_depth=max_depth, active_ids=next_active, shift=shift
            )
            if u_l == 'bool' or u_r == 'bool' or u_l != u_r:
                raise _ExprError('unit_mismatch', f'div 量纲不匹配: {u_l} / {u_r}')
            scale = node.get('scale', 1)
            if type(scale) not in (int, float) or scale <= 0:
                raise ValueError('div.scale 必须为正数')
            out_unit = 'pct' if scale == 100 else 'ratio'
            return out_unit, (o_l | o_r), max(m_l, m_r)

        if op == 'consecutive_growth':
            years_cnt = node.get('years', 3)
            if type(years_cnt) is not int or years_cnt <= 0 or years_cnt > 10:
                raise ValueError('consecutive_growth.years 必须为 1–10 的整数')
            field = node.get('field', 'revenue')
            if not is_registered_field(field):
                raise ValueError(f'consecutive_growth 不支持字段: {field!r}')
            offsets = {shift - idx for idx in range(years_cnt + 1)}
            return 'bool', offsets, max(offsets)

        raise ValueError(f'不支持的变量构造运算: {op}')

    def _eval_expr_ast(
        self,
        node: dict,
        ymap: dict[int, dict[str, Fraction | None]],
        base_year: int,
        shift: int,
    ) -> tuple[Fraction | bool | None, str | None]:
        op = node['op']

        if op == 'field':
            local_off = node['offset'] if node.get('offset') is not None else -int(node.get('lag', 0))
            yr = base_year + shift + local_off
            row = ymap.get(yr)
            val = row.get(node['field']) if row else None
            if val is None:
                return None, f"缺少 {yr} 年 {node['field']}"
            return val, None

        if op == 'lag':
            k = node.get('k', node.get('lag', 1))
            return self._eval_expr_ast(node['arg'], ymap, base_year, shift - k)

        if op == 'yoy':
            v_curr, e_curr = self._eval_expr_ast(node['arg'], ymap, base_year, shift)
            v_prev, e_prev = self._eval_expr_ast(node['arg'], ymap, base_year, shift - 1)
            if e_curr is not None:
                return None, e_curr
            if e_prev is not None:
                return None, e_prev
            assert isinstance(v_curr, Fraction) and isinstance(v_prev, Fraction)
            if v_prev <= 0:
                return None, '同比基期非正或为零'
            return 100 * (v_curr - v_prev) / v_prev, None

        if op in ('sub', 'add'):
            args = node.get('args')
            left_n, right_n = (args[0], args[1]) if isinstance(args, list) and len(args) == 2 else (node['left'], node['right'])
            v_l, e_l = self._eval_expr_ast(left_n, ymap, base_year, shift)
            v_r, e_r = self._eval_expr_ast(right_n, ymap, base_year, shift)
            if e_l is not None:
                return None, e_l
            if e_r is not None:
                return None, e_r
            assert isinstance(v_l, Fraction) and isinstance(v_r, Fraction)
            return (v_l - v_r) if op == 'sub' else (v_l + v_r), None

        if op == 'mean':
            vals: list[Fraction] = []
            for item in node['args']:
                vi, ei = self._eval_expr_ast(item, ymap, base_year, shift)
                if ei is not None:
                    return None, ei
                assert isinstance(vi, Fraction)
                vals.append(vi)
            return sum(vals, Fraction(0)) / len(vals), None

        if op == 'div':
            v_l, e_l = self._eval_expr_ast(node['left'], ymap, base_year, shift)
            v_r, e_r = self._eval_expr_ast(node['right'], ymap, base_year, shift)
            if e_l is not None:
                return None, e_l
            if e_r is not None:
                return None, e_r
            assert isinstance(v_l, Fraction) and isinstance(v_r, Fraction)
            if v_r == 0:
                return None, '除数为零'
            scale = Fraction(str(node.get('scale', 1)))
            return scale * v_l / v_r, None

        if op == 'consecutive_growth':
            years_cnt = node.get('years', 3)
            field = node.get('field', 'revenue')
            for idx in range(years_cnt):
                yr_curr = base_year + shift - idx
                yr_prev = yr_curr - 1
                v_curr = (ymap.get(yr_curr) or {}).get(field)
                v_prev = (ymap.get(yr_prev) or {}).get(field)
                if v_curr is None or v_prev is None:
                    return None, f'缺少 {yr_prev} 或 {yr_curr} 年 {field}'
                if v_prev <= 0:
                    return None, f'{yr_prev} 年基期 {field} 非正'
                if not (v_curr > v_prev):
                    return False, None
            return True, None

        raise ValueError(f'不支持的运算: {op}')

    def _tool_construct_variable(self, params: dict) -> dict:
        allowed_keys = {'snapshot_id', 'session_id', 'year', 'industry', 'role', 'expr', 'name', 'max_depth'}
        unknown = set(params) - allowed_keys
        if unknown:
            raise ValueError(f'construct_variable 包含未支持参数: {sorted(unknown)}')

        year = params.get('year')
        industry = params.get('industry')
        role = params.get('role', 'group')
        expr = params.get('expr')
        max_depth = params.get('max_depth', MAX_EXPR_DEPTH)

        if type(year) is not int:
            raise ValueError('construct_variable 需要整数 year')
        if not isinstance(industry, str) or not industry.strip():
            raise ValueError('construct_variable 需要有效 industry')
        if role not in ('group', 'outcome'):
            raise ValueError(f'role 仅支持 group 或 outcome，得到 {role!r}')
        if type(max_depth) is not int or max_depth <= 0 or max_depth > MAX_EXPR_DEPTH:
            raise ValueError(f'max_depth 必须为 1–{MAX_EXPR_DEPTH} 的整数')

        try:
            inferred_unit, rel_offsets, max_offset = self._analyze_expr_ast(
                expr, depth=1, max_depth=max_depth, active_ids=set(), shift=0
            )
        except _ExprError as exc:
            return {
                'ok': False,
                'status': 'rejected',
                'error_code': exc.code,
                'error': exc.message,
            }

        if role == 'group' and max_offset > 0:
            return {
                'ok': False,
                'status': 'rejected',
                'error_code': 'lookahead_leakage',
                'error': f'分组变量禁止使用未来年份偏移 (+{max_offset})，以防止前视泄漏',
            }

        cov = get_snapshot_coverage(self.db_path, self.snapshot_id, session_id=self.session_id)
        avail_years = {int(y) for y in cov.get('years') or []}
        required_years = sorted(year + off for off in rel_offsets)
        missing_years = [yr for yr in required_years if yr not in avail_years]
        if missing_years:
            return {
                'ok': False,
                'status': 'missing_data',
                'error_code': 'missing_years',
                'error': f"样本缺少年份 {', '.join(str(y) for y in missing_years)}",
                'required_years': required_years,
                'missing_years': missing_years,
            }

        _, selected = _load_panel_from_snapshot(
            self.db_path, self.snapshot_id, year, industry.strip(), required_years, self.session_id
        )
        if not selected:
            raise ValueError('基准年或行业无数据')

        values: list[dict] = []
        excluded: dict[str, str] = {}
        for code, name, ymap in selected:
            val, err = self._eval_expr_ast(expr, ymap, year, 0)
            if err is not None or val is None:
                excluded[code] = err or '计算失败'
                continue
            out_val: float | bool = val if isinstance(val, bool) else float(val)
            values.append({'code': code, 'name': name, 'value': out_val})

        return {
            'ok': True,
            'name': params.get('name') or 'custom_var',
            'role': role,
            'unit': inferred_unit,
            'year': year,
            'industry': industry.strip(),
            'required_years': required_years,
            'valid_n': len(values),
            'excluded_n': len(excluded),
            'excluded': excluded,
            'values': values,
        }


class _ExprError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
