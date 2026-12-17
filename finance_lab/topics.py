# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G2-3 研究专题与多公司对比的规则通道。

内置规则（intent.py）面向单一任务；这里识别三类研究专题和 2–5 家公司的同口径对比，
直接给出由受控操作组成的研究计划。只做识别与编排，不计算任何数字。

- 多公司对比：问题里能唯一识别出 2–5 家公司并提到指标时，只比较这些公司；
  没写年份时默认取所有公司都有数据的最近一年，并在“默认设置”里写明，不悄悄换成全行业排名。
- 专题一 cash_quality：利润增长，钱收回来了吗？
- 专题二 roe_drivers：ROE 变化靠什么？
- 专题三 peer_edge：公司比同行强在哪里，能持续吗？
"""
from __future__ import annotations

import re
from typing import Any

from . import semantics as _sem
from .company_resolver import extract_mentioned_metrics, resolve_company_mentions
from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id, get_metric
from .hypotheses import validate_hypotheses
from .ops.panel import Panel

TOPICS_VERSION = 'g2-topics-v2'  # v2：两家公司 ROE 高低之问改用 dupont_gap（G2-12 阶段 3）
MAX_COMPANIES = 5
DEFAULT_SPAN = 5

TOPIC_ZH = {
    'company_compare': '多公司同口径对比',
    'cash_quality': '利润增长，钱收回来了吗',
    'roe_drivers': 'ROE 变化靠什么',
    'peer_edge': '比同行强在哪里，能持续吗',
    'profit_diagnosis': '盈利能力为什么变化（假设与反证）',
}

_CASH_RE = re.compile(r'(钱|现金).{0,6}(收回|回来|到手|进账|收到)|回款|含金量|利润质量|盈利质量|收益质量|纸面利润|真金白银'
                      r'|现金流.{0,8}(利润|盈利|赚)|(利润|盈利|赚的钱).{0,8}现金流?')
_ROE_RE = re.compile(r'(roe|净资产收益率)', re.I)
# “A 的 ROE 为什么比 B 高”问的是两家公司同一年的差距，不是各自随时间的变化
_GAP_RE = re.compile(r'比.{1,16}?(高|低|好|差|强|弱|多|少)|不如|高于|低于|差距|差在|差异|领先|落后')
_POS_RE = re.compile(r'同行|同业|行业(里|中|内)|位置|分位|排名|象限')
_ROE_WHY_RE = re.compile(r'靠什么|靠的是|为什么|为何|驱动|来自|来源|原因|拆解|拆分|怎么来|哪些因素|什么因素|贡献')
_EDGE_RE = re.compile(r'(比|相比|相对|跑赢|胜过|强于|优于|超过).{0,4}(同行|同业|行业|对手|竞争者)|强在哪|好在哪|优势|护城河'
                      r'|能(否|不能)?持续|可持续|持续性|领先.{0,3}(同行|同业|行业)')
_DIAG_WHY_RE = re.compile(r'为什么|为何|怎么回事|什么原因|原因|因为什么|怎么会')
_DIAG_WHAT_RE = re.compile(r'盈利能力|利润率|净利率|毛利率|利润|赚钱能力|盈利|赚钱|获利')
_DOWN_RE = re.compile(r'下降|下滑|变差|减少|走低|恶化|变弱|下跌|降低|缩水|不行了|变少')
_UP_RE = re.compile(r'上升|提高|提升|变好|改善|增长|增加|走高|变强|变多')
_RECENT_RE = re.compile(r'(?:近|最近|过去)\s*([一二两三四五六七八九十\d]+)\s*年')
_CN_NUM = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}


# ---------------------------------------------------------------- 识别要素

def resolve_companies(question: str, panel: Panel) -> dict[str, Any]:
    """返回 {'codes': [...], 'ambiguous': [...候选...] | None, 'outside': 术语 | None}。"""
    comps = [{'code': c, 'name': panel.name(c)} for c in panel.codes]
    res = resolve_company_mentions(question, comps)
    st = res['status']
    if st == 'resolved':
        return {'codes': [res['company']['code']], 'ambiguous': None, 'outside': None}
    if st == 'not_in_snapshot':
        return {'codes': [], 'ambiguous': None, 'outside': res.get('matched_term')}
    if st != 'ambiguous':
        return {'codes': [], 'ambiguous': None, 'outside': None}
    # G2-12：多公司与真歧义的区分已统一到 resolve_company_mentions（快速回答与深入研究共用）
    if res.get('multiple'):
        return {'codes': [c['code'] for c in res['companies']], 'ambiguous': None, 'outside': None}
    return {'codes': [], 'ambiguous': res['candidates'], 'outside': None}


_YEAR_RANGE_RE = re.compile(r'(?:19|20)\d{2}\s*年?\s*(?:至|到|[-~—–－～])\s*(?:19|20)\d{2}')


def _years_asked(question: str, panel: Panel) -> tuple[list[int], int | None]:
    ys = sorted({int(m) for m in re.findall(r'(?<!\d)((?:19|20)\d{2})(?!\d)', question)})
    m = _RECENT_RE.search(question)
    recent = None
    if m:
        raw = m.group(1)
        recent = int(raw) if raw.isdigit() else _CN_NUM.get(raw)
    return ys, recent


def _company_years(panel: Panel, codes: list[str]) -> list[int]:
    return [y for y in panel.years if all(panel.has_year(c, y) for c in codes)]


def _window(question: str, panel: Panel, codes: list[str], defaults: list[str], *, min_years: int = 2) -> tuple[int, int] | str:
    """研究区间：明确写了两个年份取首尾；只写一个年份取它及之前最多 4 年；都没写取共同有数据的最近 5 年。"""
    avail = _company_years(panel, codes)
    if len(avail) < min_years:
        return '所选公司共同有数据的年份不足，无法做多年对照'
    ys, recent = _years_asked(question, panel)
    bad = [y for y in ys if y not in avail]
    if bad:
        return f'{"、".join(map(str, bad))} 年不在所选公司共同有数据的年份内（{avail[0]}–{avail[-1]}）'
    if len(ys) >= 2:
        return ys[0], ys[-1]
    if len(ys) == 1:
        prior = [y for y in avail if y <= ys[0]][-DEFAULT_SPAN:]
        if len(prior) < min_years:
            return f'{ys[0]} 年之前没有足够的往年数据'
        if prior[0] != ys[0]:
            defaults.append(f'只写了 {ys[0]} 年，补看 {prior[0]}–{ys[0]} 年的变化')
        return prior[0], ys[0]
    span = recent or DEFAULT_SPAN
    pick = avail[-span:]
    if len(pick) < min_years:
        return '共同有数据的年份不足'
    if recent:
        if len(pick) < recent:
            defaults.append(f'要求看近 {recent} 年，样本只有 {len(pick)} 年：{pick[0]}–{pick[-1]} 年')
    else:
        defaults.append(f'未指定年份，默认看共同有数据的最近 {len(pick)} 年（{pick[0]}–{pick[-1]} 年）')
    return pick[0], pick[-1]


def _ok_metric(panel: Panel, template: str, mid: str) -> bool:
    if not _sem.applicability(mid, template)['ok']:
        return False
    deps = INDICATOR_DICTIONARY[mid].get('depends_on') or [mid]
    return all(panel.field_has_data(d) for d in deps)


def _metrics_asked(question: str, panel: Panel, template: str) -> tuple[list[str], list[str]]:
    """返回 (可用指标, 不适用或无数据的指标中文名)。"""
    found = [canonical_metric_id(m) for m in extract_mentioned_metrics(question, include_raw=True)]
    ok, bad = [], []
    for m in dict.fromkeys(found):
        if m not in INDICATOR_DICTIONARY:
            continue
        (ok if _ok_metric(panel, template, m) else bad).append(m)
    return ok[:6], [get_metric(m)['zh_name'] for m in bad]


def _clarify(topic: str, question: str, options: list[str], reason: str) -> dict[str, Any]:
    return {'status': 'clarify', 'topic': topic, 'reason': reason,
            'clarification': {'kind': 'topic_' + topic, 'question': question, 'options': options}}


def _plan(topic: str, intent: str, subs: list[tuple[str, str]], steps: list[dict], defaults: list[str]) -> dict[str, Any]:
    return {'status': 'plan', 'topic': topic,
            'plan': {'intent': intent, 'topic': topic, 'topic_version': TOPICS_VERSION,
                     'sub_questions': [{'id': q, 'text': t} for q, t in subs],
                     'steps': steps, 'defaults_used': defaults}}


# ---------------------------------------------------------------- 专题编排

def _cash_plan(question: str, panel: Panel, template: str, codes: list[str]) -> dict[str, Any]:
    if template == 'bank':
        return {'status': 'reject', 'topic': 'cash_quality',
                'reason': '银行的经营现金流主要随存贷款变动，不适合用“利润有没有收回现金”来判断，可改问资产质量或拨备。'}
    codes = codes[:3]
    defaults: list[str] = []
    win = _window(question, panel, codes, defaults, min_years=1)
    if isinstance(win, str):
        return {'status': 'missing_data', 'topic': 'cash_quality', 'reason': win}
    y0, y1 = win
    names = '、'.join(panel.name(c) for c in codes)
    steps: list[dict] = []
    years = [y for y in panel.years if y0 <= y <= y1]
    for c in codes:
        steps.append({'op': 'cash_quality', 'args': {'company': c, 'start_year': y0, 'end_year': y1},
                      'reason': '逐年对照净利润与经营现金流，找出背离年份、幅度和低基数年份', 'sub_question': 'Q1'})
        ms = [m for m in ('ocf_to_profit', 'ar_turnover_days', 'inventory_turnover_days', 'revenue_growth_pct', 'profit_growth_pct')
              if _ok_metric(panel, template, m)]
        if ms and len(years) >= 2:
            steps.append({'op': 'series', 'args': {'company': c, 'metrics': ms, 'years': years},
                          'reason': '看净现比、回款与存货周转、营收和利润增速的走势，检查背离的可能来源', 'sub_question': 'Q2'})
    if len(codes) >= 2:
        steps.append({'op': 'company_compare', 'args': {'companies': codes, 'metrics': ['ocf_to_profit'], 'years': years},
                      'reason': '所问公司之间对比利润的现金含量', 'sub_question': 'Q3'})
    else:
        ind = panel.industry(codes[0], y1)
        if ind and _ok_metric(panel, template, 'ocf_to_profit'):
            steps.append({'op': 'cross_section', 'args': {'metric': 'ocf_to_profit', 'year': y1, 'peers': ind, 'target': codes[0]},
                          'reason': '同行参照：净现比在同业中的位置', 'sub_question': 'Q3'})
    hyps: list[dict] = []
    if len(codes) == 1 and y0 < y1:
        c = codes[0]
        hyps = [
            {'id': 'H1', 'text': '回款放慢占用了现金', 'guide': 'working_capital', 'scope': 'in_data',
             'checks': [_chg(panel, c, 'ar_turnover_days', y0, y1, 'increase', 'support'),
                        _chg(panel, c, 'ocf_to_profit', y0, y1, 'increase', 'refute')],
             'next_step': '查阅应收账款账龄与主要客户回款情况'},
            {'id': 'H2', 'text': '存货积压占用了现金', 'guide': 'working_capital', 'scope': 'in_data',
             'checks': [_chg(panel, c, 'inventory_turnover_days', y0, y1, 'increase', 'support'),
                        _chg(panel, c, 'ocf_to_profit', y0, y1, 'increase', 'refute')],
             'next_step': '查阅存货构成与跌价准备'},
            {'id': 'H3', 'text': '非经常性收益抬高了账面利润', 'guide': 'earnings_quality', 'scope': 'out_of_data',
             'requires': ['非经常性损益明细'], 'forbidden_claims': ['非经常性'], 'next_step': '查阅年报中的非经常性损益表'},
        ]
        hyps, _ = validate_hypotheses(hyps, panel, template)
    subs = [('Q1', '哪些年份现金流与利润背离，幅度多大，利润增速是否受低基数影响'),
            ('Q2', '背离可能来自应收、存货还是其他因素（给出可替代解释与待查资料）'),
            ('Q3', '与同行或所比较公司相比，利润的现金含量处于什么水平')]
    out = _plan('cash_quality', f'检查{names} {y0}–{y1} 年利润是否收回了现金', subs, steps, defaults)
    out['plan']['hypotheses'] = hyps
    return out


def _roe_gap_plan(question: str, panel: Panel, template: str, codes: list[str]) -> dict[str, Any]:
    """两家公司同一年的 ROE 差距：从后一家逐项替换成前一家的杜邦因素（dupont_gap）。"""
    a, b = codes[0], codes[1]
    defaults: list[str] = []
    avail = _company_years(panel, [a, b])
    first_ok = panel.years[0] + 1  # ROE 用平均净资产，需要上一年数据
    ok_years = [yy for yy in avail if yy >= first_ok]
    ys, _ = _years_asked(question, panel)
    if ys:
        y = ys[-1]
    elif ok_years:
        y = ok_years[-1]
        defaults.append(f'未指定年份，默认比较两家都有数据的最近一年 {y} 年')
    else:
        return {'status': 'missing_data', 'topic': 'roe_drivers', 'reason': '两家公司没有共同可计算 ROE 的年份'}
    if y not in ok_years:
        return {'status': 'missing_data', 'topic': 'roe_drivers',
                'reason': f'{y} 年无法比较两家的 ROE：需要两家当年和上一年的数据，样本最早可算 {first_ok} 年'}
    na, nb = panel.name(a), panel.name(b)
    steps: list[dict] = [{'op': 'dupont_gap', 'args': {'company': a, 'base_company': b, 'year': y},
                          'reason': f'从{nb}的 ROE 出发，把利润率、周转率、杠杆逐项换成{na}的值，看差距各来自哪一项', 'sub_question': 'Q1'}]
    hist = [yy for yy in ok_years if yy <= y][-DEFAULT_SPAN:]
    drivers = [m for m in ('roe', 'net_margin', 'asset_turnover', 'debt_to_assets') if _ok_metric(panel, template, m)]
    steps.append({'op': 'company_compare', 'args': {'companies': [a, b], 'metrics': drivers, 'years': hist},
                  'reason': '看 ROE 及三个驱动因素在几年里的差距是否一直存在', 'sub_question': 'Q2'})
    margin = [m for m in ('gross_margin_pct', 'period_expense_ratio_pct') if _ok_metric(panel, template, m)]
    if margin:
        steps.append({'op': 'company_compare', 'args': {'companies': [a, b], 'metrics': margin, 'years': [y]},
                      'reason': '利润率的差距来自毛利率还是费用率', 'sub_question': 'Q2'})
    subs = [('Q1', f'{y} 年{na}与{nb}的 ROE 差距分别来自利润率、周转率还是杠杆'),
            ('Q2', '差距是否每年都在，利润率差距来自毛利还是费用')]
    if _POS_RE.search(question):
        asked, _ = _metrics_asked(question, panel, template)
        others = [m for m in asked if m not in ('roe', 'dupont_roe')]
        x = others[0] if others else ('gross_margin_pct' if _ok_metric(panel, template, 'gross_margin_pct') else 'net_margin')
        ind = panel.industry(a, y)
        args: dict[str, Any] = {'x_metric': x, 'y_metric': 'roe', 'year': y, 'target': a}
        if ind:
            args['peers'] = ind
        steps.append({'op': 'metric_pair', 'args': args,
                      'reason': f'同行参照：{get_metric(x)["zh_name"]}与 ROE 在同业中的位置（只描述分布，不推断两者关系）',
                      'sub_question': 'Q3'})
        subs.append(('Q3', f'两家在同行中的位置'))
    return _plan('roe_drivers', f'比较 {y} 年{na}与{nb}的 ROE 差距来自哪里', subs, steps, defaults)


def _roe_plan(question: str, panel: Panel, template: str, codes: list[str]) -> dict[str, Any]:
    if len(codes) == 2 and _GAP_RE.search(question) and template not in ('bank', 'insurance'):
        return _roe_gap_plan(question, panel, template, codes)
    codes = codes[:3]
    defaults: list[str] = []
    avail = _company_years(panel, codes)
    ys, _ = _years_asked(question, panel)
    if len(ys) >= 2:
        by, y = ys[0], ys[-1]
    elif len(ys) == 1:
        y, by = ys[0], ys[0] - 1
    else:
        if len(avail) < 3:
            return {'status': 'missing_data', 'topic': 'roe_drivers', 'reason': '共同有数据的年份不足，无法拆解 ROE 的变化'}
        y, by = avail[-1], avail[-2]
        defaults.append(f'未指定年份，默认拆解 {by}→{y} 年的 ROE 变化')
    first_ok = panel.years[0] + 1  # ROE 用平均净资产，需要上一年数据
    if by < first_ok or y not in avail or by not in avail:
        return {'status': 'missing_data', 'topic': 'roe_drivers',
                'reason': f'ROE 拆解需要 {by}、{y} 两年及更早一年的数据；样本可拆解的最早基期是 {first_ok} 年'}
    hist = [yy for yy in avail if first_ok <= yy <= y][-DEFAULT_SPAN:]
    steps: list[dict] = []
    for c in codes:
        steps.append({'op': 'decompose', 'args': {'company': c, 'kind': 'dupont', 'year': y, 'base_year': by},
                      'reason': '杜邦连环替代：利润率、周转率、杠杆各贡献多少（同时给出逆序替代，检查顺序影响）', 'sub_question': 'Q1'})
        ms = [m for m in ('roe', 'net_margin', 'asset_turnover', 'debt_to_assets', 'gross_margin_pct', 'period_expense_ratio_pct')
              if _ok_metric(panel, template, m)]
        if len(hist) >= 2:
            steps.append({'op': 'series', 'args': {'company': c, 'metrics': ms, 'years': hist},
                          'reason': '看 ROE、三个驱动因素以及毛利率、期间费用率的多年走势', 'sub_question': 'Q2'})
        if template != 'bank':
            for yy in (by, y):
                steps.append({'op': 'decompose', 'args': {'company': c, 'kind': 'expense_structure', 'year': yy},
                              'reason': f'{yy} 年成本费用结构，检查利润率变化来自毛利还是费用', 'sub_question': 'Q2'})
    if len(codes) >= 2:
        steps.append({'op': 'company_compare', 'args': {'companies': codes, 'metrics': ['roe', 'net_margin', 'asset_turnover'],
                                                         'years': [by, y]},
                      'reason': '所问公司之间对比 ROE 及其驱动因素', 'sub_question': 'Q3'})
    subs = [('Q1', f'ROE 从 {by} 到 {y} 年的变化分别来自利润率、周转率还是杠杆，三项能否加总到实际变化'),
            ('Q2', '利润率变化背后是毛利率还是费用率，哪些字段缺失')]
    if len(codes) >= 2:
        subs.append(('Q3', '所问公司之间的差别'))
    names = '、'.join(panel.name(c) for c in codes)
    return _plan('roe_drivers', f'拆解{names} {by}→{y} 年 ROE 变化的来源', subs, steps, defaults)


def _first_year(panel: Panel, *mids: str) -> int:
    offs = [min(_sem.SEMANTICS[m]['window_offsets'] or [0]) for m in mids if m in _sem.SEMANTICS]
    return panel.years[0] - min(offs or [0])


def _chg(panel: Panel, c: str, m: str, y0: int, y1: int, expect: str, role: str, kind: str = 'change',
         other: str | None = None, direction: str | None = None) -> dict:
    s0 = max(y0, _first_year(panel, m, *([other] if other else [])))
    args: dict[str, Any] = {'company': c, 'metric': m, 'start_year': s0, 'end_year': y1}
    if other:
        args['other_metric'] = other
    if direction:
        args['metric_direction'] = direction
    return {'role': role, 'kind': kind, 'args': args, 'expect': expect}


def _diag_plan(question: str, panel: Panel, template: str, codes: list[str]) -> dict[str, Any]:
    """专题四（G2-4）：盈利能力为什么变化——先确认现象，再逐个检验候选解释并检查反证。"""
    c = codes[0]
    defaults: list[str] = []
    if len(codes) > 1:
        defaults.append(f'问题里有多家公司，只诊断第一家：{panel.name(c)}')
    win = _window(question, panel, [c], defaults)
    if isinstance(win, str):
        return {'status': 'missing_data', 'topic': 'profit_diagnosis', 'reason': win}
    y0, y1 = win
    down = bool(_DOWN_RE.search(question)) or not _UP_RE.search(question)
    exp, opp = ('decrease', 'increase') if down else ('increase', 'decrease')
    w = '下降' if down else '上升'
    main = 'gross_margin_pct' if '毛利率' in question and _ok_metric(panel, template, 'gross_margin_pct') else 'net_margin'
    if not _ok_metric(panel, template, main):
        return {'status': 'missing_data', 'topic': 'profit_diagnosis', 'reason': '样本缺少计算利润率所需的字段'}
    mz = get_metric(main)['zh_name']
    nm = re.sub(r'（.*$', '', panel.name(c))
    years = [y for y in panel.years if y0 <= y <= y1 and panel.has_year(c, y)]
    ex = next((m for m in ('period_expense_ratio_pct', 'sga_ratio_pct') if _ok_metric(panel, template, m)), None)
    ms = [m for m in ('net_margin', 'gross_margin_pct', ex, 'asset_turnover', 'revenue_growth_pct', 'assets_growth_pct')
          if m and _ok_metric(panel, template, m)]
    steps = [{'op': 'series', 'args': {'company': c, 'metrics': ms, 'years': years},
              'reason': '利润率及其可能驱动因素的多年走势', 'sub_question': 'Q1'}]
    if template != 'bank' and _ok_metric(panel, template, 'revenue'):
        steps.append({'op': 'decompose', 'args': {'company': c, 'kind': 'profit', 'year': y1, 'base_year': y0},
                      'reason': '净利润变化来自营收规模还是利润率', 'sub_question': 'Q2'})
    hyps: list[dict] = [{'id': 'H1', 'premise': True, 'text': f'{nm}的{mz}确实{w}了', 'guide': 'profit_diagnosis', 'scope': 'in_data',
                         'checks': [_chg(panel, c, main, y0, y1, exp, 'support')], 'next_step': None}]
    gm = 'gross_margin_pct' if _ok_metric(panel, template, 'gross_margin_pct') else None
    exz = get_metric(ex)['zh_name'] if ex else '期间费用率'
    # 缺少对照指标时仍保留假设：没有反证检验 → 程序判为“证据不足”，而不是悄悄删掉
    if gm:
        hyps.append({'id': 'H2', 'text': f'毛利率{w}是主要原因', 'guide': 'profit_diagnosis', 'scope': 'in_data',
                     'checks': [_chg(panel, c, gm, y0, y1, exp, 'support')]
                     + ([_chg(panel, c, ex, y0, y1, 'larger', 'refute', 'larger_change', gm, opp)] if ex else []),
                     'next_step': '查阅营业成本构成与产品结构' + ('' if ex else '；样本缺少费用数据，无法对照费用变化')})
    if ex:
        hyps.append({'id': 'H3', 'text': f'{exz}{"上升" if down else "下降"}是主要原因', 'guide': 'profit_diagnosis', 'scope': 'in_data',
                     'checks': [_chg(panel, c, ex, y0, y1, opp, 'support')]
                     + ([_chg(panel, c, gm, y0, y1, 'larger', 'refute', 'larger_change', ex, exp)] if gm else []),
                     'next_step': '查阅销售、管理、研发费用明细'})
    if _ok_metric(panel, template, 'asset_turnover') and _ok_metric(panel, template, 'assets'):
        hyps.append({'id': 'H4', 'text': '资产扩张快于收入，摊薄了资产回报' if down else '资产周转加快，提高了资产回报',
                     'guide': 'profit_diagnosis', 'scope': 'in_data',
                     'checks': [_chg(panel, c, 'asset_turnover', y0, y1, exp, 'support'),
                                # 与周转率检验用同一窗口（周转率要用平均资产，最早从样本第二年起）
                                _chg(panel, c, 'revenue', max(y0, _first_year(panel, 'asset_turnover')), y1,
                                     'faster' if down else 'slower', 'refute', 'faster_growth', 'assets')],
                     'next_step': '查阅在建工程与新增产能的投产进度'})
    if panel.industry(c, y1):
        hyps.append({'id': 'H5', 'text': f'同行也普遍{w}，不是公司独有的{"问题" if down else "改善"}', 'guide': 'peer_comparison', 'scope': 'in_data',
                     'checks': [_chg(panel, c, main, y0, y1, exp, 'support', 'peer_change'),
                                _chg(panel, c, main, y0, y1, exp, 'refute', 'company_specific')],
                     'next_step': '对照同行年报中的行业景气描述'})
    hyps.append({'id': 'H6', 'scope': 'out_of_data', 'guide': 'profit_diagnosis',
                 'text': '产品降价或价格竞争压低了利润率' if down else '提价或产品结构改善推高了利润率',
                 'requires': ['产品售价与销量', '价格政策'],
                 'forbidden_claims': ['降价', '价格战', '售价下降', '价格竞争'] if down else ['提价', '涨价', '产品结构'],
                 'next_step': '查阅年报管理层讨论中的平均售价、销量与价格政策'})
    hyps, notes = validate_hypotheses(hyps, panel, template)
    if notes:
        defaults.append('部分假设缺少可用指标，已跳过')
    subs = [('Q1', f'{nm}的{mz}在 {y0}–{y1} 年是否真的{w}'),
            ('Q2', '各个候选解释是否得到数据支持，可能推翻它们的因素是否成立'),
            ('Q3', '哪些解释需要财报以外的证据')]
    out = _plan('profit_diagnosis', f'诊断{nm} {y0}–{y1} 年{mz}{w}的原因：先确认现象，再逐个检验假设', subs, steps, defaults)
    out['plan']['hypotheses'] = hyps
    return out


_EDGE_DEFAULT = {'general': ('gross_margin_pct', 'net_margin', 'roe'), 'bank': ('roe', 'roa', 'cost_income_ratio_pct')}


def _edge_plan(question: str, panel: Panel, template: str, codes: list[str]) -> dict[str, Any]:
    codes = codes[:2]
    defaults: list[str] = []
    asked, bad = _metrics_asked(question, panel, template)
    asked = [m for m in asked if INDICATOR_DICTIONARY[m].get('kind') != 'raw'] or []
    if not asked:
        asked = [m for m in _EDGE_DEFAULT.get(template, _EDGE_DEFAULT['general']) if m in INDICATOR_DICTIONARY and _ok_metric(panel, template, m)]
        defaults.append('未指定比较哪个方面，默认看' + '、'.join(get_metric(m)['zh_name'] for m in asked))
    if bad:
        defaults.append(f'{"、".join(bad)}不适用于当前报表模板或样本无数据，已跳过')
    asked = asked[:3]
    win = _window(question, panel, codes, defaults)
    if isinstance(win, str):
        return {'status': 'missing_data', 'topic': 'peer_edge', 'reason': win}
    y0, y1 = win
    first = {m: panel.years[0] - min(_sem.SEMANTICS[m]['window_offsets'] or [0]) for m in asked if m in _sem.SEMANTICS}
    steps: list[dict] = []
    for c in codes:
        if not panel.industry(c, y1):
            return {'status': 'missing_data', 'topic': 'peer_edge', 'reason': f'{panel.name(c)} {y1} 年没有行业归属，无法确定同行'}
        for m in asked:
            s0 = max(y0, first.get(m, y0))
            if s0 >= y1:
                continue
            steps.append({'op': 'peer_persistence', 'args': {'company': c, 'metric': m, 'start_year': s0, 'end_year': y1},
                          'reason': f'逐年对比{get_metric(m)["zh_name"]}与同行中位数，拆分自身变化、同行变化和样本构成变化', 'sub_question': 'Q1'})
    if not steps:
        return {'status': 'missing_data', 'topic': 'peer_edge', 'reason': '可用年份不足两年，无法判断优势能否持续'}
    if len(codes) == 2:
        steps.append({'op': 'company_compare', 'args': {'companies': codes, 'metrics': asked, 'years': [y0, y1] if y0 != y1 else [y1]},
                      'reason': '两家公司之间直接对比', 'sub_question': 'Q2'})
    names = '、'.join(panel.name(c) for c in codes)
    subs = [('Q1', '强在哪些指标、与同行中位数差多少，逐年是否一直领先'),
            ('Q2', '差距的变化来自公司自身、同行整体还是同行样本构成的变化')]
    return _plan('peer_edge', f'检查{names}相对同行的优势及其持续性（{y0}–{y1} 年）', subs, steps, defaults)


def _compare_plan(question: str, panel: Panel, template: str, codes: list[str]) -> dict[str, Any]:
    if len(codes) > MAX_COMPANIES:
        return _clarify('company_compare', f'一次最多比较 {MAX_COMPANIES} 家公司，请减少公司数量',
                        [panel.name(c) for c in codes], f'问题里有 {len(codes)} 家公司')
    asked, bad = _metrics_asked(question, panel, template)
    if not asked:
        why = f'{"、".join(bad)}不适用于当前报表模板或样本无数据' if bad else '问题里没有可识别的指标'
        return _clarify('company_compare', f'要比较{"、".join(panel.name(c) for c in codes)}的哪个指标？',
                        ['毛利率', '销售净利率', '净资产收益率（ROE）', '营业收入'], why)
    defaults: list[str] = []
    if bad:
        defaults.append(f'{"、".join(bad)}不适用于当前报表模板或样本无数据，已跳过')
    avail = _company_years(panel, codes)
    ys, recent = _years_asked(question, panel)
    if not avail:
        return {'status': 'missing_data', 'topic': 'company_compare', 'reason': '所选公司没有共同的数据年份'}
    out_of = [y for y in ys if y not in avail]
    if out_of:
        return {'status': 'missing_data', 'topic': 'company_compare',
                'reason': f'{"、".join(map(str, out_of))} 年不在所选公司共同有数据的年份内（{avail[0]}–{avail[-1]}）'}
    if ys:
        # “2016–2025 年”“2016 至 2025 年”是区间，取区间内各年；“2022 和 2024 年”只比这两年（G3-4）
        ranged = len(ys) == 2 and _YEAR_RANGE_RE.search(question)
        years = ys if len(ys) <= 2 and not ranged else [y for y in avail if ys[0] <= y <= ys[-1]]
        main = ys[-1]
    elif recent:
        years = avail[-recent:]
        main = years[-1]
    else:
        main = avail[-1]
        years = [main]
        defaults.append(f'未指定年份，默认比较 {main} 年（所选公司都有数据的最近一年）')
    steps = [{'op': 'company_compare', 'args': {'companies': codes, 'metrics': asked, 'years': years[-10:]},
              'reason': '只在所问公司之间做同口径对比', 'sub_question': 'Q1'}]
    hist = [y for y in avail if y <= main][-DEFAULT_SPAN:]
    if len(years) == 1 and len(hist) >= 2:
        steps.append({'op': 'company_compare', 'args': {'companies': codes, 'metrics': asked, 'years': hist},
                      'reason': '补看往年，判断差距是一直存在还是某一年才出现', 'sub_question': 'Q2'})
    names = '、'.join(panel.name(c) for c in codes)
    metric_zh = '、'.join(get_metric(m)['zh_name'] for m in asked)
    subs = [('Q1', f'{names}的{metric_zh}谁高谁低、差多少')]
    if len(steps) > 1:
        subs.append(('Q2', '差距在往年是否一直存在'))
    return _plan('company_compare', f'对比{names}的{metric_zh}', subs, steps, defaults)


# ---------------------------------------------------------------- 入口

def detect_topic(question: str, panel: Panel, template: str) -> dict[str, Any] | None:
    """识别研究专题或多公司对比；不属于这几类时返回 None，交给原有规则。"""
    q = question or ''
    template = _sem.normalize_template(template)
    topic = None
    if _CASH_RE.search(q):
        topic = 'cash_quality'
    elif _ROE_RE.search(q) and _ROE_WHY_RE.search(q):
        topic = 'roe_drivers'
    elif _DIAG_WHY_RE.search(q) and _DIAG_WHAT_RE.search(q) and (_DOWN_RE.search(q) or _UP_RE.search(q)):
        topic = 'profit_diagnosis'
    elif _EDGE_RE.search(q):
        topic = 'peer_edge'
    comp = resolve_companies(q, panel)
    if comp['outside']:
        if topic is None and not comp['codes']:
            return None  # 交给原有规则给出“不在样本中”的说明
    if comp['ambiguous']:
        if topic is None:
            return None
        return _clarify(topic, '问题里的公司名称不能唯一确定，请选择要研究的公司',
                        [c['name'] for c in comp['ambiguous'][:8]], '公司名称有歧义')
    codes = comp['codes']
    if topic is None:
        return _compare_plan(q, panel, template, codes) if len(codes) >= 2 else None
    if not codes:
        return _clarify(topic, f'想研究哪家公司？（{TOPIC_ZH[topic]}）', [panel.name(c) for c in panel.codes[:6]],
                        '问题里没有识别到当前样本中的公司')
    return {'cash_quality': _cash_plan, 'roe_drivers': _roe_plan, 'peer_edge': _edge_plan,
            'profit_diagnosis': _diag_plan}[topic](q, panel, template, codes)
