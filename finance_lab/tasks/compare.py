# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Built-in `compare` task plugin preserving exact 0.1/0.2 behavior and hashes."""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from fractions import Fraction
from typing import Any, Callable

from ..dictionary import INDICATOR_DICTIONARY, canonical_metric_id, check_metric_availability
from ..stats_engine import (
    NON_RANDOM_SAMPLE_DISCLAIMER,
    PERM_ALGORITHM_VERSION,
    fisher_exact_two_sided,
    permutation_mean_diff_test,
)
from .. import kernels as K
from .base import (
    legacy_metric_of,
    removal_reasons,
    ALLOWED_EVENTS,
    ALLOWED_SUMMARIES,
    TaskPlugin,
    _ALLOWED_OUTCOME_KEYS,
    fraction_str,
    metric_window_years,
    validate_group_by_clause,
)


class CompareTask(TaskPlugin):
    task_id = 'compare'
    task_version = '0.1'
    tool_name = 'group_compare'
    allowed_plan_keys = TaskPlugin.allowed_plan_keys | frozenset(
        {'permutation_seed', 'n_permutations', 'perm_algorithm'}
    )
    allowed_change_keys = allowed_plan_keys

    def input_contract(self) -> dict:
        return {
            'task': self.task_id,
            'task_version': self.task_version,
            'tool_name': self.tool_name,
            'allowed_plan_keys': sorted(self.allowed_plan_keys),
            'allowed_change_keys': sorted(self.allowed_change_keys or self.allowed_plan_keys),
            'requires_outcome': True,
            'allowed_events': list(ALLOWED_EVENTS),
            'allowed_summaries': list(ALLOWED_SUMMARIES),
        }

    def validate_plan_fields(
        self,
        plan: dict,
        context: dict,
        *,
        available_fields: set[str],
        available_years: set[int],
    ) -> dict | None:
        _gb, err = validate_group_by_clause(plan, available_fields, available_years)
        if err is not None:
            return err

        outcome = plan.get('outcome')
        if not isinstance(outcome, dict) or not all(isinstance(k, str) for k in outcome.keys()):
            return {'ok': False, 'status': 'invalid_plan', 'error': '比较任务必须指定合法 outcome 对象'}
        extra_out = set(outcome.keys()) - _ALLOWED_OUTCOME_KEYS
        if extra_out:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'outcome 包含非法或未知字段: {sorted(extra_out)}'}

        o_metric = outcome.get('metric')
        o_horizon = outcome.get('horizon')
        o_event = outcome.get('event')
        if not isinstance(o_metric, str) or canonical_metric_id(o_metric) not in INDICATOR_DICTIONARY:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'未知或非字符串结果指标: {o_metric!r}'}
        if type(o_horizon) is not int or o_horizon < 0:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'horizon 必须为非负整数: {o_horizon!r}'}
        if not isinstance(o_event, str) or o_event not in ALLOWED_EVENTS:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'不支持的事件类型: {o_event!r}'}

        summary = plan.get('summary')
        if not isinstance(summary, str) or summary not in ALLOWED_SUMMARIES:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'不支持的汇总方式: {summary!r}'}

        perm_keys_present = [k for k in ('permutation_seed', 'n_permutations', 'perm_algorithm') if plan.get(k) is not None]
        if summary == 'event_rate' and perm_keys_present:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'event_rate 模式不支持置换检验参数: {perm_keys_present}'}
        if plan.get('permutation_seed') is not None and type(plan['permutation_seed']) is not int:
            return {'ok': False, 'status': 'invalid_plan', 'error': f"permutation_seed 必须为整数: {plan['permutation_seed']!r}"}
        if plan.get('n_permutations') is not None:
            np_val = plan['n_permutations']
            if type(np_val) is not int or not (500 <= np_val <= 10000):
                return {'ok': False, 'status': 'invalid_plan', 'error': f'n_permutations 必须为 500–10000 的整数: {np_val!r}'}
        if plan.get('perm_algorithm') is not None and plan['perm_algorithm'] != PERM_ALGORITHM_VERSION:
            return {'ok': False, 'status': 'invalid_plan', 'error': f"不支持的置换算法版本: {plan['perm_algorithm']!r}"}

        year = int(plan['year'])
        o_check = check_metric_availability(o_metric, available_fields, available_years, year, horizon=o_horizon)
        if not o_check['ok']:
            return {
                'ok': False,
                'status': 'missing_data',
                'missing': o_check,
                'alternatives': o_check['alternatives'],
            }
        return None

    def canonical_params_view(self, params: dict) -> dict:
        view = super().canonical_params_view(params)
        extra = dict(view.get('_extra') or {})
        for pk in ('permutation_seed', 'n_permutations', 'perm_algorithm'):
            if pk in extra:
                view[pk] = extra.pop(pk)
        if extra:
            view['_extra'] = extra
        else:
            view.pop('_extra', None)
        return view

    def required_years(self, plan: dict) -> set[int]:
        year = int(plan['year'])
        yrs = super().required_years(plan)
        outcome = plan.get('outcome') or {}
        o_metric = outcome.get('metric')
        horizon = int(outcome.get('horizon', 1))
        if isinstance(o_metric, str):
            yrs |= metric_window_years(o_metric, year) | metric_window_years(o_metric, year + horizon)
        return yrs

    def is_v01_standard(self, plan: dict, exclude_codes: set[str] | list[str]) -> bool:
        if exclude_codes:
            return False
        if plan.get('task') != 'compare':
            return False
        gb = plan.get('group_by') or {}
        out = plan.get('outcome') or {}
        return (
            gb.get('metric') == 'ar_minus_revenue_growth_pp'
            and gb.get('op') in ('gt', 'ge')
            and out == {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}
            and plan.get('summary') == 'event_rate'
        )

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
        year = int(plan['year'])
        gb = plan['group_by']
        g_metric = gb['metric']
        outcome = plan['outcome']
        o_metric = outcome['metric']
        horizon = outcome['horizon']
        event = outcome['event']
        summary_kind = plan['summary']

        # G2-7：分组、结果指标变化、组间检验由统一内核计算（与深入研究的 group_compare 同一实现）
        rows = captured['compare'][0] if captured is not None else K.outcome_rows([(c, n) for c, n, _ in selected], legacy_metric_of(selected, compute_metric),
                              group_metric=g_metric, op=gb['op'], threshold=gb['threshold_pp'], outcome_metric=o_metric,
                              horizon=horizon, event=event, year=year, excluded=excluded, skip=removal_reasons(exclude_set))
        records = []
        names = {c: n for c, n, _ in selected}
        for r in rows:
            g_val, now_val, later_val, delta, event_hit = r['group_value'], r['now'], r['later'], r['change'], r['hit']
            rec = {
                'code': r['code'],
                'name': names[r['code']],
                'metric_value': float(g_val),
                'outcome_pct': float(now_val),
                'next_outcome_pct': float(later_val),
                'change_pct': float(delta),
                'change_pct_fraction': fraction_str(delta),
                'down': later_val < now_val,
                'event': event,
                'event_hit': event_hit,
                'observed': r['in_group'],
            }
            if event == 'increase':
                rec['up'] = event_hit
            if g_metric == 'ar_minus_revenue_growth_pp':
                rec['gap_pp'] = float(g_val)
            if o_metric == 'roa':
                rec['roa_pct'] = float(now_val)
                rec['next_roa_pct'] = float(later_val)
            records.append(rec)

        seed = int(plan.get('permutation_seed')) if plan.get('permutation_seed') is not None else 42
        n_perm = int(plan.get('n_permutations')) if plan.get('n_permutations') is not None else 2000
        gs = captured['compare'][1] if captured is not None else K.group_summary(rows, summary_kind, seed=seed, n_permutations=n_perm)
        groups = []
        for g in gs['groups']:
            n, k = g['n'], g['event_count']
            entry: dict[str, Any] = {
                'n': n,
                'event': event,
                'event_count': k,
                'down': k,
                'rate': k / n if n else None,
            }
            if event == 'increase':
                entry['up'] = k
            if summary_kind == 'mean_diff':
                entry['mean_change'] = float(g['change_sum'] / n) if n else None
            groups.append(entry)

        if summary_kind == 'mean_diff':
            stat_test: dict[str, Any] = {
                'method': 'permutation_mean_diff',
                'perm_algorithm': gs['test']['algorithm_version'],
                **gs['test'],
            }
        else:
            stat_test = {
                'method': 'fisher_exact',
                **gs['test'],
            }

        result = {
            'version': rule_version,
            'dataset': dataset_sha256,
            'params': deepcopy(plan),
            'records': records,
            'excluded': excluded,
            'groups': groups,
            'stat_test': stat_test,
        }
        result['id'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]
        return result

    def compute_group_diff_pp(self, result: dict, summary: str | None) -> float | None:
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

    def recompute_from_csv(self, blob: bytes, plan: dict, *, exclude_codes: set[str], metadata: dict | None = None) -> dict:
        if self.is_v01_standard(plan, exclude_codes):
            from ..core import run as run_v01

            gb = plan['group_by']
            return run_v01(
                blob,
                year=int(plan['year']),
                industry=plan['industry'],
                op=gb['op'],
                threshold_pp=gb['threshold_pp'],
            )
        return super().recompute_from_csv(blob, plan, exclude_codes=exclude_codes, metadata=metadata)

    def compute_exact_stats(self, result: dict, canon_plan: dict) -> dict[str, Any]:
        summary_kind = canon_plan.get('summary') or 'event_rate'
        outcome = canon_plan.get('outcome') or {}
        event = outcome.get('event') or 'decrease'
        records = result.get('records') or []

        obs_recs = [r for r in records if r.get('observed') is True]
        ctrl_recs = [r for r in records if r.get('observed') is False]

        def _hit(r: dict) -> bool:
            return bool(r['event_hit']) if 'event_hit' in r else bool(r.get('down'))

        obs_n, ctrl_n = len(obs_recs), len(ctrl_recs)
        obs_cnt = sum(1 for r in obs_recs if _hit(r))
        ctrl_cnt = sum(1 for r in ctrl_recs if _hit(r))
        obs_rate = Fraction(obs_cnt, obs_n) if obs_n else None
        ctrl_rate = Fraction(ctrl_cnt, ctrl_n) if ctrl_n else None

        obs_mean: Fraction | None = None
        ctrl_mean: Fraction | None = None
        exact_diff_pp: Fraction | None = None
        if summary_kind == 'mean_diff':
            if obs_n and all(r.get('change_pct') is not None for r in obs_recs):
                obs_mean = sum(
                    (
                        Fraction(str(r['change_pct_fraction']))
                        if r.get('change_pct_fraction') is not None
                        else Fraction(str(r['change_pct']))
                        for r in obs_recs
                    ),
                    Fraction(0),
                ) / obs_n
            if ctrl_n and all(r.get('change_pct') is not None for r in ctrl_recs):
                ctrl_mean = sum(
                    (
                        Fraction(str(r['change_pct_fraction']))
                        if r.get('change_pct_fraction') is not None
                        else Fraction(str(r['change_pct']))
                        for r in ctrl_recs
                    ),
                    Fraction(0),
                ) / ctrl_n
            if obs_mean is not None and ctrl_mean is not None:
                exact_diff_pp = obs_mean - ctrl_mean
            obs_sorted = sorted(obs_recs, key=lambda r: str(r.get('code') or ''))
            ctrl_sorted = sorted(ctrl_recs, key=lambda r: str(r.get('code') or ''))
            if all((r.get('change_pct_fraction') is not None or r.get('change_pct') is not None) for r in obs_sorted + ctrl_sorted):
                obs_vals = [
                    Fraction(str(r['change_pct_fraction']))
                    if r.get('change_pct_fraction') is not None
                    else Fraction(str(r['change_pct']))
                    for r in obs_sorted
                ]
                ctrl_vals = [
                    Fraction(str(r['change_pct_fraction']))
                    if r.get('change_pct_fraction') is not None
                    else Fraction(str(r['change_pct']))
                    for r in ctrl_sorted
                ]
                seed = int(canon_plan.get('permutation_seed')) if canon_plan.get('permutation_seed') is not None else 42
                n_perm = int(canon_plan.get('n_permutations')) if canon_plan.get('n_permutations') is not None else 2000
                perm_res = permutation_mean_diff_test(obs_vals, ctrl_vals, seed=seed, n_permutations=n_perm)
                stat_test: dict[str, Any] = {
                    'method': 'permutation_mean_diff',
                    'perm_algorithm': perm_res['algorithm_version'],
                    **perm_res,
                }
            else:
                stat_test = None
        else:
            if obs_rate is not None and ctrl_rate is not None:
                exact_diff_pp = 100 * (obs_rate - ctrl_rate)
            fisher_res = fisher_exact_two_sided(obs_cnt, obs_n - obs_cnt, ctrl_cnt, ctrl_n - ctrl_cnt)
            stat_test = {'method': 'fisher_exact', **fisher_res}

        return {
            'task': 'compare',
            'summary_kind': summary_kind,
            'event': event,
            'observed': {'n': obs_n, 'count': obs_cnt, 'rate': obs_rate, 'mean_change': obs_mean, 'records': obs_recs},
            'control': {'n': ctrl_n, 'count': ctrl_cnt, 'rate': ctrl_rate, 'mean_change': ctrl_mean, 'records': ctrl_recs},
            'exact_diff_pp': exact_diff_pp,
            'diff_pp': float(exact_diff_pp) if exact_diff_pp is not None else None,
            'stat_test': stat_test,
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
        obs_recs = stats['observed']['records']
        ctrl_recs = stats['control']['records']
        obs_n, ctrl_n = stats['observed']['n'], stats['control']['n']
        obs_count, ctrl_count = stats['observed']['count'], stats['control']['count']
        obs_rate, ctrl_rate = stats['observed']['rate'], stats['control']['rate']
        summary_kind = stats['summary_kind']
        exact_diff_pp = stats['exact_diff_pp']
        recomputed_diff_pp = stats['diff_pp']
        failed: list[str] = []

        if len(groups) < 2:
            failed.append('groups')
        else:
            g0, g1 = groups[0], groups[1]
            g0_cnt = g0.get('event_count') if 'event_count' in g0 else g0.get('down')
            g1_cnt = g1.get('event_count') if 'event_count' in g1 else g1.get('down')
            if g0.get('n') != obs_n or g0_cnt != obs_count:
                failed.append('denominator' if g0.get('n') != obs_n else 'numerator')
            if g1.get('n') != ctrl_n or g1_cnt != ctrl_count:
                failed.append('denominator' if g1.get('n') != ctrl_n else 'numerator')
            if obs_rate is None and g0.get('rate') is not None:
                failed.append('rate')
            elif obs_rate is not None and (g0.get('rate') is None or abs(float(obs_rate) - float(g0['rate'])) > 1e-12):
                failed.append('rate')
            if ctrl_rate is None and g1.get('rate') is not None:
                failed.append('rate')
            elif ctrl_rate is not None and (g1.get('rate') is None or abs(float(ctrl_rate) - float(g1['rate'])) > 1e-12):
                failed.append('rate')

        if summary_kind == 'mean_diff':
            if any(r.get('change_pct') is None for r in obs_recs + ctrl_recs):
                failed.append('mean_change')
            obs_mean = stats['observed']['mean_change']
            ctrl_mean = stats['control']['mean_change']
            if len(groups) >= 2:
                g0, g1 = groups[0], groups[1]
                if obs_mean is None and g0.get('mean_change') is not None:
                    failed.append('mean_change')
                elif obs_mean is not None and (
                    g0.get('mean_change') is None or abs(float(obs_mean) - float(g0['mean_change'])) > 1e-6
                ):
                    failed.append('mean_change')
                if ctrl_mean is None and g1.get('mean_change') is not None:
                    failed.append('mean_change')
                elif ctrl_mean is not None and (
                    g1.get('mean_change') is None or abs(float(ctrl_mean) - float(g1['mean_change'])) > 1e-6
                ):
                    failed.append('mean_change')

        return {
            'failed_fields': sorted(set(failed)),
            'plan_event': stats['event'],
            'observed': stats['observed'],
            'control': stats['control'],
            'exact_diff_pp': exact_diff_pp,
            'diff_pp': recomputed_diff_pp,
            'stat_test': stats.get('stat_test'),
        }

    def compare_member_record(
        self,
        code: str,
        expected_rec: dict,
        actual_rec: dict,
        add_mismatch: Callable[[str, Any, Any, str], None],
    ) -> bool:
        exp_hit = bool(expected_rec.get('event_hit', expected_rec.get('down')))
        act_hit = bool(actual_rec.get('event_hit', actual_rec.get('down')))
        if type(actual_rec.get('observed')) is not bool or bool(expected_rec.get('observed')) != bool(actual_rec.get('observed')) or exp_hit != act_hit:
            add_mismatch(
                'members',
                {'code': code, 'observed': bool(expected_rec.get('observed')), 'event_hit': exp_hit},
                {'code': code, 'observed': actual_rec.get('observed'), 'event_hit': act_hit},
                f'成员 {code} 的分组或事件命中状态与重算不一致',
            )
            return False

        val_key = 'gap_pp' if 'gap_pp' in expected_rec else 'metric_value'
        exp_val = expected_rec.get(val_key)
        act_val = actual_rec.get(val_key)
        if exp_val is not None:
            if (
                act_val is None
                or type(act_val) not in (int, float)
                or not math.isfinite(float(act_val))
                or abs(float(exp_val) - float(act_val)) > 1e-6
            ):
                add_mismatch('members', exp_val, act_val, f'成员 {code} 的指标值 {val_key} 与重算不一致')
                return False

        for opt_num in ('outcome_pct', 'next_outcome_pct', 'change_pct', 'roa_pct', 'next_roa_pct'):
            if opt_num in expected_rec:
                ev = expected_rec[opt_num]
                av = actual_rec.get(opt_num)
                if ev is not None and (
                    av is None
                    or type(av) not in (int, float)
                    or not math.isfinite(float(av))
                    or abs(float(ev) - float(av)) > 1e-6
                ):
                    add_mismatch(opt_num, ev, av, f'成员 {code} 的 {opt_num} 与重算不一致')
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
        if len(exp_groups) != len(act_groups):
            add_mismatch('groups', len(exp_groups), len(act_groups), 'groups 数组长度与重算不一致')
            return
        for idx, (eg, ag) in enumerate(zip(exp_groups, act_groups)):
            grp_label = 'observed' if idx == 0 else 'control'
            if ag.get('n') != eg.get('n'):
                add_mismatch('denominator', eg.get('n'), ag.get('n'), f'{grp_label} 组样本数（分母 n）与重算不一致')
            eg_cnt = eg.get('event_count') if 'event_count' in eg else eg.get('down')
            ag_cnt = ag.get('event_count') if 'event_count' in ag else ag.get('down')
            if ag_cnt != eg_cnt:
                add_mismatch('numerator', eg_cnt, ag_cnt, f'{grp_label} 组事件数（分子）与重算不一致')
            e_rate, a_rate = eg.get('rate'), ag.get('rate')
            if (e_rate is None) != (a_rate is None):
                add_mismatch('rate', e_rate, a_rate, f'{grp_label} 组比例与重算不一致')
            elif e_rate is not None and a_rate is not None and abs(float(e_rate) - float(a_rate)) > 1e-9:
                add_mismatch('rate', e_rate, a_rate, f'{grp_label} 组比例与重算不一致')
            if exp_stats['summary_kind'] == 'mean_diff':
                e_mc, a_mc = eg.get('mean_change'), ag.get('mean_change')
                if (e_mc is None) != (a_mc is None) or (
                    e_mc is not None and a_mc is not None and abs(float(e_mc) - float(a_mc)) > 1e-6
                ):
                    add_mismatch('mean_change', e_mc, a_mc, f'{grp_label} 组平均变化与重算不一致')
            if saved_exact_groups and idx < len(saved_exact_groups):
                seg = saved_exact_groups[idx]
                exp_rf = fraction_str(exp_stats[grp_label]['rate'])
                if seg.get('n') != eg.get('n'):
                    add_mismatch('denominator', eg.get('n'), seg.get('n'), f'exact_groups[{idx}].n 与重算不一致')
                if seg.get('count') != eg_cnt:
                    add_mismatch('numerator', eg.get('down'), seg.get('count'), f'exact_groups[{idx}].count 与重算不一致')
                if seg.get('rate_fraction') != exp_rf:
                    add_mismatch('rate', exp_rf, seg.get('rate_fraction'), f'exact_groups[{idx}].rate_fraction 与重算不一致')

        exp_st = expected_res.get('stat_test')
        act_st = saved_res.get('stat_test')
        if exp_st is not None or act_st is not None:
            if not isinstance(act_st, dict):
                add_mismatch('stat_test', exp_st, act_st, '结果缺少 stat_test 统计检验对象或格式非法')
                return
            if exp_st is None:
                exp_st = exp_stats.get('stat_test')
            if isinstance(exp_st, dict):
                for sk in ('method', 'suppressed', 'suppressed_code', 'p_suppressed_reason', 'p_value_fraction', 'disclaimer'):
                    if act_st.get(sk) != exp_st.get(sk):
                        add_mismatch(f'stat_test.{sk}', exp_st.get(sk), act_st.get(sk), f'stat_test.{sk} 与重算不一致')
                ep, ap = exp_st.get('p_value'), act_st.get('p_value')
                if (ep is None) != (ap is None) or (
                    ep is not None and (type(ap) not in (int, float) or not math.isfinite(float(ap)) or abs(float(ep) - float(ap)) > 1e-9)
                ):
                    add_mismatch('stat_test.p_value', ep, ap, 'stat_test.p_value 数值与重算不一致')
                if exp_st.get('method') == 'fisher_exact':
                    if act_st.get('p_obs_fraction') != exp_st.get('p_obs_fraction'):
                        add_mismatch('stat_test.p_obs_fraction', exp_st.get('p_obs_fraction'), act_st.get('p_obs_fraction'), 'stat_test.p_obs_fraction 与重算不一致')
                    exp_tbl, act_tbl = exp_st.get('table') or {}, act_st.get('table')
                    if not isinstance(act_tbl, dict):
                        add_mismatch('stat_test.table', exp_tbl, act_tbl, 'stat_test.table 缺失或格式非法')
                    else:
                        for tk in ('a', 'b', 'c', 'd', 'n1', 'n2', 'n', 'k'):
                            ev, av = exp_tbl.get(tk), act_tbl.get(tk)
                            if type(av) is not int or av != ev:
                                add_mismatch(f'stat_test.table.{tk}', ev, av, f'stat_test.table.{tk} 与重算不一致')
                elif exp_st.get('method') == 'permutation_mean_diff':
                    for pk in ('perm_algorithm', 'algorithm_version', 'permutation_seed', 'n_permutations', 'extreme_count', 'obs_diff_fraction', 'is_monte_carlo_estimate'):
                        if act_st.get(pk) != exp_st.get(pk):
                            add_mismatch(f'stat_test.{pk}', exp_st.get(pk), act_st.get(pk), f'stat_test.{pk} 与重算不一致')
                    for ik in ('n1', 'n2', 'n'):
                        ev, av = exp_st.get(ik), act_st.get(ik)
                        if type(av) is not int or av != ev:
                            add_mismatch(f'stat_test.{ik}', ev, av, f'stat_test.{ik} 与重算不一致')
                    e_od, a_od = exp_st.get('obs_diff'), act_st.get('obs_diff')
                    if (e_od is None) != (a_od is None) or (
                        e_od is not None and (type(a_od) not in (int, float) or not math.isfinite(float(a_od)) or abs(float(e_od) - float(a_od)) > 1e-9)
                    ):
                        add_mismatch('stat_test.obs_diff', e_od, a_od, 'stat_test.obs_diff 数值与重算不一致')

    def build_auto_claims(self, study_id: str, primary: dict, make_scoped_claim_id) -> list[dict]:
        p_recomp = primary['recomp']
        p_plan = p_recomp['canon_plan']
        claims: list[dict] = []
        idx = 1
        if p_plan.get('summary') == 'event_rate':
            obs_rate = p_recomp['observed']['rate']
            ctrl_rate = p_recomp['control']['rate']
            event = p_recomp['plan_event']
            rate_field_suffix = 'up_rate' if event == 'increase' else 'down_rate'
            if obs_rate is not None and ctrl_rate is not None:
                if obs_rate > ctrl_rate:
                    direction = 'higher'
                elif obs_rate < ctrl_rate:
                    direction = 'lower'
                else:
                    direction = 'equal'
                claims.append(
                    {
                        'claim_id': make_scoped_claim_id(study_id, f'K{idx:02d}'),
                        'kind': 'group_comparison',
                        'result_id': primary['result_id'],
                        'left': f'observed.{rate_field_suffix}',
                        'right': f'control.{rate_field_suffix}',
                        'direction': direction,
                        'unit': 'percentage_point',
                        '_auto_generated': True,
                    }
                )
                idx += 1

            c_key = 'up' if event == 'increase' else 'down'
            for gname in ('observed', 'control'):
                if p_recomp[gname]['n'] > 0:
                    claims.append(
                        {
                            'claim_id': make_scoped_claim_id(study_id, f'K{idx:02d}'),
                            'kind': 'group_rate',
                            'result_id': primary['result_id'],
                            'group': gname,
                            'event': event,
                            c_key: int(p_recomp[gname]['count']),
                            'n': int(p_recomp[gname]['n']),
                            '_auto_generated': True,
                        }
                    )
                    idx += 1

        st = primary['summary'].get('stat_test') or p_recomp.get('stat_test')
        if isinstance(st, dict) and st.get('method') in ('fisher_exact', 'permutation_mean_diff'):
            st_claim: dict[str, Any] = {
                'claim_id': make_scoped_claim_id(study_id, f'K{idx:02d}'),
                'kind': 'task_claim',
                'subtype': st['method'],
                'result_id': primary['result_id'],
                'suppressed': bool(st.get('suppressed')),
                'suppressed_code': st.get('suppressed_code'),
                'p_suppressed_reason': st.get('p_suppressed_reason'),
                'p_value_fraction': st.get('p_value_fraction'),
                'disclaimer': st.get('disclaimer'),
                '_auto_generated': True,
            }
            if st['method'] == 'permutation_mean_diff':
                st_claim.update(
                    {
                        'perm_algorithm': st.get('perm_algorithm') or st.get('algorithm_version'),
                        'permutation_seed': st.get('permutation_seed'),
                        'n_permutations': st.get('n_permutations'),
                        'extreme_count': st.get('extreme_count'),
                        'obs_diff_fraction': st.get('obs_diff_fraction'),
                    }
                )
            claims.append(st_claim)
        return claims

    def verify_task_claim(self, claim: dict, *, stats: dict, result: dict) -> dict[str, Any]:
        subtype = claim.get('subtype')
        if subtype not in ('fisher_exact', 'permutation_mean_diff'):
            return {
                'ok': False,
                'error_code': 'unsupported_claim_subtype',
                'failed_fields': ['subtype'],
                'reason': f'不支持的 compare 统计检验声明子类型: {subtype}',
            }
        st = stats.get('stat_test') or result.get('stat_test')
        if not isinstance(st, dict) or st.get('method') != subtype:
            return {
                'ok': False,
                'error_code': 'stat_test_missing',
                'failed_fields': ['stat_test'],
                'reason': f'统计检验重算结果缺失或方法不匹配: {subtype}',
            }
        for k in ('suppressed', 'suppressed_code', 'p_suppressed_reason', 'p_value_fraction', 'disclaimer'):
            if claim.get(k) != st.get(k):
                return {
                    'ok': False,
                    'error_code': 'stat_test_claim_mismatch',
                    'failed_fields': [k],
                    'reason': f'统计检验声明 {k} 核验失败: 声明={claim.get(k)!r}, 实际={st.get(k)!r}',
                }
        if subtype == 'permutation_mean_diff':
            for pk in ('perm_algorithm', 'permutation_seed', 'n_permutations', 'extreme_count', 'obs_diff_fraction'):
                if claim.get(pk) != st.get(pk):
                    return {
                        'ok': False,
                        'error_code': 'stat_test_claim_mismatch',
                        'failed_fields': [pk],
                        'reason': f'置换检验声明 {pk} 核验失败: 声明={claim.get(pk)!r}, 实际={st.get(pk)!r}',
                    }
        rendered = (
            f"{subtype}: p_suppressed_reason={st.get('p_suppressed_reason')}"
            if st.get('suppressed')
            else f"{subtype}: p={st.get('p_value'):.6f} ({st.get('p_value_fraction')})"
        )
        return {
            'ok': True,
            'failed_fields': [],
            'reason': None,
            'rendered_text': rendered,
            'recomputed': deepcopy(st),
        }

    def build_exact_groups(self, recomp: dict, summary_groups: list[dict]) -> list[dict]:
        summary_kind = recomp['canon_plan'].get('summary') or 'event_rate'
        out = []
        for idx, key in enumerate(('observed', 'control')):
            grp = recomp[key]
            s_grp = summary_groups[idx] if idx < len(summary_groups) else {}
            item: dict[str, Any] = {
                'group': key,
                'n': int(grp['n']),
                'count': int(grp['count']),
                'rate_fraction': fraction_str(grp['rate']),
                'rate': float(grp['rate']) if grp['rate'] is not None else None,
            }
            if summary_kind == 'mean_diff':
                item['mean_change'] = s_grp.get('mean_change')
            out.append(item)
        return out

    def format_condition(
        self,
        plan: dict,
        *,
        metric_labels: dict[str, str],
        op_symbols: dict[str, str],
        exclude_codes: list[str] | None = None,
    ) -> str:
        gb = plan.get('group_by') or {}
        out = plan.get('outcome') or {}
        g_metric = metric_labels.get(gb.get('metric', ''), str(gb.get('metric') or '-'))
        op_sym = op_symbols.get(gb.get('op', ''), str(gb.get('op') or ''))
        th_val = gb.get('threshold_pp')
        th_str = f'{th_val:g}' if isinstance(th_val, (int, float)) else str(th_val)
        out_label = metric_labels.get(out.get('metric', ''), str(out.get('metric') or '-'))
        summary_kind = plan.get('summary') or 'event_rate'
        if summary_kind == 'mean_diff':
            desc = f'分组：{g_metric} {op_sym} {th_str} pp；结果：{out_label}均值变化（pp）'
        else:
            ev_zh = '上升' if out.get('event') == 'increase' else '下降'
            desc = f'分组：{g_metric} {op_sym} {th_str} pp；结果：{out_label}{ev_zh}（比例）'
        if exclude_codes:
            desc += f"；移除 `{','.join(exclude_codes)}`"
        return desc

    def format_group_summary(self, recomp: dict, summary_groups: list[dict], group_key: str) -> str:
        canon = recomp['canon_plan']
        idx = 0 if group_key == 'observed' else 1
        s_grp = summary_groups[idx] if idx < len(summary_groups) else {}
        grp = recomp[group_key]
        n = int(grp['n'])
        if n == 0:
            return '无样本'
        if canon.get('summary') == 'mean_diff':
            mc = s_grp.get('mean_change')
            return f'均值 {mc:+.2f} pp ({n}家)' if mc is not None else f'0/{n}'
        ev_zh = '上升' if recomp['plan_event'] == 'increase' else '下降'
        return f"{ev_zh} {grp['count']}/{n}"

    def format_diff(self, recomp: dict) -> str:
        if recomp['diff_pp'] is None:
            return '不可估计'
        return f"{recomp['diff_pp']:+.2f} pp"

    def render_primary_lines(self, primary: dict, summary: dict, recomp: dict) -> list[str]:
        p_plan = recomp['canon_plan']
        lines: list[str] = []
        if p_plan.get('summary') == 'mean_diff':
            for label, gkey, idx in (('观察组', 'observed', 0), ('对照组', 'control', 1)):
                grp = (summary.get('groups') or [])[idx] if idx < len(summary.get('groups') or []) else {}
                names = '、'.join(f"{r['name']}({r['code']})" for r in recomp[gkey]['records']) or '无'
                if grp.get('n') and grp.get('mean_change') is not None:
                    lines.append(f"- **{label}**（{grp['n']} 家：{names}）：平均变化 `{grp['mean_change']:+.2f}` 个百分点")
                else:
                    lines.append(f'- **{label}**：无样本')
            if recomp['diff_pp'] is not None:
                lines.append(
                    f"- **组间均值差（观察组减对照组）**：`{recomp['diff_pp']:+.2f}` 个百分点（精确分数 `{fraction_str(recomp['exact_diff_pp'])}`）"
                )
        else:
            ev_zh = '上升' if recomp['plan_event'] == 'increase' else '下降'
            for label, gkey in (('观察组', 'observed'), ('对照组', 'control')):
                grp = recomp[gkey]
                all_names = '、'.join(f"{r['name']}({r['code']})" for r in grp['records']) or '无'
                hit_names = '、'.join(
                    f"{r['name']}({r['code']})"
                    for r in grp['records']
                    if r.get('event_hit', r.get('down'))
                ) or '无'
                if grp['n']:
                    lines.append(
                        f"- **{label}**（{all_names}）：{ev_zh} `{grp['count']}/{grp['n']}`（`{float(grp['rate']):.1%}`），命中公司：{hit_names}"
                    )
                else:
                    lines.append(f'- **{label}**：无样本')
            if recomp['diff_pp'] is not None:
                lines.append(
                    f"- **组间差（观察组减对照组）**：`{recomp['diff_pp']:+.2f}` 个百分点（精确分数 `{fraction_str(recomp['exact_diff_pp'])}`）"
                )
            else:
                lines.append('- **组间差**：因存在空组，停止组间差值计算（不可估计）')
        st = summary.get('stat_test') or recomp.get('stat_test')
        if isinstance(st, dict):
            if st.get('method') == 'fisher_exact':
                if st.get('suppressed'):
                    lines.append(f"- **Fisher 双侧精确检验**：不展示 p 值（原因：`{st.get('p_suppressed_reason')}`）")
                else:
                    lines.append(
                        f"- **Fisher 双侧精确检验**：`p = {st['p_value']:.6f}`（精确分数 `{st['p_value_fraction']}`）"
                    )
            elif st.get('method') == 'permutation_mean_diff':
                if st.get('suppressed'):
                    lines.append(f"- **均值差置换检验（`{st.get('perm_algorithm')}`）**：不展示 p 值（原因：`{st.get('p_suppressed_reason')}`）")
                else:
                    lines.append(
                        f"- **均值差置换检验（`{st.get('perm_algorithm')}`，种子 `{st['permutation_seed']}`，{st['n_permutations']} 次）**："
                        f"极端次数 `E={st['extreme_count']}`，蒙特卡洛估计 `p = {st['p_value']:.6f}`（精确分数 `{st['p_value_fraction']}`）"
                    )
            lines.append(f"- **统计检验边界说明**：{st.get('disclaimer') or NON_RANDOM_SAMPLE_DISCLAIMER}")
        return lines
