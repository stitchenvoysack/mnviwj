# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Built-in `company_lookup` task plugin (Q3a): single-company query & multi-year trend."""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from fractions import Fraction
from typing import Any, Callable

from ..dictionary import INDICATOR_DICTIONARY, canonical_metric_id, check_metric_availability, get_metric
from .. import kernels as K
from .base import ALLOWED_EVENTS, TaskPlugin, fraction_str, legacy_metric_of, metric_window_years

_DIRECTION_ZH = {
    'increase': '上升',
    'decrease': '下降',
    'flat': '持平',
}

_UNIT_LABELS = {
    '%': '%',
    'percentage_point': '个百分点',
    '倍': '倍',
    '天': '天',
    '次': '次',
    '元': '元',
    'boolean_0_1': '',
}


def _delta_unit_label(unit: str) -> str:
    if unit in ('%', 'percentage_point'):
        return '个百分点'
    return _UNIT_LABELS.get(unit, '')


def _extract_raw_fractions(
    ymap: dict[int, dict[str, Fraction | None]],
    metric_id: str,
    target_year: int,
) -> dict[str, str]:
    spec = get_metric(canonical_metric_id(metric_id))
    expr_spec = spec.get('expr_spec') or {}
    req = expr_spec.get('required') or [(dep, [0]) for dep in (spec.get('depends_on') or [])]
    out: dict[str, str] = {}
    for field, offsets in req:
        for off in offsets:
            y_dep = int(target_year) + int(off)
            val = (ymap.get(y_dep) or {}).get(field)
            key = f'{field}@{y_dep}'
            out[key] = fraction_str(val) if val is not None else None  # type: ignore[assignment]
    return {k: v for k, v in out.items() if v is not None}


MAX_COMPANIES = 5


def plan_company_codes(plan: dict) -> list[str]:
    """G2-12：方案涉及的公司（1–5 家）。多公司时 company_codes 优先，company_code 为第一家。"""
    raw = plan.get('company_codes')
    if isinstance(raw, list) and raw:
        out: list[str] = []
        for c in raw:
            c = str(c).strip()
            if c and c not in out:
                out.append(c)
        return out
    cc = plan.get('company_code')
    return [str(cc).strip()] if cc is not None and str(cc).strip() else []


class CompanyLookupTask(TaskPlugin):
    task_id = 'company_lookup'
    task_version = '0.1.0'
    tool_name = 'group_compare'
    allowed_plan_keys = frozenset(
        {'task', 'sample', 'year', 'industry', 'company_code', 'company_codes', 'metrics', 'years', 'outcome'}
    )
    allowed_change_keys = allowed_plan_keys

    def input_contract(self) -> dict:
        return {
            'task': self.task_id,
            'task_version': self.task_version,
            'tool_name': self.tool_name,
            'allowed_plan_keys': sorted(self.allowed_plan_keys),
            'allowed_change_keys': sorted(self.allowed_change_keys),
            'requires_outcome': False,
        }

    def validate_plan_fields(
        self,
        plan: dict,
        context: dict,
        *,
        available_fields: set[str],
        available_years: set[int],
    ) -> dict | None:
        raw_codes = plan.get('company_codes')
        if raw_codes is not None:
            if not isinstance(raw_codes, list) or not all(isinstance(c, str) and c.strip() for c in raw_codes):
                return {'ok': False, 'status': 'invalid_plan', 'error': 'company_codes 必须为非空字符串组成的列表'}
            codes = plan_company_codes(plan)
            if not (2 <= len(codes) <= MAX_COMPANIES):
                return {'ok': False, 'status': 'invalid_plan', 'error': f'company_codes 须为 2–{MAX_COMPANIES} 家不同公司'}
            if plan.get('company_code') is not None and str(plan['company_code']).strip() != codes[0]:
                return {'ok': False, 'status': 'invalid_plan', 'error': 'company_code 必须等于 company_codes 的第一家'}
            if plan.get('outcome') is not None:
                return {'ok': False, 'status': 'invalid_plan', 'error': '多家公司对比不支持次年结果检验（outcome）'}
        else:
            company_code = plan.get('company_code')
            if not isinstance(company_code, str) or not company_code.strip():
                return {'ok': False, 'status': 'invalid_plan', 'error': 'company_lookup 必须提供非空 company_code'}
            codes = [company_code.strip()]
        multi = len(codes) > 1
        code_norm = codes[0]

        ctx_companies = context.get('companies')
        comp_years_by_code: dict[str, set[int]] = {}
        if isinstance(ctx_companies, list) and ctx_companies:
            for code_i in codes:
                matched_comp = next((c for c in ctx_companies if str(c.get('code')) == code_i), None)
                if matched_comp is None:
                    return {
                        'ok': False,
                        'status': 'missing_data',
                        'missing': {
                            'reason': f'当前快照中未找到企业代码 {code_i}',
                            'company_code': code_i,
                        },
                        'alternatives': [f"{c['name']}({c['code']})" for c in ctx_companies[:5]],
                    }
                comp_years_by_code[code_i] = set(int(y) for y in (matched_comp.get('years') or []))
        comp_years = comp_years_by_code.get(code_norm) or set(available_years)

        raw_metrics = plan.get('metrics')
        if not isinstance(raw_metrics, list) or not (1 <= len(raw_metrics) <= 6):
            return {'ok': False, 'status': 'invalid_plan', 'error': 'metrics 必须为 1–6 个指标代码组成的列表'}
        metrics_norm: list[str] = []
        for rm in raw_metrics:
            if not isinstance(rm, str) or not rm.strip():
                return {'ok': False, 'status': 'invalid_plan', 'error': f'metrics 包含非字符串项: {rm!r}'}
            cm = canonical_metric_id(rm.strip())
            if cm not in INDICATOR_DICTIONARY:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'未知指标: {rm!r}'}
            if cm not in metrics_norm:
                metrics_norm.append(cm)

        raw_years = plan.get('years')
        if raw_years is None:
            eval_years = [int(plan['year'])]
        else:
            if not isinstance(raw_years, list) or not (1 <= len(raw_years) <= 10):
                return {'ok': False, 'status': 'invalid_plan', 'error': 'years 必须为 1–10 个整数年份组成的列表'}
            if not all(type(y) is int for y in raw_years):
                return {'ok': False, 'status': 'invalid_plan', 'error': 'years 中的每个元素必须为整数'}
            eval_years = sorted(set(raw_years))

        missing_yrs = [y for y in eval_years if available_years and y not in available_years]
        if missing_yrs:
            return {
                'ok': False,
                'status': 'missing_data',
                'missing': {
                    'reason': f'样本缺少指定查询年份 {missing_yrs}',
                    'missing_years': missing_yrs,
                    'available_years': sorted(available_years),
                },
                'alternatives': sorted(available_years),
            }
        if multi:
            for code_i, yrs_i in comp_years_by_code.items():
                if yrs_i and not any(y in yrs_i for y in eval_years):
                    return {
                        'ok': False,
                        'status': 'missing_data',
                        'missing': {
                            'reason': f'企业 {code_i} 在所选年份 {eval_years} 都没有财报数据',
                            'company_code': code_i,
                            'missing_years': eval_years,
                            'available_years': sorted(yrs_i),
                        },
                        'alternatives': sorted(yrs_i),
                    }
            comp_missing_yrs: list[int] = []  # 多家对比：个别公司缺某年时该点记为缺失并注明原因
        else:
            comp_missing_yrs = [y for y in eval_years if comp_years and y not in comp_years]
        if comp_missing_yrs:
            return {
                'ok': False,
                'status': 'missing_data',
                'missing': {
                    'reason': f'企业 {code_norm} 缺少年度 {comp_missing_yrs} 的财报数据',
                    'company_code': code_norm,
                    'missing_years': comp_missing_yrs,
                    'available_years': sorted(comp_years),
                },
                'alternatives': sorted(comp_years),
            }

        for mid in metrics_norm:
            spec = get_metric(mid)
            miss_deps = sorted(set(spec['depends_on']) - available_fields)
            if miss_deps:
                return {
                    'ok': False,
                    'status': 'missing_data',
                    'missing': {
                        'metric_id': mid,
                        'zh_name': spec['zh_name'],
                        'missing_fields': miss_deps,
                        'missing_years': [],
                        'reason': f"当前样本缺少计算 {spec['zh_name']} 所需的字段 {', '.join(miss_deps)}",
                    },
                    'alternatives': list(spec.get('alternatives') or []),
                }
            if len(eval_years) == 1:
                chk = check_metric_availability(mid, available_fields, available_years, eval_years[0], horizon=0)
                if not chk['ok']:
                    return {
                        'ok': False,
                        'status': 'missing_data',
                        'missing': chk,
                        'alternatives': chk['alternatives'],
                    }
            else:
                any_ok = any(
                    check_metric_availability(mid, available_fields, available_years, yr, horizon=0)['ok']
                    for yr in eval_years
                )
                if not any_ok:
                    chk0 = check_metric_availability(mid, available_fields, available_years, eval_years[-1], horizon=0)
                    return {
                        'ok': False,
                        'status': 'missing_data',
                        'missing': chk0,
                        'alternatives': chk0['alternatives'],
                    }

        outcome = plan.get('outcome')
        if outcome is not None:
            if not isinstance(outcome, dict) or set(outcome.keys()) != {'metric', 'horizon', 'event'}:
                return {'ok': False, 'status': 'invalid_plan', 'error': 'outcome 必须包含 metric, horizon, event'}
            o_metric = outcome.get('metric')
            o_horizon = outcome.get('horizon')
            o_event = outcome.get('event')
            if not isinstance(o_metric, str) or canonical_metric_id(o_metric) not in INDICATOR_DICTIONARY:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'未知结果指标: {o_metric!r}'}
            if type(o_horizon) is not int or o_horizon < 1 or o_horizon > 3:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'horizon 必须为 1–3 的整数: {o_horizon!r}'}
            if o_event not in ALLOWED_EVENTS:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'非法事件类型: {o_event!r}'}
            o_chk = check_metric_availability(o_metric, available_fields, available_years, int(plan['year']), horizon=o_horizon)
            if not o_chk['ok']:
                return {
                    'ok': False,
                    'status': 'missing_data',
                    'missing': o_chk,
                    'alternatives': o_chk['alternatives'],
                }

        return None

    def validate_change_fields(self, changes: dict) -> str | None:
        base_err = super().validate_change_fields(changes)
        if base_err is not None:
            return base_err
        if 'company_code' in changes and (not isinstance(changes['company_code'], str) or not changes['company_code'].strip()):
            return '追问 changes.company_code 必须为非空字符串'
        if 'company_codes' in changes:
            cs = changes['company_codes']
            if cs is not None and (not isinstance(cs, list) or not all(isinstance(x, str) and x.strip() for x in cs)):
                return '追问 changes.company_codes 必须为非空字符串列表'
        if 'metrics' in changes:
            ms = changes['metrics']
            if not isinstance(ms, list) or not ms or not all(isinstance(x, str) and x.strip() for x in ms):
                return '追问 changes.metrics 必须为非空字符串列表'
        if 'years' in changes:
            ys = changes['years']
            if not isinstance(ys, list) or not ys or not all(type(y) is int for y in ys):
                return '追问 changes.years 必须为非空整数列表'
        return None

    def canonical_params_view(self, params: dict) -> dict:
        view = super().canonical_params_view(params)
        extra = dict(view.get('_extra') or {})
        raw_cc = extra.pop('company_code', params.get('company_code'))
        raw_codes = extra.pop('company_codes', params.get('company_codes'))
        raw_metrics = extra.pop('metrics', params.get('metrics')) or []
        raw_years = extra.pop('years', params.get('years'))
        view['company_code'] = str(raw_cc).strip() if raw_cc is not None else None
        # 只有多公司方案才带 company_codes，单公司方案的规范形式（及方案编号）保持不变
        if isinstance(raw_codes, list) and raw_codes:
            view['company_codes'] = plan_company_codes({'company_codes': raw_codes})
            view['company_code'] = view['company_codes'][0]
        view['metrics'] = [canonical_metric_id(str(m)) for m in raw_metrics]
        if raw_years is not None:
            view['years'] = sorted({int(y) for y in raw_years})
        elif view.get('year') is not None:
            view['years'] = [int(view['year'])]
        if extra:
            view['_extra'] = extra
        else:
            view.pop('_extra', None)
        return view

    def required_years(self, plan: dict) -> set[int]:
        eval_years = [int(y) for y in (plan.get('years') or [plan['year']])]
        yrs = set(eval_years)
        for mid in plan.get('metrics') or []:
            cm = canonical_metric_id(str(mid))
            for y in eval_years:
                yrs |= metric_window_years(cm, y)
        outcome = plan.get('outcome')
        if isinstance(outcome, dict) and outcome.get('metric'):
            base_yr = int(plan['year'])
            hz = int(outcome.get('horizon') or 1)
            om = canonical_metric_id(str(outcome['metric']))
            yrs |= {base_yr, base_yr + hz}
            yrs |= metric_window_years(om, base_yr)
            yrs |= metric_window_years(om, base_yr + hz)
        return yrs

    def render_result(
        self,
        plan: dict,
        *,
        selected: list[tuple[str, str, dict[int, dict[str, Fraction | None]]]],
        dataset_sha256: str,
        exclude_set: set[str],
        excluded: dict[str, str],
        compute_metric,
        rule_version: str,
        captured: dict | None = None,
    ) -> dict:
        codes = plan_company_codes(plan)
        company_code = codes[0]
        base_year = int(plan['year'])
        eval_years = sorted({int(y) for y in (plan.get('years') or [base_year])})
        metrics = [canonical_metric_id(str(m)) for m in plan['metrics']]
        outcome = plan.get('outcome')

        # Scope strictly to the requested companies (never leak peer industry exclusions).
        excluded.clear()
        records: list[dict] = []
        avail_pts = 0
        total_pts = len(metrics) * len(eval_years) * len(codes)

        for company_code in codes:
            target_entry = next((item for item in selected if item[0] == company_code), None)
            if company_code in exclude_set:
                excluded[company_code] = '已按指定条件移除'
            elif target_entry is None:
                excluded[company_code] = f'基准年 {base_year} 未找到企业 {company_code}'
            else:
                code, name, ymap = target_entry
                metrics_data: dict[str, dict] = {}
                primary_val: float | None = None
                primary_frac: str | None = None

                metric_of = legacy_metric_of([target_entry], compute_metric)
                for mid in metrics:
                    spec = get_metric(mid)
                    series: list[dict] = []
                    valid_pairs: list[tuple[int, Fraction]] = []

                    # G2-7：逐年取值与相对上一个有值年份的变化由统一内核计算（与深入研究的 series 同一实现）
                    points = (captured[code, mid, tuple(eval_years)] if captured is not None
                              else K.series_points(metric_of, code, mid, eval_years))
                    for k in points:
                        yr, val_frac, err_msg = k['year'], k['value'], k['reason']
                        raw_fracs = _extract_raw_fractions(ymap, mid, yr)
                        is_avail = val_frac is not None
                        delta_frac: Fraction | None = k['delta']
                        dir_str: str | None = k['direction']
                        if is_avail:
                            avail_pts += 1
                            valid_pairs.append((yr, val_frac))

                        pt = {
                            'year': yr,
                            'available': is_avail,
                            'value': float(val_frac) if val_frac is not None else None,
                            'value_fraction': fraction_str(val_frac),
                            'reason': err_msg,
                            'raw_fractions': raw_fracs,
                            'delta_from_prev': float(delta_frac) if delta_frac is not None else None,
                            'delta_from_prev_fraction': fraction_str(delta_frac),
                            'direction': dir_str,
                        }
                        series.append(pt)

                        if mid == metrics[0] and is_avail and val_frac is not None:
                            if yr == base_year or primary_frac is None:
                                primary_val = float(val_frac)
                                primary_frac = fraction_str(val_frac)

                    overall_trend = None
                    if len(valid_pairs) >= 2:
                        y0, f0 = valid_pairs[0]
                        y1, f1 = valid_pairs[-1]
                        ov_delta = f1 - f0
                        ov_dir = 'increase' if ov_delta > 0 else ('decrease' if ov_delta < 0 else 'flat')
                        overall_trend = {
                            'start_year': y0,
                            'end_year': y1,
                            'change': float(ov_delta),
                            'change_fraction': fraction_str(ov_delta),
                            'direction': ov_dir,
                        }

                    metrics_data[mid] = {
                        'metric_id': mid,
                        'zh_name': spec['zh_name'],
                        'formula': spec['formula'],
                        'unit': spec['unit'],
                        'depends_on': list(spec['depends_on']),
                        'series': series,
                        'trend': overall_trend,
                    }

                outcome_check = None
                next_outcome_pct = None
                if isinstance(outcome, dict) and outcome.get('metric'):
                    o_metric = canonical_metric_id(str(outcome['metric']))
                    o_horizon = int(outcome['horizon'])
                    o_event = str(outcome['event'])
                    o_spec = get_metric(o_metric)
                    next_yr = base_year + o_horizon
                    if captured is not None:
                        points = captured[code, o_metric, tuple(sorted({base_year, next_yr}))]
                        b_val, b_err = points[0]['value'], points[0]['reason']
                        n_val, n_err = points[-1]['value'], points[-1]['reason']
                    else:
                        b_val, b_err = compute_metric(o_metric, ymap, base_year)
                        n_val, n_err = compute_metric(o_metric, ymap, next_yr)
                    if b_err is None and n_err is None and b_val is not None and n_val is not None:
                        d_val = n_val - b_val
                        is_down = n_val < b_val
                        if o_event == 'decrease':
                            ev_hit = n_val < b_val
                        elif o_event == 'increase':
                            ev_hit = n_val > b_val
                        else:
                            ev_hit = True
                        outcome_check = {
                            'metric': o_metric,
                            'zh_name': o_spec['zh_name'],
                            'unit': o_spec['unit'],
                            'base_year': base_year,
                            'next_year': next_yr,
                            'horizon': o_horizon,
                            'event': o_event,
                            'available': True,
                            'base_value': float(b_val),
                            'base_fraction': fraction_str(b_val),
                            'next_value': float(n_val),
                            'next_fraction': fraction_str(n_val),
                            'delta_value': float(d_val),
                            'delta_fraction': fraction_str(d_val),
                            'down': is_down,
                            'event_hit': ev_hit,
                            'reason': None,
                        }
                        next_outcome_pct = float(n_val)
                    else:
                        outcome_check = {
                            'metric': o_metric,
                            'zh_name': o_spec['zh_name'],
                            'unit': o_spec['unit'],
                            'base_year': base_year,
                            'next_year': next_yr,
                            'horizon': o_horizon,
                            'event': o_event,
                            'available': False,
                            'base_value': None,
                            'base_fraction': None,
                            'next_value': None,
                            'next_fraction': None,
                            'delta_value': None,
                            'delta_fraction': None,
                            'down': None,
                            'event_hit': None,
                            'reason': b_err or n_err or '缺失次年或基准年结果指标数据',
                        }

                rec_obj: dict[str, Any] = {
                    'code': code,
                    'name': name,
                    'observed': True,
                    'metric_value': primary_val,
                    'metric_fraction': primary_frac,
                    'metrics': metrics_data,
                    'outcome_check': outcome_check,
                }
                if next_outcome_pct is not None:
                    rec_obj['next_outcome_pct'] = next_outcome_pct
                if isinstance(outcome_check, dict) and outcome_check.get('available'):
                    rec_obj['event_hit'] = bool(outcome_check['event_hit'])
                records.append(rec_obj)

        group0: dict[str, Any] = {
                'company_code': codes[0],
                'n': len(records),
                'metrics_count': len(metrics),
                'years_count': len(eval_years),
                'available_points': avail_pts,
                'missing_points': total_pts - avail_pts,
                'rate': float(Fraction(avail_pts, total_pts)) if total_pts else None,
        }
        if len(codes) > 1:
            group0['company_codes'] = codes
        groups = [group0]

        result = {
            'version': rule_version,
            'dataset': dataset_sha256,
            'params': deepcopy(plan),
            'records': records,
            'excluded': excluded,
            'groups': groups,
        }
        result['id'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]
        return result

    def compute_exact_stats(self, result: dict, canon_plan: dict) -> dict[str, Any]:
        records = result.get('records') or []
        metrics = canon_plan.get('metrics') or []
        eval_years = canon_plan.get('years') or ([canon_plan['year']] if canon_plan.get('year') is not None else [])
        total_pts = len(metrics) * len(eval_years)
        avail_pts = 0
        for rec in records:
            m_map = rec.get('metrics') or {}
            for mid in metrics:
                for pt in (m_map.get(mid) or {}).get('series') or []:
                    if pt.get('available'):
                        avail_pts += 1
        rec_n = len(records)
        return {
            'task': self.task_id,
            'summary_kind': 'company_lookup',
            'event': 'lookup',
            'observed': {
                'n': rec_n,
                'count': avail_pts,
                'rate': Fraction(avail_pts, total_pts) if total_pts else None,
                'mean_change': None,
                'records': records,
            },
            'control': {
                'n': 0,
                'count': 0,
                'rate': None,
                'mean_change': None,
                'records': [],
            },
            'exact_diff_pp': None,
            'diff_pp': None,
            'available_points': avail_pts,
            'total_points': total_pts,
        }

    def validate_result_bundle(
        self,
        *,
        summary: dict,
        canon_plan: dict,
        records: list[dict],
        groups: list[dict],
    ) -> dict[str, Any]:
        stats = self.compute_exact_stats(summary, canon_plan)
        failed: list[str] = []
        if not groups:
            failed.append('groups')
        else:
            g0 = groups[0]
            if g0.get('n') != len(records):
                failed.append('denominator')
            if g0.get('available_points') != stats['available_points']:
                failed.append('available_points')

        for rec in records:
            m_map = rec.get('metrics') or {}
            for mid, m_info in m_map.items():
                prev_f: Fraction | None = None
                for pt in m_info.get('series') or []:
                    if pt.get('available'):
                        vf = pt.get('value_fraction')
                        if not isinstance(vf, str) or pt.get('value') is None:
                            failed.append('metric_value')
                            break
                        cur_f = Fraction(vf)
                        if abs(float(cur_f) - float(pt['value'])) > 1e-9:
                            failed.append('metric_value')
                            break
                        if prev_f is not None:
                            exp_d = cur_f - prev_f
                            exp_dir = 'increase' if exp_d > 0 else ('decrease' if exp_d < 0 else 'flat')
                            if pt.get('delta_from_prev_fraction') != fraction_str(exp_d):
                                failed.append('delta')
                                break
                            if pt.get('direction') != exp_dir:
                                failed.append('direction')
                                break
                        prev_f = cur_f
        return {
            'failed_fields': sorted(set(failed)),
            'plan_event': 'lookup',
            'observed': stats['observed'],
            'control': stats['control'],
            'exact_diff_pp': None,
            'diff_pp': None,
        }

    def compare_member_record(
        self,
        code: str,
        expected_rec: dict,
        actual_rec: dict,
        add_mismatch: Callable[[str, Any, Any, str], None],
    ) -> bool:
        if actual_rec.get('name') != expected_rec.get('name'):
            add_mismatch('name', expected_rec.get('name'), actual_rec.get('name'), f'企业 {code} 名称不一致')
            return False
        if bool(actual_rec.get('observed')) != bool(expected_rec.get('observed')):
            add_mismatch('observed', expected_rec.get('observed'), actual_rec.get('observed'), f'企业 {code} observed 不一致')
            return False
        if actual_rec.get('metric_fraction') != expected_rec.get('metric_fraction'):
            add_mismatch('metric_value', expected_rec.get('metric_fraction'), actual_rec.get('metric_fraction'), f'企业 {code} 主指标精确分数不一致')
            return False
        emv, amv = expected_rec.get('metric_value'), actual_rec.get('metric_value')
        if (emv is None) != (amv is None):
            add_mismatch('metric_value', emv, amv, f'企业 {code} 主指标缺失状态不一致')
            return False
        if emv is not None and (type(amv) not in (int, float) or not math.isfinite(float(amv)) or abs(float(emv) - float(amv)) > 1e-6):
            add_mismatch('metric_value', emv, amv, f'企业 {code} 主指标数值不一致')
            return False

        exp_metrics = expected_rec.get('metrics') or {}
        act_metrics = actual_rec.get('metrics') or {}
        if set(exp_metrics) != set(act_metrics):
            add_mismatch('metrics', sorted(exp_metrics), sorted(act_metrics), f'企业 {code} 指标集合不一致')
            return False

        for mid in sorted(exp_metrics):
            em, am = exp_metrics[mid], act_metrics[mid]
            if am.get('zh_name') != em.get('zh_name'):
                add_mismatch('zh_name', em.get('zh_name'), am.get('zh_name'), f'企业 {code} 指标 {mid} 中文名称不一致')
                return False
            if am.get('depends_on') != em.get('depends_on'):
                add_mismatch('depends_on', em.get('depends_on'), am.get('depends_on'), f'企业 {code} 指标 {mid} 依赖字段不一致')
                return False
            if em.get('formula') != am.get('formula') or em.get('unit') != am.get('unit'):
                add_mismatch('formula', em.get('formula'), am.get('formula'), f'企业 {code} 指标 {mid} 口径公式不一致')
                return False
            e_series = em.get('series') or []
            a_series = am.get('series') or []
            if len(e_series) != len(a_series):
                add_mismatch('series', len(e_series), len(a_series), f'企业 {code} 指标 {mid} 年份序列长度不一致')
                return False
            for ep, ap in zip(e_series, a_series):
                yr = ep.get('year')
                if ap.get('year') != yr or bool(ap.get('available')) != bool(ep.get('available')):
                    add_mismatch('series', ep, ap, f'企业 {code} 指标 {mid}({yr}) 可用性或年份不一致')
                    return False
                if ap.get('value_fraction') != ep.get('value_fraction'):
                    add_mismatch('metric_value', ep.get('value_fraction'), ap.get('value_fraction'), f'企业 {code} 指标 {mid}({yr}) 精确分数不一致')
                    return False
                ev, av = ep.get('value'), ap.get('value')
                if (ev is None) != (av is None) or (ev is not None and (type(av) not in (int, float) or not math.isfinite(float(av)) or abs(float(ev) - float(av)) > 1e-6)):
                    add_mismatch('metric_value', ev, av, f'企业 {code} 指标 {mid}({yr}) 数值不一致')
                    return False
                if (ap.get('raw_fractions') or {}) != (ep.get('raw_fractions') or {}):
                    add_mismatch('raw_values', ep.get('raw_fractions'), ap.get('raw_fractions'), f'企业 {code} 指标 {mid}({yr}) 原值与重算不一致')
                    return False
                if ap.get('delta_from_prev_fraction') != ep.get('delta_from_prev_fraction'):
                    add_mismatch('delta', ep.get('delta_from_prev_fraction'), ap.get('delta_from_prev_fraction'), f'企业 {code} 指标 {mid}({yr}) 年际变化不一致')
                    return False
                ed, ad = ep.get('delta_from_prev'), ap.get('delta_from_prev')
                if (ed is None) != (ad is None) or (ed is not None and (type(ad) not in (int, float) or not math.isfinite(float(ad)) or abs(float(ed) - float(ad)) > 1e-6)):
                    add_mismatch('delta_from_prev', ed, ad, f'企业 {code} 指标 {mid}({yr}) 变化量 delta_from_prev 与重算不一致')
                    return False
                if ap.get('direction') != ep.get('direction'):
                    add_mismatch('direction', ep.get('direction'), ap.get('direction'), f'企业 {code} 指标 {mid}({yr}) 方向不一致')
                    return False
                if ap.get('reason') != ep.get('reason'):
                    add_mismatch('reason', ep.get('reason'), ap.get('reason'), f'企业 {code} 指标 {mid}({yr}) 缺失原因不一致')
                    return False
            if em.get('trend') != am.get('trend'):
                add_mismatch('trend', em.get('trend'), am.get('trend'), f'企业 {code} 指标 {mid} 趋势汇总不一致')
                return False

        exp_oc = expected_rec.get('outcome_check')
        act_oc = actual_rec.get('outcome_check')
        if (exp_oc is None) != (act_oc is None):
            add_mismatch('outcome', exp_oc, act_oc, f'企业 {code} 次年检验结构缺失或多余')
            return False
        if isinstance(exp_oc, dict) and isinstance(act_oc, dict):
            for k in ('metric', 'zh_name', 'unit', 'base_year', 'next_year', 'available', 'base_fraction', 'next_fraction', 'delta_fraction', 'down', 'event_hit', 'reason'):
                if act_oc.get(k) != exp_oc.get(k):
                    add_mismatch('outcome', exp_oc.get(k), act_oc.get(k), f'企业 {code} 次年检验字段 {k} 与重算不一致')
                    return False
            for fk in ('base_value', 'next_value', 'delta_value'):
                efv, afv = exp_oc.get(fk), act_oc.get(fk)
                if (efv is None) != (afv is None) or (efv is not None and (type(afv) not in (int, float) or not math.isfinite(float(afv)) or abs(float(efv) - float(afv)) > 1e-6)):
                    add_mismatch('outcome', efv, afv, f'企业 {code} 次年检验数值 {fk} 与重算不一致')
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
        exp_groups = expected_res.get('groups') or []
        act_groups = saved_res.get('groups') or []
        if len(exp_groups) != len(act_groups) or not exp_groups:
            add_mismatch('groups', len(exp_groups), len(act_groups), 'company_lookup groups 长度不一致')
            return
        eg, ag = exp_groups[0], act_groups[0]
        for k in ('company_code', 'company_codes', 'n', 'metrics_count', 'years_count', 'available_points', 'missing_points'):
            if ag.get(k) != eg.get(k):
                add_mismatch(k, eg.get(k), ag.get(k), f'groups[0].{k} 与重算不一致')

    def build_auto_claims(
        self,
        study_id: str,
        primary: dict,
        make_scoped_claim_id: Callable[[str, str], str],
    ) -> list[dict]:
        p_sum = primary['summary']
        recs = p_sum.get('records') or []
        if not recs:
            return []
        claims: list[dict] = []
        idx = 1
        for rec in recs:
            code = rec['code']

            for mid, m_info in (rec.get('metrics') or {}).items():
                for pt in m_info.get('series') or []:
                    if not pt.get('available'):
                        continue
                    claims.append(
                        {
                            'claim_id': make_scoped_claim_id(study_id, f'K{idx:02d}'),
                            'kind': 'task_claim',
                            'subtype': 'company_metric',
                            'result_id': primary['result_id'],
                            'company_code': code,
                            'metric_id': mid,
                            'year': int(pt['year']),
                            'value_fraction': pt['value_fraction'],
                            '_auto_generated': True,
                        }
                    )
                    idx += 1

            oc = rec.get('outcome_check')
            if isinstance(oc, dict) and oc.get('available'):
                claims.append(
                    {
                        'claim_id': make_scoped_claim_id(study_id, f'K{idx:02d}'),
                        'kind': 'task_claim',
                        'subtype': 'company_outcome',
                        'result_id': primary['result_id'],
                        'company_code': code,
                        'metric_id': oc['metric'],
                        'base_year': int(oc['base_year']),
                        'next_year': int(oc['next_year']),
                        'base_fraction': oc['base_fraction'],
                        'next_fraction': oc['next_fraction'],
                        'delta_fraction': oc['delta_fraction'],
                        'down': bool(oc['down']),
                        'event': oc['event'],
                        'event_hit': bool(oc['event_hit']),
                        '_auto_generated': True,
                    }
                )
        return claims

    def verify_task_claim(self, claim: dict, *, stats: dict, result: dict) -> dict[str, Any]:
        recs = result.get('records') or []
        if not recs:
            return {
                'ok': False,
                'error_code': 'empty_company_record',
                'failed_fields': ['company_code'],
                'reason': '目标企业无合格结果记录',
            }
        subtype = claim.get('subtype') or 'company_metric'
        code = str(claim.get('company_code') or '')
        rec = next((r for r in recs if r['code'] == code), None)
        if rec is None:
            return {
                'ok': False,
                'error_code': 'company_mismatch',
                'failed_fields': ['company_code'],
                'expected': [r['code'] for r in recs] if len(recs) > 1 else recs[0]['code'],
                'actual': code,
                'reason': f"声明企业 {code} 不在结果企业 {'、'.join(r['code'] for r in recs)} 中",
            }

        if subtype == 'company_outcome':
            oc = rec.get('outcome_check')
            if not isinstance(oc, dict) or not oc.get('available'):
                return {
                    'ok': False,
                    'error_code': 'missing_outcome',
                    'failed_fields': ['outcome'],
                    'reason': '结果中不包含可用的次年结果检验数据',
                }
            for k in ('base_fraction', 'next_fraction', 'delta_fraction', 'down', 'event_hit'):
                if claim.get(k) != oc.get(k):
                    return {
                        'ok': False,
                        'error_code': 'outcome_mismatch',
                        'failed_fields': [k],
                        'expected': oc.get(k),
                        'actual': claim.get(k),
                        'reason': f'次年检验声明字段 {k} ({claim.get(k)!r}) 与重算 ({oc.get(k)!r}) 不符',
                    }
            u_lbl = _UNIT_LABELS.get(oc.get('unit', ''), '')
            d_lbl = _delta_unit_label(oc.get('unit', ''))
            dir_zh = '下降' if oc['down'] else ('上升' if Fraction(oc['delta_fraction']) > 0 else '持平')
            rendered = (
                f"{rec['name']}({rec['code']}) {oc['next_year']} 年{oc['zh_name']}为 {oc['next_value']:.2f}{u_lbl}"
                f"（较 {oc['base_year']} 年 {oc['base_value']:.2f}{u_lbl} {dir_zh} {abs(oc['delta_value']):.2f}{d_lbl}）。"
            )
            return {
                'ok': True,
                'failed_fields': [],
                'reason': None,
                'rendered_text': rendered,
                'recomputed': deepcopy(oc),
            }

        mid = str(claim.get('metric_id') or '')
        yr = claim.get('year')
        m_info = (rec.get('metrics') or {}).get(mid)
        if not isinstance(m_info, dict):
            return {
                'ok': False,
                'error_code': 'metric_mismatch',
                'failed_fields': ['metric_id'],
                'expected': sorted((rec.get('metrics') or {}).keys()),
                'actual': mid,
                'reason': f'结果中未找到指标 {mid}',
            }
        pt = next((p for p in (m_info.get('series') or []) if p.get('year') == yr), None)
        if pt is None or not pt.get('available'):
            return {
                'ok': False,
                'error_code': 'missing_metric_point',
                'failed_fields': ['year'],
                'reason': f'结果中 {mid} 在 {yr} 年不可用',
            }
        if claim.get('value_fraction') != pt.get('value_fraction'):
            return {
                'ok': False,
                'error_code': 'value_mismatch',
                'failed_fields': ['value_fraction'],
                'expected': pt.get('value_fraction'),
                'actual': claim.get('value_fraction'),
                'reason': f"{rec['name']} {yr} 年 {m_info['zh_name']} 声明分数 {claim.get('value_fraction')} 与重算 {pt.get('value_fraction')} 不符",
            }
        u_lbl = _UNIT_LABELS.get(m_info.get('unit', ''), '')
        val_txt = f"{pt['value']:.2f}{u_lbl}"
        rendered = (
            f"{rec['name']}({rec['code']}) {yr} 年{m_info['zh_name']}为 {val_txt}"
            f"（精确分数 `{pt['value_fraction']}`；公式 `{m_info['formula']}`）。"
        )
        return {
            'ok': True,
            'failed_fields': [],
            'reason': None,
            'rendered_text': rendered,
            'recomputed': {
                'company_code': rec['code'],
                'metric_id': mid,
                'year': yr,
                'value': pt['value'],
                'value_fraction': pt['value_fraction'],
            },
        }

    def build_exact_groups(self, recomp: dict, summary_groups: list[dict]) -> list[dict]:
        sg0 = summary_groups[0] if summary_groups else {}
        rate = recomp['observed']['rate']
        return [
            {
                'group': 'company_lookup',
                'company_code': sg0.get('company_code') or recomp['canon_plan'].get('company_code'),
                'n': int(recomp['observed']['n']),
                'available_points': int(sg0.get('available_points') or recomp['observed']['count']),
                'missing_points': int(sg0.get('missing_points') or 0),
                'rate_fraction': fraction_str(rate),
                'rate': float(rate) if rate is not None else None,
            }
        ]

    def format_condition(self, plan: dict, *, metric_labels: dict[str, str], op_symbols: dict[str, str], exclude_codes: list[str] | None = None) -> str:
        codes = plan_company_codes(plan)
        code = '`、`'.join(codes) if codes else '-'
        yrs = plan.get('years') or ([plan.get('year')] if plan.get('year') is not None else [])
        yr_txt = f"{yrs[0]}" if len(yrs) == 1 else f"{yrs[0]}–{yrs[-1]}"
        ms = [get_metric(canonical_metric_id(m))['zh_name'] for m in (plan.get('metrics') or [])]
        out = f"{'多家公司' if len(codes) > 1 else '单公司'} `{code}`（{yr_txt} 年：{'、'.join(ms)}）"
        if isinstance(plan.get('outcome'), dict):
            om = get_metric(canonical_metric_id(plan['outcome']['metric']))['zh_name']
            out += f" + 次年{om}检查"
        if exclude_codes:
            out += f"（移除 {','.join(exclude_codes)}）"
        return out

    def format_group_summary(self, recomp: dict, summary_groups: list[dict], group_key: str) -> str:
        if group_key == 'control':
            return '不适用（单公司）'
        sg0 = summary_groups[0] if summary_groups else {}
        return f"可用指标点 {sg0.get('available_points', recomp['observed']['count'])}"

    def format_diff(self, recomp: dict) -> str:
        return '不适用（趋势/单公司）'

    def render_primary_lines(self, primary: dict, summary: dict, recomp: dict) -> list[str]:
        recs = summary.get('records') or []
        if not recs:
            return ['- **单公司查询结果**：目标企业当前不可用。']
        lines: list[str] = []
        for rec in recs:
            lines += [
                f"- **查询对象**：`{rec['name']}({rec['code']})`",
            ]
            m_map = rec.get('metrics') or {}
            for mid, m_info in m_map.items():
                u_lbl = _UNIT_LABELS.get(m_info.get('unit', ''), '')
                d_lbl = _delta_unit_label(m_info.get('unit', ''))
                lines.append(f"- **指标口径（`{mid}` · {m_info['zh_name']}）**：`{m_info['formula']}`（单位：{m_info['unit']}）")
                lines.append('')
                lines.append('| 年度 | 指标值 | 精确分数 | 较前点变化 | 方向 | 计算原值（元 / 期间值） | 状态/说明 |')
                lines.append('|---:|---:|---|---:|---|---|---|')
                for pt in m_info.get('series') or []:
                    if pt.get('available'):
                        val_s = f"{pt['value']:.2f}{u_lbl}"
                        vf_s = f"`{pt['value_fraction']}`"
                        d_s = f"{pt['delta_from_prev']:+.2f}{d_lbl}" if pt.get('delta_from_prev') is not None else '-'
                        dir_s = _DIRECTION_ZH.get(pt.get('direction') or '', '-')
                        raw_s = '；'.join(f"`{k}`={v}" for k, v in sorted((pt.get('raw_fractions') or {}).items())) or '-'
                        note_s = '正常（原文/自动校验状态见第 6 节）'
                    else:
                        val_s, vf_s, d_s, dir_s = '-', '-', '-', '-'
                        raw_s = '；'.join(f"`{k}`={v}" for k, v in sorted((pt.get('raw_fractions') or {}).items())) or '-'
                        note_s = f"缺失/排除：{pt.get('reason') or '缺必要字段'}"
                    lines.append(f"| {pt['year']} | {val_s} | {vf_s} | {d_s} | {dir_s} | {raw_s} | {note_s} |")
                tr = m_info.get('trend')
                if isinstance(tr, dict):
                    lines.append(
                        f"- **区间总体变化（{tr['start_year']}→{tr['end_year']}）**：{_DIRECTION_ZH.get(tr['direction'], tr['direction'])} "
                        f"`{tr['change']:+.2f}{d_lbl}`（精确分数 `{tr['change_fraction']}`）。"
                    )
            oc = rec.get('outcome_check')
            if isinstance(oc, dict):
                if oc.get('available'):
                    u_lbl = _UNIT_LABELS.get(oc.get('unit', ''), '')
                    d_lbl = _delta_unit_label(oc.get('unit', ''))
                    dir_zh = '下降' if oc['down'] else ('上升' if Fraction(oc['delta_fraction']) > 0 else '持平')
                    lines.append(
                        f"- **后续年度检验（{oc['zh_name']}）**：{oc['base_year']} 年 `{oc['base_value']:.2f}{u_lbl}` → "
                        f"{oc['next_year']} 年 `{oc['next_value']:.2f}{u_lbl}`，**{dir_zh}** `{abs(oc['delta_value']):.2f}{d_lbl}`"
                        f"（精确变化 `{oc['delta_fraction']}`）。"
                    )
                else:
                    lines.append(f"- **后续年度检验（{oc['zh_name']}）**：不可用（{oc.get('reason')}）。")
        return lines
