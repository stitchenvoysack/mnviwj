# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Built-in `dupont` task plugin (Q3c-2.1): 3-factor DuPont ROE chain-substitution decomposition."""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from fractions import Fraction
from typing import Any, Callable

from ..stats_engine import DEFAULT_DUPONT_CHAIN_ORDER, evaluate_dupont_change
from .base import TaskPlugin

_DUPONT_REQUIRED_FIELDS = ('revenue', 'parent_profit', 'assets', 'parent_equity')
_FACTOR_LABELS = {
    'net_profit_margin_parent': '归母销售净利率（%）',
    'asset_turnover': '总资产周转率（次）',
    'equity_multiplier': '归母权益乘数（倍）',
}


class DupontTask(TaskPlugin):
    task_id = 'dupont'
    task_version = '0.1.0'
    tool_name = 'group_compare'
    allowed_plan_keys = frozenset(
        {'task', 'sample', 'year', 'base_year', 'industry', 'company_code', 'chain_order'}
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

    @staticmethod
    def _resolve_years(plan: dict) -> tuple[int, int]:
        target_year = int(plan['year'])
        base_year = int(plan['base_year']) if plan.get('base_year') is not None else (target_year - 1)
        return base_year, target_year

    @staticmethod
    def _resolve_chain_order(plan: dict) -> list[str]:
        raw = plan.get('chain_order')
        if raw is None:
            return list(DEFAULT_DUPONT_CHAIN_ORDER)
        return [str(x) for x in raw]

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
            return {'ok': False, 'status': 'invalid_plan', 'error': 'dupont 必须提供非空 company_code'}
        code_norm = company_code.strip()

        target_year = int(plan['year'])
        raw_base = plan.get('base_year')
        if raw_base is not None and type(raw_base) is not int:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'base_year 必须为整数: {raw_base!r}'}
        base_year = raw_base if raw_base is not None else (target_year - 1)
        if base_year >= target_year:
            return {'ok': False, 'status': 'invalid_plan', 'error': f'base_year ({base_year}) 必须小于 year ({target_year})'}

        chain_order = plan.get('chain_order')
        if chain_order is not None:
            if (
                not isinstance(chain_order, (list, tuple))
                or len(chain_order) != 3
                or not all(isinstance(x, str) for x in chain_order)
                or set(chain_order) != set(DEFAULT_DUPONT_CHAIN_ORDER)
            ):
                return {'ok': False, 'status': 'invalid_plan', 'error': f'chain_order 必须为 {list(DEFAULT_DUPONT_CHAIN_ORDER)} 的排列'}

        needed_years = sorted({base_year - 1, base_year, target_year - 1, target_year})
        if available_years:
            missing_y = [y for y in needed_years if y not in available_years]
            if missing_y:
                return {
                    'ok': False,
                    'status': 'missing_data',
                    'missing': {
                        'reason': f'杜邦三因子连环替代（{base_year}→{target_year}）缺少相邻年度数据: {missing_y}',
                        'missing_years': missing_y,
                        'available_years': sorted(available_years),
                    },
                    'alternatives': sorted(available_years),
                }

        missing_f = [f for f in _DUPONT_REQUIRED_FIELDS if f not in available_fields]
        if missing_f:
            return {
                'ok': False,
                'status': 'missing_data',
                'missing': {'reason': f'杜邦分解缺少必要字段: {missing_f}', 'missing_fields': missing_f},
                'alternatives': [],
            }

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
            comp_missing = [y for y in needed_years if y not in comp_years]
            if comp_missing:
                return {
                    'ok': False,
                    'status': 'missing_data',
                    'missing': {'reason': f'目标企业 {code_norm} 缺少杜邦分解所需年度: {comp_missing}', 'missing_years': comp_missing},
                    'alternatives': sorted(comp_years),
                }
        return None

    def validate_change_fields(self, changes: dict) -> str | None:
        base_err = super().validate_change_fields(changes)
        if base_err is not None:
            return base_err
        if 'company_code' in changes and (not isinstance(changes['company_code'], str) or not changes['company_code'].strip()):
            return '追问 changes.company_code 必须为非空字符串'
        if 'base_year' in changes and changes['base_year'] is not None and type(changes['base_year']) is not int:
            return '追问 changes.base_year 必须为整数'
        if 'chain_order' in changes and changes['chain_order'] is not None:
            co = changes['chain_order']
            if not isinstance(co, (list, tuple)) or len(co) != 3 or set(co) != set(DEFAULT_DUPONT_CHAIN_ORDER):
                return f'追问 changes.chain_order 必须为 {list(DEFAULT_DUPONT_CHAIN_ORDER)} 的排列'
        return None

    def canonical_params_view(self, params: dict) -> dict:
        view = super().canonical_params_view(params)
        extra = dict(view.get('_extra') or {})
        raw_cc = extra.pop('company_code', params.get('company_code'))
        raw_by = extra.pop('base_year', params.get('base_year'))
        raw_co = extra.pop('chain_order', params.get('chain_order'))
        target_y = int(view['year']) if view.get('year') is not None else None
        view['company_code'] = str(raw_cc).strip() if raw_cc is not None else None
        view['base_year'] = int(raw_by) if raw_by is not None else (target_y - 1 if target_y is not None else None)
        view['chain_order'] = [str(x) for x in raw_co] if raw_co is not None else list(DEFAULT_DUPONT_CHAIN_ORDER)
        if extra:
            view['_extra'] = extra
        else:
            view.pop('_extra', None)
        return view

    def required_years(self, plan: dict) -> set[int]:
        base_year, target_year = self._resolve_years(plan)
        return {base_year - 1, base_year, target_year - 1, target_year}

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
        target_code = str(plan['company_code']).strip()
        base_year, target_year = self._resolve_years(plan)
        chain_order = self._resolve_chain_order(plan)

        target_tuple = next(((c, n, ym) for c, n, ym in selected if c == target_code), None)
        records: list[dict[str, Any]] = []
        group_entry: dict[str, Any] = {
            'company_code': target_code,
            'target_name': target_tuple[1] if target_tuple else None,
            'base_year': base_year,
            'target_year': target_year,
            'chain_order': list(chain_order),
            'available': False,
            'n': 0,
            'matched': 0,
        }

        if target_tuple is None:
            excluded[target_code] = '所选年度与行业样本中不存在该企业'
        elif target_code in exclude_set:
            excluded[target_code] = '已按指定条件移除'
        else:
            code, name, ymap = target_tuple
            dec = captured['dupont'] if captured is not None else evaluate_dupont_change(ymap, base_year, target_year, chain_order=chain_order)
            if not dec.get('ok'):
                excluded[code] = dec.get('reason') or '无法完成杜邦三因子分解'
            else:
                rec = {
                    'code': code,
                    'name': name,
                    'observed': True,
                    'base_year': base_year,
                    'target_year': target_year,
                    'chain_order': dec['chain_order'],
                    'reverse_order': dec['reverse_order'],
                    'roe_base_pct': dec['roe_base_pct'],
                    'roe_base_fraction': dec['roe_base_fraction'],
                    'roe_curr_pct': dec['roe_curr_pct'],
                    'roe_curr_fraction': dec['roe_curr_fraction'],
                    'delta_roe_pp': dec['delta_roe_pp'],
                    'delta_roe_fraction': dec['delta_roe_fraction'],
                    'base_factors': dec['base_factors'],
                    'base_factors_fraction': dec['base_factors_fraction'],
                    'curr_factors': dec['curr_factors'],
                    'curr_factors_fraction': dec['curr_factors_fraction'],
                    'contributions_pp': dec['contributions_pp'],
                    'contributions_fraction': dec['contributions_fraction'],
                    'reverse_contributions_pp': dec['reverse_contributions_pp'],
                    'reverse_contributions_fraction': dec['reverse_contributions_fraction'],
                    'dominant_factor': dec['dominant_factor'],
                    'dominant_factors': dec['dominant_factors'],
                    'dominant_tied': dec['dominant_tied'],
                    'same_sign_top_factors': dec['same_sign_top_factors'],
                    'reverse_dominant_factors': dec['reverse_dominant_factors'],
                    'reverse_same_sign_top_factors': dec['reverse_same_sign_top_factors'],
                    'order_sensitive': dec['order_sensitive'],
                    'identity_exact': dec['identity_exact'],
                }
                records.append(rec)
                group_entry.update(
                    {
                        'available': True,
                        'n': 1,
                        'matched': 1,
                        'roe_base_pct': dec['roe_base_pct'],
                        'roe_base_fraction': dec['roe_base_fraction'],
                        'roe_curr_pct': dec['roe_curr_pct'],
                        'roe_curr_fraction': dec['roe_curr_fraction'],
                        'delta_roe_pp': dec['delta_roe_pp'],
                        'delta_roe_fraction': dec['delta_roe_fraction'],
                        'contributions_pp': dec['contributions_pp'],
                        'contributions_fraction': dec['contributions_fraction'],
                        'reverse_contributions_pp': dec['reverse_contributions_pp'],
                        'reverse_contributions_fraction': dec['reverse_contributions_fraction'],
                        'dominant_factor': dec['dominant_factor'],
                        'dominant_factors': dec['dominant_factors'],
                        'dominant_tied': dec['dominant_tied'],
                        'same_sign_top_factors': dec['same_sign_top_factors'],
                        'reverse_dominant_factors': dec['reverse_dominant_factors'],
                        'order_sensitive': dec['order_sensitive'],
                        'identity_exact': dec['identity_exact'],
                    }
                )

        if group_entry.get('available') and records:
            from ..decompose_methods import factor_tree
            group_entry['factor_tree'] = factor_tree({'kind': 'dupont', **group_entry, **records[0]})
        result = {
            'version': rule_version,
            'dataset': dataset_sha256,
            'params': deepcopy(plan),
            'records': records,
            'excluded': excluded,
            'groups': [group_entry],
        }
        result['id'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]
        return result

    def compute_exact_stats(self, result: dict, canon_plan: dict) -> dict[str, Any]:
        records = result.get('records') or []
        g0 = (result.get('groups') or [{}])[0]
        rec0 = records[0] if records else None
        available = bool(rec0 is not None and g0.get('available'))
        return {
            'task': self.task_id,
            'summary_kind': 'dupont',
            'event': 'dupont_decomposition',
            'available': available,
            'record': rec0,
            'observed': {'n': 1 if rec0 else 0, 'count': 1 if rec0 else 0, 'rate': None, 'mean_change': None, 'records': records},
            'control': {'n': 0, 'count': 0, 'rate': None, 'mean_change': None, 'records': []},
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
        failed: list[str] = []
        if not groups or len(groups) != 1:
            failed.append('groups')
        elif groups[0].get('available') and not records:
            failed.append('members')
        return {
            'failed_fields': sorted(set(failed)),
            'plan_event': 'dupont_decomposition',
            'record': stats['record'],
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
        for k in (
            'base_year', 'target_year', 'chain_order', 'reverse_order',
            'roe_base_fraction', 'roe_curr_fraction', 'delta_roe_fraction',
            'base_factors_fraction', 'curr_factors_fraction',
            'contributions_fraction', 'reverse_contributions_fraction',
            'dominant_factor', 'dominant_factors', 'dominant_tied',
            'same_sign_top_factors', 'reverse_dominant_factors',
            'reverse_same_sign_top_factors', 'order_sensitive', 'identity_exact',
        ):
            if actual_rec.get(k) != expected_rec.get(k):
                add_mismatch(k, expected_rec.get(k), actual_rec.get(k), f'成员 {code} 的 {k} 与重算不一致')
                return False
        for fk in ('roe_base_pct', 'roe_curr_pct', 'delta_roe_pp'):
            ev, av = expected_rec.get(fk), actual_rec.get(fk)
            if type(av) not in (int, float) or not math.isfinite(float(av)) or abs(float(ev) - float(av)) > 1e-6:
                add_mismatch(fk, ev, av, f'成员 {code} 的 {fk} 数值与重算不一致')
                return False
        for map_key in ('base_factors', 'curr_factors', 'contributions_pp', 'reverse_contributions_pp'):
            em, am = expected_rec.get(map_key) or {}, actual_rec.get(map_key)
            if not isinstance(am, dict) or set(em) != set(am):
                add_mismatch(map_key, em, am, f'成员 {code} 的 {map_key} 键集合不一致')
                return False
            for sub_k, ev in em.items():
                av = am.get(sub_k)
                if type(av) not in (int, float) or not math.isfinite(float(av)) or abs(float(ev) - float(av)) > 1e-6:
                    add_mismatch(map_key, ev, av, f'成员 {code} 的 {map_key}.{sub_k} 与重算不一致')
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
            add_mismatch('groups', len(exp_groups), len(act_groups), 'dupont groups 长度不一致')
            return
        eg, ag = exp_groups[0], act_groups[0]
        for k in (
            'company_code', 'target_name', 'base_year', 'target_year', 'chain_order',
            'available', 'n', 'matched',
            'roe_base_fraction', 'roe_curr_fraction', 'delta_roe_fraction',
            'contributions_fraction', 'reverse_contributions_fraction',
            'dominant_factor', 'dominant_factors', 'dominant_tied',
            'same_sign_top_factors', 'reverse_dominant_factors',
            'order_sensitive', 'identity_exact',
        ):
            if ag.get(k) != eg.get(k):
                add_mismatch(k, eg.get(k), ag.get(k), f'groups[0].{k} 与重算不一致')
        if ag.get('factor_tree') is not None and ag.get('factor_tree') != eg.get('factor_tree'):
            add_mismatch('groups[0].factor_tree', eg.get('factor_tree'), ag.get('factor_tree'), '因子树与重算不一致')
        if eg.get('available'):
            for fk in ('roe_base_pct', 'roe_curr_pct', 'delta_roe_pp'):
                ev, av = eg.get(fk), ag.get(fk)
                if type(av) not in (int, float) or not math.isfinite(float(av)) or abs(float(ev) - float(av)) > 1e-6:
                    add_mismatch(fk, ev, av, f'groups[0].{fk} 数值与重算不一致')
            for map_key in ('contributions_pp', 'reverse_contributions_pp'):
                em, am = eg.get(map_key) or {}, ag.get(map_key)
                if not isinstance(am, dict) or set(em) != set(am):
                    add_mismatch(f'groups[0].{map_key}', em, am, f'groups[0].{map_key} 键集合不一致')
                    continue
                for sub_k, ev in em.items():
                    av = am.get(sub_k)
                    if type(av) not in (int, float) or not math.isfinite(float(av)) or abs(float(ev) - float(av)) > 1e-6:
                        add_mismatch(f'groups[0].{map_key}.{sub_k}', ev, av, f'groups[0].{map_key}.{sub_k} 与重算不一致')

    def build_auto_claims(
        self,
        study_id: str,
        primary: dict,
        make_scoped_claim_id: Callable[[str, str], str],
    ) -> list[dict]:
        g0 = (primary['summary'].get('groups') or [{}])[0]
        if not g0.get('available'):
            return []
        return [
            {
                'claim_id': make_scoped_claim_id(study_id, 'K01'),
                'kind': 'task_claim',
                'subtype': 'dupont_decomposition',
                'result_id': primary['result_id'],
                'company_code': g0['company_code'],
                'base_year': int(g0['base_year']),
                'target_year': int(g0['target_year']),
                'roe_base_fraction': g0['roe_base_fraction'],
                'roe_curr_fraction': g0['roe_curr_fraction'],
                'delta_roe_fraction': g0['delta_roe_fraction'],
                'contributions_fraction': g0['contributions_fraction'],
                'dominant_factors': list(g0['dominant_factors']),
                'same_sign_top_factors': list(g0['same_sign_top_factors']),
                'order_sensitive': bool(g0['order_sensitive']),
                'identity_exact': bool(g0['identity_exact']),
                '_auto_generated': True,
            }
        ]

    def verify_task_claim(self, claim: dict, *, stats: dict, result: dict) -> dict[str, Any]:
        if claim.get('subtype') != 'dupont_decomposition':
            return {
                'ok': False,
                'error_code': 'unsupported_claim_subtype',
                'failed_fields': ['subtype'],
                'reason': f"不支持的 dupont 声明子类型: {claim.get('subtype')}",
            }
        rec = stats.get('record') or ((result.get('records') or [None])[0])
        if not rec:
            return {
                'ok': False,
                'error_code': 'dupont_unavailable',
                'failed_fields': ['company_code'],
                'reason': '目标企业杜邦分解结果不可用，无法核验声明',
            }
        for k in (
            'base_year', 'target_year', 'roe_base_fraction', 'roe_curr_fraction',
            'delta_roe_fraction', 'contributions_fraction', 'dominant_factors',
            'same_sign_top_factors', 'order_sensitive', 'identity_exact',
        ):
            if claim.get(k) != rec.get(k):
                return {
                    'ok': False,
                    'error_code': 'dupont_claim_mismatch',
                    'failed_fields': [k],
                    'reason': f'杜邦声明字段 {k} 核验失败: 声明={claim.get(k)!r}, 实际={rec.get(k)!r}',
                }
        if claim.get('company_code') != rec.get('code'):
            return {
                'ok': False,
                'error_code': 'dupont_claim_mismatch',
                'failed_fields': ['company_code'],
                'reason': f"杜邦声明企业代码不一致: {claim.get('company_code')!r} != {rec.get('code')!r}",
            }
        dom_zh = '、'.join(_FACTOR_LABELS.get(f, f).split('（', 1)[0] for f in rec['dominant_factors'])
        rendered = (
            f"{rec['name']}({rec['code']}) {rec['base_year']}→{rec['target_year']} 年归母 ROE "
            f"由 {rec['roe_base_pct']:.2f}% 变化至 {rec['roe_curr_pct']:.2f}%（{rec['delta_roe_pp']:+.2f} pp），"
            f"第一主导因子为 {dom_zh}。"
        )
        return {
            'ok': True,
            'failed_fields': [],
            'reason': None,
            'rendered_text': rendered,
            'recomputed': deepcopy(rec),
        }

    def format_condition(
        self,
        plan: dict,
        *,
        metric_labels: dict[str, str],
        op_symbols: dict[str, str],
        exclude_codes: list[str] | None = None,
    ) -> str:
        by, ty = self._resolve_years(plan)
        order_zh = ' → '.join(_FACTOR_LABELS.get(f, f).split('（', 1)[0] for f in self._resolve_chain_order(plan))
        desc = f"杜邦拆解 `{plan.get('company_code')}`（{by}→{ty}，顺序：{order_zh}）"
        if exclude_codes:
            desc += f"；移除 `{','.join(exclude_codes)}`"
        return desc

    def format_group_summary(self, recomp: dict, summary_groups: list[dict], group_key: str) -> str:
        if group_key != 'observed':
            return '-'
        g0 = summary_groups[0] if summary_groups else {}
        if not g0.get('available'):
            return '不可用'
        dom = _FACTOR_LABELS.get(g0.get('dominant_factor', ''), g0.get('dominant_factor', '-')).split('（', 1)[0]
        return f"ROE {g0['roe_base_pct']:.2f}%→{g0['roe_curr_pct']:.2f}%（主导：{dom}）"

    def format_diff(self, recomp: dict) -> str:
        rec = recomp.get('record')
        if not rec:
            return '不可用'
        return f"{rec['delta_roe_pp']:+.2f} pp"

    def render_primary_lines(self, primary: dict, summary: dict, recomp: dict) -> list[str]:
        g0 = (summary.get('groups') or [{}])[0]
        rec = recomp.get('record') or ((summary.get('records') or [None])[0])
        if not rec or not g0.get('available'):
            return ['- **杜邦分解**：目标企业缺少相邻两年财务字段或分母非正，无法完成连环替代拆解。']

        dom_zh = '、'.join(_FACTOR_LABELS.get(f, f).split('（', 1)[0] for f in rec['dominant_factors'])
        same_zh = '、'.join(_FACTOR_LABELS.get(f, f).split('（', 1)[0] for f in rec['same_sign_top_factors']) or '无'
        lines = [
            f"- **目标企业**：`{rec['name']}({rec['code']})`（{rec['base_year']} → {rec['target_year']}）",
            f"- **归母 ROE 变化**：`{rec['roe_base_pct']:.6f}%` → `{rec['roe_curr_pct']:.6f}%`，总变化 `{rec['delta_roe_pp']:+.6f}` 个百分点（精确分数 `{rec['delta_roe_fraction']}`，恒等校验 `{'通过' if rec['identity_exact'] else '失败'}`）",
            f"- **第一主导因子（绝对贡献最大）**：`{dom_zh}`{'（并列）' if rec['dominant_tied'] else ''}；**同方向最大贡献因子**：`{same_zh}`",
            f"- **替代顺序敏感性检查（正序 vs 逆序）**：`{'替代顺序敏感' if rec['order_sensitive'] else '顺序稳健（第一主导因子一致）'}`",
            '- **口径说明**：杜邦连环替代反映各财务因子的会计分解贡献，不构成因果推断。',
            '',
            '| 因子 | 期初值 | 期末值 | 正序贡献 (pp) | 正序精确分数 | 逆序贡献 (pp) |',
            '|---|---:|---:|---:|---|---:|',
        ]
        for f in rec['chain_order']:
            lbl = _FACTOR_LABELS.get(f, f)
            b_v = rec['base_factors'][f]
            c_v = rec['curr_factors'][f]
            d_f = rec['contributions_pp'][f]
            d_frac = rec['contributions_fraction'][f]
            rev_f = rec['reverse_contributions_pp'][f]
            lines.append(f'| {lbl} | {b_v:.6f} | {c_v:.6f} | {d_f:+.6f} | `{d_frac}` | {rev_f:+.6f} |')
        return lines
