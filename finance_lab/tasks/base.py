# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Shared TaskPlugin interface, constants, and validation helpers for B1-3 task plugins."""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Any, Callable

from ..dictionary import INDICATOR_DICTIONARY, canonical_metric_id, check_metric_availability, get_metric

ALLOWED_OPS = ('gt', 'ge', 'lt', 'le')
ALLOWED_EVENTS = ('decrease', 'increase', 'change_magnitude')
ALLOWED_SUMMARIES = ('event_rate', 'mean_diff', 'list')

_ALLOWED_GROUP_BY_KEYS = frozenset({'metric', 'op', 'threshold_pp'})
_ALLOWED_OUTCOME_KEYS = frozenset({'metric', 'horizon', 'event'})

OPS_MAP: dict[str, Callable[[Fraction, Fraction], bool]] = {
    'gt': lambda a, b: a > b,
    'ge': lambda a, b: a >= b,
    'lt': lambda a, b: a < b,
    'le': lambda a, b: a <= b,
}


def fraction_str(val: Fraction | None) -> str | None:
    if val is None:
        return None
    return f'{val.numerator}/{val.denominator}'


def legacy_metric_of(selected: list, compute_metric: Callable) -> Callable:
    """G2-7：把任务层的年度表与取数函数包装成统一内核的取数接口 (code, metric, year)。"""
    ymaps = {code: ymap for code, _name, ymap in selected}
    return lambda code, mid, year: compute_metric(mid, ymaps[code], year)


def removal_reasons(exclude_set: set[str]) -> dict[str, str]:
    return {c: '已按指定条件移除' for c in sorted(exclude_set)}


def metric_window_years(metric_id: str, at_year: int) -> set[int]:
    try:
        offs = get_metric(canonical_metric_id(metric_id)).get('window_offsets') or [0]
    except KeyError:
        offs = [-1, 0]
    return {at_year + int(off) for off in offs}


def validate_group_by_clause(
    plan: dict,
    available_fields: set[str],
    available_years: set[int],
) -> tuple[dict | None, dict | None]:
    """Validate common group_by schema and dictionary availability. Returns (group_by, error_dict)."""
    group_by = plan.get('group_by')
    if not isinstance(group_by, dict) or not all(isinstance(k, str) for k in group_by.keys()):
        return None, {'ok': False, 'status': 'invalid_plan', 'error': 'group_by 必须为字符串键对象'}
    extra_gb = set(group_by.keys()) - _ALLOWED_GROUP_BY_KEYS
    if extra_gb:
        return None, {'ok': False, 'status': 'invalid_plan', 'error': f'group_by 包含非法或未知字段: {sorted(extra_gb)}'}
    g_metric = group_by.get('metric')
    g_op = group_by.get('op')
    g_threshold = group_by.get('threshold_pp')
    if not isinstance(g_metric, str) or canonical_metric_id(g_metric) not in INDICATOR_DICTIONARY:
        return None, {'ok': False, 'status': 'invalid_plan', 'error': f'未知或非字符串分组指标: {g_metric!r}'}
    if not isinstance(g_op, str) or g_op not in ALLOWED_OPS:
        return None, {'ok': False, 'status': 'invalid_plan', 'error': f'非法比较符: {g_op!r}'}
    if type(g_threshold) not in (int, float) or not math.isfinite(g_threshold):
        return None, {'ok': False, 'status': 'invalid_plan', 'error': f'门槛必须为有限数值: {g_threshold!r}'}

    year = int(plan['year'])
    g_check = check_metric_availability(g_metric, available_fields, available_years, year, horizon=0)
    if not g_check['ok']:
        return None, {
            'ok': False,
            'status': 'missing_data',
            'missing': g_check,
            'alternatives': g_check['alternatives'],
        }
    return group_by, None


class TaskPlugin:
    """Unified interface for every research task type (intent, query, evidence, replay, report, tools)."""

    task_id: str = ''
    task_version: str = '0.1'
    tool_name: str = 'group_compare'
    allowed_plan_keys: frozenset[str] = frozenset(
        {'task', 'sample', 'year', 'industry', 'group_by', 'outcome', 'summary'}
    )
    allowed_change_keys: frozenset[str] | None = None

    def input_contract(self) -> dict:
        return {
            'task': self.task_id,
            'task_version': self.task_version,
            'tool_name': self.tool_name,
            'allowed_plan_keys': sorted(self.allowed_plan_keys),
            'allowed_change_keys': sorted(self.allowed_change_keys or self.allowed_plan_keys),
        }

    def validate_plan_fields(
        self,
        plan: dict,
        context: dict,
        *,
        available_fields: set[str],
        available_years: set[int],
    ) -> dict | None:
        raise NotImplementedError

    def validate_change_fields(self, changes: dict) -> str | None:
        """Validate task-specific followup `changes` fields (called after top-level key whitelist check)."""
        for str_key in ('task', 'sample', 'industry', 'summary'):
            if str_key in changes and not isinstance(changes[str_key], str):
                return f'追问 changes.{str_key} 必须为字符串'
        if 'year' in changes and type(changes['year']) is not int:
            return '追问 changes.year 必须为整数'
        if 'group_by' in changes:
            gb = changes['group_by']
            if not isinstance(gb, dict) or not gb:
                return '追问 changes.group_by 必须为非空对象'
            if not all(isinstance(k, str) for k in gb.keys()):
                return '追问 changes.group_by 的键必须为字符串'
            extra_gb = set(gb.keys()) - _ALLOWED_GROUP_BY_KEYS
            if extra_gb:
                return f'追问 changes.group_by 包含非法字段: {sorted(extra_gb)}'
            for k in ('metric', 'op'):
                if k in gb and not isinstance(gb[k], str):
                    return f'追问 changes.group_by.{k} 必须为字符串'
            if 'threshold_pp' in gb and (
                type(gb['threshold_pp']) not in (int, float) or not math.isfinite(gb['threshold_pp'])
            ):
                return '追问 changes.group_by.threshold_pp 必须为有限数值'
        if 'outcome' in changes:
            out = changes['outcome']
            if not isinstance(out, dict) or not out:
                return '追问 changes.outcome 必须为非空对象'
            if not all(isinstance(k, str) for k in out.keys()):
                return '追问 changes.outcome 的键必须为字符串'
            extra_out = set(out.keys()) - _ALLOWED_OUTCOME_KEYS
            if extra_out:
                return f'追问 changes.outcome 包含非法字段: {sorted(extra_out)}'
            for k in ('metric', 'event'):
                if k in out and not isinstance(out[k], str):
                    return f'追问 changes.outcome.{k} 必须为字符串'
            if 'horizon' in out and (type(out['horizon']) is not int or out['horizon'] < 0):
                return '追问 changes.outcome.horizon 必须为非负整数'
        return None

    def canonical_params_view(self, params: dict) -> dict:
        """Canonicalize task parameters without collapsing group-less or custom fields."""
        view: dict[str, Any] = {
            'task': params.get('task') or self.task_id,
            'year': int(params['year']) if params.get('year') is not None else None,
            'industry': params.get('industry'),
        }
        if 'group_by' in params:
            gb = params.get('group_by') or {}
            th = gb.get('threshold_pp')
            view['group_by'] = {
                'metric': gb.get('metric'),
                'op': gb.get('op'),
                'threshold_pp': float(Fraction(str(th))) if th is not None else None,
            }
        if 'outcome' in params and params.get('outcome'):
            out = params['outcome']
            view['outcome'] = {
                'metric': out.get('metric'),
                'horizon': int(out['horizon']) if out.get('horizon') is not None else None,
                'event': out.get('event'),
            }
        if 'summary' in params:
            view['summary'] = params.get('summary')
        known = {'task', 'sample', 'year', 'industry', 'group_by', 'outcome', 'summary'}
        extra = {k: v for k, v in params.items() if k not in known}
        if extra:
            view['_extra'] = extra
        return view

    def required_years(self, plan: dict) -> set[int]:
        year = int(plan['year'])
        g_metric = (plan.get('group_by') or {}).get('metric')
        yrs = {year - 1, year}
        if isinstance(g_metric, str):
            yrs |= metric_window_years(g_metric, year)
        return yrs

    def is_v01_standard(self, plan: dict, exclude_codes: set[str] | list[str]) -> bool:
        return False

    def execute(
        self,
        plan: dict,
        *,
        selected: list[tuple[str, str, dict[int, dict[str, Fraction | None]]]],
        dataset_sha256: str,
        exclude_set: set[str],
        excluded: dict[str, str],
        compute_metric: Callable[[str, dict[int, dict[str, Fraction | None]], int], tuple[Fraction | None, str | None]],
        rule_version: str,
    ) -> dict:
        """历史复算从原始输入独立计算，不能复用确认时捕获的值。"""
        return self.render_result(plan, selected=selected, dataset_sha256=dataset_sha256,
                                  exclude_set=exclude_set, excluded=excluded,
                                  compute_metric=compute_metric, rule_version=rule_version)

    def render_result(self, plan: dict, *, captured: dict | None = None, **kwargs) -> dict:
        """有 captured 时只整理由 Ops 算好的精确值。"""
        raise NotImplementedError

    def compute_group_diff_pp(self, result: dict, summary: str | None) -> float | None:
        return None

    def recompute_from_csv(
        self,
        blob: bytes,
        plan: dict,
        *,
        exclude_codes: set[str],
        metadata: dict | None = None,
    ) -> dict:
        from copy import deepcopy
        from ..dataset_reader import load_year_rows
        from ..metrics_engine import compute_metric
        from ..storage import RULE_VERSION

        year = int(plan['year'])
        industry = plan['industry']
        years_needed = sorted(self.required_years(plan))
        excluded: dict[str, str] = {}
        dataset_sha256, selected = load_year_rows(
            blob, year, industry, years_needed, pre_excluded=excluded, metadata=metadata
        )
        if not selected:
            raise ValueError('基准年或行业无数据')
        return self.execute(
            deepcopy(plan),
            selected=selected,
            dataset_sha256=dataset_sha256,
            exclude_set=set(exclude_codes),
            excluded=excluded,
            compute_metric=compute_metric,
            rule_version=RULE_VERSION,
        )

    def compute_exact_stats(self, result: dict, canon_plan: dict) -> dict[str, Any]:
        raise NotImplementedError

    def validate_result_bundle(
        self,
        *,
        summary: dict,
        canon_plan: dict,
        records: list[dict],
        groups: list[dict],
    ) -> dict[str, Any]:
        """Task-owned structural, count, rate, and summary validation for evidence bundles."""
        stats = self.compute_exact_stats(summary, canon_plan)
        failed: list[str] = []
        if not isinstance(groups, list) or not groups:
            failed.append('groups')
        else:
            g0 = groups[0] if isinstance(groups[0], dict) else {}
            obs_n = int(stats['observed']['n'])
            if g0.get('n') != obs_n:
                failed.append('denominator')
            if 'matched' in g0 and g0.get('matched') != int(stats['observed'].get('count', obs_n)):
                failed.append('matched')
            exp_rate = stats['observed'].get('rate')
            if exp_rate is None and g0.get('rate') is not None:
                failed.append('rate')
            elif exp_rate is not None and (g0.get('rate') is None or abs(float(exp_rate) - float(g0['rate'])) > 1e-12):
                failed.append('rate')
        return {
            'failed_fields': sorted(set(failed)),
            'plan_event': stats.get('event', 'decrease'),
            'observed': stats['observed'],
            'control': stats['control'],
            'exact_diff_pp': stats.get('exact_diff_pp'),
            'diff_pp': stats.get('diff_pp'),
        }

    def verify_task_claim(self, claim: dict, *, stats: dict, result: dict) -> dict[str, Any]:
        """Verify and render plugin-defined claim (`kind='task_claim'`)."""
        return {
            'ok': False,
            'failed_fields': ['kind'],
            'reason': f'任务 {self.task_id} 不支持自定义声明核验',
            'rendered_text': None,
            'recomputed': None,
        }

    def compare_member_record(
        self,
        code: str,
        expected_rec: dict,
        actual_rec: dict,
        add_mismatch: Callable[[str, Any, Any, str], None],
    ) -> bool:
        """Strictly compare every expected member field against saved record."""
        for field_name, exp_v in expected_rec.items():
            if field_name not in actual_rec:
                add_mismatch(field_name, exp_v, None, f'成员 {code} 缺少必需字段 {field_name}')
                return False
            act_v = actual_rec[field_name]
            if (exp_v is None) != (act_v is None):
                add_mismatch(field_name, exp_v, act_v, f'成员 {code} 的 {field_name} 空值状态与重算不一致')
                return False
            if exp_v is None:
                continue
            if isinstance(exp_v, bool):
                if type(act_v) is not bool or act_v != exp_v:
                    add_mismatch(field_name, exp_v, act_v, f'成员 {code} 的 {field_name} 与重算不一致')
                    return False
            elif isinstance(exp_v, (int, float)):
                if (
                    type(act_v) not in (int, float)
                    or not math.isfinite(float(act_v))
                    or abs(float(exp_v) - float(act_v)) > 1e-6
                ):
                    add_mismatch(field_name, exp_v, act_v, f'成员 {code} 的 {field_name} 数值与重算不一致')
                    return False
            elif act_v != exp_v:
                add_mismatch(field_name, exp_v, act_v, f'成员 {code} 的 {field_name} 与重算不一致')
                return False
        return True

    def compare_groups(
        self,
        saved_res: dict,
        expected_res: dict,
        exp_stats: dict,
        saved_exact_groups: list[dict] | None,
        add_mismatch: Callable[[str, Any, Any, str], None],
    ) -> None:
        """Compare saved groups (and exact_groups if present) against freshly recomputed output."""
        exp_groups = expected_res.get('groups') or []
        act_groups = saved_res.get('groups') or []
        if len(exp_groups) != len(act_groups):
            add_mismatch('groups', len(exp_groups), len(act_groups), 'groups 数组长度与重算不一致')
            return
        for idx, (eg, ag) in enumerate(zip(exp_groups, act_groups)):
            if not isinstance(ag, dict):
                add_mismatch('groups', eg, ag, f'groups[{idx}] 必须为 JSON 对象')
                continue
            if ag.get('n') != eg.get('n'):
                add_mismatch('denominator', eg.get('n'), ag.get('n'), f'groups[{idx}].n 与重算不一致')
            if 'matched' in eg and ag.get('matched') != eg.get('matched'):
                add_mismatch('matched', eg.get('matched'), ag.get('matched'), f'groups[{idx}].matched 与重算不一致')
            e_rate, a_rate = eg.get('rate'), ag.get('rate')
            if (e_rate is None) != (a_rate is None):
                add_mismatch('rate', e_rate, a_rate, f'groups[{idx}].rate 与重算不一致')
            elif e_rate is not None and a_rate is not None and abs(float(e_rate) - float(a_rate)) > 1e-9:
                add_mismatch('rate', e_rate, a_rate, f'groups[{idx}].rate 与重算不一致')
            if saved_exact_groups and idx < len(saved_exact_groups):
                seg = saved_exact_groups[idx]
                if seg.get('n') != eg.get('n'):
                    add_mismatch('denominator', eg.get('n'), seg.get('n'), f'exact_groups[{idx}].n 与重算不一致')
                if 'matched' in eg and seg.get('matched') != eg.get('matched'):
                    add_mismatch('matched', eg.get('matched'), seg.get('matched'), f'exact_groups[{idx}].matched 与重算不一致')

    def build_auto_claims(self, study_id: str, primary: dict, make_scoped_claim_id) -> list[dict]:
        return []

    def build_exact_groups(self, recomp: dict, summary_groups: list[dict]) -> list[dict]:
        return []

    def format_condition(
        self,
        plan: dict,
        *,
        metric_labels: dict[str, str],
        op_symbols: dict[str, str],
        exclude_codes: list[str] | None = None,
    ) -> str:
        gb = plan.get('group_by') or {}
        g_metric = metric_labels.get(gb.get('metric', ''), str(gb.get('metric') or '-'))
        op_sym = op_symbols.get(gb.get('op', ''), str(gb.get('op') or ''))
        th_val = gb.get('threshold_pp')
        th_str = f'{th_val:g}' if isinstance(th_val, (int, float)) else str(th_val)
        desc = f'{self.task_id}：{g_metric} {op_sym} {th_str}'
        if exclude_codes:
            desc += f"；移除 `{','.join(exclude_codes)}`"
        return desc

    def format_group_summary(self, recomp: dict, summary_groups: list[dict], group_key: str) -> str:
        grp = recomp.get(group_key) or {}
        return f"{int(grp.get('n', 0))} 家"

    def format_diff(self, recomp: dict) -> str:
        diff = recomp.get('diff_pp')
        return f'{diff:+.2f} pp' if diff is not None else '不适用'

    def render_primary_lines(self, primary: dict, summary: dict, recomp: dict) -> list[str]:
        return []
