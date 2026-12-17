"""Built-in `screen` task plugin preserving exact 0.2 behavior and report/replay parity."""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from fractions import Fraction
from typing import Any, Callable

from ..dictionary import INDICATOR_DICTIONARY, canonical_metric_id, check_metric_availability, get_metric
from .. import kernels as K
from .base import (ALLOWED_OPS, TaskPlugin, fraction_str, legacy_metric_of, metric_window_years, removal_reasons,
                   validate_group_by_clause)
from .ranking import unit_label

_ALLOWED_SORT_KEYS = frozenset({'metric', 'order'})


class ScreenTask(TaskPlugin):
    task_id = 'screen'
    task_version = '0.1'
    tool_name = 'group_compare'
    allowed_plan_keys = frozenset(
        {'task', 'sample', 'year', 'industry', 'group_by', 'summary', 'conditions', 'sort_by', 'top_n'}
    )
    allowed_change_keys = allowed_plan_keys

    def input_contract(self) -> dict:
        return {
            'task': self.task_id,
            'task_version': self.task_version,
            'tool_name': self.tool_name,
            'allowed_plan_keys': sorted(self.allowed_plan_keys),
            'allowed_change_keys': sorted(self.allowed_change_keys or self.allowed_plan_keys),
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
        if plan.get('outcome') is not None:
            return {'ok': False, 'status': 'invalid_plan', 'error': 'screen 任务不应设置 outcome'}
        has_gb = 'group_by' in plan and plan['group_by'] is not None
        has_conds = 'conditions' in plan and plan['conditions'] is not None
        if has_gb and has_conds:
            return {'ok': False, 'status': 'invalid_plan', 'error': 'screen 不能同时传入 group_by 与 conditions'}
        if not has_gb and not has_conds:
            return {'ok': False, 'status': 'invalid_plan', 'error': 'screen 必须提供 group_by 或 conditions'}

        if has_gb:
            if plan.get('sort_by') is not None or plan.get('top_n') is not None:
                return {'ok': False, 'status': 'invalid_plan', 'error': '单条件 group_by 模式不支持 sort_by / top_n，请改用 conditions'}
            _gb, err = validate_group_by_clause(plan, available_fields, available_years)
            return err

        conds = plan.get('conditions')
        if not isinstance(conds, list) or not (1 <= len(conds) <= 3):
            return {'ok': False, 'status': 'invalid_plan', 'error': 'conditions 必须为 1–3 个筛选条件组成的列表'}

        year = int(plan['year'])
        for idx, cond in enumerate(conds):
            if not isinstance(cond, dict):
                return {'ok': False, 'status': 'invalid_plan', 'error': f'conditions[{idx}] 必须为对象'}
            extra_c = set(cond.keys()) - {'metric', 'op', 'threshold', 'threshold_pp'}
            if extra_c:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'conditions[{idx}] 包含未知字段: {sorted(extra_c)}'}
            c_m = cond.get('metric')
            c_op = cond.get('op')
            c_th = cond.get('threshold') if 'threshold' in cond else cond.get('threshold_pp')
            if not isinstance(c_m, str) or canonical_metric_id(c_m) not in INDICATOR_DICTIONARY:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'conditions[{idx}] 存在未知指标: {c_m!r}'}
            if not isinstance(c_op, str) or c_op not in ALLOWED_OPS:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'conditions[{idx}] 非法比较符: {c_op!r}'}
            if type(c_th) not in (int, float) or not math.isfinite(c_th):
                return {'ok': False, 'status': 'invalid_plan', 'error': f'conditions[{idx}] 门槛必须为有限数值: {c_th!r}'}
            chk = check_metric_availability(canonical_metric_id(c_m), available_fields, available_years, year, horizon=0)
            if not chk['ok']:
                return {'ok': False, 'status': 'missing_data', 'missing': chk, 'alternatives': chk['alternatives']}

        sort_by = plan.get('sort_by')
        if sort_by is not None:
            if not isinstance(sort_by, dict) or set(sort_by.keys()) - _ALLOWED_SORT_KEYS:
                return {'ok': False, 'status': 'invalid_plan', 'error': 'sort_by 仅支持 metric 和 order 字段'}
            s_m = sort_by.get('metric')
            s_ord = sort_by.get('order', 'desc')
            if not isinstance(s_m, str) or canonical_metric_id(s_m) not in INDICATOR_DICTIONARY:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'sort_by.metric 未知: {s_m!r}'}
            if s_ord not in ('desc', 'asc'):
                return {'ok': False, 'status': 'invalid_plan', 'error': f'sort_by.order 仅支持 desc 或 asc: {s_ord!r}'}
            s_chk = check_metric_availability(canonical_metric_id(s_m), available_fields, available_years, year, horizon=0)
            if not s_chk['ok']:
                return {'ok': False, 'status': 'missing_data', 'missing': s_chk, 'alternatives': s_chk['alternatives']}

        top_n = plan.get('top_n')
        if top_n is not None:
            if type(top_n) is not int or top_n < 1 or top_n > 100:
                return {'ok': False, 'status': 'invalid_plan', 'error': f'top_n 必须为 1–100 的整数: {top_n!r}'}
        return None

    def canonical_params_view(self, params: dict) -> dict:
        view = super().canonical_params_view(params)
        extra = dict(view.get('_extra') or {})
        if 'conditions' in params and params.get('conditions') is not None:
            raw_conds = extra.pop('conditions', params.get('conditions')) or []
            norm_conds = []
            for c in raw_conds:
                th = c.get('threshold') if 'threshold' in c else c.get('threshold_pp')
                norm_conds.append(
                    {
                        'metric': canonical_metric_id(str(c.get('metric'))),
                        'op': c.get('op'),
                        'threshold': float(Fraction(str(th))) if th is not None else None,
                    }
                )
            view['conditions'] = norm_conds
        if 'sort_by' in params and params.get('sort_by') is not None:
            sb = extra.pop('sort_by', params.get('sort_by')) or {}
            view['sort_by'] = {
                'metric': canonical_metric_id(str(sb.get('metric'))),
                'order': str(sb.get('order') or 'desc'),
            }
        if 'top_n' in params and params.get('top_n') is not None:
            view['top_n'] = int(extra.pop('top_n', params.get('top_n')))
        if extra:
            view['_extra'] = extra
        else:
            view.pop('_extra', None)
        return view

    def required_years(self, plan: dict) -> set[int]:
        yr = int(plan['year'])
        yrs = {yr}
        if plan.get('group_by'):
            gm = (plan.get('group_by') or {}).get('metric')
            if isinstance(gm, str):
                yrs |= metric_window_years(gm, yr)
        for c in plan.get('conditions') or []:
            if isinstance(c, dict) and isinstance(c.get('metric'), str):
                yrs |= metric_window_years(c['metric'], yr)
        sb = plan.get('sort_by')
        if isinstance(sb, dict) and isinstance(sb.get('metric'), str):
            yrs |= metric_window_years(sb['metric'], yr)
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
        if 'conditions' in plan and plan['conditions'] is not None:
            return self._execute_multi(
                plan,
                selected=selected,
                dataset_sha256=dataset_sha256,
                exclude_set=exclude_set,
                excluded=excluded,
                compute_metric=compute_metric,
                rule_version=rule_version, captured=captured,
            )
        year = int(plan['year'])
        gb = plan['group_by']
        if captured is not None:
            funnel = captured['screen']
            passed = {r['code'] for r in funnel['selected']}
            rows = [{'code': r['code'], 'name': r['name'], 'value': r['vals'][funnel['sort_metric']],
                     'in_group': r['code'] in passed} for r in funnel['eligible']]
        else:
            rows = K.threshold_split([(c, n) for c, n, _ in selected], legacy_metric_of(selected, compute_metric),
                                 gb['metric'], gb['op'], gb['threshold_pp'], year,
                                 excluded=excluded, skip=removal_reasons(exclude_set))
        records = [{'code': r['code'], 'name': r['name'], 'metric_value': float(r['value']),
                    'matched': r['in_group'], 'observed': r['in_group']} for r in rows]

        groups = []
        for flag in (True, False):
            subset = [r for r in records if r['observed'] == flag]
            groups.append(
                {
                    'n': len(subset),
                    'matched': len(subset) if flag else 0,
                    'rate': len(subset) / len(records) if records else None,
                }
            )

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

    def _execute_multi(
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
        year = int(plan['year'])
        conds = [{'metric': c['metric'], 'op': c['op'],
                  'threshold': c.get('threshold') if 'threshold' in c else c.get('threshold_pp')} for c in plan['conditions']]
        top_n = int(plan['top_n']) if plan.get('top_n') is not None else None
        # G2-7：取数、顺序漏斗、排序与前 N 名（含并列扩展）由统一内核计算（与深入研究的 screen 同一实现）
        fr = captured['screen'] if captured is not None else K.screen_funnel([(c, n) for c, n, _ in selected], legacy_metric_of(selected, compute_metric), conds, year,
                             sort_by=plan.get('sort_by'), top_n=top_n, excluded=excluded, skip=removal_reasons(exclude_set))
        norm_conds = fr['conditions']
        sort_metric, sort_order = fr['sort_metric'], fr['sort_order']
        eligible_rows = fr['eligible']
        funnel: list[dict[str, Any]] = []
        for st in fr['steps']:
            mid, op_str, th_frac = st['metric'], st['op'], st['threshold']
            spec = get_metric(mid)
            passed, filtered_out = st['passed'], st['failed']

            # Identify boundary companies closest to threshold (up to 2 passing + 2 failing)
            near_pass = sorted(passed, key=lambda r: (abs(r['vals'][mid] - th_frac), r['code']))[:2]
            near_fail = sorted(filtered_out, key=lambda r: (abs(r['vals'][mid] - th_frac), r['code']))[:2]
            boundary = [
                {
                    'code': r['code'],
                    'name': r['name'],
                    'passed': ok,
                    'value': float(r['vals'][mid]),
                    'fraction': fraction_str(r['vals'][mid]),
                    'distance': float(abs(r['vals'][mid] - th_frac)),
                }
                for rows_, ok in ((near_pass, True), (near_fail, False)) for r in rows_
            ]
            funnel.append(
                {
                    'step': st['step'],
                    'metric': mid,
                    'zh_name': spec['zh_name'],
                    'op': op_str,
                    'threshold': float(th_frac),
                    'threshold_fraction': fraction_str(th_frac),
                    'unit': spec['unit'],
                    'input_count': len(st['input']),
                    'passed_count': len(passed),
                    'filtered_out_count': len(filtered_out),
                    'filtered_out_codes': [r['code'] for r in filtered_out],
                    'filtered_out_names': [f"{r['name']}({r['code']})" for r in filtered_out],
                    'boundary_companies': boundary,
                }
            )

        selected_ranked = fr['selected']
        cutoff_tie_extended = fr['cutoff_tie_extended']

        selected_by_code = {it['code']: it for it in selected_ranked}
        records: list[dict[str, Any]] = []
        # Emit matched companies in exact sorted order first
        for it in selected_ranked:
            cond_vals = {
                m: {'value': float(v), 'fraction': fraction_str(v)}
                for m, v in sorted(it['vals'].items())
            }
            records.append(
                {
                    'code': it['code'],
                    'name': it['name'],
                    'metric_value': float(it['value_frac']),
                    'metric_fraction': fraction_str(it['value_frac']),
                    'rank': int(it['rank']),
                    'tie_count': int(it['tie_count']),
                    'condition_values': cond_vals,
                    'matched': True,
                    'observed': True,
                }
            )
        # Emit non-matched eligible companies
        for row in eligible_rows:
            if row['code'] in selected_by_code:
                continue
            sv = row['vals'][sort_metric]
            cond_vals = {
                m: {'value': float(v), 'fraction': fraction_str(v)}
                for m, v in sorted(row['vals'].items())
            }
            records.append(
                {
                    'code': row['code'],
                    'name': row['name'],
                    'metric_value': float(sv),
                    'metric_fraction': fraction_str(sv),
                    'rank': None,
                    'tie_count': None,
                    'condition_values': cond_vals,
                    'matched': False,
                    'observed': False,
                }
            )

        matched_n = len(selected_ranked)
        non_matched_n = len(records) - matched_n
        groups = [
            {
                'n': matched_n,
                'matched': matched_n,
                'rate': matched_n / len(records) if records else None,
                'condition_count': len(norm_conds),
                'funnel': funnel,
                'sort_by': {'metric': sort_metric, 'order': sort_order},
                'top_n': top_n,
                'tie_policy': 'include_ties',
                'cutoff_tie_extended': cutoff_tie_extended,
            },
            {
                'n': non_matched_n,
                'matched': 0,
                'rate': non_matched_n / len(records) if records else None,
            },
        ]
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
        obs_recs = [r for r in records if r.get('observed') is True]
        ctrl_recs = [r for r in records if r.get('observed') is False]
        obs_n, ctrl_n = len(obs_recs), len(ctrl_recs)
        obs_cnt = sum(1 for r in obs_recs if bool(r.get('down')))
        ctrl_cnt = sum(1 for r in ctrl_recs if bool(r.get('down')))
        return {
            'task': 'screen',
            'summary_kind': canon_plan.get('summary') or 'event_rate',
            'event': 'decrease',
            'observed': {
                'n': obs_n,
                'count': obs_cnt,
                'rate': Fraction(obs_cnt, obs_n) if obs_n else None,
                'mean_change': None,
                'records': obs_recs,
            },
            'control': {
                'n': ctrl_n,
                'count': ctrl_cnt,
                'rate': Fraction(ctrl_cnt, ctrl_n) if ctrl_n else None,
                'mean_change': None,
                'records': ctrl_recs,
            },
            'exact_diff_pp': None,
            'diff_pp': None,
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
        obs_n, ctrl_n = stats['observed']['n'], stats['control']['n']
        failed: list[str] = []
        if len(groups) < 2:
            failed.append('groups')
        else:
            g0, g1 = groups[0], groups[1]
            total_n = len(records)
            obs_share = Fraction(obs_n, total_n) if total_n else None
            ctrl_share = Fraction(ctrl_n, total_n) if total_n else None
            if g0.get('n') != obs_n:
                failed.append('denominator')
            if g0.get('matched') != obs_n:
                failed.append('matched')
            if g1.get('n') != ctrl_n:
                failed.append('denominator')
            if g1.get('matched') != 0:
                failed.append('matched')
            if obs_share is None and g0.get('rate') is not None:
                failed.append('rate')
            elif obs_share is not None and (g0.get('rate') is None or abs(float(obs_share) - float(g0['rate'])) > 1e-12):
                failed.append('rate')
            if ctrl_share is None and g1.get('rate') is not None:
                failed.append('rate')
            elif ctrl_share is not None and (g1.get('rate') is None or abs(float(ctrl_share) - float(g1['rate'])) > 1e-12):
                failed.append('rate')
        return {
            'failed_fields': sorted(set(failed)),
            'plan_event': 'decrease',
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
        for bkey in ('observed', 'matched'):
            if bkey not in actual_rec or type(actual_rec[bkey]) is not bool:
                add_mismatch(bkey, expected_rec[bkey], actual_rec.get(bkey), f'成员 {code} 缺少或损坏 {bkey} 布尔标记')
                return False
            if actual_rec[bkey] != expected_rec[bkey]:
                add_mismatch(bkey, expected_rec[bkey], actual_rec[bkey], f'成员 {code} 的 {bkey} 与重算不一致')
                return False
        if actual_rec['matched'] != actual_rec['observed']:
            add_mismatch('matched', actual_rec['observed'], actual_rec['matched'], f'成员 {code} 的 matched 与 observed 不一致')
            return False

        if 'metric_value' not in actual_rec or actual_rec['metric_value'] is None:
            add_mismatch('metric_value', expected_rec['metric_value'], None, f'成员 {code} 缺少必需字段 metric_value')
            return False
        act_mv = actual_rec['metric_value']
        if type(act_mv) not in (int, float) or not math.isfinite(float(act_mv)):
            add_mismatch('metric_value', expected_rec['metric_value'], act_mv, f'成员 {code} 的 metric_value 类型或数值非法')
            return False
        if abs(float(expected_rec['metric_value']) - float(act_mv)) > 1e-6:
            add_mismatch('metric_value', expected_rec['metric_value'], act_mv, f'成员 {code} 的 metric_value 与重算不一致')
            return False

        if actual_rec.get('name') != expected_rec.get('name'):
            add_mismatch('name', expected_rec.get('name'), actual_rec.get('name'), f'成员 {code} 的名称与重算不一致')
            return False
        if 'condition_values' in expected_rec:
            if actual_rec.get('condition_values') != expected_rec.get('condition_values'):
                add_mismatch('condition_values', expected_rec.get('condition_values'), actual_rec.get('condition_values'), f'成员 {code} 多条件指标值与重算不一致')
                return False
            if actual_rec.get('metric_fraction') != expected_rec.get('metric_fraction'):
                add_mismatch('metric_value', expected_rec.get('metric_fraction'), actual_rec.get('metric_fraction'), f'成员 {code} 排序指标分数与重算不一致')
                return False
            if actual_rec.get('rank') != expected_rec.get('rank') or actual_rec.get('tie_count') != expected_rec.get('tie_count'):
                add_mismatch('rank', expected_rec.get('rank'), actual_rec.get('rank'), f'成员 {code} 排名或并列数与重算不一致')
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
        exp_recs = expected_res.get('records') or []
        if len(exp_groups) != len(act_groups):
            add_mismatch('groups', len(exp_groups), len(act_groups), 'groups 数组长度与重算不一致')
            return
        for idx, (eg, ag) in enumerate(zip(exp_groups, act_groups)):
            grp_label = 'observed' if idx == 0 else 'control'
            if ag.get('n') != eg.get('n'):
                add_mismatch('denominator', eg.get('n'), ag.get('n'), f'{grp_label} 组样本数（分母 n）与重算不一致')
            if ag.get('matched') != eg.get('matched'):
                add_mismatch('matched', eg.get('matched'), ag.get('matched'), f'{grp_label} 组命中数 matched 与重算不一致')
            e_rate, a_rate = eg.get('rate'), ag.get('rate')
            if (e_rate is None) != (a_rate is None):
                add_mismatch('rate', e_rate, a_rate, f'{grp_label} 组比例与重算不一致')
            elif e_rate is not None and a_rate is not None and abs(float(e_rate) - float(a_rate)) > 1e-9:
                add_mismatch('rate', e_rate, a_rate, f'{grp_label} 组比例与重算不一致')
            if saved_exact_groups and idx < len(saved_exact_groups):
                seg = saved_exact_groups[idx]
                exp_rf = fraction_str(Fraction(eg['n'], len(exp_recs))) if exp_recs else None
                if seg.get('n') != eg.get('n'):
                    add_mismatch('denominator', eg.get('n'), seg.get('n'), f'exact_groups[{idx}].n 与重算不一致')
                if seg.get('rate_fraction') != exp_rf:
                    add_mismatch('rate', exp_rf, seg.get('rate_fraction'), f'exact_groups[{idx}].rate_fraction 与重算不一致')
            if idx == 0 and 'funnel' in eg:
                for fk in ('condition_count', 'funnel', 'sort_by', 'top_n', 'tie_policy', 'cutoff_tie_extended'):
                    if ag.get(fk) != eg.get(fk):
                        add_mismatch(fk, eg.get(fk), ag.get(fk), f'groups[0].{fk} 与重算不一致')

    def build_exact_groups(self, recomp: dict, summary_groups: list[dict]) -> list[dict]:
        obs_n = int(recomp['observed']['n'])
        ctrl_n = int(recomp['control']['n'])
        total = obs_n + ctrl_n
        obs_share = Fraction(obs_n, total) if total else None
        ctrl_share = Fraction(ctrl_n, total) if total else None
        return [
            {
                'group': 'observed',
                'n': obs_n,
                'matched': obs_n,
                'rate_fraction': fraction_str(obs_share),
                'rate': float(obs_share) if obs_share is not None else None,
            },
            {
                'group': 'control',
                'n': ctrl_n,
                'matched': 0,
                'rate_fraction': fraction_str(ctrl_share),
                'rate': float(ctrl_share) if ctrl_share is not None else None,
            },
        ]

    def build_auto_claims(
        self,
        study_id: str,
        primary: dict,
        make_scoped_claim_id: Callable[[str, str], str],
    ) -> list[dict]:
        canon_plan = primary['recomp']['canon_plan']
        if not canon_plan.get('conditions'):
            return []
        p_sum = primary['summary']
        recs = p_sum.get('records') or []
        matched_codes = [r['code'] for r in recs if r.get('observed')]
        g0 = (p_sum.get('groups') or [{}])[0]
        funnel_steps = [
            {
                'metric': st['metric'],
                'passed_count': int(st['passed_count']),
                'filtered_out_count': int(st['filtered_out_count']),
            }
            for st in (g0.get('funnel') or [])
        ]
        return [
            {
                'claim_id': make_scoped_claim_id(study_id, 'K01'),
                'kind': 'task_claim',
                'subtype': 'multi_screen',
                'result_id': primary['result_id'],
                'matched_codes': matched_codes,
                'matched_count': len(matched_codes),
                'eligible_count': len(recs),
                'funnel_steps': funnel_steps,
                '_auto_generated': True,
            }
        ]

    def verify_task_claim(self, claim: dict, *, stats: dict, result: dict) -> dict[str, Any]:
        recs = result.get('records') or []
        matched_codes = [r['code'] for r in recs if r.get('observed')]
        g0 = (result.get('groups') or [{}])[0]
        exp_steps = [
            {
                'metric': st['metric'],
                'passed_count': int(st['passed_count']),
                'filtered_out_count': int(st['filtered_out_count']),
            }
            for st in (g0.get('funnel') or [])
        ]
        if claim.get('matched_codes') != matched_codes or claim.get('matched_count') != len(matched_codes):
            return {
                'ok': False,
                'error_code': 'screen_matched_mismatch',
                'failed_fields': ['matched_codes', 'matched_count'],
                'expected': {'matched_codes': matched_codes, 'matched_count': len(matched_codes)},
                'actual': {'matched_codes': claim.get('matched_codes'), 'matched_count': claim.get('matched_count')},
                'reason': '多条件筛选命中名单或数量与重算不一致',
            }
        if claim.get('eligible_count') != len(recs) or claim.get('funnel_steps') != exp_steps:
            return {
                'ok': False,
                'error_code': 'screen_funnel_mismatch',
                'failed_fields': ['eligible_count', 'funnel_steps'],
                'expected': {'eligible_count': len(recs), 'funnel_steps': exp_steps},
                'actual': {'eligible_count': claim.get('eligible_count'), 'funnel_steps': claim.get('funnel_steps')},
                'reason': '多条件筛选漏斗计数与重算不一致',
            }
        return {
            'ok': True,
            'failed_fields': [],
            'reason': None,
            'rendered_text': f"多条件筛选合格 {len(recs)} 家，交集命中 {len(matched_codes)} 家（{', '.join(matched_codes) or '无'}）。",
            'recomputed': {'matched_codes': matched_codes, 'matched_count': len(matched_codes), 'eligible_count': len(recs), 'funnel_steps': exp_steps},
        }

    def format_condition(
        self,
        plan: dict,
        *,
        metric_labels: dict[str, str],
        op_symbols: dict[str, str],
        exclude_codes: list[str] | None = None,
    ) -> str:
        if plan.get('conditions'):
            parts = []
            for c in plan['conditions']:
                cm = canonical_metric_id(str(c['metric']))
                m_zh = get_metric(cm)['zh_name']
                op_sym = op_symbols.get(c.get('op', ''), str(c.get('op') or ''))
                th_val = c.get('threshold') if 'threshold' in c else c.get('threshold_pp')
                th_str = f'{th_val:g}' if isinstance(th_val, (int, float)) else str(th_val)
                u_s = unit_label(get_metric(cm)['unit'])
                parts.append(f'{m_zh} {op_sym} {th_str}{u_s}')
            desc = '多条件筛选（且）：' + ' 且 '.join(parts)
            if plan.get('top_n') is not None:
                desc += f"（前 {plan['top_n']} 名）"
            if exclude_codes:
                desc += f"；移除 `{','.join(exclude_codes)}`"
            return desc
        gb = plan.get('group_by') or {}
        g_metric = metric_labels.get(gb.get('metric', ''), str(gb.get('metric') or '-'))
        op_sym = op_symbols.get(gb.get('op', ''), str(gb.get('op') or ''))
        th_val = gb.get('threshold_pp')
        th_str = f'{th_val:g}' if isinstance(th_val, (int, float)) else str(th_val)
        unit_s = '%' if gb.get('metric') in ('revenue_growth_pct', 'ar_growth_pct') else ' pp'
        desc = f'筛选：{g_metric} {op_sym} {th_str}{unit_s}'
        if exclude_codes:
            desc += f"；移除 `{','.join(exclude_codes)}`"
        return desc

    def format_group_summary(self, recomp: dict, summary_groups: list[dict], group_key: str) -> str:
        n = int(recomp[group_key]['n'])
        return f'命中 {n} 家' if group_key == 'observed' else f'未命中 {n} 家'

    def format_diff(self, recomp: dict) -> str:
        return '不适用（筛选）'

    def render_primary_lines(self, primary: dict, summary: dict, recomp: dict) -> list[str]:
        recs = summary.get('records') or []
        g0 = (summary.get('groups') or [{}])[0]
        if 'funnel' not in g0:
            matched_names = '、'.join(f"{r['name']}({r['code']})" for r in recs if r.get('observed')) or '无'
            return [f"- **筛选命中**：`{g0.get('n', 0)}/{len(recs)}` 家（{matched_names}）"]

        matched_recs = [r for r in recs if r.get('observed')]
        sb = g0.get('sort_by') or {}
        s_metric = sb.get('metric', '')
        s_zh = get_metric(canonical_metric_id(s_metric))['zh_name'] if s_metric in INDICATOR_DICTIONARY else s_metric
        s_ord = '升序' if sb.get('order') == 'asc' else '降序'
        lines = [
            f"- **多条件交集命中**：`{len(matched_recs)}/{len(recs)}` 家（按 {s_zh}{s_ord}）"
        ]
        if g0.get('top_n') is not None:
            tie_note = '（第 N 名存在并列，已按规则一并纳入）' if g0.get('cutoff_tie_extended') else '（若遇并列将一并纳入）'
            lines.append(f"- **前 N 名截断**：取前 `{g0['top_n']}` 名{tie_note}。")
        lines.extend([
            '',
            '| 步骤 | 筛选条件 | 进入样本 | 通过数 | 筛除数 | 筛除名单 | 临界公司 |',
            '|---:|---|---:|---:|---:|---|---|',
        ])
        op_syms = {'gt': '>', 'ge': '>=', 'lt': '<', 'le': '<='}
        for st in g0.get('funnel') or []:
            u_s = unit_label(st.get('unit', ''))
            cond_s = f"{st['zh_name']} {op_syms.get(st['op'], st['op'])} {st['threshold']:g}{u_s}"
            out_s = '、'.join(st.get('filtered_out_names') or []) or '无'
            bnd_s = '；'.join(
                f"{b['name']}({b['code']}): {b['value']:.2f}{u_s}({'过' if b['passed'] else '未过'})"
                for b in (st.get('boundary_companies') or [])
            ) or '-'
            lines.append(
                f"| {st['step']} | {cond_s} | {st['input_count']} | {st['passed_count']} | {st['filtered_out_count']} | {out_s} | {bnd_s} |"
            )

        if matched_recs:
            lines.extend([
                '',
                '| 排名 | 代码 | 企业 | 排序指标值 | 精确分数 | 各条件实测值 |',
                '|---:|---|---|---:|---|---|',
            ])
            s_unit = unit_label(get_metric(canonical_metric_id(s_metric))['unit']) if s_metric in INDICATOR_DICTIONARY else ''
            for r in matched_recs:
                cvals = '；'.join(
                    f"`{m}`={v['value']:.2f}{unit_label(get_metric(m)['unit'])}"
                    for m, v in sorted((r.get('condition_values') or {}).items())
                )
                lines.append(
                    f"| {r['rank']} | `{r['code']}` | {r['name']} | {r['metric_value']:.2f}{s_unit} | `{r['metric_fraction']}` | {cvals} |"
                )
        return lines
