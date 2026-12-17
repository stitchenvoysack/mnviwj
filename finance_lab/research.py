# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G1-D 研究循环 + G1-F 问题理解。

流程：
1. 问题理解：越界请求先拦截；规则解析给出置信度，只有完全明确的已验证问法走快速通道，
   其余交给模型拆成子问题与初步操作计划；模型不可用时规则通道仍能处理已验证问法。
2. 计划展示给用户确认（默认）；也可以授权一个预算后自动研究。
3. 执行与审视：每轮执行后模型读到结果摘要与充分性信号，决定补参照、往下拆、请求澄清或结束。
4. 硬约束由程序负责：调用预算（模型调用与操作步数分开计）、相同操作去重、审视轮数上限、
   前视检查（操作层校验）、每个动作必须写理由。
5. 兜底：出现“只有一个时间点”等信号时，程序自动补往年和同业参照；补不了的写进局限说明。
   局限说明由程序根据信号生成，不交给模型。

所有数字都由操作层计算并带结果编号；模型只决定算什么。
"""
from __future__ import annotations

import hashlib
import re
import os

from . import currency as _ccy
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

from . import semantics as _sem
from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id, delta_unit, get_metric
from .intent import _detect_out_of_bounds, _normalize_text, interpret_question
from .llm_client import LLMClient, LLMServiceError
from .model_gateway import ModelBudgetExceeded, ModelGateway, empty_usage
from .ops import ARG_SHAPES, OP_SPECS, OPS_VERSION, OpsValidationError, Panel, op_catalog, op_signatures, run_program, validate_program
from .ops.compile import compile_task_plan
from .ops.engine import _canon
from .kernels import dupont_contributions
from .direction_check import plain_effect_names
from .capabilities import compact_capability_catalog, lookup_catalog
from .topics import detect_topic
from .research_progress import Cancelled, checkpoint, current
from .hypotheses import STATUS_ZH as HYP_STATUS_ZH, evaluate as evaluate_hypotheses, guide_catalog, required_steps, validate_hypotheses

RESEARCH_VERSION = 'g2-research-v2'
PLANNER_PROMPT_VERSION = 'g2-planner-v7'
REVIEWER_PROMPT_VERSION = 'g2-reviewer-v4'
# 默认 5 次模型调用：规划 1 + 审视 2 + 写结论 1 + 重写被拒条目 1（G2-13 盲读排查：默认 4 次时重写几乎没有额度）

DEFAULT_BUDGET = {'model_calls': 5, 'op_steps': 20, 'review_rounds': None}
# G5-1 B1：模型调用与审视轮数不再写死 10 次 / 5 轮上限；op_steps 仍受 Ops 单程序 24 步限制。
# 部署方可用 FINANCE_LAB_MAX_MODEL_CALLS 设置资源上限，越界明确报错，不静默截断。
BUDGET_LIMITS = {'model_calls': (1, None), 'op_steps': (4, 24), 'review_rounds': (0, None)}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def normalize_budget(budget: dict | None) -> dict[str, int]:
    """G5-1：model_calls 显式值须为正整数（拒绝布尔、小数、负数）；
    未指定 review_rounds 时不限轮数（None），由 _review_loop 按实时余额决定；
    旧记录里显式保存的轮数限制保持有效。"""
    out = dict(DEFAULT_BUDGET)
    for k, (lo, hi) in BUDGET_LIMITS.items():
        if budget and k in budget:
            v = budget[k]
            if type(v) is not int or v < lo or (hi is not None and v > hi):
                raise ValueError(f'预算 {k} 必须为不小于 {lo} 的整数' + (f'且不超过 {hi}' if hi is not None else ''))
            out[k] = v
    cap = os.getenv('FINANCE_LAB_MAX_MODEL_CALLS')
    if cap and out['model_calls'] > int(cap):
        raise ValueError(f'本次部署的模型调用资源上限为 {cap} 次，请调低后再试')
    return out


# ================================================================ 结果摘要（程序生成）

def _fmt(x: dict | None, unit: str, currency: str) -> str:
    if x is None:
        return '无法计算'
    v = Fraction(x['fraction']) if x.get('fraction') else Fraction(str(x['value']))
    if unit in ('%',):
        return f'{float(v):.2f}%'
    if unit == 'percentage_point':
        return f'{float(v):.2f} 个百分点'
    if unit == '天':
        return f'{float(v):.1f} 天'
    if unit == '元':
        return _ccy.format_money(float(v), currency)
    if unit == 'boolean_0_1':
        return '是' if v else '否'
    return f'{float(v):.4g}'


def _period_lines(rid: str, o: dict) -> list[str]:
    """D-01：财年期末跨度与按期末 / 截止日调整的说明。"""
    p = o.get('periods') or {}
    if not p.get('available'):
        return []
    out = []
    span = p.get('span')
    if span and span['days'] > 92:
        out.append(f'{rid} 各公司该财年期末从 {span["min"]} 到 {span["max"]}，相差 {span["days"]} 天（财年不完全对齐）')
    if p.get('n_after', 0) < p.get('n_before', 0):
        how = '、'.join(x for x in ((f'期末相差不超过 {p["window_days"]} 天' if p.get('window_days') else ''),
                                    (f'截至 {p["as_of"]} 已披露' if p.get('as_of') else '')) if x)
        s = f'{rid} 按{how}调整后比较对象 {p["n_after"]} 家（调整前 {p["n_before"]} 家）'
        if p.get('target_rank_before') is not None and o.get('target', {}).get('available'):
            s += f'，目标名次 {o["target"]["rank"]}/{o["n"]}（调整前 {p["target_rank_before"]}/{p.get("valid_n_before")}）'
        out.append(s)
    return out


def _summarize_period(rid: str, op: str, o: dict, currency: str) -> list[str]:
    """按期间结构输出的结果（季度、变化率）：每期写 label，缺失写原因。"""
    lines: list[str] = []

    def val(p: dict, unit: str) -> str:
        return _fmt(p['value'], unit, currency) if p.get('value') is not None else f'无法计算（{p.get("reason")}）'

    if op == 'series':
        for m in o['metrics']:
            pts = '，'.join(f'{p["label"]} {val(p, m["unit"])}' for p in m['points'])
            lines.append(f'{rid} {o["name"]} {m["zh_name"]}：{pts}')
    elif op == 'company_compare':
        for m in o['metrics']:
            for e in m['by_period']:
                vals = '，'.join(f'{r["name"]} {_fmt(r["value"], m["unit"], currency)}' for r in e['rows'])
                s = f'{rid} {e["label"]}{m["zh_name"]}：{vals or "均无法计算"}'
                if e['missing']:
                    s += '；无法计算：' + '、'.join(f'{x["name"]}（{x["reason"]}）' for x in e['missing'])
                lines.append(s)
    elif op == 'cross_section':
        st = o.get('stats') or {}
        head = f'{rid} {o["label"]}{o["zh_name"]}（{o["basis"]}，有效 {o["n"]} 家）'
        if st:
            head += f'：中位数 {_fmt(st.get("median"), o["unit"], currency)}'
        lines.append(head)
        t = o.get('target')
        if t and t.get('available'):
            direction = '从低到高' if o['order'] == 'asc' else '从高到低'
            lines.append(f'{rid} {t["name"]}为 {_fmt(t["value"], o["unit"], currency)}，{direction}排第 {t["rank"]}/{o["n"]}')
        elif t:
            lines.append(f'{rid} {t["name"]}的{o["zh_name"]}无法计算：{t.get("reason")}')
        if o.get('excluded'):
            lines.append(f'{rid} 无法计算 {len(o["excluded"])} 家：' + '、'.join(list(o['excluded'])[:6]))
    elif op == 'trend':
        pts = '，'.join(f'{p["label"]} {val(p, o["unit"])}' for p in o['points'])
        lines.append(f'{rid} {o["name"]} {o["zh_name"]}：{pts}')
        if o.get('change'):
            lines.append(f'{rid} {o["start_label"]}→{o["end_label"]} 变化 {_fmt(o["change"], delta_unit(o["unit"]), currency)}，{o.get("pattern")}')
    return lines


def summarize_result(res: dict, currency: str = 'CNY') -> list[str]:
    currency = res.get('currency') or currency  # B7-6：跨市场样本的结果自带币种
    """把一个操作结果写成几行事实摘要（只引用结果里已有的数），供界面与模型审视使用。"""
    op, o = res['op'], res['output']
    rid = res['result_id']
    lines: list[str] = []
    from .period_values import period_note, period_shaped
    if period_shaped(o):
        return (_summarize_period(rid, op, o, currency) + ([f'{rid} 口径：{period_note(o)}'] if period_note(o) else [])
                + ([f'{rid} 版本：{o["version_note"]}'] if o.get('version_note') else []))
    if op == 'peer_set':
        lines.append(f'{rid} 比较对象：{o["basis"]}，{o["year"]} 年共 {o["n"]} 家')
    elif op == 'quarter_series':
        m = o['metrics'][0]
        for p in m['points']:
            label = f'{rid} {o["name"]} {o["year"]} Q{p["quarter"]} {m["zh_name"]}'
            if p['value'] is None:
                lines.append(f'{label} · {p["reason"]}')
            else:
                span = (p['start'] + ' 至 ' if p['start'] else '截至 ') + p['end']
                lines.append(f'{label} {_fmt(p["value"], m["unit"], currency)}（{span}，{p["filed"]} 可用）')
    elif op == 'series':
        for m in o['metrics']:
            pts = '，'.join(f'{p["year"]} 年 {_fmt(p["value"], m["unit"], currency)}' for p in m['points'])
            lines.append(f'{rid} {o["name"]} {m["zh_name"]}：{pts}')
    elif op == 'cross_section':
        st = o.get('stats') or {}
        head = f'{rid} {o["year"]} 年{o["zh_name"]}（{o["basis"]}，有效 {o["n"]} 家）'
        if st:
            head += f'：中位数 {_fmt(st.get("median"), o["unit"], currency)}，四分位 {_fmt(st.get("q1"), o["unit"], currency)}–{_fmt(st.get("q3"), o["unit"], currency)}'
        lines.append(head)
        t = o.get('target')
        if t:
            if t.get('available'):
                direction = '从低到高' if o['order'] == 'asc' else '从高到低'
                lines.append(f'{rid} {t["name"]}为 {_fmt(t["value"], o["unit"], currency)}，{direction}排第 {t["rank"]}/{o["n"]}，'
                             f'比中位数{"高" if Fraction(t["diff_vs_median"]["fraction"]) >= 0 else "低"} '
                             f'{_fmt({"fraction": str(abs(Fraction(t["diff_vs_median"]["fraction"])))}, delta_unit(o["unit"]), currency)}')
            else:
                lines.append(f'{rid} {t["name"]}的{o["zh_name"]}无法计算：{t.get("reason")}')
        lines += _period_lines(rid, o)
    elif op == 'trend':
        if o.get('change'):
            s = (f'{rid} {o["name"]} {o["zh_name"]} {o["start_year"]}→{o["end_year"]}：'
                 f'{_fmt(o["start"], o["unit"], currency)} → {_fmt(o["end"], o["unit"], currency)}，'
                 f'变化 {_fmt(o["change"], delta_unit(o["unit"]), currency)}，{o.get("pattern")}')
            if o.get('cagr_pct_approx') is not None:
                s += f'，年复合增速约 {o["cagr_pct_approx"]:.2f}%'
            lines.append(s)
        else:
            lines.append(f'{rid} {o["name"]} {o["zh_name"]}区间变化不可得')
    elif op == 'decompose':
        if not o.get('available'):
            lines.append(f'{rid} {o["name"]} {o["kind"]} 拆解无法计算：{o.get("reason")}')
        else:
            # G5-2R0：分解方法注册表；未知 kind 明确报错，不再兜底成 expense_structure。
            from .decompose_methods import get_method
            lines.append(f'{rid} {get_method(o["kind"]).summarize(o, lambda v, u: _fmt(v, u, currency))}')
    elif op == 'screen':
        names = '、'.join(m['name'] for m in o['matched'][:10])
        lines.append(f'{rid} {o["year"]} 年筛选：{o["eligible_n"]} 家参与，{o["matched_n"]} 家入选' + (f'：{names}' if names else ''))
        lines += _period_lines(rid, o)
    elif op == 'group_compare':
        g0, g1 = o['groups']
        om = get_metric(o['outcome']['metric'])['zh_name']
        if o['summary'] == 'mean_diff':
            lines.append(f'{rid} 分组比较（{om}平均变化）：符合条件组 {g0["n"]} 家、其余 {g1["n"]} 家，'
                         f'差值 {_fmt(o.get("diff"), get_metric(o["outcome"]["metric"])["unit"], currency)}，p={o["test"].get("p_value")}')
        else:
            lines.append(f'{rid} 分组比较（{om}事件比例）：符合条件组 {g0["event_count"]}/{g0["n"]}，其余 {g1["event_count"]}/{g1["n"]}，'
                         f'差 {_fmt(o.get("diff_pp"), "percentage_point", currency)}，p={o["test"].get("p_value")}')
    elif op == 'derive':
        lines.append(f'{rid} 衍生指标 {o["name"]}：{o["n"]} 家可计算')
    elif op == 'company_compare':
        for m in o['metrics']:
            for e in m['by_year']:
                vals = '，'.join(f'{r["name"]} {_fmt(r["value"], m["unit"], currency)}' for r in e['rows'])
                s = f'{rid} {e["year"]} 年{m["zh_name"]}：{vals or "均无法计算"}'
                if e.get('spread') and not e.get('all_equal'):
                    s += f'；最高的{e["highest"]["name"]}比最低的{e["lowest"]["name"]}高 {_fmt(e["spread"], delta_unit(m["unit"]), currency)}'
                if e['missing']:
                    s += '；无法计算：' + '、'.join(x['name'] for x in e['missing'])
                lines.append(s)
    elif op == 'cash_quality':
        cum = o['cumulative']
        if cum.get('profit'):
            lines.append(f'{rid} {o["name"]} {cum["years"][0]}–{cum["years"][-1]} 年累计净利润 {_fmt(cum["profit"], "元", currency)}，'
                         f'累计经营现金流 {_fmt(cum["operating_cash_flow"], "元", currency)}'
                         + (f'，净现比 {_fmt(cum["ocf_to_profit"], "ratio", currency)}' if cum.get('ocf_to_profit') else ''))
        for r in o['rows']:
            if r['year'] in o['divergence_years']:
                why = {'negative_ocf': '经营现金流为负', 'ocf_below_profit': '经营现金流低于净利润',
                       'profit_up_cash_down': '利润增加而经营现金流减少'}
                tags = '、'.join(why[f] for f in r['flags'] if f in why)
                lines.append(f'{rid} {r["year"]} 年{tags}：净利润 {_fmt(r["profit"], "元", currency)}，经营现金流 '
                             f'{_fmt(r["operating_cash_flow"], "元", currency)}'
                             + (f'，现金流比利润少 {_fmt({"fraction": str(-Fraction(r["ocf_minus_profit"]["fraction"]))}, "元", currency)}'
                                if Fraction(r['ocf_minus_profit']['fraction']) < 0 else ''))
        if not o['divergence_years']:
            lines.append(f'{rid} {o["start_year"]}–{o["end_year"]} 年没有出现经营现金流低于净利润或与利润反向变化的年份')
        else:
            for r in o['rows']:
                if r.get('explanations'):
                    lines.append(f'{rid} {r["year"]} 年可能的解释：' + '；'.join(e['text'] for e in r['explanations']))
            lines.append(f'{rid} 待查资料：' + '、'.join(o['pending_materials']))
        if o['low_base_years']:
            lines.append(f'{rid} 利润增速受低基数影响的年份：{"、".join(map(str, o["low_base_years"]))}')
    elif op == 'peer_persistence':
        rows = [r for r in o['rows'] if r.get('gap_rolling')]
        if rows:
            first, last = rows[0], rows[-1]
            lines.append(f'{rid} {o["name"]} {o["zh_name"]}与同行中位数之差（{o["basis"]}，不含本公司）：'
                         f'{first["year"]} 年 {_fmt(first["gap_rolling"], delta_unit(o["unit"]), currency)}，'
                         f'{last["year"]} 年 {_fmt(last["gap_rolling"], delta_unit(o["unit"]), currency)}')
        lines.append(f'{rid} 固定样本（区间内每年都有数据的同行）{len(o["fixed_members"])} 家')
        pers = o['persistence']
        if pers.get('note'):
            lines.append(f'{rid} {pers["note"]}')
        if pers.get('years_judged'):
            lines.append(f'{rid} 可判断的 {pers["years_judged"]} 个年份中，{pers["years_ahead"]} 个年份处在同行中位数的较好一侧')
        d = o['decomposition']
        if d.get('available'):
            u = delta_unit(o['unit'])
            lines.append(f'{rid} 差距变化 {_fmt(d["gap_change"], u, currency)} = 自身变化 {_fmt(d["own_change"], u, currency)} − '
                         f'同行整体变化 {_fmt(d["peer_change"], u, currency)} − 样本构成变化 {_fmt(d["composition_effect"], u, currency)}')
    elif op == 'dupont_gap':
        if not o.get('available'):
            lines.append(f'{rid} {o["name"]}与{o["base_name"]}的杜邦差异拆解无法计算：{o.get("reason")}')
        else:
            labels = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
            contrib = '，'.join(f'{labels[k]} {float(Fraction(v)):+.2f} 个百分点' for k, v in dupont_contributions(o))
            lines.append(f'{rid} {o["year"]} 年 ROE：{o["name"]} {_fmt(o["roe_curr"], "%", currency)}，{o["base_name"]} '
                         f'{_fmt(o["roe_base"], "%", currency)}；从后者换成前者的贡献：{contrib}')
    elif op == 'metric_pair':
        if o['points']:
            qc = o['quadrant_counts']
            lines.append(f'{rid} {o["year"]} 年 {o["n"]} 家公司的{o["x"]["zh_name"]}与{o["y"]["zh_name"]}：'
                         f'两项都高于中位数 {qc["high_x_high_y"]} 家、都低于 {qc["low_x_low_y"]} 家、'
                         f'{o["x"]["zh_name"]}高而{o["y"]["zh_name"]}低 {qc["high_x_low_y"]} 家、反之 {qc["low_x_high_y"]} 家')
            t = o.get('target') or {}
            if t.get('available'):
                where = {'high_x_high_y': '两项都高于中位数', 'low_x_low_y': '两项都低于中位数',
                         'high_x_low_y': f'{o["x"]["zh_name"]}高于、{o["y"]["zh_name"]}低于中位数',
                         'low_x_high_y': f'{o["x"]["zh_name"]}低于、{o["y"]["zh_name"]}高于中位数',
                         'on_median': '恰好落在中位数线上'}[t['quadrant']]
                lines.append(f'{rid} {t["name"]}{where}')
        else:
            lines.append(f'{rid} {o["year"]} 年没有公司两个指标都能计算')
    elif op == 'threshold_sweep':
        sym = {'gt': '>', 'ge': '≥', 'lt': '<', 'le': '≤'}[o['op']]
        pts = '，'.join(f'{sym}{_fmt(r["threshold"], o["unit"], currency)}：{r["passed_count"]} 家' for r in o['rows'])
        lines.append(f'{rid} {o["year"]} 年{o["zh_name"]}门槛扫描（{o["eligible_n"]} 家可计算）：{pts}')
    elif op == 'coverage':
        per = '，'.join(f'{p["year"]} 年 {p["available_n"]}/{o["n_companies"]}' for p in o['per_year'])
        lines.append(f'{rid} {o["zh_name"]}数据覆盖：{o["available_cells"]}/{o["total_cells"]} 个公司年份可计算（{per}）')
        if o.get('as_of'):
            lines.append(f'{rid} 年度可用性按 {o["as_of"]} 截止日过滤；披露日未知或尚未披露不视为可用')
        if o.get('disclosure'):
            from .disclosure import STATUS_ZH
            counts = o['disclosure']['by_status']
            lines.append(f'{rid} 披露状态：' + '，'.join(f'{STATUS_ZH[k]} {v} 项' for k, v in counts.items()) +
                         f'；多版本待核 {o["disclosure"]["multi_version_n"]} 项，修订申报待核 {o["disclosure"]["restatement_pending_n"]} 项，'
                         f'数值重述 {o["disclosure"]["restated_n"]} 项')
    elif op == 'diff_results':
        parts = [f'{i["label"]} {float(Fraction(i["delta"]["fraction"])):+.4g}' for i in o['items'] if i.get('delta')]
        lines.append(f'{rid} {o["target"]} 相对 {o["base"]}：' + ('，'.join(parts[:8]) or '无可比项'))
    return lines


# ================================================================ 局限说明（程序生成）

_LIMIT_TEMPLATES = {
    'single_point': '只有一个时间点：{message}',
    'small_sample': '样本量小：{message}，统计结论应谨慎',
    'high_missing': '数据缺失较多：{message}',
    'target_missing': '目标数据缺失：{message}',
    'inconclusive': '分组差异不显著：{message}，不能据此认为两组不同',
    'empty_result': '筛选结果为空：{message}',
    'sign_change': '变化率不可用：{message}',
    'order_sensitive': '归因对顺序敏感：{message}',
    'fiscal_misaligned': '财年错位：{message}',
    'low_base': '低基数：{message}',
    'sample_changed': '样本构成变化：{message}',
    'standard_switch': '会计准则切换：{message}',
    'mixed_standards': '会计准则不同：{message}',
}


def build_limitations(record: dict) -> list[dict[str, Any]]:
    """根据最终结果的充分性信号生成局限说明；被兜底步骤补上的信号注明“已补参照”。"""
    out: list[dict[str, Any]] = []
    results = record.get('results') or []
    # 同一公司同一指标：有 ≥2 个可用年份的 series → 单点已被补上往年参照
    multi: dict[tuple[str, str], str] = {}
    for r in results:
        if r['op'] == 'series':
            for m in r['output']['metrics']:
                if m['available_n'] >= 2:
                    multi.setdefault((r['output']['company'], m['metric_id']), r['result_id'])
    seen: set[str] = set()
    by_text: dict[str, dict[str, Any]] = {}
    for res in results:
        for s in res['signals']:
            key = f'{res["result_id"]}:{s["code"]}:{s.get("metric", "")}'
            if key in seen:
                continue
            seen.add(key)
            text = _LIMIT_TEMPLATES.get(s['code'], '{message}').format(message=s['message'])
            dup = by_text.get(f'{s["code"]}|{text}')
            if dup is not None and s['code'] != 'single_point':
                # 同一局限出现在多个结果中：合并为一条，列出全部结果编号
                dup.setdefault('also', []).append(res['result_id'])
                continue
            item = {'result_id': res['result_id'], 'code': s['code'], 'text': text}
            by = multi.get((res['output'].get('company'), s.get('metric'))) if s['code'] == 'single_point' else None
            if by:
                item['addressed'] = True
                item['addressed_by'] = by
                item['text'] += f'（已由 {by} 补充往年参照）'
            out.append(item)
            by_text[f'{s["code"]}|{text}'] = item
    for h in record.get('hypotheses') or []:
        if h.get('status') in ('insufficient', 'out_of_scope'):
            txt = f'假设 {h["id"]}“{h["text"]}”{HYP_STATUS_ZH[h["status"]]}'
            if h.get('note'):
                txt += f'：{h["note"]}'
            if h.get('next_step'):
                txt += f'；下一步：{h["next_step"]}'
            out.append({'result_id': None, 'code': 'hypothesis_open', 'text': txt})
    return out


# ================================================================ 兜底：自动补参照

def guard_steps(record: dict, panel: Panel) -> list[dict[str, Any]]:
    """单点结果自动补往年与同业参照（不消耗模型预算）。"""
    steps = record['steps']
    existing = {_canon({'op': s['op'], 'args': s['args']}) for s in steps}
    have_series: dict[tuple[str, str], set[int]] = {}
    have_cross: set[tuple[str, int]] = set()
    for s in steps:
        if 'period' in s['args']:
            continue  # 期间步骤（季度、变化率）不自动补年度参照
        if s['op'] == 'series':
            for m in s['args']['metrics']:
                have_series.setdefault((s['args']['company'], canonical_metric_id(m)), set()).update(s['args']['years'])
        if s['op'] == 'cross_section':
            have_cross.add((canonical_metric_id(s['args']['metric']), s['args']['year']))
    template = record['template']
    adds: list[dict[str, Any]] = []
    for res in record.get('results') or []:
        if res['op'] != 'series' or 'period' in res['args']:
            continue
        code = res['args']['company']
        for sig in res['signals']:
            if sig['code'] != 'single_point':
                continue
            mid = sig.get('metric')
            if not mid:
                continue
            years_req = res['args']['years']
            pts = next((m['points'] for m in res['output']['metrics'] if m['metric_id'] == mid), [])
            have = [p['year'] for p in pts if p['value'] is not None]
            last = have[-1] if have else max(years_req)  # 唯一可用的年份
            hist = [y for y in panel.years if y <= last and panel.has_year(code, y)]
            covers = f'{res["result_id"]}:single_point:{mid}'
            if len(have_series.get((code, mid), set())) < 2 and len(hist) >= 2:
                args = {'company': code, 'metrics': [mid], 'years': hist}
                adds.append({'op': 'series', 'args': args, 'covers': covers,
                             'reason': f'{res["result_id"]} 只有一个时间点，补充 {hist[0]}–{hist[-1]} 年往年数据作参照'})
                have_series[(code, mid)] = set(hist)
            ind = panel.industry(code, last)
            if (mid, last) not in have_cross and ind and _sem.applicability(mid, template)['ok']:
                args = {'metric': mid, 'year': last, 'peers': ind, 'target': code}
                adds.append({'op': 'cross_section', 'args': args, 'covers': covers,
                             'reason': f'{res["result_id"]} 只有一个时间点，补充 {last} 年同业分布作参照'})
                have_cross.add((mid, last))
    return [a for a in adds if _canon({'op': a['op'], 'args': a['args']}) not in existing]


# ================================================================ 问题理解

def rule_confidence(candidate: dict) -> str:
    """规则解析置信度：只有全部要素明确（无默认补全）才算 high，才可走快速通道。"""
    st = candidate.get('status')
    if st == 'executable' and not (candidate.get('explanation') or {}).get('defaults_used'):
        return 'high'
    if st in ('executable', 'executable_with_defaults'):
        return 'medium'
    return 'low'


def _rule_reference_steps(plan: dict, panel: Panel, template: str) -> list[dict[str, Any]]:
    """规则通道的研究计划：在原任务之外，按任务类型补自身历史或同业参照。"""
    task = plan['task']
    year = int(plan['year'])
    extra: list[dict[str, Any]] = []
    code = plan.get('company_code')
    years_all = [y for y in panel.years if code is None or panel.has_year(code, y)]
    if task == 'company_lookup':
        metrics = [canonical_metric_id(m) for m in plan['metrics']]
        req_years = list(plan.get('years') or [year])
        if len(req_years) == 1:
            hist = [y for y in years_all if y <= req_years[0]]
            if len(hist) >= 2:
                extra.append({'op': 'series', 'args': {'company': code, 'metrics': metrics, 'years': hist},
                              'reason': '单年问题：补充往年数据，看自身变化', 'sub_question': 'Q2'})
        ind = panel.industry(code, max(req_years))
        for m in metrics[:2]:
            if INDICATOR_DICTIONARY[m].get('kind') != 'raw' and ind:
                extra.append({'op': 'cross_section', 'args': {'metric': m, 'year': max(req_years), 'peers': ind, 'target': code},
                              'reason': f'补充同业参照：{get_metric(m)["zh_name"]}在同业中的位置', 'sub_question': 'Q3'})
    elif task == 'peer_compare':
        hist = [y for y in years_all if y <= year]
        if len(hist) >= 2:
            extra.append({'op': 'series', 'args': {'company': code, 'metrics': [canonical_metric_id(plan['metric'])], 'years': hist},
                          'reason': '补充目标公司往年数值，看排名背后的自身变化', 'sub_question': 'Q2'})
    elif task == 'dupont':
        ms = [m for m in ('roe', 'net_margin', 'asset_turnover', 'debt_to_assets') if _sem.applicability(m, template)['ok']]
        hist = [y for y in years_all if y <= year]
        extra.append({'op': 'series', 'args': {'company': code, 'metrics': ms, 'years': hist},
                      'reason': '补充 ROE 及其驱动因素的多年走势', 'sub_question': 'Q2'})
        extra.append({'op': 'decompose', 'args': {'company': code, 'kind': 'profit', 'year': year,
                                                  'base_year': int(plan.get('base_year') or year - 1)},
                      'reason': '净利润变化来自营收还是净利率', 'sub_question': 'Q2'})
    return extra


_RULE_SUBQ = {
    'company_lookup': [('Q1', '所问指标的数值'), ('Q2', '与自身往年相比如何'), ('Q3', '在同业中处于什么位置')],
    'peer_compare': [('Q1', '在同业中的排名与分位'), ('Q2', '自身数值的多年变化')],
    'dupont': [('Q1', 'ROE 变化由哪个因素驱动'), ('Q2', '驱动因素的多年走势与利润来源')],
    'screen': [('Q1', '哪些公司满足条件')],
    'compare': [('Q1', '两组公司的后续表现是否不同')],
}


def rule_plan(candidate: dict, panel: Panel, template: str) -> dict[str, Any]:
    plan = candidate['plan']
    base = compile_task_plan(plan)
    steps = [{'op': s['op'], 'args': s['args'], 'reason': '对应问题本身', 'sub_question': 'Q1'} for s in base['steps']]
    steps += _rule_reference_steps(plan, panel, template)
    return {
        'intent': candidate.get('summary_zh') or '',
        'sub_questions': [{'id': q, 'text': t} for q, t in _RULE_SUBQ.get(plan['task'], [('Q1', '回答问题')])],
        'steps': steps,
        'defaults_used': list((candidate.get('explanation') or {}).get('defaults_used') or []),
    }


# ================================================================ 模型角色

_PLANNER_SYSTEM = """你是财报研究助手的研究规划模块。你的任务是把用户问题拆成子问题，并用受控操作集写出初步计划。你不计算任何数字，也不写结论。
只输出一个 JSON 对象：
{"status": "plan" | "clarify" | "reject",
 "intent": "一句话说明研究意图",
 "sub_questions": [{"id": "Q1", "text": "子问题", "why": "为什么要回答它"}],
 "steps": [{"op": "操作名", "args": {...}, "reason": "这一步回答什么、为什么需要", "sub_question": "Q1"}],
 "clarification": {"question": "...", "options": ["...", "..."]},
 "reject_reason": "..."}
规则：
1. 只能使用 op_catalog 中的操作；参数必须符合其 required/optional 定义；定义里的类型名（如 group_by、outcome、conditions、expr）怎么写，严格照 arg_shapes 的示例和说明。第 k 个步骤的结果编号为 Rk，后面的步骤可用 {"ref": "Rk"} 引用前面 peer_set 的名单或用 diff_results 比较两个结果。
2. 公司只能用 context.companies 中的 code；年份必须在 context.years 内；指标只能用 metrics 中 applicable=true 的 metric_id。
3. 好的研究要有参照：问单一年份时，同时看往年（series 或 trend）和同业位置（cross_section）；问“为什么/驱动因素”时用 decompose；问“哪些公司”时用 screen。
   问“利润增长、钱收回来了吗/利润质量”时用 cash_quality；问“比同行强在哪、能否持续”时用 peer_persistence；
   问 2–5 家指定公司之间的比较时用 company_compare，只比较这些公司，不要换成全行业排名；没写年份时用共同有数据的最近一年并在 intent 中说明。
   问“A 的 ROE 为什么比 B 高”时用 dupont_gap（company=A，base_company=B）；问“两个指标有没有关系、目标公司在哪个象限”时用 metric_pair（只描述分布，不下相关或因果结论）；
   问“门槛定多少合适 / 换个门槛剩几家”时用 threshold_sweep；数据缺得多、需要先看哪些公司哪些年份有数时用 coverage。
   如果给了 topic_hint（程序识别出的研究专题和参考步骤），可以采用、删减或补充，但要保留其核心步骤。
4. 每个步骤必须写 reason；不要重复相同的步骤；总步数不超过 budget.op_steps。
5. 需要上一年数据的指标（如 ROE、ROA、增速、周转天数、杜邦拆解）在 first_computable_year 之前无法计算；trend 的 start_year、decompose 的 base_year 也要不早于该年。
6. peers 只能写行业名称或 {"ref": "Rk"}（引用 peer_set 结果）；diff_results 的 base/target 必须是 {"ref": "Rk"}。
7. 问题有实质歧义（如口径不明、公司不唯一）时 status="clarify"；请求预测、估值、投资建议或超出财报数据范围时 status="reject"。
8. 你看不到任何数据数值，禁止在 intent、reason 中写出具体数字结论。
9. 问“为什么/靠什么/原因”时，把每个候选解释写成假设（hypotheses，格式见 method_guides.hypothesis_schema）：
   每个假设至少一个支持检验（role=support）和一个可能推翻它的反证检验（role=refute），检验只能用 check_kinds 中的类型；
   “先确认现象是否真的发生”写成 premise=true 的前提假设；需要财报以外证据的解释（售价、销量、市场份额、政策等）写成 scope=out_of_data，
   并用 forbidden_claims 登记在没有证据时不能断言的说法。程序会自动补上检验所需的步骤、判定每个假设的状态，你不要写状态。
   method_guides 给出各类问题的方法、常见误区和停止条件，按问题选用，不必每题照搬。
10. 季度、滚动四季、同比/环比增速、指定截止日的问题，用 series / company_compare / cross_section / trend 的 period 和 transform 参数（见 period_contract），
   不要用年份参数凑。context.quarters 列出有季度数据的公司和财季；没有季度数据时不要用 frequency=quarter，status="clarify" 说明只能按年度查询。
   “最近 N 个季度”用 range={type: latest, count: N}，程序按共同报告日历取，缺值留空，不要为每家公司各取最近一期。
   “同比增速”是 transform={type: growth_rate, comparison: yoy}；“环比”是 previous；“增减额/差额”用 difference；比率指标（毛利率、净利率等）只能用 difference。
   流量（营收、利润、现金流）季度口径用 basis=single（单季）、ttm（滚动四季）或 ytd（年初至今）；资产、负债只能取季末值（basis 省略）。
11. 给了 previous_plan 时这是追问：在上一轮已确认的步骤上只改用户这次要求改变的条件（如“换成滚动四季”只改 period.basis，
   “再加上通用”只在公司列表里加一家，“切回年度”把 frequency 改为 annual），其余公司、指标、期间范围和变换原样保留，用同一个操作。
   杜邦分解的 chain_order 只能是 net_profit_margin_parent、asset_turnover、equity_multiplier 三个英文因子 ID 的排列，不得使用中文名称或对象；
   用户要求反向替代时用 ["equity_multiplier", "asset_turnover", "net_profit_margin_parent"]，并与原顺序结果做 diff_results。
12. 问“谁更稳定、波动更小”时：目前没有已注册的稳定性统计方法，照常取逐期数值（如逐季同比增速），在 sub_questions 里注明只能展示
   逐期数值和可比较的范围、不能判断谁更稳定。“截至某日能看到什么”用 period.as_of，不要改用更早的期间范围。
   同问上半年累计与第二季度单季，生成两个同年 Q2 步骤，basis 分别为 ytd 和 single。现金流与利润要按相同期间比较，归母净利润不能替代净利润。
   切回年报对照排名时分别用原季度与同年年度 cross_section，并说明有效样本差异。多种期间有歧义先澄清。
   context.quarters.coverage 给出每家公司各字段可算的单季期数和滚动四季期数，据此判断可比较的范围。
13. 能力发现：capability_map 按主题列出可用指标、分解方法与图表。decompose 的 kind 必须与问题匹配——
   现金转换周期/回款存货付款谁拖慢现金周转用 ccc；ROE 变化用 dupont；ROA 变化用 roa_two_factor；毛利额变化用 gross_profit_change；
   自由现金流变化用 fcf_change；净营运资本变化用 nwc_change；费用变化贡献用 expense_change；资产增长结构用 asset_growth_structure；
   借款净额变化用 net_borrowings_change；存货/应收周转天数变化用 inventory_days_change/ar_days_change；研发投入变化用 rd_change；
   费用结构快照用 expense_structure（不需要 base_year）。禁止把分解问题写成 expense_structure 来凑数。
14. 需要完整公式、字段依赖、操作参数或图表输入约束时，先输出 {"status": "lookup", "lookup_catalog": {"metric_ids": [...], "ops": [...], "views": [...]}} 补查；
   程序返回只读目录后你再给计划。补查不是研究步骤、不生成结果编号，每项研究最多补查一轮，列表最多 12 个 ID。"""

_REVIEWER_SYSTEM = """你是财报研究助手的研究审视模块。你会看到用户问题、子问题、已执行步骤的结果摘要（由程序计算）和充分性信号。
请判断现有结果是否足以回答各个子问题，并决定下一步。只输出一个 JSON 对象：
{"action": "add_steps" | "finish" | "clarify",
 "reason": "为什么这样决定（引用结果编号，如 R2）",
 "steps": [{"op": "...", "args": {...}, "reason": "...", "sub_question": "Q1"}],
 "clarification": {"question": "...", "options": ["..."]}}
规则：
1. 只有确有必要才追加步骤：补参照（往年、同业、规模相近公司）、往下拆（decompose）、比较两个结果（diff_results）。新步骤编号从 next_result_id 开始顺延，可引用已有结果编号。
2. 出现 single_point（只有一个时间点）、target_missing、small_sample 等信号时，优先补参照；无法补时选择 finish，程序会把局限写入说明。
3. 步骤参数里类型名的写法照 arg_shapes。不得重复已执行的步骤；追加步数不得超过 remaining_budget.op_steps。
4. 不要写结论，不要写出新的数字；数字只能来自结果摘要。
5. hypotheses 是程序判定的假设状态（支持/矛盾/证据不足/超出数据范围）。证据不足时优先补能检验它的步骤；
   可以在输出中加 "hypotheses": [...] 提出新的假设（格式同规划阶段），程序会补检验步骤并判定，不要自己写状态。"""


def _context_for_model(question: str, panel: Panel, template: str, currency: str, budget: dict) -> dict[str, Any]:
    metrics = []
    for mid, sem in _sem.SEMANTICS.items():
        entry = INDICATOR_DICTIONARY[mid]
        avail = all(panel.field_has_data(d) for d in entry.get('depends_on') or [mid])
        first = panel.years[0] - min(sem['window_offsets'] or [0])
        metrics.append({'metric_id': mid, 'zh_name': sem['zh_name'], 'unit': sem['unit'], 'dimension': sem['dimension'],
                        'direction': sem['direction'], 'applicable': tmpl_ok(mid, template) and avail,
                        'first_computable_year': first,
                        **({'colloquial': sem['colloquial']} if sem['colloquial'] else {})})
    latest = panel.years[-1]
    return {
        'question': question,
        'context': {
            'years': panel.years,
            'industries': panel.industries(latest),
            'statement_template': template,
            'currency': currency,
            'companies': [{'code': c, 'name': panel.name(c), 'industry': panel.industry(c, latest),
                           **({'currency': panel.currencies.get(c)} if panel.currencies else {})} for c in panel.codes],
            **({'currency_rule': '跨市场数据集：金额按各公司原币保存，未做汇率换算。不同币种公司之间不能比较、排序或筛选金额'
                                 '（营收、利润、资产等），只能比较比率、利润率和增速；同一币种的公司之间可以比较金额。'}
               if panel.currencies else {}),
        },
        'metrics': metrics,
        'op_catalog': op_catalog()['ops'],
        'arg_shapes': ARG_SHAPES,
        'period_contract': op_catalog()['period_contract'],
        # G5-2R4：紧凑能力目录（主题 → 指标 + 方法 + 图表），不含公式（公式走按需补查）
        'capability_map': compact_capability_catalog(),
        'quarters': _quarter_context(panel),
        **guide_catalog(),
        'budget': budget,
    }


def _quarter_context(panel: Panel) -> dict[str, Any] | None:
    """有季度数据时告诉模型：哪些公司、哪些财年有季度披露，哪些指标能按季度算。"""
    if not panel.quarter_data:
        return None
    from .period_store import MARKET_NOTE
    from .period_values import quarter_metrics
    man = panel.quarter_manifest or {}
    out = {'companies': {c: sorted(ys) for c, ys in panel.quarter_data.items()},
           'metrics': quarter_metrics(),
           'note': man.get('note') or MARKET_NOTE['us']}
    if man.get('currency'):
        out['currency'] = man['currency']
    if man.get('coverage'):  # 每家公司各字段可算的单季和滚动四季期数，供规划时判断可比较的范围
        from .period_values import metric_plan
        available = {f for d in man['coverage']['companies'].values() for f, v in d['fields'].items()
                     if v['single_computable']}
        out['metrics'] = [m for m in out['metrics'] if set(metric_plan(m)[1]) <= available]
        out['coverage'] = {c: {f: [v['single_computable'], v['ttm_computable']] for f, v in d['fields'].items()}
                           for c, d in man['coverage']['companies'].items()}
    return out


def tmpl_ok(mid: str, template: str) -> bool:
    return _sem.applicability(mid, template)['ok']


_REF_RE = re.compile(r'R\d{1,2}')


def _clean_model_steps(raw_steps: Any) -> tuple[list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    out: list[dict[str, Any]] = []
    if not isinstance(raw_steps, list):
        return [], ['模型未给出步骤列表']
    for i, s in enumerate(raw_steps):
        if not isinstance(s, dict) or not isinstance(s.get('op'), str) or s['op'] not in OP_SPECS or not isinstance(s.get('args'), dict):
            notes.append(f'第 {i + 1} 个步骤格式不合法，已拒绝')
            continue
        if OP_SPECS[s['op']].get('legacy'):  # B4-R7：新计划不得生成旧版操作（只用于复算旧研究）
            notes.append(f'第 {i + 1} 个步骤用了旧版操作 {s["op"]}，已拒绝；季度请用 series / company_compare 的 period 参数')
            continue
        reason = s.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            notes.append(f'第 {i + 1} 个步骤（{s.get("op")}）没有写理由，已拒绝')
            continue
        args = deepcopy(s['args'])
        for key in ('peers', 'base', 'target'):
            v = args.get(key)
            if isinstance(v, str) and _REF_RE.fullmatch(v.strip()) and not (key == 'target' and s['op'] != 'diff_results'):
                args[key] = {'ref': v.strip()}
                notes.append(f'第 {i + 1} 个步骤的 {key}="{v}" 已规范为引用 {{"ref": "{v.strip()}"}}')
        out.append({'op': s['op'], 'args': args, 'reason': reason.strip()[:200],
                    'sub_question': s.get('sub_question') if isinstance(s.get('sub_question'), str) else None})
    return out, notes


# ================================================================ 研究记录与执行

class ResearchError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _program_of(steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {'steps': [{'id': f'R{i + 1}', 'op': s['op'], 'args': s['args'], 'reason': s.get('reason')} for i, s in enumerate(steps)]}


def _try_append(record: dict, new_steps: list[dict[str, Any]], panel: Panel, actor: str, round_no: int) -> tuple[list[dict], list[str]]:
    """去重、预算截断、整体校验后追加步骤；返回 (已接受的步骤, 说明)。"""
    notes: list[str] = []
    existing = {_canon({'op': s['op'], 'args': s['args']}) for s in record['steps']}
    accepted: list[dict[str, Any]] = []
    for s in new_steps:
        key = _canon({'op': s['op'], 'args': s['args']})
        if key in existing:
            notes.append(f'与已执行步骤相同，不重复执行：{s["op"]}')
            continue
        if len(record['steps']) + len(accepted) >= record['budget']['op_steps']:
            notes.append(f'操作步数已达预算上限 {record["budget"]["op_steps"]}，其余步骤未执行')
            record['unfinished'].append(f'{actor} 提出的步骤因预算不足未执行：{s.get("reason") or s["op"]}')
            break
        candidate = {**s, 'actor': actor, 'round': round_no}
        errors = validate_program(_program_of(record['steps'] + accepted + [candidate]), panel, template=record['template'])
        mine = [e for e in errors if e.get('step') == f'R{len(record["steps"]) + len(accepted) + 1}']
        if errors and not mine:
            raise OpsValidationError(errors)
        if mine:
            notes.append(f'{s["op"]} 未通过校验，已拒绝：' + '；'.join(e['message'] for e in mine))
            continue
        existing.add(key)
        accepted.append(candidate)
    record['steps'].extend(accepted)
    return accepted, notes


def _execute(record: dict, panel: Panel) -> None:
    old_count = len(record['results'])
    res = run_program(_program_of(record['steps']), panel, template=record['template'],
                      progress=current.get(), prior=getattr(panel, 'prior_results', None))
    if len(res['results']) < old_count:
        checkpoint()
    if record.get('parent_run_id'):
        record['reused'] = res.get('reused', [])
    record['program_run'] = {k: res[k] for k in ('ops_version', 'dataset', 'template', 'program', 'program_digest', 'currencies')
                             if k in res}
    record['results'] = res['results']
    for r in record['results']:
        r['summary'] = summarize_result(r, record['currency'])
    checkpoint()


def _execute_added(record: dict, panel: Panel, base: int, who: str) -> bool:
    """G3-4：执行补充步骤（审视追加、兜底参照、假设检验）；补充步骤运行失败时保留主结果。

    base 为补充前的步骤数。失败时逐步重试找出第一个出错的补充步骤，它和其后的补充步骤
    （后面的步骤可能引用它）一并撤下，已有结果按撤下后的程序重算，并写明未完成的原因。返回是否全部执行。"""
    try:
        _execute(record, panel)
        return True
    except Cancelled:
        raise
    except Exception as first:  # noqa: BLE001 - 补充步骤的任何运行错误都不能拖垮主结果
        if base <= 0:
            raise
        added = record['steps'][base:]
        keep = base
        err: Exception = first
        for i in range(1, len(added) + 1):
            record['steps'] = record['steps'][:base] + added[:i]
            try:
                _execute(record, panel)
                keep = base + i
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                err = exc
                break
        dropped = added[keep - base:]
        record['steps'] = record['steps'][:base] + added[:keep - base]
        _execute(record, panel)
        record['guards'] = [g for g in record.get('guards') or [] if int(g['step'][1:]) <= len(record['steps'])]
        msg = str(err).strip() or type(err).__name__
        for st in dropped:
            record['unfinished'].append(f'{who}补充的“{st.get("reason") or st["op"]}”运行失败，已撤下并保留主结果：{msg[:200]}')
        record['actions'].append({'actor': 'program', 'action': 'drop_failed_steps', 'round': record['round'], 'at': _now(),
                                  'reason': f'{len(dropped)} 个补充步骤运行失败，已撤下，主结果不受影响',
                                  'steps': [f'R{base + (keep - base) + j + 1}' for j in range(len(dropped))]})
        return False


def _apply_guards(record: dict, panel: Panel) -> None:
    adds = guard_steps(record, panel)
    if not adds:
        return
    ok_adds = []
    for a in adds:  # B7 审阅 05：自动补的参照也须通过同样的校验（如跨币种的同业金额分布），不通过就跳过并说明
        trial = record['steps'] + [{**x, 'sub_question': None} for x in ok_adds] + [{**a, 'sub_question': None}]
        errs = [e for e in validate_program(_program_of(trial), panel, template=record['template'])
                if e.get('step') == f'R{len(trial)}']
        if errs:
            what = '同业参照' if a['op'] == 'cross_section' else '往年参照'
            record['unfinished'].append(f'未补{what}：{errs[0]["message"]}')
            continue
        ok_adds.append(a)
    adds = ok_adds
    room = record['budget']['op_steps'] - len(record['steps'])
    use, skipped = adds[:max(0, room)], adds[max(0, room):]
    base = len(record['steps'])
    for a in use:
        covers = a.pop('covers')
        record['steps'].append({**a, 'actor': 'guard', 'round': record['round'], 'sub_question': None})
        record['guards'].append({'step': f'R{len(record["steps"])}', 'covers': covers, 'reason': a['reason']})
    for a in skipped:
        record['unfinished'].append(f'兜底参照因预算不足未补：{a["reason"]}')
    if use:
        record['actions'].append({'actor': 'guard', 'action': 'add_reference', 'round': record['round'], 'at': _now(),
                                  'reason': '出现“只有一个时间点”信号，程序自动补往年与同业参照',
                                  'steps': [g['step'] for g in record['guards'][-len(use):]]})
        _execute_added(record, panel, base, '程序')


def _check_hypotheses(record: dict, panel: Panel) -> None:
    """G2-4：补上假设检验所需而尚未执行的步骤（计入预算），再由程序判定每个假设的状态。"""
    hyps = record.get('hypotheses') or []
    if not hyps:
        return
    adds = required_steps(hyps, record['steps'], panel)
    if adds:
        room = record['budget']['op_steps'] - len(record['steps'])
        use, skipped = adds[:max(0, room)], adds[max(0, room):]
        if use:
            base = len(record['steps'])
            accepted, _ = _try_append(record, [{k: v for k, v in a.items()} for a in use], panel, 'hypothesis', record['round'])
            if accepted:
                record['actions'].append({'actor': 'program', 'action': 'add_checks', 'round': record['round'], 'at': _now(),
                                          'reason': '为检验假设补充所需的分析',
                                          'steps': [f'R{record["steps"].index(a) + 1}' for a in accepted]})
                _execute_added(record, panel, base, '假设检验')
        for a in skipped:
            record['unfinished'].append(f'假设检验因预算不足未执行：{a["reason"]}')
    record['hypotheses'] = evaluate_hypotheses(hyps, record['results'], panel, record.get('currency') or 'CNY')


def _finish(record: dict, panel: Panel, status: str = 'done') -> None:
    checkpoint('检查往年和同行参照')
    _apply_guards(record, panel)
    checkpoint('核对研究假设')
    _check_hypotheses(record, panel)
    checkpoint('关联年报原文')
    if record.get('version') == RESEARCH_VERSION:
        from .filing_evidence import VERSION, collect
        record['filing_evidence'] = {'version': VERSION, 'reports': collect(record['results'], panel)}
    record['limitations'] = build_limitations(record)
    record['status'] = status
    record['pending'] = None
    record['actions'].append({'actor': 'program', 'action': 'finish', 'round': record['round'], 'at': _now(),
                              'reason': {'done': '研究结束', 'budget_exhausted': '预算用尽，给出部分结果与未完成说明'}.get(status, status)})


class ResearchEngine:
    """一次研究的状态机：plan → (confirm) → execute → review → … → done。"""

    def __init__(self, panel: Panel, *, template: str, currency: str, client: LLMClient | None):
        self.panel = panel
        self.template = _sem.normalize_template(template)
        self.currency = currency
        self.client = client

    # -- 模型调用（计入预算并记入研究记录）
    def gateway(self, record: dict) -> ModelGateway | None:
        return ModelGateway(self.client, record) if self.client is not None else None

    def _reserve(self, record: dict) -> int:
        """为结论撰写预留的模型调用次数：授权不少于 5 次时预留 2 次（撰写 + 重写被拒条目一次），
        不少于 2 次时预留 1 次，否则不预留。"""
        n = record['budget']['model_calls']
        return 2 if n >= 5 else 1 if n >= 2 else 0

    def _call_model(self, record: dict, system: str, payload: dict, prompt_version: str, role: str = 'planner') -> dict:
        gw = self.gateway(record)
        assert gw is not None
        try:
            return gw.call(role, system, payload, prompt_version, reserve=self._reserve(record))
        except ModelBudgetExceeded as exc:
            raise ResearchError('budget_exhausted', str(exc)) from exc

    def new_record(self, question: str, sample: str, mode: str, budget: dict | None) -> dict[str, Any]:
        if mode not in ('confirm', 'auto'):
            raise ResearchError('bad_mode', 'mode 只能是 confirm 或 auto')
        return {
            'run_id': 'RR_' + uuid.uuid4().hex[:12], 'version': RESEARCH_VERSION, 'ops_version': OPS_VERSION,
            'question': question, 'sample': sample, 'dataset': self.panel.dataset_sha256,
            'template': self.template, 'currency': self.currency, 'mode': mode,
            'budget': normalize_budget(budget), 'usage': empty_usage(),
            'status': 'new', 'revision': 0, 'round': 0, 'understanding': None,
            # G5-1：提示策略随研究固定（full / compact_review），旧记录恢复按已保存计划复算。
            'prompt_strategy': os.getenv('FINANCE_LAB_PROMPT_STRATEGY', 'full'),
            'sub_questions': [], 'steps': [], 'results': [], 'guards': [], 'actions': [],
            'pending': None, 'limitations': [], 'unfinished': [], 'model_calls': [], 'hypotheses': [],
            'created_at': _now(), 'updated_at': _now(),
        }

    # -- 1. 问题理解与规划
    def plan(self, record: dict, context: dict) -> dict:
        q = record['question']
        oob = _detect_out_of_bounds(_normalize_text(q))
        if oob is not None:
            record.update(status='rejected', understanding={'source': 'guard', 'reason': oob['reason']})
            return record
        if self.client is None:
            # 未配置模型：季度问法由规则兜底（生成带 period 的通用操作）
            from .quarter_research import plan as quarter_plan
            planned = quarter_plan(self, record)
            if planned is not None:
                return planned
        topic = detect_topic(q, self.panel, self.template)
        if topic is not None and self.client is None:
            return self._apply_topic(record, topic)
        topic_plan = topic['plan'] if topic and topic['status'] == 'plan' else None
        rule = interpret_question(q, {**context, 'statement_template': self.template})
        conf = rule_confidence(rule)
        record['understanding'] = {'rule_status': rule.get('status'), 'rule_confidence': conf,
                                   'rule_summary': rule.get('summary_zh')}
        # B4-R4：配置了模型时首问一律由模型理解，规则只作提示；未配置模型才走规则
        use_model = self.client is not None
        if not use_model and topic is not None:
            return self._apply_topic(record, topic)
        if not use_model:
            if rule.get('status') in ('executable', 'executable_with_defaults'):
                return self._accept_plan(record, rule_plan(rule, self.panel, self.template),
                                         source='rule_fast_path' if conf == 'high' else 'rule_only')
            record['status'] = {'clarify': 'needs_clarification', 'missing_data': 'missing_data', 'rejected': 'rejected'}.get(
                rule.get('status'), 'needs_model')
            if (rule.get('clarification') or {}).get('kind') == 'unrecognized_question':
                record['status'] = 'needs_model'
            record['understanding'].update(source='rule', clarification=rule.get('clarification'), missing=rule.get('missing'),
                                           reason=rule.get('summary_zh'))
            if record['status'] == 'needs_model':
                record['understanding']['reason'] = '内置规则没能理解这个问题。请在“模型设置”里配置模型后重试，或换成示例中的问法。'
            return record
        payload = _context_for_model(q, self.panel, self.template, self.currency, record['budget'])
        if context.get('previous'):
            payload['previous_plan'] = context['previous']
        if conf in ('high', 'medium') and not context.get('previous'):
            payload['rule_hint'] = {'summary': rule.get('summary_zh'), 'defaults_used': (rule.get('explanation') or {}).get('defaults_used')}
        if topic is not None:
            record['understanding']['topic'] = topic['topic']
            payload['topic_hint'] = {'topic': topic['topic'], 'status': topic['status'],
                                     **({'intent': topic_plan['intent'], 'defaults_used': topic_plan['defaults_used'],
                                         'suggested_steps': [{k: st[k] for k in ('op', 'args', 'reason')} for st in topic_plan['steps']]}
                                        if topic_plan else {'reason': topic.get('reason')})}
        try:
            parsed = self._call_model(record, _PLANNER_SYSTEM, payload, PLANNER_PROMPT_VERSION)
            # G5-2R4 E4：按需补查（只读目录，不计研究步骤、不生成 R 编号；最多一轮；再次请求按实际发送扣额）
            if isinstance(parsed, dict) and (parsed.get('status') == 'lookup' or parsed.get('lookup_catalog')) \
                    and not record.get('catalog_lookup_done'):
                req = parsed.get('lookup_catalog') or {}
                record['catalog_lookup_done'] = True
                try:
                    found = lookup_catalog(metric_ids=req.get('metric_ids'), ops=req.get('ops'), views=req.get('views'))
                    record['actions'].append({'actor': 'model', 'action': 'lookup_catalog', 'round': 0, 'at': _now(),
                                              'reason': '按需补查指标/操作定义（只读目录，不是研究步骤）',
                                              'notes': [f"指标 {len(found.get('metrics') or {})} 项、操作 {len(found.get('ops') or {})} 项、视图 {len(found.get('views') or {})} 项"]})
                    payload['catalog_lookup_result'] = found
                except ValueError as exc:
                    payload['catalog_lookup_error'] = str(exc)
                parsed = self._call_model(record, _PLANNER_SYSTEM, payload, PLANNER_PROMPT_VERSION)
            plan, status, notes = self._model_plan(parsed)
            if status == 'failed' and self.gateway(record).remaining() > self._reserve(record):
                # 校验失败时带着逐条原因重试一次
                payload['validation_feedback'] = notes
                parsed = self._call_model(record, _PLANNER_SYSTEM, payload, PLANNER_PROMPT_VERSION)
                plan, status, notes = self._model_plan(parsed)
        except LLMServiceError as exc:
            # 已配置模型但调用失败：保留问题，提示重试，不静默改用规则（B4-R4）
            record.update(status='failed')
            record['understanding'].update(source='model', model_error=str(exc),
                                           reason=f'模型服务不可用：{str(exc).rstrip("。")}。问题已保留，请稍后重试；'
                                                  '如需离线回答，可在“模型设置”里关闭模型后用内置规则。')
            return record
        if plan is None:
            record['status'] = status
            pd = parsed if isinstance(parsed, dict) else {}
            reason = pd.get('reject_reason') if status == 'rejected' else None
            if status == 'failed':
                reason = '模型给出的研究计划未通过校验：' + '；'.join(notes[:5])
            record['understanding'].update(source='model', reason=reason, clarification=pd.get('clarification'), errors=notes)
            return record
        if notes:
            record['understanding']['model_notes'] = notes
        return self._accept_plan(record, plan, source='model')

    def _apply_topic(self, record: dict, topic: dict) -> dict:
        """G2-3：研究专题与多公司对比的规则通道。"""
        record['understanding'] = {'source': 'rule_topic', 'topic': topic['topic'], 'topic_status': topic['status']}
        if topic['status'] == 'plan':
            return self._accept_plan(record, topic['plan'], source='rule_topic')
        record['status'] = {'clarify': 'needs_clarification', 'missing_data': 'missing_data', 'reject': 'rejected'}[topic['status']]
        record['understanding'].update(reason=topic.get('reason'), clarification=topic.get('clarification'))
        return record

    def _model_plan(self, parsed: Any) -> tuple[dict | None, str, list[str]]:
        if not isinstance(parsed, dict):
            return None, 'failed', ['模型输出不是 JSON 对象']
        st = parsed.get('status')
        if st == 'clarify':
            return None, 'needs_clarification', []
        if st == 'reject':
            return None, 'rejected', []
        steps, notes = _clean_model_steps(parsed.get('steps'))
        if not steps:
            return None, 'failed', [*notes, '模型没有给出可执行的步骤']
        errors = validate_program(_program_of(steps), self.panel, template=self.template)
        if errors:
            return None, 'failed', [f'{e.get("step") or ""} {e["message"]}'.strip() for e in errors]
        raw_subs = parsed.get('sub_questions')
        subs = [s for s in (raw_subs if isinstance(raw_subs, list) else []) if isinstance(s, dict) and isinstance(s.get('text'), str)]
        hyps, hnotes = validate_hypotheses(parsed.get('hypotheses'), self.panel, self.template)
        notes = notes + hnotes
        return {'intent': str(parsed.get('intent') or '')[:200], 'hypotheses': hyps,
                'sub_questions': [{'id': str(s.get('id') or f'Q{i + 1}'), 'text': s['text'][:120],
                                   **({'why': str(s['why'])[:160]} if s.get('why') else {})} for i, s in enumerate(subs)],
                'steps': steps, 'defaults_used': []}, 'ok', notes

    def _accept_plan(self, record: dict, plan: dict, *, source: str) -> dict:
        record['understanding'].update(source=source, intent=plan['intent'], defaults_used=plan.get('defaults_used') or [])
        record['sub_questions'] = plan['sub_questions']
        actor = 'model' if source == 'model' else 'rule'
        hyps = list(plan.get('hypotheses') or [])
        record['hypotheses'] = hyps
        plan_steps = list(plan['steps']) + required_steps(hyps, list(plan['steps']), self.panel)
        if len(plan_steps) > record['budget']['op_steps']:
            record['unfinished'].append(f'计划步骤超过预算 {record["budget"]["op_steps"]} 步，其余 {len(plan_steps) - record["budget"]["op_steps"]} 步未列入')
        steps = [{**s, 'actor': actor, 'round': 0} for s in plan_steps][: record['budget']['op_steps']]
        errors = validate_program(_program_of(steps), self.panel, template=self.template)
        own = len(plan['steps'])
        bad = {int(e['step'][1:]) - 1 for e in errors if str(e.get('step') or '').startswith('R')}
        if errors and bad and min(bad) >= own and all(e.get('step') for e in errors):
            # 程序按假设自动补的核对步骤未通过校验（如跨市场数据集里跨币种的金额排名）：跳过并写明，不让整个计划失败
            for i in sorted(bad):
                msg = next(e['message'] for e in errors if e['step'] == f'R{i + 1}')
                record['unfinished'].append(f'自动补充的核对未执行（{steps[i]["op"]}）：{msg}')
            steps = [st for i, st in enumerate(steps) if i not in bad]
            errors = validate_program(_program_of(steps), self.panel, template=self.template)
        if errors and all(e.get('code') == 'mixed_currency' for e in errors):
            # B7-6：问题本身要求跨币种比较金额（如跨市场数据集里“哪家营收最高”），拒绝并说明可改问什么
            record['status'] = 'rejected'
            record.setdefault('understanding', {}).update(reason=errors[0]['message'], errors=[e['message'] for e in errors])
            return record
        if errors:
            raise OpsValidationError(errors)
        record['pending'] = {'kind': 'plan', 'steps': steps}
        record['status'] = 'awaiting_confirmation'
        record['actions'].append({'actor': actor, 'action': 'plan', 'round': 0, 'at': _now(),
                                  'reason': plan['intent'] or '按问题拆解子问题并给出初步操作计划',
                                  'steps': [f'R{i + 1}' for i in range(len(steps))]})
        return record

    # -- 2. 确认后执行 + 审视循环
    def company_names(self) -> list[str]:
        return company_names(self.panel)

    def conclude(self, record: dict) -> dict:
        """研究结束后生成结论（事实层逐条核对 + 解读层），只生成一次。"""
        from .conclusion import write_conclusion

        if record['status'] in ('done', 'budget_exhausted') and not record.get('conclusion'):
            checkpoint('生成并核对结论')
            record['conclusion'] = write_conclusion(record, self.gateway(record), self.company_names())
            record['actions'].append({'actor': 'program', 'action': 'conclude', 'round': record['round'], 'at': _now(),
                                      'reason': f'生成结论：{len(record["conclusion"]["facts"])} 条事实、'
                                                f'{len(record["conclusion"]["interpretations"])} 条解读通过核对，'
                                                f'{len(record["conclusion"]["dropped"])} 条未通过已删去'})
        return record

    def confirm(self, record: dict) -> dict:
        return self.conclude(self._confirm(record))

    def _confirm(self, record: dict) -> dict:
        if record['status'] != 'awaiting_confirmation' or not record.get('pending'):
            raise ResearchError('not_pending', '当前没有待确认的计划')
        pend = record['pending']
        record['pending'] = None
        if pend['kind'] == 'resume_review':
            # G5-1 B4：追加预算后恢复审视——不执行新步骤，直接继续 _review_loop；
            # 已用额度沿用记录，不重跑已成功步骤。
            record['actions'].append({'actor': 'user', 'action': 'confirm', 'round': record['round'], 'at': _now(),
                                      'reason': '追加预算后继续审视'})
            return self._review_loop(record)
        if pend['kind'] == 'review':
            record['round'] += 1
        actor = pend['steps'][0].get('actor') or 'model'
        raw = [{k: v for k, v in s.items() if k not in ('actor', 'round')} for s in pend['steps']]
        base = len(record['steps'])
        accepted, notes = _try_append(record, raw, self.panel, actor, record['round'])
        record['actions'].append({'actor': 'user', 'action': 'confirm', 'round': record['round'], 'at': _now(),
                                  'reason': '用户确认执行', 'steps': [f'R{record["steps"].index(s) + 1}' for s in accepted],
                                  **({'notes': notes} if notes else {})})
        if pend['kind'] == 'review':
            _execute_added(record, self.panel, base, '模型')
        else:
            _execute(record, self.panel)
        if record['understanding'].get('source') == 'quarter':
            _finish(record, self.panel)
            return record
        return self._review_loop(record)

    def _review_loop(self, record: dict) -> dict:
        while True:
            if self.client is None:
                _finish(record, self.panel)
                return record
            rr = record['budget'].get('review_rounds')
            if rr is not None and record['round'] >= rr:
                _finish(record, self.panel)
                return record
            if self.gateway(record).remaining() <= self._reserve(record):
                record['unfinished'].append(f'模型调用预算已用完（为撰写结论预留 {self._reserve(record)} 次），未再审视是否需要补充分析')
                _finish(record, self.panel, 'budget_exhausted')
                return record
            payload = {
                'question': record['question'], 'sub_questions': record['sub_questions'],
                'results': [{'result_id': r['result_id'], 'op': r['op'], 'reason': r.get('reason'),
                             'summary': plain_effect_names(r['summary']), 'signals': [s['code'] for s in r['signals']]} for r in record['results']],
                'executed_steps': _program_of(record['steps'])['steps'],
                'next_result_id': f'R{len(record["steps"]) + 1}',
                'remaining_budget': {'op_steps': record['budget']['op_steps'] - len(record['steps']),
                                     'model_calls': self.gateway(record).remaining() - self._reserve(record) - 1},
                'op_catalog': op_signatures() if record.get('prompt_strategy') == 'compact_review' else op_catalog()['ops'],
                'arg_shapes': ARG_SHAPES,
            }
            if record.get('hypotheses'):
                record['hypotheses'] = evaluate_hypotheses(record['hypotheses'], record['results'], self.panel, self.currency)
                payload['hypotheses'] = [{'id': h['id'], 'text': h['text'], 'status': h['status'], 'note': h.get('note'),
                                          'supporting': [e['desc'] for e in h['supporting']],
                                          'contradicting': [e['desc'] for e in h['contradicting']]} for h in record['hypotheses']]
                payload.update(guide_catalog())
            try:
                parsed = self._call_model(record, _REVIEWER_SYSTEM, payload, REVIEWER_PROMPT_VERSION, role='reviewer')
            except LLMServiceError as exc:
                record['unfinished'].append(f'审视时模型服务不可用：{exc}')
                _finish(record, self.panel)
                return record
            action = parsed.get('action') if isinstance(parsed, dict) else None
            reason = str((parsed or {}).get('reason') or '').strip()[:300]
            if isinstance(parsed, dict) and parsed.get('hypotheses'):
                new_h, hnotes = validate_hypotheses(parsed['hypotheses'], self.panel, self.template)
                taken = {h['id'] for h in record['hypotheses']}
                for h in new_h:
                    if h['id'] in taken:
                        h['id'] = f'H{len(taken) + 1}'
                    h['premise'] = False
                    taken.add(h['id'])
                record['hypotheses'] = (record.get('hypotheses') or []) + new_h
                if new_h or hnotes:
                    record['actions'].append({'actor': 'model', 'action': 'add_hypotheses', 'round': record['round'], 'at': _now(),
                                              'reason': f'提出 {len(new_h)} 个新假设', **({'notes': hnotes} if hnotes else {})})
            if action not in ('add_steps', 'finish', 'clarify') or not reason:
                record['actions'].append({'actor': 'model', 'action': 'invalid', 'round': record['round'], 'at': _now(),
                                          'reason': '审视输出不合法（缺少动作或理由），按结束处理'})
                _finish(record, self.panel)
                return record
            if action == 'finish':
                record['actions'].append({'actor': 'model', 'action': 'finish', 'round': record['round'], 'at': _now(), 'reason': reason})
                _finish(record, self.panel)
                return record
            if action == 'clarify':
                record['actions'].append({'actor': 'model', 'action': 'clarify', 'round': record['round'], 'at': _now(),
                                          'reason': reason, 'clarification': parsed.get('clarification')})
                record['limitations'] = build_limitations(record)
                record['status'] = 'needs_clarification'
                return record
            steps, notes = _clean_model_steps(parsed.get('steps'))
            if not steps:
                record['actions'].append({'actor': 'model', 'action': 'add_steps', 'round': record['round'], 'at': _now(),
                                          'reason': reason, 'notes': notes + ['没有可执行的新步骤，按结束处理']})
                _finish(record, self.panel)
                return record
            proposal = [{**s, 'actor': 'model', 'round': record['round'] + 1} for s in steps]
            if record['mode'] == 'confirm':
                # 默认模式：模型追加的分析也要用户确认
                try:
                    probe = deepcopy(record)
                    probe['unfinished'] = []
                    ok_steps, more = _try_append(probe, steps, self.panel, 'model', record['round'] + 1)
                except OpsValidationError as exc:
                    ok_steps, more = [], [f'追加步骤未通过校验：{exc}']
                if not ok_steps:
                    record['actions'].append({'actor': 'model', 'action': 'add_steps', 'round': record['round'], 'at': _now(),
                                              'reason': reason, 'notes': notes + more + ['没有可执行的新步骤，按结束处理']})
                    _finish(record, self.panel)
                    return record
                notes = notes + more
                proposal = [{k: v for k, v in st.items()} for st in ok_steps]
                record['pending'] = {'kind': 'review', 'steps': proposal, 'reason': reason, 'actor': 'model'}
                record['status'] = 'awaiting_confirmation'
                record['actions'].append({'actor': 'model', 'action': 'propose_steps', 'round': record['round'], 'at': _now(),
                                          'reason': reason, **({'notes': notes} if notes else {})})
                record['limitations'] = build_limitations(record)
                return record
            record['round'] += 1
            base = len(record['steps'])
            try:
                accepted, more = _try_append(record, steps, self.panel, 'model', record['round'])
            except OpsValidationError as exc:
                record['actions'].append({'actor': 'model', 'action': 'add_steps', 'round': record['round'], 'at': _now(),
                                          'reason': reason, 'notes': notes + [f'追加步骤未通过校验，已拒绝：{exc}']})
                _finish(record, self.panel)
                return record
            record['actions'].append({'actor': 'model', 'action': 'add_steps', 'round': record['round'], 'at': _now(),
                                      'reason': reason, 'steps': [f'R{record["steps"].index(s) + 1}' for s in accepted],
                                      **({'notes': notes + more} if notes or more else {})})
            if not accepted:
                _finish(record, self.panel)
                return record
            if not _execute_added(record, self.panel, base, '模型'):
                _finish(record, self.panel)
                return record

    def decline(self, record: dict) -> dict:
        return self.conclude(self._decline(record))

    def _decline(self, record: dict) -> dict:
        """用户不接受模型追加的步骤：以现有结果结束。"""
        if record['status'] != 'awaiting_confirmation' or (record.get('pending') or {}).get('kind') != 'review':
            raise ResearchError('not_pending', '当前没有待确认的追加步骤')
        record['actions'].append({'actor': 'user', 'action': 'decline', 'round': record['round'], 'at': _now(),
                                  'reason': '用户选择不执行追加步骤'})
        _finish(record, self.panel)
        return record


def company_names(panel: Panel) -> list[str]:
    """用于核对结论中提到的公司：全称、中文名、英文名。"""
    out: set[str] = set()
    for c in panel.codes:
        full = panel.name(c)
        out.add(full)
        m = re.match(r'^(.+?)（(.+)）$', full)
        if m:
            out.update({m.group(1), m.group(2)})
    return sorted((n for n in out if len(n) >= 2), key=len, reverse=True)


def record_digest(record: dict) -> str:
    keep = {k: record[k] for k in ('question', 'dataset', 'template', 'steps', 'guards',
                                      'parent_run_id', 'followup', 'reused', 'update_of', 'update_comparison') if k in record}
    if 'filing_evidence' in record:
        keep['filing_evidence'] = record['filing_evidence']
        keep['hypothesis_specs'] = [{k: v for k, v in h.items() if k not in ('supporting', 'contradicting', 'missing')}
                                    for h in record.get('hypotheses') or []]
    keep['results'] = [r['digest'] for r in record.get('results') or []]
    if record.get('hypotheses'):  # 旧记录没有该字段，保持原摘要不变
        keep['hypotheses'] = [{'id': h['id'], 'status': h.get('status')} for h in record['hypotheses']]
    concl = record.get('conclusion') or {}
    keep['conclusion'] = {'facts': concl.get('facts') or [], 'interpretations': concl.get('interpretations') or [],
                          'plain': concl.get('plain') or {}, 'takeaway': concl.get('takeaway')}
    if concl.get('findings'):  # G2-13 起才有；旧记录摘要不变
        keep['conclusion']['findings'] = concl['findings']
    if concl.get('blocks'):  # G2-13 A3 起才有；旧记录摘要不变
        keep['conclusion']['blocks'] = concl['blocks']
    return hashlib.sha256(_canon(keep).encode('utf-8')).hexdigest()


def import_confirmed(engine: ResearchEngine, record: dict, saved: dict) -> None:
    """引用已确认快答的精确结果，不追加未确认的步骤或调用模型。"""
    from .filing_evidence import VERSION, collect
    if (saved['dataset'] != record['dataset'] or saved['ops_version'] != OPS_VERSION
            or saved['template'] != record['template']):
        raise ResearchError('source_mismatch', '快答与研究的样本或计算版本不一致')
    record['program_run'] = {k: v for k, v in saved.items() if k in (
        'ops_version', 'dataset', 'template', 'program', 'program_digest', 'currencies')}
    record['steps'] = [{'op': s['op'], 'args': s['args'], 'actor': 'user', 'round': 0, 'reason': '沿用已确认的快答'}
                       for s in saved['program']['steps']]
    record['results'] = [{**r, 'summary': summarize_result(r, record['currency'])} for r in saved['results']]
    record['filing_evidence'] = {'version': VERSION, 'reports': collect(record['results'], engine.panel)}
    record['status'] = 'done'
    record['limitations'] = build_limitations(record)
    record['actions'].append({'actor': 'user', 'action': 'import_quick', 'at': _now(), 'round': 0,
                              'reason': '从已确认的快答继续研究'})
    engine.conclude(record)
