# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G2-13 A3：把已核对的结论排成内容块（content blocks），让正文与图表一起回答问题。

纯函数，不调用模型、不产生新数字。输入是已经过核对的结论（事实、解读、大白话、总结、发现）和计算结果，
输出一组带版本号的内容块。每个块只引用已有的东西：

- ``answer``：开头直接回答问题（一句话总结 → 第一个子问题的大白话 → 第一条事实，按此顺序取第一个存在的；
  程序生成的结论总结只是解读的拼接，若有带发现的事实，开头用第一条带发现的事实）；
- ``notice``：必须先说的提醒（目前只有“问题的前提与数据不符”）；
- ``section``：子问题标题；
- ``paragraph``：子问题的正文。有大白话时只放大白话，解读收进依据；没有大白话时放解读；
  同一句话已作为开头回答时不再重复；
- ``figure``：子问题的关键图，只给结果编号、图的组件名、指标和要标出的年份，数值由前端从结果读取；
  由该子问题事实引用的发现决定（拐点标出转折年，贡献用分解图，两公司差距用对比折线等），
  没有发现时按被引用最多的结果选；多指标结果画本节事实引用最多的指标；“其他”分组不配图；
- ``evidence``：子问题的事实与解读编号（页面默认折叠，点数字可查依据）；
- ``limits``：本次结论用到的发现的限制说明（去重），以及没有答案的子问题。

内容块由结论确定性地生成。复算时不要求与当前排版规则逐字一致（排版规则可以改进），只核对块里没有
未经核对的内容（见 :func:`verify_blocks`）。
"""
from __future__ import annotations

from typing import Any

BLOCKS_VERSION = 'g2-13-blocks-v1'
MAX_FIGURES = 4
MAX_PARAGRAPH_INTERPS = 2

# 每种操作结果能画的图（与前端 defaultOpViews 一致）；None 表示该操作没有合适的图
_OP_FIGURE: dict[str, str | None] = {
    'quarter_series': 'line', 'series': 'line', 'trend': 'line', 'company_compare': 'multi_line', 'cross_section': 'rank_strip',
    'dupont_gap': 'diff_bridge', 'peer_persistence': 'peer_gap', 'threshold_sweep': 'threshold_bars',
    'cash_quality': 'cash_vs_profit', 'metric_pair': 'scatter', 'screen': 'funnel', 'group_compare': 'group_bars',
    'coverage': 'coverage',
}
# 直接回答“为什么 / 在哪”的结果优先作图（与前端 ANSWER_OPS 一致）
_ANSWER_OPS = {'dupont_gap', 'decompose', 'metric_pair', 'threshold_sweep', 'peer_persistence', 'cash_quality'}
_LEAD_FINDINGS = {'turning_point', 'contribution', 'peer_gap', 'pair_gap', 'divergence', 'persistence'}
# 直接回答“谁更高 / 差在哪 / 为什么”的发现优先作开头；单家公司的拐点、持续性次之（G2-13 A6：比较两家公司时开头曾是一家的小拐点）
_LEAD_FIRST = {'pair_gap', 'peer_gap', 'divergence', 'contribution'}
_COMMON_LIMIT = '这是财报数字的变化，不说明经营上的原因'  # 与 findings.LIMIT_ACCOUNTING 相同


def _figure_for_result(r: dict, metric: str | None = None) -> dict[str, Any] | None:
    op, o = r.get('op'), r.get('output') or {}
    if op == 'decompose':
        comp = 'share_bars' if o.get('kind') == 'expense_structure' else 'waterfall'
    elif op == 'company_compare':
        comp = 'multi_line' if len(o.get('years') or o.get('keys') or []) > 1 else 'multi_bar'
    else:
        comp = _OP_FIGURE.get(op or '')
    if not comp:
        return None
    fig: dict[str, Any] = {'result': r['result_id'], 'component': comp}
    if comp in ('line', 'multi_line', 'multi_bar'):
        ms = [m['metric_id'] for m in o.get('metrics') or [] if m.get('metric_id')]
        if op == 'trend':
            pass
        elif metric and metric in ms:
            fig['metric'] = metric
        elif ms:
            fig['metric'] = ms[0]
        else:
            return None
    return fig


def _figure_for_finding(f: dict, by_id: dict[str, dict]) -> dict[str, Any] | None:
    r = by_id.get(f.get('source') or '')
    if r is None:
        return None
    fig = _figure_for_result(r, f.get('metric'))
    if fig is None:
        return None
    if f['type'] == 'turning_point' and fig['component'] in ('line', 'multi_line'):
        fig['mark'] = {'years': list(f['period']['turn']), 'label': '高点' if f['subtype'] == 'peak' else '低点'}
    elif f['type'] == 'range_extreme' and fig['component'] in ('line', 'multi_line'):
        fig['mark'] = {'years': list(f['period']['at']), 'label': '最高' if f['subtype'] == 'high' else '最低'}
    fig['finding'] = f['id']
    return fig


def _path_str(path: list) -> str:
    """结果内的位置写成引用字符串；分数字段（xxx_fraction）按结果清单的命名去掉后缀。"""
    out = ''
    for i, p in enumerate(path):
        if isinstance(p, int):
            out += f'[{p}]'
        else:
            name = p[:-len('_fraction')] if p.endswith('_fraction') else p
            out += name if i == 0 else f'.{name}'
    return out


def _expand_refs(refs: list[str], findings: dict[str, dict]) -> list[str]:
    """发现的数值编号（Xk:名称）按登记的公式还原成结果中的原始位置；其余引用原样保留。"""
    out: list[str] = []

    def walk(fid: str, key: str, depth: int) -> None:
        e = (findings.get(fid) or {}).get('values', {}).get(key)
        if not e or depth > 8:
            return
        fm = e['formula']
        if fm['op'] == 'pick':
            out.append(f'{fm["src"]}:{_path_str(fm["path"])}')
        else:
            for a in fm.get('args') or []:
                walk(fid, a, depth + 1)

    for r in refs:
        head, _, key = r.partition(':')
        if head.startswith('X') and head[1:].isdigit():
            walk(head, key, 0)
        else:
            out.append(r)
    return out


def _metric_counts(fact_list: list[dict], result: dict) -> dict[str, int]:
    """一组事实中引用了某个多指标结果（序列、公司对比）各指标的事实条数。"""
    ms = [m.get('metric_id') for m in (result.get('output') or {}).get('metrics') or []]
    out: dict[str, int] = {}
    for f in fact_list:
        seen: set[str] = set()  # 按事实计数：一条事实对同一指标只算一次
        for r in f.get('refs') or []:
            rid, _, path = r.partition(':')
            if rid != result['result_id'] or not path.startswith('metrics['):
                continue
            try:
                i = int(path[len('metrics['):path.index(']')])
            except ValueError:
                continue
            if 0 <= i < len(ms) and ms[i]:
                seen.add(ms[i])
        for m in seen:
            out[m] = out.get(m, 0) + 1
    return out


def _focus_metric(fig: dict[str, Any], fact_list: list[dict], by_id: dict[str, dict]) -> dict[str, Any]:
    """多指标结果的图画本节事实引用最多的指标；换了指标就去掉只属于原指标的标记。"""
    if 'metric' not in fig:
        return fig
    counts = _metric_counts(fact_list, by_id[fig['result']])
    if not counts:
        return fig
    best = max(counts, key=lambda m: (counts[m], m == fig['metric']))
    if best != fig['metric'] and counts[best] > counts.get(fig['metric'], 0):
        fig = {k: v for k, v in fig.items() if k not in ('mark', 'finding')}
        fig['metric'] = best
    return fig


def _cited_findings(fact_list: list[dict]) -> list[str]:
    seen: list[str] = []
    for f in fact_list:
        ids = ([f['finding']] if f.get('finding') else []) + [r.split(':')[0] for r in f.get('refs') or [] if r.startswith('X')]
        for x in ids:
            if x not in seen:
                seen.append(x)
    return seen


def _chosen(cand: dict[str, Any], choice: str | None) -> bool:
    """候选图是否就是模型指定的图（发现编号或结果编号）。"""
    if not choice:
        return False
    return cand.get('finding') == choice or (choice.startswith('R') and cand['result'] == choice)


def compose_blocks(conclusion: dict, record: dict) -> dict[str, Any]:
    """由已核对的结论生成内容块。"""
    results = record.get('results') or []
    by_id = {r['result_id']: r for r in results}
    facts = {f['id']: f for f in conclusion.get('facts') or []}
    interps = {i['id']: i for i in conclusion.get('interpretations') or []}
    findings = {f['id']: f for f in ((conclusion.get('findings') or {}).get('items') or [])}
    subq = {q['id']: q.get('text') for q in record.get('sub_questions') or []}
    plain_by_q = dict(conclusion.get('plain') or {})

    groups: list[dict[str, Any]] = []
    for a in conclusion.get('answers') or []:
        groups.append({'sub_question': a.get('sub_question'), 'title': subq.get(a.get('sub_question')),
                       'facts': [x for x in a.get('facts') or [] if x in facts],
                       'interps': [x for x in a.get('interpretations') or [] if x in interps],
                       'plain': a.get('plain') or plain_by_q.get(a.get('sub_question')),
                       'figure_choice': a.get('figure') if isinstance(a.get('figure'), str) else None})
    if not groups and len(subq) > 1:
        # 程序写的结论没有按子问题分组：按事实引用的结果（或发现的来源结果）归到该结果所属的子问题（G2-13 A6：总结按指标分节）
        step_q = {f'R{i + 1}': st.get('sub_question') for i, st in enumerate(record.get('steps') or [])}

        def q_of(f: dict) -> str | None:
            rids = [r.split(':')[0] for r in f.get('refs') or []]
            rids = [(findings.get(r) or {}).get('source') if r.startswith('X') else r for r in rids]
            qs = {step_q.get(r) for r in rids if r} - {None}
            return qs.pop() if len(qs) == 1 else None

        for qid, text in subq.items():
            fs = [x for x, f in facts.items() if q_of(f) == qid]
            if not fs:
                continue
            ins = [x for x, i in interps.items() if i.get('based_on') and set(i['based_on']) <= set(fs)]
            groups.append({'sub_question': qid, 'title': text, 'facts': fs, 'interps': ins,
                           'plain': plain_by_q.get(qid), 'figure_choice': None})
    used = {x for g in groups for x in g['facts'] + g['interps']}
    rest_f = [x for x in facts if x not in used]
    rest_i = [x for x in interps if x not in used]
    if not groups or rest_f or rest_i:
        groups.append({'sub_question': None, 'title': '其他' if groups else None, 'facts': rest_f, 'interps': rest_i,
                       'plain': None, 'other': bool(groups)})

    items: list[dict[str, Any]] = []

    def add(block: dict[str, Any]) -> dict[str, Any]:
        block = {'id': f'B{len(items) + 1}', **block}
        items.append(block)
        return block

    # 1. 开头直接回答
    lead: dict[str, Any] | None = None
    tk = conclusion.get('takeaway')
    # 程序生成的结论：总结只是解读的拼接，开头改用程序找出的发现（草稿已把发现排在最前）
    # 异常值、区间高低点、门槛敏感性、反证是背景信息，不作开头（G2-13 A5：快速回答“排第几”时开头曾是异常值）
    found_first = None
    # 先在主问题（第一个子问题）里找，没有发现就用它的第一条事实；其余子问题是补充的背景，不能抢在答案前面（G7-4）
    main = [g for g in groups if len(subq) > 1 and g['sub_question'] == next(iter(subq)) and g['facts']]
    for scope in ([main, groups] if main else [groups]):
        for kinds in (_LEAD_FIRST, _LEAD_FINDINGS):
            found_first = next((f for g in scope for x in g['facts'] for f in [facts[x]]
                                if (findings.get(f.get('finding') or '') or {}).get('type') in kinds), None)
            if found_first is not None:
                break
        if found_first is None and scope is main:
            found_first = next((f for g in main for x in g['facts'] for f in [facts[x]] if not f.get('finding')), None)
        if found_first is not None:
            break
    if conclusion.get('source') == 'rule' and found_first is None:
        # 没有可作开头的发现时，用第一条直接给出数值的事实（如“排第 5 位”），比解读拼成的总结更直接
        found_first = next((f for g in groups for x in g['facts'] for f in [facts[x]] if not f.get('finding')), None)
    if conclusion.get('source') == 'rule' and found_first is not None:
        lead = {'type': 'answer', 'source': 'fact', 'text': found_first['text'], 'based_on': [found_first['id']]}
    elif tk and tk.get('text'):
        lead = {'type': 'answer', 'source': 'takeaway', 'text': tk['text'], 'based_on': list(tk.get('based_on') or [])}
    else:
        for g in groups:
            if g['plain'] and g['plain'].get('text'):
                lead = {'type': 'answer', 'source': 'plain', 'sub_question': g['sub_question'], 'text': g['plain']['text'],
                        'based_on': list(g['plain'].get('based_on') or [])}
                break
        if lead is None:
            first = next((facts[x] for g in groups for x in g['facts']), None)
            if first is not None:
                lead = {'type': 'answer', 'source': 'fact', 'text': first['text'], 'based_on': [first['id']]}
    if lead:
        add(lead)
    # 开头用了某条发现时，所在一节的图就画这条发现，让图与开头的回答对应
    lead_finding = facts[lead['based_on'][0]].get('finding') if lead and lead['source'] == 'fact' else None

    # 2. 必须先说的提醒：前提与数据不符
    for f in findings.values():
        if f['type'] == 'counter' and f['subtype'] == 'premise_false':
            add({'type': 'notice', 'kind': 'premise_false', 'text': f['text'], 'finding': f['id']})

    # 3. 逐个子问题：标题 → 正文 → 关键图 → 依据
    used_results: set[str] = set()
    used_findings: list[str] = []
    n_fig = 0
    unanswered: list[str] = []
    multi = sum(1 for g in groups if g['facts'] or g['interps'] or g['plain']) > 1
    for g in groups:
        if not (g['facts'] or g['interps'] or g['plain']):
            if g['title']:
                unanswered.append(g['title'])
            continue
        q = g['sub_question']
        if g['title'] and multi:  # 只有一节时，子问题标题多是复述原问题，不显示
            add({'type': 'section', 'sub_question': q, 'title': g['title']})
        lead_is_this_plain = lead is not None and lead.get('source') == 'plain' and lead.get('sub_question') == q
        in_lead = set((lead or {}).get('based_on') or [])  # 开头已经依据的解读不再单独成段
        para_interps: list[str] = []
        if g['plain'] and g['plain'].get('text'):
            if not lead_is_this_plain:
                add({'type': 'paragraph', 'kind': 'plain', 'sub_question': q, 'text': g['plain']['text'],
                     'based_on': list(g['plain'].get('based_on') or [])})
        else:
            para_interps = [x for x in g['interps'] if x not in in_lead][:MAX_PARAGRAPH_INTERPS]
            for iid in para_interps:
                add({'type': 'paragraph', 'kind': 'interpretation', 'sub_question': q, 'text': interps[iid]['text'],
                     'based_on': list(interps[iid].get('based_on') or [])})
        fact_list = [facts[x] for x in g['facts']]
        cited = [x for x in _cited_findings(fact_list) if x in findings]
        # 计数用：发现编号还原成结果位置，引用发现的事实也算作引用了对应结果
        flat = [{**f, 'refs': _expand_refs(f.get('refs') or [], findings)} for f in fact_list]
        used_findings += [x for x in cited if x not in used_findings]
        if n_fig < MAX_FIGURES and not g.get('other'):  # “其他”分组只放依据，不配图
            # 候选：本节引用的发现对应的图，以及本节事实直接引用的结果的图。排序：
            # 0) 模型为本子问题指定的图（answers[].figure，须是本节引用的结果或发现，否则忽略）最优先，
            #    其次是开头所用发现对应的图；
            # 1) 直接回答“为什么 / 在哪”的结果（拆解、差距分解、门槛扫描等）优先；
            # 2) 其次是本节事实引用最多的指标或结果（发现编号先还原成结果位置再计数）；
            # 3) 同分时发现对应的图（带拐点等标记）优先；4) 最后按先后顺序。
            counts: dict[str, int] = {}
            for f in flat:
                for rid in {r.split(':')[0] for r in f.get('refs') or []}:  # 按事实计数
                    if rid in by_id:
                        counts[rid] = counts.get(rid, 0) + 1
            cands = [c for c in (_figure_for_finding(findings[fid], by_id) for fid in cited) if c]
            have = {c['result'] for c in cands}
            cands += [c for c in (_figure_for_result(by_id[rid]) for rid in counts if rid not in have) if c]
            cands = [_focus_metric(c, flat, by_id) for c in cands if c['result'] not in used_results]

            def rank(c: dict[str, Any]) -> tuple:
                r = by_id[c['result']]
                score = _metric_counts(flat, r).get(c['metric'], 0) if 'metric' in c else counts.get(c['result'], 0)
                return (_chosen(c, g.get('figure_choice')),
                        lead_finding is not None and c.get('finding') == lead_finding,
                        r.get('op') in _ANSWER_OPS, score, 'finding' in c, -cands.index(c))

            fig = max(cands, key=rank) if cands else None
            if fig is not None:
                fact_for_fig = next((f['id'] for f in fact_list
                                     if any(r.split(':')[0] in (fig['result'], fig.get('finding')) for r in f.get('refs') or [])
                                     or f.get('finding') == fig.get('finding')), None)
                add({'type': 'figure', 'sub_question': q, **fig, 'fact': fact_for_fig,
                     **({'chosen_by': 'model'} if _chosen(fig, g.get('figure_choice')) else {})})
                used_results.add(fig['result'])
                n_fig += 1
        ev_interps = [x for x in g['interps'] if x not in para_interps]
        if g['facts'] or ev_interps:
            add({'type': 'evidence', 'sub_question': q, 'facts': list(g['facts']), 'interpretations': ev_interps})

    # 4. 限制：所用发现的限制（去重；“财报数字不说明经营原因”合并为一条）与没有答案的子问题
    lim: list[dict[str, Any]] = []
    seen_text: set[str] = set()
    common = False
    for fid in used_findings:
        for t in findings[fid].get('limits') or []:
            if t == _COMMON_LIMIT:
                common = True
                continue
            if t not in seen_text:
                seen_text.add(t)
                lim.append({'text': t, 'finding': fid})
    for t in unanswered:
        lim.append({'text': f'现有结果不足以回答：{t}', 'kind': 'unanswered'})
    if common and not any('不说明经营上的原因' in x['text'] for x in lim):  # 已有同义的限制时不再重复
        lim.append({'text': '文中描述的是财报数字的变化，不说明经营上的原因', 'kind': 'accounting'})
    if lim:
        add({'type': 'limits', 'items': lim})
    return {'version': BLOCKS_VERSION, 'items': items}


_LIMIT_TEMPLATES = ('文中描述的是财报数字的变化，不说明经营上的原因',)


def verify_blocks(stored: dict, conclusion: dict, record: dict) -> list[str]:
    """复算核对：内容块不得带入未经核对的内容。

    不要求与当前排版规则逐字一致（排版规则可以改进，旧记录照常复算），只检查：
    文字逐字来自已核对的总结、大白话、解读或事实；引用的编号都存在；图引用的结果存在、组件是该结果能画的图、
    指标与标记年份在结果范围内；限制说明来自所用发现登记的限制，或固定说法。
    """
    if stored.get('version') != BLOCKS_VERSION:
        return [f'未知的内容块版本：{stored.get("version")}']
    errs: list[str] = []
    facts = {f['id']: f for f in conclusion.get('facts') or []}
    interps = {i['id']: i for i in conclusion.get('interpretations') or []}
    claims = set(facts) | set(interps)
    texts = {f['text'] for f in facts.values()} | {i['text'] for i in interps.values()}
    tk = conclusion.get('takeaway') or {}
    if tk.get('text'):
        texts.add(tk['text'])
    for pl in list((conclusion.get('plain') or {}).values()) + [a.get('plain') for a in conclusion.get('answers') or []]:
        if pl and pl.get('text'):
            texts.add(pl['text'])
    findings = {f['id']: f for f in ((conclusion.get('findings') or {}).get('items') or [])}
    limits_ok = {t for f in findings.values() for t in f.get('limits') or []} | set(_LIMIT_TEMPLATES)
    by_id = {r['result_id']: r for r in record.get('results') or []}
    subq = {q.get('text') for q in record.get('sub_questions') or []} | {'其他'}
    for b in stored.get('items') or []:
        bid, t = b.get('id'), b.get('type')
        where = f'{bid}（{t}）'
        if t in ('answer', 'paragraph'):
            if b.get('text') not in texts:
                errs.append(f'{where} 的文字不是已核对的内容')
            bad = [x for x in b.get('based_on') or [] if x not in claims]
            if bad:
                errs.append(f'{where} 依据的编号不存在：{"、".join(bad)}')
        elif t == 'notice':
            f = findings.get(b.get('finding') or '')
            if f is None or f.get('text') != b.get('text'):
                errs.append(f'{where} 的提醒不是程序找出的发现')
        elif t == 'section':
            if b.get('title') not in subq:
                errs.append(f'{where} 的标题不是子问题')
        elif t == 'figure':
            r = by_id.get(b.get('result') or '')
            if r is None:
                errs.append(f'{where} 引用的结果不存在')
                continue
            base = _figure_for_result(r, b.get('metric'))
            if base is None or base['component'] != b.get('component'):
                errs.append(f'{where} 的图不是该结果能画的图')
            ms = [m.get('metric_id') for m in (r.get('output') or {}).get('metrics') or []]
            if b.get('metric') and b['metric'] not in ms:
                errs.append(f'{where} 的指标不在结果中')
            ys = set((r.get('output') or {}).get('years') or []) | {
                p.get('year') for m in (r.get('output') or {}).get('metrics') or [] for p in m.get('points') or []} | {
                p.get('year') for p in (r.get('output') or {}).get('points') or [] if isinstance(p, dict)}  # 走势类结果的逐年数值
            for y in (b.get('mark') or {}).get('years') or []:
                if y not in ys:
                    errs.append(f'{where} 标出的 {y} 年不在结果中')
            if b.get('finding') and b['finding'] not in findings:
                errs.append(f'{where} 引用的发现不存在')
            if b.get('fact') and b['fact'] not in facts:
                errs.append(f'{where} 关联的事实不存在')
        elif t == 'evidence':
            bad = [x for x in (b.get('facts') or []) + (b.get('interpretations') or []) if x not in claims]
            if bad:
                errs.append(f'{where} 引用的编号不存在：{"、".join(bad)}')
        elif t == 'limits':
            for it in b.get('items') or []:
                txt = it.get('text') or ''
                if it.get('kind') == 'unanswered':
                    if not (txt.startswith('现有结果不足以回答：') and txt[len('现有结果不足以回答：'):] in subq):
                        errs.append(f'{where} 的说明不是未回答的子问题')
                elif txt not in limits_ok:
                    errs.append(f'{where} 的限制说明不是程序登记的限制')
        else:
            errs.append(f'{where} 是未知的块类型')
    return errs
