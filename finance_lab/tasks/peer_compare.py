# free signals: https://194-242-56-10.sslip.io/m/gh
"""Built-in `peer_compare` task plugin (Q3b-1): industry peer ranking, quartiles, and percentile."""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from fractions import Fraction
from typing import Any, Callable

from ..dictionary import INDICATOR_DICTIONARY, canonical_metric_id, check_metric_availability, get_metric
from .. import kernels as K
from .base import TaskPlugin, fraction_str, legacy_metric_of, metric_window_years, removal_reasons
from .ranking import delta_unit_label, exact_quantiles, rank_metric_items, unit_label

_SCOPE_NOTE = '排名仅适用于本次同业快照中的有效样本（含目标公司，按未舍入精确分数排序）'


class PeerCompareTask(TaskPlugin):
    task_id = 'peer_compare'
    task_version = '0.1.0'
    tool_name = 'group_compare'
    allowed_plan_keys = frozenset(
        {'task', 'sample', 'year', 'industry', 'company_code', 'metric', 'order', 'sub_industry'}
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
        company_code = plan.get('company_code')
        if not isinstance(company_code, str) or not company_code.strip():
            return {'ok': False, 'status': 'invalid_plan', 'error': 'peer_compare 必须提供非空 company_code'}
        code_norm = company_code.strip()

        ctx_companies = context.get('companies')
        if isinstance(ctx_companies, list) and ctx_companies:
            matched_comp = next((c for c in ctx_companies if str(c.get('code')) == code_norm), None)
            if matched_comp is None:
                return {
                    'ok': False,
                    'status': 'missing_data',
                    'missing': {'reason': f'当前快照中未找到企业代码 {code_norm}', 'company_code': code_norm},
                    'alternatives': [f"{c['name']}({c['code']})" for c in ctx_companies[:5]],
                }
            comp_years = {int(y) for y in (matched_comp.get('years') or [])}
            if int(plan['year']) not in comp_years:
                return {
                    'ok': False,
                    'status': 'missing_data',
                    'missing': {'reason': f'目标企业 {code_norm} 缺少 {plan["year"]} 年数据', 'missing_years': [int(plan['year'])]},
                    'alternatives': sorted(comp_years),
                }

        metric = plan.get('metric')
        if not isinstance(metric, str) or not metric.strip():
            return {'ok': False, 'status': 'invalid_plan', 'error': 'peer_compare 必须指定非空 metric'}
        cm = canonical_metric_id(metric.strip())
        if cm not in INDICATOR_DICTIONARY:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'未知指标: {metric!r}'}

        chk = check_metric_availability(cm, available_fields, available_years, int(plan['year']), horizon=0)
        if not chk['ok']:
            return {'ok': False, 'status': 'missing_data', 'missing': chk, 'alternatives': chk['alternatives']}

        order = plan.get('order', 'desc')
        if order not in ('desc', 'asc'):
            return {'ok': False, 'status': 'invalid_plan', 'error': f'order 仅支持 desc 或 asc: {order!r}'}

        if plan.get('sub_industry') is not None and not isinstance(plan.get('sub_industry'), str):
            return {'ok': False, 'status': 'invalid_plan', 'error': 'sub_industry 必须为字符串'}
        return None

    def validate_change_fields(self, changes: dict) -> str | None:
        base_err = super().validate_change_fields(changes)
        if base_err is not None:
            return base_err
        if 'company_code' in changes and (not isinstance(changes['company_code'], str) or not changes['company_code'].strip()):
            return '追问 changes.company_code 必须为非空字符串'
        if 'metric' in changes and (not isinstance(changes['metric'], str) or not changes['metric'].strip()):
            return '追问 changes.metric 必须为非空字符串'
        if 'order' in changes and changes['order'] not in ('desc', 'asc'):
            return '追问 changes.order 必须为 desc 或 asc'
        if 'sub_industry' in changes and changes['sub_industry'] is not None and not isinstance(changes['sub_industry'], str):
            return '追问 changes.sub_industry 必须为字符串或 null'
        return None

    def canonical_params_view(self, params: dict) -> dict:
        view = super().canonical_params_view(params)
        extra = dict(view.get('_extra') or {})
        raw_cc = extra.pop('company_code', params.get('company_code'))
        raw_m = extra.pop('metric', params.get('metric'))
        raw_ord = extra.pop('order', params.get('order', 'desc'))
        raw_sub = extra.pop('sub_industry', params.get('sub_industry'))
        view['company_code'] = str(raw_cc).strip() if raw_cc is not None else None
        view['metric'] = canonical_metric_id(str(raw_m).strip()) if raw_m is not None else None
        view['order'] = str(raw_ord) if raw_ord is not None else 'desc'
        if raw_sub is not None:
            view['sub_industry'] = str(raw_sub)
        if extra:
            view['_extra'] = extra
        else:
            view.pop('_extra', None)
        return view

    def required_years(self, plan: dict) -> set[int]:
        yr = int(plan['year'])
        cm = canonical_metric_id(str(plan['metric']))
        return {yr} | metric_window_years(cm, yr)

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
        target_code = str(plan['company_code']).strip()
        metric_id = canonical_metric_id(str(plan['metric']))
        order = str(plan.get('order') or 'desc')
        spec = get_metric(metric_id)

        seen_codes: set[str] = set()
        for code, _name, _ymap in selected:
            if code in seen_codes:
                raise ValueError(f'同业对比样本中公司代码重复: {code}（同一公司跨年不能计作多家）')
            seen_codes.add(code)

        # G2-7：排名、分位、四分位由统一内核计算（与深入研究的 cross_section 同一实现）
        cs = captured['cross_section'] if captured is not None else K.cross_section([(c, n) for c, n, _ in selected], legacy_metric_of(selected, compute_metric), metric_id, year,
                             order, excluded=excluded, skip=removal_reasons(exclude_set))
        ranked = cs['ranked']
        records: list[dict[str, Any]] = []
        target_row: dict[str, Any] | None = None
        for item in ranked:
            is_target = item['code'] == target_code
            rec = {
                'code': item['code'],
                'name': item['name'],
                'observed': is_target,
                'is_target': is_target,
                'metric_value': float(item['value_frac']),
                'metric_fraction': fraction_str(item['value_frac']),
                'rank': int(item['rank']),
                'tie_count': int(item['tie_count']),
                'percentile': float(item['percentile_frac']),
                'percentile_fraction': fraction_str(item['percentile_frac']),
            }
            if is_target:
                target_row = {**rec, 'value_frac': item['value_frac'], 'percentile_frac': item['percentile_frac']}
            records.append(rec)

        peer_n = len(ranked)
        if peer_n > 0:
            q = cs['quantiles']
            q1_f, med_f, q3_f = q['q1'], q['median'], q['q3']
            min_f = min(item['value_frac'] for item in ranked)
            max_f = max(item['value_frac'] for item in ranked)
        else:
            q1_f = med_f = q3_f = min_f = max_f = None

        diff_f = (target_row['value_frac'] - med_f) if (target_row is not None and med_f is not None) else None
        groups = [
            {
                'company_code': target_code,
                'target_name': target_row['name'] if target_row else None,
                'target_available': target_row is not None,
                'metric_id': metric_id,
                'zh_name': spec['zh_name'],
                'formula': spec['formula'],
                'unit': spec['unit'],
                'order': order,
                'n': peer_n,
                'matched': 1 if target_row is not None else 0,
                'target_value': target_row['metric_value'] if target_row else None,
                'target_fraction': target_row['metric_fraction'] if target_row else None,
                'rank': target_row['rank'] if target_row else None,
                'tie_count': target_row['tie_count'] if target_row else None,
                'percentile': target_row['percentile'] if target_row else None,
                'percentile_fraction': target_row['percentile_fraction'] if target_row else None,
                'q1': float(q1_f) if q1_f is not None else None,
                'q1_fraction': fraction_str(q1_f),
                'median': float(med_f) if med_f is not None else None,
                'median_fraction': fraction_str(med_f),
                'q3': float(q3_f) if q3_f is not None else None,
                'q3_fraction': fraction_str(q3_f),
                'diff_vs_median': float(diff_f) if diff_f is not None else None,
                'diff_vs_median_fraction': fraction_str(diff_f),
                'low_sample_warning': peer_n < 10,
                'scope_note': _SCOPE_NOTE,
                'rate': float(Fraction(1, peer_n)) if (target_row is not None and peer_n) else None,
            }
        ]

        result = {
            'version': rule_version,
            'dataset': dataset_sha256,
            'params': deepcopy(plan),
            'records': records,
            'excluded': excluded,
            'groups': groups,
            'view_stats': {'min': float(min_f) if min_f is not None else None, 'min_fraction': fraction_str(min_f),
                           'max': float(max_f) if max_f is not None else None, 'max_fraction': fraction_str(max_f)},
        }
        result['id'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]
        return result

    def compute_exact_stats(self, result: dict, canon_plan: dict) -> dict[str, Any]:
        records = result.get('records') or []
        target_code = str(canon_plan.get('company_code') or '')
        order = str(canon_plan.get('order') or 'desc')
        items = [
            {'code': r['code'], 'name': r.get('name'), 'value_frac': Fraction(r['metric_fraction'])}
            for r in records
            if isinstance(r, dict) and r.get('metric_fraction') is not None
        ]
        ranked = rank_metric_items(items, order=order)
        peer_n = len(ranked)
        q = exact_quantiles([it['value_frac'] for it in ranked]) if peer_n else None
        t_item = next((it for it in ranked if it['code'] == target_code), None)
        diff_f = (t_item['value_frac'] - q['median']) if (t_item is not None and q is not None) else None
        target_recs = [r for r in records if r.get('code') == target_code]
        other_recs = [r for r in records if r.get('code') != target_code]
        return {
            'task': self.task_id,
            'summary_kind': 'peer_compare',
            'event': 'peer_rank',
            'observed': {
                'n': len(target_recs),
                'count': 1 if t_item is not None else 0,
                'rate': Fraction(1, peer_n) if (t_item is not None and peer_n) else None,
                'mean_change': None,
                'records': target_recs,
            },
            'control': {
                'n': len(other_recs),
                'count': 0,
                'rate': None,
                'mean_change': None,
                'records': other_recs,
            },
            'exact_diff_pp': None,
            'diff_pp': None,
            'peer_n': peer_n,
            'ranked': ranked,
            'quantiles': q,
            'target_item': t_item,
            'diff_vs_median_frac': diff_f,
            'low_sample_warning': peer_n < 10,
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
            if g0.get('n') != stats['peer_n']:
                failed.append('denominator')
            ti = stats['target_item']
            q = stats['quantiles']
            if ti is not None and q is not None:
                if g0.get('rank') != ti['rank']:
                    failed.append('rank')
                if g0.get('tie_count') != ti['tie_count']:
                    failed.append('tie_count')
                if g0.get('median_fraction') != fraction_str(q['median']):
                    failed.append('median')
                if g0.get('diff_vs_median_fraction') != fraction_str(stats['diff_vs_median_frac']):
                    failed.append('diff_vs_median')
            if g0.get('low_sample_warning') != (stats['peer_n'] < 10):
                failed.append('low_sample_warning')
        return {
            'failed_fields': sorted(set(failed)),
            'plan_event': 'peer_rank',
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
            add_mismatch('name', expected_rec.get('name'), actual_rec.get('name'), f'成员 {code} 名称不一致')
            return False
        for bk in ('observed', 'is_target'):
            if type(actual_rec.get(bk)) is not bool or actual_rec.get(bk) != expected_rec.get(bk):
                add_mismatch(bk, expected_rec.get(bk), actual_rec.get(bk), f'成员 {code} {bk} 标记不一致')
                return False
        if actual_rec.get('metric_fraction') != expected_rec.get('metric_fraction'):
            add_mismatch('metric_value', expected_rec.get('metric_fraction'), actual_rec.get('metric_fraction'), f'成员 {code} 精确分数不一致')
            return False
        emv, amv = expected_rec.get('metric_value'), actual_rec.get('metric_value')
        if type(amv) not in (int, float) or not math.isfinite(float(amv)) or abs(float(emv) - float(amv)) > 1e-6:
            add_mismatch('metric_value', emv, amv, f'成员 {code} 指标数值不一致')
            return False
        for ik in ('rank', 'tie_count'):
            if actual_rec.get(ik) != expected_rec.get(ik):
                add_mismatch(ik, expected_rec.get(ik), actual_rec.get(ik), f'成员 {code} 的 {ik} 与重算不一致')
                return False
        if actual_rec.get('percentile_fraction') != expected_rec.get('percentile_fraction'):
            add_mismatch('percentile_fraction', expected_rec.get('percentile_fraction'), actual_rec.get('percentile_fraction'), f'成员 {code} 分位分数不一致')
            return False
        ep = expected_rec.get('percentile')
        if 'percentile' not in actual_rec:
            add_mismatch('percentile', ep, None, f'成员 {code} 缺少 percentile 字段')
            return False
        ap = actual_rec.get('percentile')
        if type(ap) not in (int, float) or not math.isfinite(float(ap)) or abs(float(ep) - float(ap)) > 1e-6:
            add_mismatch('percentile', ep, ap, f'成员 {code} 分位数值（percentile）与重算分数不一致')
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
            add_mismatch('groups', len(exp_groups), len(act_groups), 'peer_compare groups 长度不一致')
            return
        eg, ag = exp_groups[0], act_groups[0]
        for k in (
            'company_code', 'target_name', 'target_available', 'metric_id', 'zh_name',
            'formula', 'unit', 'order', 'n', 'matched', 'target_fraction', 'rank',
            'tie_count', 'percentile_fraction', 'q1_fraction', 'median_fraction',
            'q3_fraction', 'diff_vs_median_fraction', 'low_sample_warning',
        ):
            if ag.get(k) != eg.get(k):
                add_mismatch(k, eg.get(k), ag.get(k), f'groups[0].{k} 与重算不一致')
        for fk in ('target_value', 'percentile', 'q1', 'median', 'q3', 'diff_vs_median'):
            ev, av = eg.get(fk), ag.get(fk)
            if (ev is None) != (av is None) or (ev is not None and (type(av) not in (int, float) or not math.isfinite(float(av)) or abs(float(ev) - float(av)) > 1e-6)):
                add_mismatch(fk, ev, av, f'groups[0].{fk} 数值与重算不一致')
        actual_view = saved_res.get('view_stats')
        if actual_view is not None:
            expected_view = expected_res.get('view_stats') or {}
            for key in ('min_fraction', 'max_fraction'):
                if actual_view.get(key) != expected_view.get(key):
                    add_mismatch(f'view_stats.{key}', expected_view.get(key), actual_view.get(key), '箱线图极值与重算不一致')

    def build_auto_claims(
        self,
        study_id: str,
        primary: dict,
        make_scoped_claim_id: Callable[[str, str], str],
    ) -> list[dict]:
        g0 = (primary['summary'].get('groups') or [{}])[0]
        if not g0.get('target_available'):
            return []
        return [
            {
                'claim_id': make_scoped_claim_id(study_id, 'K01'),
                'kind': 'task_claim',
                'subtype': 'peer_rank',
                'result_id': primary['result_id'],
                'company_code': g0['company_code'],
                'metric_id': g0['metric_id'],
                'n': int(g0['n']),
                'rank': int(g0['rank']),
                'tie_count': int(g0['tie_count']),
                'target_fraction': g0['target_fraction'],
                'median_fraction': g0['median_fraction'],
                'diff_vs_median_fraction': g0['diff_vs_median_fraction'],
                'percentile_fraction': g0['percentile_fraction'],
                '_auto_generated': True,
            }
        ]

    def verify_task_claim(self, claim: dict, *, stats: dict, result: dict) -> dict[str, Any]:
        g0 = (result.get('groups') or [{}])[0]
        if not g0.get('target_available'):
            return {'ok': False, 'error_code': 'target_unavailable', 'failed_fields': ['company_code'], 'reason': '目标企业无有效指标值'}
        for k in ('company_code', 'metric_id', 'n', 'rank', 'tie_count', 'target_fraction', 'median_fraction', 'diff_vs_median_fraction', 'percentile_fraction'):
            if claim.get(k) != g0.get(k):
                return {
                    'ok': False,
                    'error_code': 'peer_claim_mismatch',
                    'failed_fields': [k],
                    'expected': g0.get(k),
                    'actual': claim.get(k),
                    'reason': f'同业对比声明字段 {k} ({claim.get(k)!r}) 与重算 ({g0.get(k)!r}) 不符',
                }
        u_lbl = unit_label(g0.get('unit', ''))
        d_lbl = delta_unit_label(g0.get('unit', ''))
        diff_v = float(g0['diff_vs_median'])
        cmp_zh = f'高于行业中位数 {diff_v:.2f}{d_lbl}' if diff_v > 0 else (f'低于行业中位数 {abs(diff_v):.2f}{d_lbl}' if diff_v < 0 else '等于行业中位数')
        warn = '（注意：有效同业不足 10 家，分位不稳定）' if g0.get('low_sample_warning') else ''
        rendered = (
            f"{g0['target_name']}({g0['company_code']}) 的{g0['zh_name']}为 {g0['target_value']:.2f}{u_lbl}，"
            f"在 {g0['n']} 家同业中排名第 {g0['rank']}/{g0['n']}（分位 {g0['percentile']:.1f}%），"
            f"中位数 {g0['median']:.2f}{u_lbl}，{cmp_zh}。{warn}"
        )
        return {
            'ok': True,
            'failed_fields': [],
            'reason': None,
            'rendered_text': rendered,
            'recomputed': deepcopy(g0),
        }

    def build_exact_groups(self, recomp: dict, summary_groups: list[dict]) -> list[dict]:
        g0 = summary_groups[0] if summary_groups else {}
        return [
            {
                'group': 'peer_compare',
                'company_code': g0.get('company_code'),
                'n': int(g0.get('n') or recomp.get('peer_n') or 0),
                'rank': g0.get('rank'),
                'tie_count': g0.get('tie_count'),
                'target_fraction': g0.get('target_fraction'),
                'median_fraction': g0.get('median_fraction'),
                'diff_vs_median_fraction': g0.get('diff_vs_median_fraction'),
                'percentile_fraction': g0.get('percentile_fraction'),
            }
        ]

    def format_condition(self, plan: dict, *, metric_labels: dict[str, str], op_symbols: dict[str, str], exclude_codes: list[str] | None = None) -> str:
        cm = canonical_metric_id(str(plan.get('metric') or 'roa'))
        zh = get_metric(cm)['zh_name']
        ord_zh = '升序' if plan.get('order') == 'asc' else '降序'
        out = f"同业对比 `{plan.get('company_code')}`（{plan.get('year')} 年 {zh}，{ord_zh}）"
        if exclude_codes:
            out += f"（移除 {','.join(exclude_codes)}）"
        return out

    def format_group_summary(self, recomp: dict, summary_groups: list[dict], group_key: str) -> str:
        if group_key == 'control':
            g0 = summary_groups[0] if summary_groups else {}
            return f"中位数 {g0.get('median'):.2f}" if g0.get('median') is not None else '-'
        g0 = summary_groups[0] if summary_groups else {}
        return f"第 {g0.get('rank')}/{g0.get('n')} 名" if g0.get('rank') is not None else '不可用'

    def format_diff(self, recomp: dict) -> str:
        d = recomp.get('diff_vs_median_frac')
        return f'{float(d):+.2f}' if d is not None else '-'

    def render_primary_lines(self, primary: dict, summary: dict, recomp: dict) -> list[str]:
        g0 = (summary.get('groups') or [{}])[0]
        if not g0.get('target_available'):
            return ['- **同业对比结果**：目标企业当前指标不可用。']
        u_lbl = unit_label(g0.get('unit', ''))
        d_lbl = delta_unit_label(g0.get('unit', ''))
        lines = [
            f"- **范围声明**：{_SCOPE_NOTE}",
            f"- **指标口径（`{g0['metric_id']}` · {g0['zh_name']}）**：`{g0['formula']}`（单位：{g0['unit']}）",
        ]
        if g0.get('low_sample_warning'):
            lines.append(f"- **小样本提示**：当前有效同业仅 `{g0['n']}` 家（少于 10 家），分位结果不稳定，仅供描述参考。")
        lines.extend([
            '',
            '| 指标项 | 数值 / 结果 | 精确分数 |',
            '|---|---:|---|',
            f"| 目标企业 `{g0['target_name']}({g0['company_code']})` | `{g0['target_value']:.2f}{u_lbl}` | `{g0['target_fraction']}` |",
            f"| 行业排名（共 `{g0['n']}` 家，同分并列 `{g0['tie_count']}` 家） | 第 `{g0['rank']}` 名 | - |",
            f"| 经验分位 | `{g0['percentile']:.2f}%` | `{g0['percentile_fraction']}` |",
            f"| 行业中位数 | `{g0['median']:.2f}{u_lbl}` | `{g0['median_fraction']}` |",
            f"| 较行业中位数差值 | `{g0['diff_vs_median']:+.2f}{d_lbl}` | `{g0['diff_vs_median_fraction']}` |",
            f"| 下四分位数 (Q1) / 上四分位数 (Q3) | `{g0['q1']:.2f}{u_lbl}` / `{g0['q3']:.2f}{u_lbl}` | `{g0['q1_fraction']}` / `{g0['q3_fraction']}` |",
            '',
            '| 排名 | 代码 | 企业 | 指标值 | 精确分数 | 分位 | 角色 |',
            '|---:|---|---|---:|---|---:|---|',
        ])
        for rec in summary.get('records') or []:
            role = '**目标公司**' if rec.get('is_target') else '同业参照'
            lines.append(
                f"| {rec['rank']} | `{rec['code']}` | {rec['name']} | {rec['metric_value']:.2f}{u_lbl} | `{rec['metric_fraction']}` | {rec['percentile']:.1f}% | {role} |"
            )
        return lines
