# free signals: https://194-242-56-10.sslip.io/m/gh
"""Follow-up plans and inspectable evidence derived only from a session-owned snapshot."""
import re
from .company_resolver import extract_mentioned_metrics
from .conclusion import build_catalog
from .continuation import is_summary, plan_continuation, state_of
from .dictionary import get_metric
from .intent import _detect_out_of_bounds, _normalize_text
from .topics import resolve_companies


# “截至 2023 年 6 月 30 日”：按截止日看当时已披露的数据，不是“只看 2023 年”
AS_OF = re.compile(r'(?:截至|截止|到|当时).{0,3}((?:19|20)\d{2})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})')
SINCE = re.compile(r'(?:19|20)\d{2}\s*年?\s*(?:以后|之后|以来|起|开始)')
UNTIL = re.compile(r'(?:19|20)\d{2}\s*年?\s*(?:以前|之前|为止)')


def _after_rejection(eng, rec, parent):
    """G3-4：上一轮被拒绝（如跨币种金额），按拒绝理由的建议追问（“改问净利率”）。

    只改用户这次明确提出的条件：公司、年份沿用被拒绝的原问题，指标等取追问里的。
    新计划照常校验，仍不可比时会再次被拒绝。"""
    panel, q = eng.panel, rec['question']
    if eng.client is not None:
        prev = {'question': parent['question'], 'steps': [], 'state': {},
                'rejected': (parent.get('understanding') or {}).get('reason')}
        return eng.plan(rec, {'previous': prev})
    pq = parent['question']
    own, base = resolve_companies(q, panel), resolve_companies(pq, panel)
    if own['ambiguous'] or own['outside']:
        raise ValueError('追问中的公司不明确或不在原样本中，请填写完整公司名称')
    codes = own['codes'] or base['codes']
    metrics = extract_mentioned_metrics(q) or extract_mentioned_metrics(pq)
    years = sorted(set(int(x) for x in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)', q))) or \
        sorted(set(int(x) for x in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)', pq))) or [max(panel.years)]
    if codes and metrics and all(y in panel.years for y in years) and not own['codes'] and extract_mentioned_metrics(q):
        a = {'metrics': metrics, 'years': years}
        step = ({'op': 'series', 'args': {**a, 'company': codes[0]}} if len(codes) == 1
                else {'op': 'company_compare', 'args': {**a, 'companies': codes}})
        title = ('、'.join(panel.name(c) for c in codes) + ' · ' + '、'.join(map(str, years)) + ' 年 · '
                 + '、'.join(get_metric(m)['zh_name'] for m in metrics))
        rec['understanding'] = {'source': 'branch', 'after_rejection': parent['run_id']}
        return eng._accept_plan(rec, {'intent': title, 'sub_questions': [{'id': 'Q1', 'text': title}],
            'steps': [{**step, 'reason': '按上一轮拒绝理由的建议改问，公司与年份沿用原问题', 'sub_question': 'Q1'}]},
            source='branch')
    rec['question'] = pq + '（' + q + '）'
    return eng.plan(rec, {})


def plan_branch(eng, rec, parent, chain=None):
    panel = eng.panel
    q = rec['question']
    if _detect_out_of_bounds(_normalize_text(q)):
        return eng.plan(rec, {})
    if parent['status'] == 'rejected':
        return _after_rejection(eng, rec, parent)
    from .quarter_research import REQUEST, plan as quarter_plan
    if eng.client is None:
        planned = quarter_plan(eng, rec, parent)
        if planned is not None:
            return planned
    else:
        st = state_of(parent) or {}
        if (st.get('period') or REQUEST.search(q) or AS_OF.search(q)
                or any(s['op'] == 'quarter_series' for s in parent.get('steps') or [])):
            # B4-R4/R5：配置了模型时，期间相关的追问由模型在上一轮计划的基础上修改，程序校验后执行
            if st.get('period') and is_summary(q):
                raise ValueError('总结暂不支持按季度或变化率计算的研究。可在侧栏回看各轮结果，或新建研究查询年度数据后再总结。')
            if parent['status'] == 'needs_clarification':
                rec['question'] = parent['question'] + '（' + q + '）'
            prev = {'question': parent['question'],
                    'steps': [{'op': s['op'], 'args': s['args']} for s in parent.get('steps') or []
                              if s['op'] != 'quarter_series'] or
                             [{'op': 'quarter_series（旧版，请改用 series / company_compare 的 period）', 'args': s['args']}
                              for s in parent.get('steps') or []],
                    'state': st}
            return eng.plan(rec, {'previous': prev})
    if parent['status'] != 'needs_clarification':
        # G2-13 A6：去掉年份、总结刚才的发现
        planned = plan_continuation(eng, rec, parent, chain if chain is not None else [])
        if planned is not None:
            return planned
    args = next((s['args'] for s in parent['steps'] if any(s['args'].get(k)
                 for k in ('companies', 'company', 'target', 'codes'))), {})  # codes：截止日追问的 peer_set 名单
    st = state_of(parent)
    if st and not args.get('target'):
        # 沿用上一轮的上下文（年份取各步骤的并集），而不是第一步的参数（第一步可能只算了最近一年）
        args = {**args, 'years': st['years'], 'metrics': st['metrics']}
        args.pop('metric', None)
        args.pop('year', None)
    codes = args.get('companies') or args.get('codes') or [args.get('company') or args.get('target')]
    matched = resolve_companies(q, panel)
    if matched['ambiguous'] or matched['outside']:
        raise ValueError('追问中的公司不明确或不在原样本中，请填写完整公司名称')
    old_codes = [c for c in codes if c]
    codes = matched['codes'] or old_codes
    if matched['codes'] and re.search(r'再?加上|再加|加入|增加|一起比|也比', q):
        # “再加上比亚迪”：在上一轮公司之上追加，而不是只算新公司
        codes = list(dict.fromkeys([*old_codes, *matched['codes']]))
    asked = extract_mentioned_metrics(q)
    old = args.get('metrics') or ([args['metric']] if args.get('metric') else [])
    metrics = asked or old
    cut = AS_OF.search(q)
    as_of = f'{int(cut[1]):04d}-{int(cut[2]):02d}-{int(cut[3]):02d}' if cut else None
    dates = sorted(set(int(x) for x in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)', AS_OF.sub('', q))))
    prev_years = args.get('years') or [args.get('year') or args.get('end_year') or max(panel.years)]
    years = dates or prev_years
    if len(dates) == 2 and re.search('至|到|[-~—]', q):
        years = list(range(dates[0], dates[1]+1))
    elif len(dates) == 1 and SINCE.search(q):  # “只看 2020 年以后”：沿用上一轮的终止年
        years = [y for y in panel.years if dates[0] <= y <= max(max(prev_years), dates[0])]
    elif len(dates) == 1 and UNTIL.search(q):
        years = [y for y in panel.years if min(min(prev_years), dates[0]) <= y <= dates[0]]
    if as_of and not dates:  # 截止日之前已有年报的年份
        years = [y for y in prev_years if y < int(as_of[:4])] or prev_years
    if any(y not in panel.years for y in years):
        raise ValueError('指定年度不在原研究的样本范围内')
    peer = bool(re.search('同业|同行|行业|排名|排第', q)) or (
        bool(args.get('target')) and not asked and len(years) == 1)
    if peer and len(dates) > 1:
        raise ValueError('同业排名追问请指定一个年度')
    if not codes and not matched['codes'] and parent['status'] != 'needs_clarification':
        raise ValueError('上一项研究没有确定单家公司，请在追问中指明公司')
    if parent['status'] == 'needs_clarification':
        rec['question'] = parent['question'] + '（' + q + '）'
    elif codes and metrics and as_of:
        # 未配置模型时的截止日追问：所列公司按截止日已披露的数据，最近一个已披露年度
        steps = [{'op': 'peer_set', 'args': {'codes': codes, 'year': max(years)}}] if len(codes) > 1 else []
        steps += [{'op': 'cross_section', 'args': {'metric': m, 'year': max(years), 'as_of': as_of,
                                                   **({'peers': {'ref': 'R1'}} if len(codes) > 1 else {'target': codes[0]})}}
                  for m in metrics]
        title = '、'.join(panel.name(c) for c in codes) + f' · 截至 {as_of} · ' + '、'.join(get_metric(m)['zh_name'] for m in metrics)
        rec['understanding'] = {}
        return eng._accept_plan(rec, {'intent': title, 'sub_questions': [{'id': 'Q1', 'text': title}],
            'steps': [{**st, 'reason': '沿用原研究快照，按截止日查看当时已披露的数据', 'sub_question': 'Q1'} for st in steps]},
            source='branch')
    elif codes and metrics and (asked or peer or dates or matched['codes']) and not re.search(
            r'为什么|为何|原因|驱动|筛选|高于|低于|近.{1,2}年|超过|百分|[<>%]|杜邦|现金流质量|持续|分解|增长了多少', q):
        if peer and not asked and len(metrics) > 1:
            raise ValueError('上一步包含多项指标，请指定要与同行比较的指标')
        steps = []
        if peer:
            for code in codes:
                for metric in metrics:
                    a = {'target': code, 'metric': metric, 'year': max(years),
                         'peers': panel.industry(code, max(years))}
                    for key in ('as_of', 'period_window_days', 'order'):
                        if key in args and (key != 'order' or not asked):
                            a[key] = args[key]
                    if re.search('从高到低|降序', q):
                        a['order'] = 'desc'
                    elif re.search('从低到高|升序', q):
                        a['order'] = 'asc'
                    steps.append({'op': 'cross_section', 'args': a})
        else:
            a = {'metrics': metrics, 'years': years}
            if len(codes) == 1:
                steps.append({'op': 'series', 'args': {**a, 'company': codes[0]}})
            else:
                steps.append({'op': 'company_compare', 'args': {**a, 'companies': codes}})
        if len(steps) > rec['budget']['op_steps']:
            raise ValueError('追问超过分析步数预算，请缩小公司或指标范围')
        title = '、'.join(panel.name(c) for c in codes) + ' · ' + '、'.join(map(str, [max(years)] if peer else years))
        title += ' 年 · ' + '、'.join(get_metric(m)['zh_name'] for m in metrics) + ('同业排名' if peer else '')
        rec['understanding'] = {}
        return eng._accept_plan(rec, {'intent': title, 'sub_questions': [{'id': 'Q1', 'text': title}],
            'steps': [{**step, 'reason': '沿用原研究快照，按追问调整分析', 'sub_question': 'Q1'} for step in steps]},
            source='branch')
    elif codes and not matched['codes']:
        rec['question'] = '、'.join(panel.name(c).split('（')[0] for c in codes) + '：' + q
    ctx = {'sample': rec['sample'], 'years': panel.years, 'available_fields': panel.fields,
           'adjacent_years': [y for y in panel.years if y-1 in panel.years and y+1 in panel.years],
           'industries_by_year': {y: panel.industries(y) for y in panel.years},
           'companies': [{'code': c, 'name': panel.name(c)} for c in panel.codes]}
    return eng.plan(rec, ctx)


def inspect_evidence(rec, panel, result_id):
    result = next((r for r in rec['results'] if r['result_id'] == result_id), None)
    if not result:
        raise KeyError('未找到该结果')
    entries = []
    for ref, fact in build_catalog([result], rec['currency']).items():
        if ':funnel[' in ref or ref.endswith(':group_by.threshold'):  # 用户设定的门槛不是计算结果，没有公式和来源
            continue
        item = {'ref': ref, 'label': fact['label'], 'display': fact['display'],
                'exact': str(fact['value']) if fact['value'] is not None else '', 'inputs': []}
        if len(fact['metrics']) == 1:
            metric = fact['metrics'][0]
            try:
                spec = get_metric(metric)
            except KeyError:  # Computed outputs may have no dictionary definition.
                entries.append(item)
                continue
            item['formula'] = spec.get('formula')
            item['definition'] = spec.get('scope_rule')
            # A group statistic has no single-company numerator or denominator.
            if len(fact['names']) == 1 and ref.endswith('.value') and len(fact['years']) == 1:
                y = fact['years'][0]
                codes = [c for c in panel.codes if panel.has_year(c, y) and panel.name(c, y) == fact['names'][0]]
                if len(codes) == 1:
                    c = codes[0]
                    item.update(company=c, period=panel.period(c, y))
                    required = (spec.get('expr_spec') or {}).get('required') or [(metric, [0])]
                    for field, offsets in required:
                        for offset in offsets:
                            v = panel.raw(c, field, y + offset)
                            item['inputs'].append({'field': field, 'year': y + offset,
                                                   'value': str(v) if v is not None else None})
        entries.append(item)
    return {'entries': entries, 'snapshot': (rec.get('snapshot') or {}).get('id') or rec['dataset'],
            'currency': rec['currency'], 'summary': result['summary'], 'operation': result['op']}
