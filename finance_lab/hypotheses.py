# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-4 假设、证据与反证。

分工（R-02）：
- 模型或规则专题可以提出假设，每个假设写明要用哪些检验（支持检验、反证检验）；
- 程序把每个检验编译成受控操作步骤（与研究计划一起执行、计入步数预算、可离线复算），
  再按结果逐项判定，并由程序给出状态——模型不能写状态，也不能写数值；
- 方法指南（METHOD_GUIDES）只提供方法、常见误区、证据要求和停止条件，不规定每题固定步骤。

状态（程序判定）：
- supported 支持：所有支持检验成立，且至少检查过一个反证、反证都不成立；
- contradicted 矛盾：有支持检验不成立，或有反证成立；
- insufficient 证据不足：缺数据、预算不够没算完，或没有检查任何反证；
- out_of_scope 超出数据范围：需要财报结构化数据以外的证据（如产品售价、市场份额）。

前提假设（premise=True，如“利润率确实下降了”）只需支持检验；前提不成立时，其余假设不再判断。
未获支持的假设可登记 forbidden_claims（如“降价”）：结论里出现这些说法而没有“可能、待验证”等限定时，核对不通过。
"""
from __future__ import annotations

import re
from fractions import Fraction
from typing import Any

from . import semantics as _sem
from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id, get_metric
from .ops.panel import Panel

MIN_CLAIM_CHARS, MAX_CLAIM_CHARS = 2, 12  # 不能断言的说法：单字会误伤正常用词，整句无法匹配
MAX_HYPOTHESES = 6
MAX_CHECKS = 4

STATUS_ZH = {'supported': '支持', 'contradicted': '矛盾', 'insufficient': '证据不足', 'out_of_scope': '超出数据范围'}
HEDGE_WORDS = ('可能', '或许', '也许', '假设', '待验证', '有待', '尚未证实', '未经证实', '未证实', '无法确认', '无法判断',
               '不能确定', '不能确认', '需要', '需查', '需进一步', '超出', '缺少', '没有证据', '无法证实')

# ---------------------------------------------------------------- 方法指南（Skill：方法、误区、证据要求、停止条件）

METHOD_GUIDES: dict[str, dict[str, Any]] = {
    'earnings_quality': {
        'zh': '盈利质量',
        'method': '对照利润与经营现金流，看利润有多少变成了现金；再看应收、存货是否快于营收。',
        'evidence': ['cash_quality', '净现比 ocf_to_profit', '应收账款周转天数 ar_turnover_days', '存货周转天数 inventory_turnover_days'],
        'pitfalls': ['单年净现比波动大，至少看三年累计', '利润增速高可能来自低基数', '银行不适用'],
        'stop': '累计净现比和背离年份都已给出，且每个背离年份都列了可替代解释后停止。',
    },
    'profit_diagnosis': {
        'zh': '盈利诊断',
        'method': '先确认利润率变化是否真的发生，再拆毛利率、期间费用率、资产周转，并与同行同期变化对照。',
        'evidence': ['trend 净利率 / 毛利率 / 期间费用率', 'decompose profit', 'peer_persistence 净利率'],
        'pitfalls': ['没有确认下降就解释原因', '把行业共同下滑当成公司自身问题', '把降价、需求等财报外原因写成已证实'],
        'stop': '前提已确认，每个主要解释都检查过至少一个反证，或已说明缺什么证据。',
    },
    'working_capital': {
        'zh': '营运资本',
        'method': '看应收、存货、应付的周转天数变化，以及它们相对营收的增速。',
        'evidence': ['ar_turnover_days', 'inventory_turnover_days', 'ar_minus_revenue_growth_pp'],
        'pitfalls': ['期末时点数受季节性影响', '应付增加可以掩盖应收、存货占用'],
        'stop': '主要周转天数的多年走势和同行位置都已给出。',
    },
    'cash_flow': {
        'zh': '现金流',
        'method': '经营现金流、投资支出与自由现金流放在一起看，区分经营造血和扩张消耗。',
        'evidence': ['operating_cash_flow', 'cash_for_long_term_assets', 'free_cash_flow'],
        'pitfalls': ['单年资本开支高峰不代表长期', '经营现金流受预收、应付时点影响'],
        'stop': '多年经营现金流和自由现金流走势已给出。',
    },
    'peer_comparison': {
        'zh': '同行比较',
        'method': '目标公司与同行中位数逐年对比，区分公司自身变化、同行整体变化和样本构成变化。',
        'evidence': ['peer_persistence', 'cross_section', 'company_compare'],
        'pitfalls': ['同行家数少时中位数不稳', '公司进出样本会改变中位数', '财年错位'],
        'stop': '逐年位置和差距变化拆分都已给出，小样本与样本变化已提示。',
    },
    'growth_quality': {
        'zh': '增长质量',
        'method': '营收增长是否伴随利润和现金流同步增长，增长是否靠资产或负债扩张。',
        'evidence': ['revenue_growth_pct', 'profit_growth_pct', 'assets_growth_pct', 'ocf_to_revenue_pct'],
        'pitfalls': ['低基数', '并购带来的跳增'],
        'stop': '营收、利润、资产、现金流增速的多年对照已给出。',
    },
    'financial_risk': {
        'zh': '财务风险',
        'method': '看负债率、有息负债、短期偿债能力和现金覆盖。',
        'evidence': ['debt_to_assets', 'interest_bearing_debt_ratio_pct', 'current_ratio', 'cash_ratio'],
        'pitfalls': ['行业杠杆水平差异大，需与同行比', '银行、保险用专门口径'],
        'stop': '主要偿债指标的多年走势与同行位置已给出。',
    },
    'hypothesis_testing': {
        'zh': '假设检验',
        'method': '每个解释写成可检验的假设：支持它的证据、可能推翻它的证据各至少一条；状态由程序判定。',
        'evidence': ['hypotheses.checks'],
        'pitfalls': ['只找支持证据', '把相关当成因果', '证据不足时仍下结论'],
        'stop': '每个主要假设都已判定状态，或已写明还缺什么证据。',
    },
}

# ---------------------------------------------------------------- 检验语言

CHECK_KINDS: dict[str, dict[str, Any]] = {
    'change': {'zh': '区间变化方向', 'args': ('company', 'metric', 'start_year', 'end_year'), 'expect': ('increase', 'decrease')},
    'peer_change': {'zh': '同行中位数变化方向（固定样本，不含本公司）', 'args': ('company', 'metric', 'start_year', 'end_year'),
                    'expect': ('increase', 'decrease')},
    'company_specific': {'zh': '与同行差距的变化方向，且幅度不小于同行整体变化', 'args': ('company', 'metric', 'start_year', 'end_year'),
                         'expect': ('increase', 'decrease')},
    'larger_change': {'zh': '一个指标的变化幅度大于另一个（可要求第一个指标的变化方向 metric_direction）',
                      'args': ('company', 'metric', 'other_metric', 'start_year', 'end_year'), 'optional': ('metric_direction',),
                      'expect': ('larger', 'smaller')},
    'faster_growth': {'zh': '区间内一个金额指标的增长率高于另一个', 'args': ('company', 'metric', 'other_metric', 'start_year', 'end_year'),
                      'expect': ('faster', 'slower')},
    'metric_gt': {'zh': '同一年两个指标比大小', 'args': ('company', 'metric', 'other_metric', 'year'), 'expect': ('greater', 'less')},
    'vs_peer': {'zh': '某年相对同行中位数的位置', 'args': ('company', 'metric', 'year'), 'expect': ('above', 'below')},
}


def guide_catalog() -> dict[str, Any]:
    """发给规划模型的方法指南与检验语言说明。"""
    return {
        'method_guides': {k: {kk: v[kk] for kk in ('zh', 'method', 'evidence', 'pitfalls', 'stop')} for k, v in METHOD_GUIDES.items()},
        'check_kinds': {k: {'zh': v['zh'], 'args': list(v['args']), 'optional': list(v.get('optional', ())), 'expect': list(v['expect'])}
                        for k, v in CHECK_KINDS.items()},
        'hypothesis_schema': {
            'id': 'H1', 'text': '不含数字的一句话假设', 'guide': '方法指南编号', 'premise': '可选，前提假设为 true',
            'scope': 'in_data | out_of_data', 'requires': ['out_of_data 时逐项写需要的外部证据'],
            'checks': [{'id': 'C1', 'role': 'support | refute', 'kind': '检验类型', 'args': {}, 'expect': '期望'}],
            'forbidden_claims': ['可选：未获支持时不能断言的说法，每项一个短语，如“降价”'], 'next_step': '下一步要查什么'},
    }


def _metric_ok(panel: Panel, template: str, mid: str) -> bool:
    if mid not in INDICATOR_DICTIONARY or not _sem.applicability(mid, template)['ok']:
        return False
    return all(panel.field_has_data(d) for d in INDICATOR_DICTIONARY[mid].get('depends_on') or [mid])


def _text_items(raw: Any) -> list[str]:
    """模型应返回列表；返回一句话时按一整条处理，不能逐字拆开。"""
    items = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
    return [x.strip() for x in items if isinstance(x, str) and x.strip()]


def _claim_phrases(raw: Any) -> list[str]:
    """不能断言的说法。写成一句话时，取其中加引号的说法；没有引号就按标点分开，过长的整句无法用于匹配，舍弃。"""
    if isinstance(raw, str):
        quoted = re.findall(r'[“「『"]([^”」』"]+)[”」』"]', raw)
        parts = [p.strip() for q in (quoted or [raw]) for p in re.split(r'[、，。；,;\n]', q)]
        items = [p for p in parts if len(p) <= MAX_CLAIM_CHARS]
    else:
        items = [x[:MAX_CLAIM_CHARS] for x in _text_items(raw)]
    return list(dict.fromkeys(x for x in items if len(x) >= MIN_CLAIM_CHARS))[:4]


def validate_hypotheses(raw: Any, panel: Panel, template: str) -> tuple[list[dict[str, Any]], list[str]]:
    """校验假设清单；不合格的假设或检验被丢弃并说明原因。"""
    notes: list[str] = []
    out: list[dict[str, Any]] = []
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ['hypotheses 必须是数组']
    years = set(panel.years)
    seen_ids: set[str] = set()
    for i, h in enumerate(raw[:MAX_HYPOTHESES]):
        tag = f'假设 {i + 1}'
        if not isinstance(h, dict) or not isinstance(h.get('text'), str) or not h['text'].strip():
            notes.append(f'{tag} 缺少文本，已丢弃')
            continue
        text = h['text'].strip()[:80]
        if re.search(r'\d', text):
            notes.append(f'{tag} 的文本含数字（假设只写方向，数字由程序计算），已丢弃')
            continue
        hid = str(h.get('id') or f'H{i + 1}')
        if hid in seen_ids:
            hid = f'H{i + 1}'
        seen_ids.add(hid)
        scope = h.get('scope') or 'in_data'
        item: dict[str, Any] = {'id': hid, 'text': text, 'scope': scope, 'premise': bool(h.get('premise')),
                                'guide': h.get('guide') if isinstance(h.get('guide'), str) and h['guide'] in METHOD_GUIDES else None,
                                'forbidden_claims': _claim_phrases(h.get('forbidden_claims')),
                                'next_step': str(h.get('next_step') or '')[:120] or None, 'checks': []}
        if scope == 'out_of_data':
            item['requires'] = [x[:30] for x in _text_items(h.get('requires'))][:3] or ['财报以外的资料']
            out.append(item)
            continue
        if scope != 'in_data':
            notes.append(f'{tag} 的 scope 只能是 in_data 或 out_of_data，已丢弃')
            continue
        checks = h.get('checks')
        for j, c in enumerate((checks if isinstance(checks, list) else [])[:MAX_CHECKS]):
            ctag = f'{tag} 检验 {j + 1}'
            if not isinstance(c, dict) or not isinstance(c.get('kind'), str) or c['kind'] not in CHECK_KINDS or c.get('role') not in ('support', 'refute'):
                notes.append(f'{ctag} 的 kind 或 role 不合法，已丢弃')
                continue
            spec = CHECK_KINDS[c['kind']]
            a = c.get('args') if isinstance(c.get('args'), dict) else {}
            bad = [k for k in spec['args'] if k not in a]
            if bad or set(a) - set(spec['args']) - set(spec.get('optional', ())):
                notes.append(f'{ctag} 参数应为 {"、".join(spec["args"])}，已丢弃')
                continue
            if 'metric_direction' in a and a['metric_direction'] not in ('increase', 'decrease'):
                notes.append(f'{ctag} metric_direction 只能是 increase 或 decrease，已丢弃')
                continue
            if not panel.has_company(str(a['company'])):
                notes.append(f'{ctag} 公司 {a["company"]!r} 不在样本中，已丢弃')
                continue
            ms = [a['metric']] + ([a['other_metric']] if 'other_metric' in a else [])
            if not all(isinstance(m, str) and _metric_ok(panel, template, canonical_metric_id(m)) for m in ms):
                notes.append(f'{ctag} 指标不适用或样本无数据，已丢弃')
                continue
            ys = [a[k] for k in ('start_year', 'end_year', 'year') if k in a]
            if not all(type(y) is int and y in years for y in ys) or ('start_year' in a and a['start_year'] >= a['end_year']):
                notes.append(f'{ctag} 年份不在样本内或起止顺序不对，已丢弃')
                continue
            if c.get('expect') not in spec['expect']:
                notes.append(f'{ctag} expect 只能是 {"、".join(spec["expect"])}，已丢弃')
                continue
            args = {**a, 'metric': canonical_metric_id(a['metric'])}
            if 'other_metric' in a:
                args['other_metric'] = canonical_metric_id(a['other_metric'])
            item['checks'].append({'id': str(c.get('id') or f'C{j + 1}'), 'role': c['role'], 'kind': c['kind'],
                                   'args': args, 'expect': c['expect']})
        if not any(c['role'] == 'support' for c in item['checks']):
            notes.append(f'{tag}（{text}）没有可用的支持检验，已丢弃')
            continue
        out.append(item)
    if sum(1 for h in out if h['premise']) > 1:
        notes.append('只能有一个前提假设，其余的按普通假设处理')
        first = True
        for h in out:
            if h['premise'] and not first:
                h['premise'] = False
            first = first and not h['premise']
    return out, notes


# ---------------------------------------------------------------- 检验 → 操作步骤

def _needs(check: dict, panel: Panel) -> list[dict[str, Any]]:
    a, k = check['args'], check['kind']
    if k == 'change':
        return [{'op': 'trend', 'args': {'company': a['company'], 'metric': a['metric'], 'start_year': a['start_year'], 'end_year': a['end_year']}}]
    if k in ('peer_change', 'company_specific'):
        return [{'op': 'peer_persistence', 'args': {'company': a['company'], 'metric': a['metric'],
                                                     'start_year': a['start_year'], 'end_year': a['end_year']}}]
    if k in ('larger_change', 'faster_growth'):
        return [{'op': 'trend', 'args': {'company': a['company'], 'metric': m, 'start_year': a['start_year'], 'end_year': a['end_year']}}
                for m in (a['metric'], a['other_metric'])]
    if k == 'metric_gt':
        return [{'op': 'series', 'args': {'company': a['company'], 'metrics': [a['metric'], a['other_metric']], 'years': [a['year']]}}]
    ind = panel.industry(a['company'], a['year'])
    return [{'op': 'cross_section', 'args': {'metric': a['metric'], 'year': a['year'], 'peers': ind, 'target': a['company']}}]


def _covers(have: dict, need: dict) -> bool:
    """已有步骤是否已经能提供该检验所需的数值。"""
    if have['op'] != need['op']:
        return False
    h, n = have['args'], need['args']
    if need['op'] == 'series':
        return (h.get('company') == n['company'] and set(map(canonical_metric_id, n['metrics'])) <= set(map(canonical_metric_id, h.get('metrics') or []))
                and set(n['years']) <= set(h.get('years') or []))
    if need['op'] == 'cross_section':
        return canonical_metric_id(h.get('metric', '')) == n['metric'] and h.get('year') == n['year'] and h.get('target') == n['target']
    if need['op'] == 'peer_persistence':
        return all(h.get(k) == n[k] for k in ('company', 'start_year', 'end_year')) and canonical_metric_id(h.get('metric', '')) == n['metric']
    return all(h.get(k) == n[k] for k in ('company', 'start_year', 'end_year')) and canonical_metric_id(h.get('metric', '')) == n['metric']


def describe_check(check: dict, panel: Panel) -> str:
    a, k, e = check['args'], check['kind'], check['expect']
    nm = panel.name(a['company'])
    m = get_metric(a['metric'])['zh_name']
    o = get_metric(a['other_metric'])['zh_name'] if 'other_metric' in a else ''
    span = f'{a.get("start_year")}→{a.get("end_year")} 年'
    word = {'increase': '上升', 'decrease': '下降', 'larger': '大于', 'faster': '快于', 'slower': '慢于', 'smaller': '小于', 'greater': '高于', 'less': '低于',
            'above': '高于', 'below': '低于'}[e]
    if k == 'change':
        return f'{nm}{m} {span}{word}'
    if k == 'peer_change':
        return f'同行{m}中位数 {span}{word}'
    if k == 'company_specific':
        return f'{nm}{m}与同行中位数的差距 {span}{"扩大" if e == "increase" else "缩小"}，且幅度不小于同行整体变化'
    if k == 'larger_change':
        md = {'increase': '上升且', 'decrease': '下降且'}.get(a.get('metric_direction'), '')
        return f'{nm}{m}{md}变化幅度{word}{o}（{span}）'
    if k == 'faster_growth':
        return f'{nm}{m}的增长{"快于" if e == "faster" else "慢于"}{o}（{span}）'
    if k == 'metric_gt':
        return f'{nm} {a["year"]} 年{m}{word}{o}'
    return f'{nm} {a["year"]} 年{m}{word}同行中位数'


def required_steps(hyps: list[dict], steps: list[dict], panel: Panel) -> list[dict[str, Any]]:
    """检验所需、但现有步骤还没有提供的操作（按假设顺序，去重）。"""
    adds: list[dict[str, Any]] = []
    for h in hyps:
        for c in h.get('checks') or []:
            for need in _needs(c, panel):
                if any(_covers(s, need) for s in steps + adds):
                    continue
                if need['op'] == 'cross_section' and not need['args']['peers']:
                    continue
                adds.append({**need, 'reason': f'检验假设 {h["id"]}：{describe_check(c, panel)}', 'sub_question': h['id']})
    return adds


# ---------------------------------------------------------------- 判定

def _F(x: Any) -> Fraction | None:
    return Fraction(x['fraction']) if isinstance(x, dict) and x.get('fraction') else None


def _find(results: list[dict], need: dict) -> dict | None:
    for r in results:
        if _covers({'op': r['op'], 'args': r['args']}, need):
            return r
    return None


def _eval_check(check: dict, results: list[dict], panel: Panel) -> dict[str, Any]:
    """返回 {outcome: holds|fails|missing, refs: [...], reason}。"""
    a, k, e = check['args'], check['kind'], check['expect']
    needs = _needs(check, panel)
    found = [_find(results, n) for n in needs]
    if any(f is None for f in found):
        return {'outcome': 'missing', 'refs': [], 'reason': '所需的分析步骤没有执行（可能因预算不足）'}
    if k == 'change':
        r = found[0]
        v = _F(r['output'].get('change'))
        if v is None:
            return {'outcome': 'missing', 'refs': [], 'reason': f'{get_metric(a["metric"])["zh_name"]}在起止年份无法计算'}
        ok = v > 0 if e == 'increase' else v < 0
        return {'outcome': 'holds' if ok else 'fails', 'refs': [f'{r["result_id"]}:change']}
    if k in ('peer_change', 'company_specific'):
        r = found[0]
        d = r['output'].get('decomposition') or {}
        if not d.get('available'):
            return {'outcome': 'missing', 'refs': [], 'reason': d.get('reason') or '差距拆分无法计算'}
        peer, gap = _F(d['peer_change']), _F(d['gap_change'])
        if k == 'peer_change':
            ok = peer > 0 if e == 'increase' else peer < 0
            return {'outcome': 'holds' if ok else 'fails', 'refs': [f'{r["result_id"]}:decomposition.peer_change']}
        ok = (gap > 0 if e == 'increase' else gap < 0) and abs(gap) >= abs(peer)
        return {'outcome': 'holds' if ok else 'fails',
                'refs': [f'{r["result_id"]}:decomposition.gap_change', f'{r["result_id"]}:decomposition.peer_change']}
    if k == 'larger_change':
        r1, r2 = found
        v1, v2 = _F(r1['output'].get('change')), _F(r2['output'].get('change'))
        if v1 is None or v2 is None:
            return {'outcome': 'missing', 'refs': [], 'reason': '起止年份有指标无法计算'}
        ok = abs(v1) > abs(v2) if e == 'larger' else abs(v1) < abs(v2)
        md = a.get('metric_direction')
        if md:
            ok = ok and (v1 > 0 if md == 'increase' else v1 < 0)
        return {'outcome': 'holds' if ok else 'fails', 'refs': [f'{r1["result_id"]}:change', f'{r2["result_id"]}:change']}
    if k == 'faster_growth':
        r1, r2 = found
        g1, g2 = _F(r1['output'].get('change_rate_pct')), _F(r2['output'].get('change_rate_pct'))
        if g1 is None or g2 is None:
            return {'outcome': 'missing', 'refs': [], 'reason': '期初值非正或缺数据，增长率无法计算'}
        ok = g1 > g2 if e == 'faster' else g1 < g2
        return {'outcome': 'holds' if ok else 'fails',
                'refs': [f'{r1["result_id"]}:change_rate_pct', f'{r2["result_id"]}:change_rate_pct']}
    if k == 'metric_gt':
        r = found[0]
        vals, refs = [], []
        for m in (a['metric'], a['other_metric']):
            i = next(i for i, mm in enumerate(r['output']['metrics']) if mm['metric_id'] == m)
            j = next(j for j, p in enumerate(r['output']['metrics'][i]['points']) if p['year'] == a['year'])
            vals.append(_F(r['output']['metrics'][i]['points'][j]['value']))
            refs.append(f'{r["result_id"]}:metrics[{i}].points[{j}].value')
        if None in vals:
            return {'outcome': 'missing', 'refs': [], 'reason': f'{a["year"]} 年有指标无法计算'}
        ok = vals[0] > vals[1] if e == 'greater' else vals[0] < vals[1]
        return {'outcome': 'holds' if ok else 'fails', 'refs': refs}
    r = found[0]
    t = r['output'].get('target') or {}
    if not t.get('available'):
        return {'outcome': 'missing', 'refs': [], 'reason': t.get('reason') or '目标公司该年无法计算'}
    d = _F(t['diff_vs_median'])
    ok = d > 0 if e == 'above' else d < 0
    return {'outcome': 'holds' if ok else 'fails', 'refs': [f'{r["result_id"]}:target.diff_vs_median']}


def evaluate(hyps: list[dict], results: list[dict], panel: Panel, currency: str = 'CNY') -> list[dict[str, Any]]:
    """逐个假设判定状态；返回带证据的新列表（不修改输入）。"""
    from .conclusion import build_catalog

    cat = build_catalog(results, currency)
    out: list[dict[str, Any]] = []
    premise_failed = None
    for h in hyps:
        item = {k: v for k, v in h.items() if k not in ('status', 'supporting', 'contradicting', 'missing', 'note')}
        item.update(supporting=[], contradicting=[], missing=[])
        if h.get('scope') == 'out_of_data':
            item['status'] = 'out_of_scope'
            item['note'] = '需要' + '、'.join(h.get('requires') or ['财报以外的资料']) + '，当前样本没有这类数据'
            out.append(item)
            continue
        holds_all = True
        refute_tested = False
        for c in h.get('checks') or []:
            ev = _eval_check(c, results, panel)
            entry = {'check_id': c['id'], 'role': c['role'], 'kind': c['kind'], 'desc': describe_check(c, panel),
                     'outcome': ev['outcome'], 'refs': ev['refs'],
                     'values': {r: cat[r]['display'] for r in ev['refs'] if r in cat}}
            if ev['outcome'] == 'missing':
                entry['reason'] = ev['reason']
                item['missing'].append(entry)
                if c['role'] == 'support':
                    holds_all = False
                continue
            if c['role'] == 'support':
                (item['supporting'] if ev['outcome'] == 'holds' else item['contradicting']).append(entry)
                holds_all = holds_all and ev['outcome'] == 'holds'
            else:
                refute_tested = True
                (item['contradicting'] if ev['outcome'] == 'holds' else item['supporting']).append(entry)
        if item['contradicting']:
            item['status'] = 'contradicted'
        elif holds_all and (refute_tested or h.get('premise')):
            item['status'] = 'supported'
        else:
            item['status'] = 'insufficient'
            if item['missing']:
                item['note'] = '缺少证据：' + '；'.join(f'{m["desc"]}（{m["reason"]}）' for m in item['missing'])
            elif not refute_tested:
                item['note'] = '没有检查可能推翻它的因素，不能判定为支持'
        if h.get('premise') and item['status'] == 'contradicted':
            premise_failed = item
        out.append(item)
    if premise_failed is not None:
        for item in out:
            if item is not premise_failed and item['status'] != 'out_of_scope':
                item['status'] = 'insufficient'
                item['note'] = f'前提“{premise_failed["text"]}”与数据不符，这个解释不再判断'
    return out


def guard_phrases(hyps: list[dict]) -> list[dict[str, Any]]:
    """未获支持的假设登记的“不能断言”的说法。

    旧记录里可能存有被逐字拆开的单字（B-29），会误伤“供应商”“销售”等正常说法，这里忽略。
    """
    out = []
    for h in hyps or []:
        phrases = [p for p in h.get('forbidden_claims') or [] if isinstance(p, str) and len(p.strip()) >= MIN_CLAIM_CHARS]
        if h.get('status') != 'supported' and phrases:
            out.append({'id': h['id'], 'text': h['text'], 'status': h.get('status'), 'phrases': phrases})
    return out


def unproven_claim_errors(text: str, guards: list[dict] | None) -> list[str]:
    if not guards or not text:
        return []
    hedged = any(w in text for w in HEDGE_WORDS)
    errs = []
    for g in guards:
        hit = [p for p in g['phrases'] if p and p in text]
        if hit and not hedged:
            errs.append(f'把未获数据支持的假设写成了事实：{g["id"]}“{g["text"]}”状态为{STATUS_ZH.get(g["status"], g["status"])}，'
                        f'提到“{hit[0]}”时须写明“可能”或“待验证”')
    return errs
