# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G2-13 A6：连续研究的上下文、条件变更与综合总结。

每一轮追问都保存“研究上下文”（公司、年份、指标），并写明本轮相对上一轮沿用了什么、改了什么。
总结刚才的发现时不调用模型做计算：按当前条件把这条研究链问过的指标重新算一遍（与沿用同一快照），
与之前某一轮参数相同的结果记下“同第几轮的哪个结果”及其摘要哈希，复算时逐项核对；
条件改变前算出的结果只作历史记录，不进入总结。
"""
from __future__ import annotations

import re
from typing import Any

from .company_resolver import extract_mentioned_metrics
from .dictionary import get_metric

CONTINUATION_VERSION = 'g2-13-continuation-v1'

_SUMMARY_VERB = re.compile(r'总结|汇总|归纳|回顾|梳理|概括')
_SUMMARY_OBJ = re.compile(r'刚才|之前|前面|以上|上面|这几轮|这几次|几轮|发现|结论|研究')
_EXCLUDE_YEARS = re.compile(r'(?:去掉|去除|剔除|排除|不看|不要|不含|拿掉|删掉)\s*((?:(?:19|20)\d{2}\s*(?:年)?\s*[、和及与,，]?\s*)+)')
_YEAR = re.compile(r'(?<!\d)((?:19|20)\d{2})(?!\d)')


def is_summary(question: str) -> bool:
    q = question or ''
    return bool(_SUMMARY_VERB.search(q) and _SUMMARY_OBJ.search(q)) and not _YEAR.search(q)


def excluded_years(question: str) -> list[int]:
    out: list[int] = []
    for m in _EXCLUDE_YEARS.finditer(question or ''):
        out += [int(y) for y in _YEAR.findall(m.group(1))]
    return sorted(set(out))


def normalize_legacy_quarter_context(args: dict) -> dict[str, Any]:
    """把旧 quarter_series 的单步参数无损映射为当前期间与绝对差额变换。"""
    year, quarter, mode = args.get('year'), str(args.get('quarter')), args.get('mode')
    if type(year) is not int or mode not in ('level', 'ttm', 'yoy', 'qoq'):
        raise ValueError('旧季度研究缺少年份或无法识别计算口径')
    if quarter == 'all':
        rng = {'type': 'span', 'start': f'{year}Q1', 'end': f'{year}Q4'}
    elif quarter in ('1', '2', '3', '4'):
        rng = {'type': 'list', 'periods': [f'{year}Q{quarter}']}
    else:
        raise ValueError('旧季度研究的季度参数无法识别')
    stock = False
    if args.get('metric'):
        from .period_values import metric_kind
        stock = metric_kind(args['metric'], 'quarter') == 'stock'
    basis = 'reported' if stock else 'ttm' if mode == 'ttm' else 'single'
    transform = {'type': 'difference', 'comparison': 'yoy' if mode == 'yoy' else 'previous'} \
        if mode in ('yoy', 'qoq') else {'type': 'level'}
    return {'period': {'frequency': 'quarter', 'basis': basis, 'range': rng}, 'transform': transform}


def state_of(rec: dict) -> dict[str, Any] | None:
    """一项研究的上下文：已保存的直接取用；旧记录按计算步骤推出（公司取第一步，年份与指标取并集）。"""
    saved = (rec.get('continuation') or {}).get('state')
    if saved:
        out = dict(saved)
        legacy_steps = [s for s in rec.get('steps') or [] if s.get('op') == 'quarter_series']
        if legacy_steps and not out.get('period'):
            contexts = []
            for step in legacy_steps:
                context = normalize_legacy_quarter_context(step.get('args') or {})
                if context not in contexts:
                    contexts.append(context)
            if len(contexts) > 1:
                raise ValueError('旧研究同时包含不同的季度口径，请明确要继续的期间和计算方式')
            out.update(contexts[0])
        return out
    companies: list[str] = []
    years: set[int] = set()
    metrics: list[str] = []
    period = transform = None
    for s in rec.get('steps') or []:
        a = s.get('args') or {}
        if s.get('op') == 'quarter_series':
            legacy = normalize_legacy_quarter_context(a)
            if period is not None and (period != legacy['period'] or transform != legacy['transform']):
                raise ValueError('旧研究同时包含不同的季度口径，请明确要继续的期间和计算方式')
            period, transform = legacy['period'], legacy['transform']
        if a.get('period') and period is None:
            period, transform = a['period'], a.get('transform') or {'type': 'level'}
        codes = a.get('companies') or [a.get('company') or a.get('target')]
        codes = [c for c in codes if isinstance(c, str) and c]
        if not codes:
            continue
        if not companies:
            companies = list(codes)
        elif set(codes) != set(companies):
            continue
        years |= {y for y in (a.get('years') or ([a['year']] if a.get('year') else [])) if type(y) is int}
        for m in a.get('metrics') or ([a['metric']] if a.get('metric') else []):
            if isinstance(m, str) and m not in metrics:
                metrics.append(m)
    if not companies or not metrics or (not years and period is None):
        return None
    out = {'companies': companies, 'years': sorted(years), 'metrics': metrics}
    if period is not None:  # B4-R5：期间和变换也是上下文，追问只改用户提到的项
        out.update(period=period, transform=transform)
    return out


def _years_text(years: list[int]) -> str:
    ys = sorted(years)
    if len(ys) > 2 and ys == list(range(ys[0], ys[-1] + 1)):
        return f'{ys[0]}–{ys[-1]} 年'
    return '、'.join(map(str, ys)) + ' 年'


def _describe(panel, key: str, value: list) -> str:
    if key == 'companies':
        return '、'.join(panel.name(c).split('（')[0] for c in value)
    if key == 'years':
        return _years_text(value)
    return '、'.join(get_metric(m)['zh_name'] for m in value)


_LABEL = {'companies': '公司', 'years': '年份', 'metrics': '指标', 'period': '期间口径', 'transform': '计算方式'}


def describe_period(p: dict | None, years: list[int] | None = None) -> str:
    if not p:
        return _years_text(years) if years else '年度'
    from .periods import BASIS_ZH
    r = p['range']
    rng = (f'最近 {r["count"]} 个{"季度" if p["frequency"] == "quarter" else "财年"}' if r['type'] == 'latest'
           else f'{r["start"]}–{r["end"]}' if r['type'] == 'span' else '、'.join(r['periods']))
    bits = ['季度' if p['frequency'] == 'quarter' else '年度', rng]
    if p['frequency'] == 'quarter':
        bits.append(BASIS_ZH.get(p.get('basis') or 'reported') or '季末')
        if p.get('alignment') == 'calendar':
            bits.append('自然季度对齐')
    if p.get('as_of'):
        bits.append(f'截至 {p["as_of"]}')
    return ' · '.join(b for b in bits if b)


def describe_transform(t: dict | None, frequency: str = 'quarter') -> str:
    t = t or {'type': 'level'}
    if t['type'] == 'level':
        return '原值'
    comp = {'yoy': '同比', 'previous': '环比' if frequency == 'quarter' else '比上年', 'base_period': f'较 {t.get("base")}'}[t['comparison']]
    return comp + ('增速' if t['type'] == 'growth_rate' else '差额')


def changes(panel, before: dict, after: dict, *, metric_mode: str) -> list[dict[str, Any]]:
    """逐项写明沿用还是改变。metric_mode='switch' 表示本轮换看其他指标（原指标仍在研究链中）。"""
    out = []
    keys = ['companies', 'years', 'metrics']
    if before.get('period') or after.get('period'):
        keys = ['companies', 'metrics', 'period', 'transform']
    for key in keys:
        if key in ('period', 'transform'):
            if key == 'period':
                b, a = describe_period(before.get('period'), before.get('years')), describe_period(after.get('period'), after.get('years'))
            else:
                fb = (before.get('period') or {}).get('frequency', 'annual')
                fa = (after.get('period') or {}).get('frequency', 'annual')
                b, a = describe_transform(before.get('transform'), fb), describe_transform(after.get('transform'), fa)
            out.append({'item': _LABEL[key], 'key': key, 'before': b, 'after': a, 'status': 'kept' if a == b else 'changed'})
            continue
        b, a = before[key], after[key]
        same = (sorted(b) == sorted(a)) if key != 'metrics' else b == a
        item = {'item': _LABEL[key], 'key': key, 'before': _describe(panel, key, b), 'after': _describe(panel, key, a),
                'status': 'kept' if same else 'changed'}
        if key == 'metrics' and not same and metric_mode == 'switch':
            item['status'] = 'switched'
        out.append(item)
    return out


def chain_of(load, rec: dict) -> list[dict]:
    """从根到父研究的研究链（不含本轮）；load(run_id) 只能读取同一会话的研究，跨会话会抛出 KeyError。"""
    out: list[dict] = []
    pid = rec.get('parent_run_id')
    seen: set[str] = set()
    while pid and pid not in seen:
        seen.add(pid)
        p = load(pid)
        out.append(p)
        pid = p.get('parent_run_id')
    return list(reversed(out))


def _steps_for(state: dict, metrics: list[str], reason: str) -> list[dict[str, Any]]:
    steps = []
    for m in metrics:
        a: dict[str, Any] = {'metrics': [m], 'years': state['years']}
        if len(state['companies']) == 1:
            steps.append({'op': 'series', 'args': {**a, 'company': state['companies'][0]}, 'reason': reason})
        else:
            steps.append({'op': 'company_compare', 'args': {**a, 'companies': state['companies']}, 'reason': reason})
    return steps


def plan_continuation(eng, rec: dict, parent: dict, chain: list[dict]) -> dict | None:
    """识别年份剔除与综合总结两类追问；其他追问返回 None，交给原有的追问规划。"""
    panel = eng.panel
    q = rec['question']
    if not chain or chain[-1]['run_id'] != parent['run_id']:  # 研究链须以父研究结尾
        chain = [*chain, parent]
    base = state_of(parent)
    if base is None:
        return None
    if base.get('period'):
        if is_summary(q):
            raise ValueError('总结暂不支持按季度或变化率计算的研究。可在侧栏回看各轮结果，或新建研究查询年度数据后再总结。')
        return None  # 期间研究的追问由模型（或无模型时的季度规则）规划
    if is_summary(q):
        metrics: list[str] = []
        for r in chain:
            for m in (state_of(r) or {}).get('metrics') or []:
                if m not in metrics:
                    metrics.append(m)
        state = {**base, 'metrics': metrics}
        title = '总结：' + _describe(panel, 'companies', state['companies']) + ' · ' + _years_text(state['years']) + ' · ' + _describe(panel, 'metrics', metrics)
        steps = _steps_for(state, metrics, '按当前条件汇总研究链中问过的指标')
        subs = [{'id': f'Q{i + 1}', 'text': get_metric(m)['zh_name']} for i, m in enumerate(metrics)]
        for i, st in enumerate(steps):  # 每项指标一节，总结按指标分段
            st['sub_question'] = subs[i]['id']
        kind = 'summary'
        diff = changes(panel, base, state, metric_mode='switch')
        for d in diff:
            if d['key'] == 'metrics':
                d['status'] = 'kept'  # 总结覆盖研究链问过的全部指标，不算换指标
                d['before'] = d['after']
    else:
        drop = excluded_years(q)
        if not drop:
            return None
        if any(y not in base['years'] for y in drop):
            raise ValueError(f'上一轮没有 {_years_text([y for y in drop if y not in base["years"]])} 的数据，无法去掉')
        years = [y for y in base['years'] if y not in drop]
        if not years:
            raise ValueError('去掉这些年份后没有剩余年份，请保留至少一个年份')
        asked = extract_mentioned_metrics(re.sub(_EXCLUDE_YEARS, '', q))
        state = {**base, 'years': years, 'metrics': asked or base['metrics']}
        title = _describe(panel, 'companies', state['companies']) + ' · ' + _years_text(years) + ' · ' + _describe(panel, 'metrics', state['metrics'])
        steps = _steps_for(state, state['metrics'], f'去掉 {_years_text(drop)}，按新年份范围重算')
        kind = 'condition'
        diff = changes(panel, base, state, metric_mode='switch' if asked else 'same')
    if len(steps) > rec['budget']['op_steps']:
        raise ValueError('追问超过分析步数预算，请缩小公司或指标范围')
    rec['continuation'] = {'version': CONTINUATION_VERSION, 'kind': kind, 'state': state, 'changes': diff,
                           'chain': [r['run_id'] for r in chain]}
    rec['understanding'] = {}
    if kind != 'summary':
        subs = [{'id': 'Q1', 'text': title}]
        steps = [{**st, 'sub_question': 'Q1'} for st in steps]
    return eng._accept_plan(rec, {'intent': title, 'sub_questions': subs, 'steps': steps}, source='branch')


def record_state(panel, rec: dict, parent: dict | None) -> None:
    """普通追问（换指标、换公司、指定年份）规划后补记上下文与沿用说明；已由 plan_continuation 记下的不再覆盖。"""
    if rec.get('continuation') or parent is None:
        return
    before, after = state_of(parent), state_of({'steps': (rec.get('pending') or {}).get('steps') or rec.get('steps') or []})
    if not before or not after:
        return
    if before.get('period') or after.get('period'):
        metric_mode = 'switch' if after['metrics'] != before['metrics'] else 'same'
        rec['continuation'] = {'version': CONTINUATION_VERSION, 'kind': 'followup', 'state': after,
                               'changes': changes(panel, before, after, metric_mode=metric_mode),
                               'chain': [*((parent.get('continuation') or {}).get('chain') or []), parent['run_id']]}
        return

    def period_label(steps):
        for step in steps:
            if step['op'] == 'quarter_series':
                from .periods import LEGACY_QUARTER_MODES
                a = step['args']
                return ('各季' if a['quarter']=='all' else 'Q'+a['quarter']) + ' · ' + LEGACY_QUARTER_MODES[a['mode']]
        return '年度'
    old = period_label(parent.get('steps') or [])
    new = period_label((rec.get('pending') or {}).get('steps') or rec.get('steps') or [])
    metric_mode = 'switch' if after['metrics'] != before['metrics'] else 'same'
    rec['continuation'] = {'version': CONTINUATION_VERSION, 'kind': 'followup', 'state': after,
                           'changes': changes(panel, before, after, metric_mode=metric_mode),
                           'chain': [*((parent.get('continuation') or {}).get('chain') or []), parent['run_id']]}

    if old != new:
        rec['continuation']['changes'].append(dict(item='期间口径',key='period',before=old,after=new,status='changed'))


def link_sources(rec: dict, chain: list[dict]) -> None:
    """总结的每个结果与研究链中参数相同的最近一轮结果对应，记下研究编号、结果编号与摘要哈希；
    条件改变前算出的结果标为历史记录。"""
    cont = rec.get('continuation') or {}
    if cont.get('kind') != 'summary':
        return
    sources, used = [], set()
    for r in rec.get('results') or []:
        src = None
        for i in range(len(chain) - 1, -1, -1):  # 最近的一轮优先
            hit = next((x for x in chain[i].get('results') or [] if x['op'] == r['op'] and x['args'] == r['args']), None)
            if hit:
                src = {'run_id': chain[i]['run_id'], 'round': i + 1, 'result_id': hit['result_id'], 'digest': hit['digest']}
                break
        entry = {'result_id': r['result_id'], 'digest': r['digest']}
        if src:
            entry['same_as'] = src
            entry['matches'] = src['digest'] == r['digest']
            used.add(src['run_id'])
        sources.append(entry)
    state = cont['state']
    history = []
    for i, p in enumerate(chain):
        st = state_of(p) or {}
        if p['run_id'] in used:
            continue
        diff = [_LABEL[k] for k in ('companies', 'years') if st.get(k) and sorted(st[k]) != sorted(state[k])]
        history.append({'run_id': p['run_id'], 'round': i + 1,
                        'reason': ('条件已改变（' + '、'.join(diff) + '），只作历史记录') if diff else '结果已被后续轮次取代，只作历史记录'})
    cont['sources'] = sources
    cont['history'] = history


def verify_sources(rec: dict) -> list[str]:
    """复算后核对：总结中每个结果的摘要哈希须与记下的来源一致。"""
    errs = []
    cont = rec.get('continuation') or {}
    digests = {r['result_id']: r['digest'] for r in rec.get('results') or []}
    for s in cont.get('sources') or []:
        if digests.get(s['result_id']) != s['digest']:
            errs.append(f'{s["result_id"]} 与记录的摘要哈希不一致')
        src = s.get('same_as')
        if src and s.get('matches') and src['digest'] != s['digest']:
            errs.append(f'{s["result_id"]} 与第 {src["round"]} 轮 {src["result_id"]} 的结果不一致')
    return errs
