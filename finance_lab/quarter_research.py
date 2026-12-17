# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Quarterly operations use only the parent study's frozen disclosure inputs."""
import re

QUARTERS = '一二三四'
REQUEST = re.compile(r'上半年|季度|单季|财季|季报|季末|[一二三四五六七八九十两\d]个?季|[Qq][1-4]|TTM|滚动四季|滚动十二个月', re.I)


_CN = {'一': 1, '两': 2, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
       '十一': 11, '十二': 12}
_ADD = re.compile(r'再加上?|加上|加入|增加|也看|也加|补上|并入')
_TO_ANNUAL = re.compile(r'切回年报|切回年度|换成年度|改成年度|改回年度|回到年度|看年度|按年度|年度口径|改看全年|换成全年')
_COUNT = re.compile(r'(?:最近|近|过去|前)\s*(\d{1,2}|十[一二]?|[一两二三四五六七八九])\s*个?\s*(?:季度|季|财季)')
_ONE_Q = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*(?:财?年)?\s*(?:第?\s*([一二三四1-4])\s*(?:季度|季)|[Qq]([1-4]))')
_YEAR_ALL = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*财?年?\s*(?:各|每|全部|四个)\s*季')


_Q_ONLY = re.compile(r'第\s*([一二三四1-4])\s*(?:季度|季)|[Qq]([1-4])')
# 年份后列举的多个季度：“2024 年第二季度和第三季度”“2024 年二、三季度”“2024 年 Q2、Q3”
_FIRST3 = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*财?年?\s*前三季度?')
_LISTED_Q = re.compile(r'(?<![前后近动个])第?\s*([一二三四1-4](?:\s*[、和与及,，]\s*第?\s*[一二三四1-4])*)\s*(?:季度|季)(?!累计)'
                       r'|[Qq]([1-4])')


def _listed_quarters(q: str) -> list[str]:
    """按年份分段，取每段里列举的季度；只写一次年份时后面的季度都归这一年（B7 审阅 09）。"""
    years = list(re.finditer(r'(?<!\d)((?:19|20)\d{2})(?!\d)', q))
    out: list[str] = []
    for i, m in enumerate(years):
        seg = q[m.end(): years[i + 1].start() if i + 1 < len(years) else len(q)]
        qs: list[int] = []
        for t in _LISTED_Q.finditer(seg):
            toks = [t.group(2)] if t.group(2) else re.findall(r'[一二三四1-4]', t.group(1))
            qs += [int(c) if c.isdigit() else QUARTERS.index(c) + 1 for c in toks]
        out += [f'{m.group(1)}Q{n}' for n in dict.fromkeys(qs)]
    return list(dict.fromkeys(out))


def _anchor_year(old_p: dict | None, old: dict) -> int:
    """追问只说“第一季度”时取上一轮期间的最后一个财年。"""
    if old_p and old_p['frequency'] == 'quarter':
        r = old_p['range']
        if r['type'] == 'span':
            return int(r['end'][:4])
        if r['type'] == 'list':
            return int(r['periods'][-1][:4])
    return max(old.get('years') or [0])


def _count(tok: str) -> int:
    return int(tok) if tok.isdigit() else _CN[tok]


def _range_text(period: dict) -> str:
    r = period['range']
    unit = '季' if period['frequency'] == 'quarter' else '年'
    if r['type'] == 'latest':
        return f'最近 {r["count"]} 个{"季度" if unit == "季" else "财年"}'
    if r['type'] == 'span':
        return f'{r["start"]}–{r["end"]}'
    return '、'.join(r['periods'])


def plan(eng, rec, parent=None):
    """未配置模型时的季度规则兜底：生成带 period/transform 的 series 或 company_compare（B4-R4）。

    配置了模型时不走这里（首问与追问都由模型规划）。追问沿用上一轮的公司、指标、期间和变换，只改用户提到的条件。
    """
    from .company_resolver import extract_mentioned_metrics
    from .continuation import excluded_years, is_summary, state_of
    from .dictionary import get_metric
    from .ops.engine import OpsValidationError
    from .periods import measure_zh
    from .period_values import STOCK_FIELDS, growth_base, quarter_metrics
    from .topics import resolve_companies

    q = rec['question']
    old = (state_of(parent) if parent else None) or {}
    old_p, old_t = old.get('period'), old.get('transform')
    old_q = bool(old_p and old_p['frequency'] == 'quarter') or any(
        s['op'] == 'quarter_series' for s in (parent or {}).get('steps') or [])
    if parent and (parent.get('understanding') or {}).get('source') == 'quarter' \
            and parent['status'] == 'needs_clarification' and not REQUEST.search(q):
        q = parent['question'] + ' ' + q
    to_annual = bool(_TO_ANNUAL.search(q))
    cutoff = re.search(r'截至?\s*(\d{4})[-年]\s*(\d{1,2})[-月]\s*(\d{1,2})日?', q)
    if cutoff:
        q = q.replace(cutoff.group(), '')
    if not REQUEST.search(q) and not old_q and not old_p:
        return None
    if old_p and not old_q and not REQUEST.search(q):
        return None  # 年度期间的追问交给原有规则

    def ask(reason):
        rec.update(status='needs_clarification',
                   understanding=dict(source='quarter', reason=reason, clarification={'question': reason}))
        return rec

    if '截至' in q or (cutoff and to_annual):
        return ask('请指定完整的季度查询截止日期，例如截至 2024 年 10 月 31 日。')
    if re.search('全年|年报', q) and REQUEST.search(q) and not to_annual:
        return ask('请分别查询年度和季度，避免混合口径。')
    if is_summary(q):
        return ask('总结暂不支持季度结果。可在侧栏回看各轮季度研究，或新建研究查询年度数据后再总结。')
    if excluded_years(q):
        return ask('季度研究不能去掉年份。请直接说要看的期间，例如“最近八个季度”或“2024 年各季度”。')

    # 公司：提到新公司且带“再加上”→ 并入；只提新公司 → 换成；没提 → 沿用
    matches = resolve_companies(q, eng.panel)
    if matches['outside'] or matches['ambiguous']:
        return ask('请指定当前样本中的公司（一次 1–5 家）。')
    olds = list(old.get('companies') or [])
    if matches['codes'] and _ADD.search(q) and olds:
        codes = olds + [c for c in matches['codes'] if c not in olds]
    else:
        codes = matches['codes'] or olds
    if not 1 <= len(codes) <= 5:
        return ask('季度查询一次看 1–5 家公司，请指定当前样本中的公司。')
    if not any(eng.panel.quarter_data.get(c) for c in codes):
        return ask('这份快照没有这些公司的季度数据。请选择有季度数据的公司，或改问年度数据。')

    # 指标
    metrics = extract_mentioned_metrics(q) or list(old.get('metrics') or [])
    previous = [s['args']['period'] for s in (parent or {}).get('steps', []) if s['args'].get('period')]
    if len({p.get('basis') for p in previous}) > 1:
        choices = [p for p in previous if p.get('basis') == ('ytd' if re.search('累计|上半年', q) else 'single')]
        if not re.search('累计|上半年|单季|第二季度', q) or not choices:
            return ask('上一轮同时有累计和单季。要按上半年累计还是第二季度单季继续？')
        old_p = choices[0]
    if '下半年' in q:
        return ask('下半年没有单独披露。可以分别查看第三、第四季度单季，或用年报全年减上半年累计：请说明要哪一种，'
                   '例如“2024 年第三季度和第四季度营收”。')
    half = '上半年' in q
    paired = half and bool(re.search(r'第?[二2]季度|[Qq]2', q))
    if half and not metrics and '收入' in q:
        metrics = ['revenue']
    if '经营现金流' in q and '跟得上' in q and '利润' in q:
        if eng.panel.quarter_manifest.get('version_policy') == 'annual_filing_date' and '归母' not in q:
            return ask('这份季度表只有归母净利润，是否用经营现金流与归母净利润比较？')
        metrics = ['operating_cash_flow', 'parent_profit' if '归母' in q else 'profit']
        old_t = None
    growth_asked = False
    if not to_annual:  # “营收同比增速”在季度里是营收加同比增速变换
        base = [growth_base(m) for m in metrics]
        growth_asked = any(base)
        metrics = list(dict.fromkeys(b or m for b, m in zip(base, metrics)))
    ok = set(quarter_metrics())
    if not metrics or len(metrics) > 3 or (not to_annual and any(m not in ok for m in metrics)):
        return ask('季度可查：营收、营业成本、净利润、经营现金流、总资产、总负债，以及毛利率、净利率、资产负债率、净现比、经营现金流营收比。请选 1–3 项。')
    stock = any(m in STOCK_FIELDS or m == 'debt_to_assets' for m in metrics)
    if stock and not all(m in STOCK_FIELDS or m == 'debt_to_assets' for m in metrics):
        return ask('流量指标（营收、利润、现金流）和季末余额（资产、负债）请分开查询。')
    ratio = all(get_metric(m)['unit'] in ('%', 'ratio') for m in metrics)
    if any(get_metric(m)['unit'] in ('%', 'ratio') for m in metrics) and not ratio:
        return ask('金额和比率请分开查询（比率只看差额，金额可看增速）。')

    # 取值口径
    if to_annual:
        basis = 'reported'
    elif stock:
        if re.search('滚动|TTM|年初至今|累计', q, re.I):
            return ask('资产、负债等余额只能看季末值，不能做滚动四季或累计。')
        basis = 'reported'
    elif re.search('TTM|滚动', q, re.I):
        basis = 'ttm'
    elif half or re.search('年初至今|累计', q) or _FIRST3.search(q):
        basis = 'ytd'
    elif re.search('单季', q):
        basis = 'single'
    else:
        basis = (old_p or {}).get('basis') if old_q and (old_p or {}).get('basis') in ('single', 'ytd', 'ttm') else 'single'

    # 变换
    comp = 'yoy' if re.search('同比|上年同季|去年同季|上年同期|去年同期', q) else \
        'previous' if re.search(r'环比|上一?个?季度?|上季', re.sub('最近一个?季度?', '', q)) else None
    kind = 'growth_rate' if re.search('增速|增长率|增幅|涨幅|%|百分比', q) else \
        'difference' if re.search('增减|差额|变化额|增加了多少|减少了多少|百分点', q) else None
    if re.search('水平|本身|原值|金额是多少|单季值|季末值', q):
        transform = {'type': 'level'}
    elif comp or kind or growth_asked:
        transform = {'type': kind or ('difference' if ratio else 'growth_rate'), 'comparison': comp or 'yoy'}
    else:
        transform = dict(old_t) if old_t else {'type': 'level'}
    if transform['type'] == 'growth_rate' and ratio:
        transform['type'] = 'difference'

    if to_annual and '排名' in q:
        if not old_q or not old_p or len(metrics) != 1 or old_p.get('as_of') or old_t and old_t.get('type') != 'level':
            return ask('请指定要对照的单个季度和一项原值指标。')
        year = _anchor_year(old_p, old)
        if not year or old_p['range']['type'] != 'list' or len(old_p['range']['periods']) != 1:
            return ask('要与哪一个季度的排名比较？请先查看该季度的单项指标。')
        common = {'metric':metrics[0]}
        if len(codes) == 1:
            common['target'] = codes[0]
        rec['understanding'] = {}
        title = f'{year} 年{get_metric(metrics[0])["zh_name"]}排名对照（各期有效样本可能不同）'
        steps = [dict(op='cross_section', args=dict(common, period=old_p), reason='原期间排名', sub_question='Q1'),
                 dict(op='cross_section', args=dict(common, year=year), reason='同年年报排名', sub_question='Q1')]
        try:
            return eng._accept_plan(rec, dict(intent=title, sub_questions=[dict(id='Q1', text=title)], steps=steps), source='quarter')
        except OpsValidationError as exc:
            return ask(f'该年度暂时无法对照：{exc}')

    # 范围
    if to_annual:
        ys = sorted(set(map(int, re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)', q))))
        rng = {'type': 'list', 'periods': [str(y) for y in ys]} if ys else {'type': 'latest', 'count': 3}
        period = {'frequency': 'annual', 'range': rng}
        if old_p and old_p.get('as_of'):  # B7 审阅 06：切回年度时沿用截止日，只取当时已披露的年报
            period['as_of'] = old_p['as_of']
    else:
        one = _ONE_Q.findall(q)
        listed = _listed_quarters(q)
        first3 = _FIRST3.search(q)
        whole = _YEAR_ALL.findall(q)
        cnt = _COUNT.search(q)
        if re.search(r'[Qq](?![1-4](?![0-9]))[0-9]|第[五六七八九0]季', q):
            return ask('请指定第一至第四季度。')
        if half:
            years = set(re.findall(r'(?:19|20)\d{2}', q))
            if len(years) > 1 or re.search('第一季度|第三季度|第四季度|[Qq][134]|滚动|TTM', q):
                return ask('请分别指定累计期间和单季期间。')
            if not years and not old_p and not old.get('years'):
                return ask('要查看哪一年的上半年？')
            y = next(iter(years)) if years else _anchor_year(old_p, old)
            rng = {'type':'list', 'periods':[f'{y}Q2']}
        elif first3:  # “2024 年前三季度”＝截至第三季度的年初至今累计，不是最近三个季度
            rng = {'type': 'list', 'periods': [f'{first3.group(1)}Q3']}
        elif one or listed:
            keys = [f'{y}Q{(int(q2) if q2 else "一二三四".index(qc) + 1 if not qc.isdigit() else int(qc))}' for y, qc, q2 in one]
            if set(keys) <= set(listed):  # 年份只写一次、后面列举多季（“2024 年第二、三季度”）
                keys = listed
            rng = {'type': 'list', 'periods': sorted(keys, key=lambda k: (k[:4], k[-1]))}
        elif whole:
            y = int(whole[0])
            rng = {'type': 'span', 'start': f'{y}Q1', 'end': f'{y}Q4'}
        elif cnt:
            rng = {'type': 'latest', 'count': _count(cnt.group(1))}
        elif _Q_ONLY.search(re.sub(r'滚动四季|上一?个?季度?|上季|上年同季|去年同季', '', q)) and (old_p or old.get('years')):
            m = _Q_ONLY.search(re.sub(r'滚动四季|上一?个?季度?|上季|上年同季|去年同季', '', q))
            qn = int(m.group(2)) if m.group(2) else '一二三四'.index(m.group(1)) + 1 if not m.group(1).isdigit() else int(m.group(1))
            rng = {'type': 'list', 'periods': [f'{_anchor_year(old_p, old)}Q{qn}']}
        elif re.search('最近一个?季度?|最新一个?季度?', q):
            rng = {'type': 'latest', 'count': 1}
        elif re.search(r'(?<!\d)(?:19|20)\d{2}(?!\d)', q):
            y = max(map(int, re.findall(r'(?<!\d)((?:19|20)\d{2})(?!\d)', q)))
            rng = {'type': 'span', 'start': f'{y}Q1', 'end': f'{y}Q4'}
        elif old_q and old_p:
            rng = old_p['range']
        elif old.get('years'):  # 年度研究上追问“按季度看”：看上一轮最近一个财年的四个季度
            y = max(old['years'])
            rng = {'type': 'span', 'start': f'{y}Q1', 'end': f'{y}Q4'}
        else:
            rng = {'type': 'latest', 'count': 4}
        if rng['type'] != 'latest':
            have = {int(y) for c in codes for y in eng.panel.quarter_data.get(c, {})}
            ks = rng.get('periods') or [rng['start'], rng['end']]
            if not all(int(k[:4]) in have for k in ks):
                return ask('快照没有这些财季的数据。可选财年为 ' + '、'.join(map(str, sorted(have))) + '。')
        period = {'frequency': 'quarter', 'basis': basis, 'range': rng}
        if cutoff:
            from datetime import date
            try:
                period['as_of'] = date(*map(int, cutoff.groups())).isoformat()
            except ValueError:
                return ask('请输入有效的截止日期。')
        elif old_q and old_p and old_p.get('as_of'):
            period['as_of'] = old_p['as_of']
        if re.search('自然季度|日历季度|按日历', q):
            period['alignment'] = 'calendar'
        elif old_q and old_p and old_p.get('alignment') == 'calendar':
            period['alignment'] = 'calendar'
    if not to_annual and basis == 'reported':
        period.pop('basis', None)
    args = {'metrics': metrics, 'period': period}
    if transform['type'] != 'level':
        args['transform'] = transform
    step = ({'op': 'series', 'args': {'company': codes[0], **args}} if len(codes) == 1
            else {'op': 'company_compare', 'args': {'companies': codes, **args}})
    names = '、'.join(eng.panel.name(c).split('（')[0] for c in codes)
    zh = '、'.join(measure_zh(get_metric(m)['zh_name'], period if period['frequency'] == 'quarter' else None, transform,
                              stock=stock) for m in metrics)
    title = f'{names} · {_range_text(period)} · {zh}'
    rec['understanding'] = {}
    try:
        if paired:
            if basis != 'ytd' or transform['type'] != 'level':
                return ask('请分别指定累计和单季的计算方式。')
            single = dict(step, args=dict(step['args'], period=dict(period, basis='single')))
            # B7 审阅 11：“上半年累计营收和第二季度净利润”——两个子句各有指标时，各自只算自己的指标
            h_at, q_at = q.index('上半年'), re.search(r'第?[二2]季度|[Qq]2', q).start()
            clauses = (q[h_at:q_at], q[q_at:]) if h_at < q_at else (q[h_at:], q[q_at:h_at])
            own = [[m for m in metrics if m in {growth_base(x) or x for x in extract_mentioned_metrics(c)}] for c in clauses]
            if all(own) and own[0] != own[1]:
                step = dict(step, args=dict(step['args'], metrics=own[0]))
                single = dict(single, args=dict(single['args'], metrics=own[1]))
            return eng._accept_plan(rec, dict(intent=f'{names} · {y} 年上半年累计与第二季度单季 · {zh}',
                sub_questions=[dict(id='Q1', text='上半年累计'), dict(id='Q2', text='第二季度单季')],
                steps=[dict(**step, reason='上半年累计', sub_question='Q1'),
                       dict(**single, reason='第二季度单季', sub_question='Q2')]), source='quarter')
        return eng._accept_plan(rec, dict(intent=title, sub_questions=[dict(id='Q1', text=title)],
                                          steps=[dict(**step, reason=title, sub_question='Q1')]), source='quarter')
    except OpsValidationError as exc:
        return ask(f'这个组合暂时算不了：{exc}')
