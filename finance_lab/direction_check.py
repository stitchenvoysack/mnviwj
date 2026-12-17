# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G7-4：核对没有写数字的涨跌说法（“2021→2025 年财务费用率上升”）。

数字核对拦不住这类错误。这里从句子里取出“指标 + 期间 + 升或降”，与结果中的逐年数值比较。
中文写法很多，宁可漏判也不误拦：只有在句子的每一种合理读法都与数据相反时才报错；
谈同业、差距、贡献、假设或带否定的分句不判断。
"""
from __future__ import annotations

import re
from fractions import Fraction
from typing import Any

UP = ('上升', '增长', '提高', '提升', '增加', '走高', '回升', '上涨', '上行', '抬升', '攀升', '跳升', '升高', '延长', '拉长', '变长',
      '升至', '增至')
DOWN = ('下降', '减少', '降低', '下滑', '走低', '回落', '下跌', '下行', '缩短', '变短', '降至', '减至', '跌至')
_DIR = re.compile('|'.join(UP + DOWN))
_SENTENCE = re.compile(r'[。；;！!？?\n]')
_CLAUSE = re.compile(r'[，：:（）()]|,(?!\d{3}(?!\d))')
_YEAR = re.compile(r'(?<![\d.])((?:19|20)\d{2})(?![\d.,%])')
# 整个分句不判断：主语不是公司自身的水平，或不是在陈述事实
_SKIP = re.compile(r'同业|同行|行业|中位数|四分位|分位|差距|之差|贡献|假设|前提|若|如果|假如|是否|可能|或许|不|未|没|无法|并非|而非|否'
                   r'|季|环比|滚动|年初|月|累计|“|”|"|H\d')
# 指标与方向词之间出现这些字样时，升降说的不是这个指标本身
_GAP = re.compile(r'比例|比重|占比|之比|率|增速|增幅|幅度|变化|影响|因素|带动|推动|导致|驱动|拉动|使|令|对应|高于|低于|优于|来自|来源'
                  r'|排名|位置|规模|口径|分母|分子|平均|为负|为正|方向|抵消|部分|其他|其余|外|均值|趋势|占用|(?<!同)比(?!\s*(?:19|20)\d{2}|上)|、|天数|周转|倍数|覆盖|余额之|两项|三项|指标|与|和|及')
_BEFORE = re.compile(r'(?:占|每|除以|剔除|扣除|相对|相比|超过|快于|慢于)$')
_AFTER = re.compile(r'^(?:了)?(?:幅度|放缓|变慢|放慢|减速|速度|加快|乏力|停滞|势头|空间|压力|趋势|的(?:假设|前提|说法|判断|幅度|空间|贡献))')
_JOIN = re.compile(r'^\s*(?:、|和|与|及|以及|还有)\s*$')
_SPAN = re.compile(r'((?:19|20)\d{2})\s*(?:财?年)?(?:的)?[^，。；]{0,16}?(?:→|–|—|-|~|～|至|到|较|比|相对|相比)[^，。；\d]{0,6}((?:19|20)\d{2})')
_SINCE = re.compile(r'后|以来|起|高点|低点|开始|自|从|之前|前|峰|谷|较|比|相对')
_YOY = re.compile(r'上年|上一年|前一年|去年|同比')  # 年度数据的同比就是与上一年比
# 期间不再沿用前一分句的说法
_NEW_PERIOD = re.compile(r'最近|近[一两二三几]?年|近期|随后|此后|之后|后来|后期|前期|前几年|先|再|又|一度|当年|高点|低点|中间|期间|每年|逐年|连续|多数|年份|区间')
_TWINS = {'ar': 'ar_turnover_days', 'inventory': 'inventory_turnover_days', 'ap': 'ap_turnover_days'}
_VALUE_PATH = re.compile(r'(?:\.value|\.target|^start|^end|_base|_curr|_base_pct|_curr_pct'
                         r'|^rows\[\d+\]\.(?:profit|operating_cash_flow|ocf_to_profit|revenue|ar|inventory))$')

Levels = dict[tuple[str, str], dict[int, set[Fraction]]]


def levels_of(cat: dict[str, dict[str, Any]]) -> Levels:
    """（公司，指标）→ 年份 → 数值；只收公司自身的年度水平值，季度结果不收。"""
    out: Levels = {}
    for ref, e in cat.items():
        if (e.get('kind') != 'level' or e['value'] is None or e.get('periods') or e.get('quarter') or e['unit'] == 'int'
                or len(e['years']) != 1 or len(e['names']) != 1 or not _VALUE_PATH.search(ref.split(':', 1)[1])):
            continue
        ids = set(e['metrics'] or e.get('scope_metrics') or [])
        if len(ids - {'dupont_roe'}) != 1:
            continue
        for mid in ids:
            out.setdefault((e['names'][0], mid), {}).setdefault(e['years'][0], set()).add(e['value'])
    return out


def _moves(series: dict[int, set[Fraction]], a: int, b: int, up: bool) -> bool:
    return any((y > x) if up else (y < x) for x in series[a] for y in series[b])


def _contradicts(series: dict[int, set[Fraction]], up: bool, kind: str, a: int = 0, b: int = 0) -> bool:
    """所有合理读法都与数据相反才为真；所需年份缺数时不判断。"""
    years = sorted(series)
    if kind == 'pair':
        return a in series and b in series and not _moves(series, a, b, up)
    if len(years) < 2 or years != list(range(years[0], years[-1] + 1)):
        return False
    pairs = [(x, y) for x in years for y in years if x < y]
    if kind == 'ends':  # “2025 年上升”：和此前任何一年比都算说得通
        if a - 1 not in series:
            return False
        pairs = [p for p in pairs if p[1] == a]
    elif kind == 'touches':  # “2023 年后回落”“较 2021 年下降”
        pairs = [p for p in pairs if a in p]
    return bool(pairs) and not any(_moves(series, x, y, up) for x, y in pairs)


Reading = tuple[str, int, int]  # (读法, 起始年, 结束年)


def _years(text: str) -> list[int]:
    return [int(y) for y in _YEAR.findall(text)]


def _period(text: str) -> Reading | None:
    """一段文字写明的期间；没有写年份时为 None。"""
    years = _years(text)
    if not years:
        return None
    if len(set(years)) == 1:
        if _YOY.search(text):
            return 'pair', years[0] - 1, years[0]
        return 'touches' if _SINCE.search(text) else 'ends', years[0], 0
    if len(years) == 2 and (_SPAN.search(text) or re.search(r'从|由', text)):
        return 'pair', min(years), max(years)
    return 'any', 0, 0


def _reading(before: str, after: str, word: str, carried: Reading | None) -> Reading:
    region = before + (after if word.endswith('至') or after.startswith(('至', '到')) else '')
    own = _period(region)
    if own:
        return own
    if not carried or _NEW_PERIOD.search(before):
        return 'any', 0, 0
    if _YOY.search(before):  # “2025 年营收增长，但毛利率较上年回落”：上年指 2024 年
        if carried[0] == 'ends':
            return 'pair', carried[1] - 1, carried[1]
        return carried if carried[0] == 'pair' and carried[2] == carried[1] + 1 else ('any', 0, 0)
    return carried


def _carry(text: str, carried: Reading | None) -> Reading | None:
    """后文没有写年份时沿用的期间。"""
    return _period(text) or carried


def direction_errors(text: Any, cat: dict[str, dict[str, Any]], company_names: list[str]) -> list[str]:
    from .company_resolver import metric_spans
    from .dictionary import INDICATOR_DICTIONARY

    if not isinstance(text, str) or not _DIR.search(text):
        return []
    levels = levels_of(cat)
    errs: list[str] = []
    companies: list[str] = []
    for sentence in _SENTENCE.split(text):
        carried: Reading | None = None
        peer = False
        for clause in (c.strip() for c in _CLAUSE.split(sentence)):
            named = [n for n in company_names if n and n in clause]
            companies = named or companies
            peer = not named and (peer or bool(re.search(r'同业|同行|行业|中位数', clause)))
            if not peer and not _SKIP.search(clause):
                errs += _clause_errors(clause, metric_spans(clause), levels, companies, carried, INDICATOR_DICTIONARY)
            carried = _carry(clause, carried)
    return list(dict.fromkeys(errs))


def _clause_errors(clause: str, spans: list[tuple[int, int, str]], levels: Levels, companies: list[str],
                   carried: Reading | None, names: dict[str, dict]) -> list[str]:
    errs = []
    last = 0
    # 指标名里的“增长”等字样不是方向词
    words = [m for m in _DIR.finditer(clause) if not any(a <= m.start() < b for a, b, _ in spans)]
    for m in words:
        start, last = last, m.end()
        near = [s for s in spans if start <= s[0] and s[1] <= m.start()]
        if not near or _AFTER.search(clause[m.end():]):
            continue
        if clause[near[-1][0]:near[-1][1]] == '盈利能力':  # 泛称，不对应某一个指标的数值（B-44）
            continue
        if _GAP.search(clause[near[-1][1]:m.start()]) or m.start() - near[-1][1] > 24:
            continue
        subjects = [near[-1]]
        for s in reversed(near[:-1]):  # “A、B 和 C 均上升”
            if not _JOIN.match(clause[s[1]:subjects[-1][0]]):
                break
            subjects.append(s)
        if _BEFORE.search(clause[:subjects[-1][0]]):
            continue
        up = m.group() in UP
        carried = _carry(clause[:start], carried)
        kind, a, b = _reading(clause[start:m.start()], clause[m.end():], m.group(), carried)
        for _, _, mid in reversed(subjects):
            ids = {mid} | ({_TWINS[mid]} if mid in _TWINS else set())
            series = [v for (n, i), v in levels.items() if i in ids and (not companies or any(c in n for c in companies))]
            if series and all(_contradicts(v, up, kind, a, b) for v in series):
                when = f'{a}→{b} 年' if kind == 'pair' else f'{a} 年' if a else '各年'
                errs.append(f'“{names[mid]["zh_name"]}{m.group()}”与{when}的数值变化方向相反')
    return errs


# ---------------------------------------------------------------- 拆解贡献的正负（B-49，v9 起）

_NEGATIVE = re.compile(r'(?<!不是)(?:负向贡献|负贡献|贡献为负|负面贡献)')
_POSITIVE = re.compile(r'(?<!不是)(?:正向贡献|正贡献|贡献为正|正面贡献)')
# “没有起到抵消作用”算否认抵消；“未能完全抵消”“不足以抵消”“抵消不了全部”说的是程度，不算
_NO_OFFSET = re.compile(r'(?:没有|没能|没|并未|未能|未)(?:起到|形成|产生|构成|带来|提供)?(?:任何|有效|明显)?抵消')
_NEXT_ITEM = re.compile(r'、|但|而|则|；')
_NO_SUBJECT = re.compile(r'^\s*(?:也|并|却|但|而|且|都|均|同样|仍|其|是|为|属于|呈|被标记为|被列为)*$')
# 这些因子只出现在杜邦、ROA、毛利额、营业利润桥接和自由现金流的拆解里
_GAIN_PARTS = {'net_profit_margin_parent', 'margin', 'turnover', 'asset_turnover', 'equity_multiplier', 'gross_margin', 'gross_profit',
               'period_expense', 'ocf', 'capex'}
_EFFECT_RULES = (
    (_NEGATIVE, lambda v, total: v > 0, '的贡献是正数，不能写成负贡献'),
    (_POSITIVE, lambda v, total: v < 0, '的贡献是负数，不能写成正贡献'),
    (_NO_OFFSET, lambda v, total: bool(total) and v * total < 0, '的贡献与总变化方向相反，起了抵消作用'),
)
_HYPOTHETICAL = re.compile(r'假设|若|如果|假如|是否|可能|或许|还是')


_KIND_FAILED = re.compile(r' (\w+) 拆解无法计算')


def plain_effect_names(x: Any) -> Any:
    """结果里的因子名“期间费用变化（负向）”容易被读成负贡献。交给模型和读者时换个说法，
    算不了的拆解也写出中文名。存档的结果不动。"""
    if isinstance(x, str):
        x = x.replace('（负向）的贡献', '对结果的影响').replace('（负向）', '对结果的影响')
        return _KIND_FAILED.sub(_kind_name, x)
    if isinstance(x, list):
        return [plain_effect_names(v) for v in x]
    if isinstance(x, dict):
        return {k: plain_effect_names(v) for k, v in x.items()}
    return x


def _kind_name(m: re.Match) -> str:
    from .decompose_methods import all_methods
    zh = {x.kind: x.zh_name for x in all_methods()}
    return f'的{zh[m[1]]}无法计算' if m[1] in zh else m[0]


def _core(label: str) -> str:
    """“可比期间费用变化（负向）的贡献” → “期间费用”。"""
    name = re.split(r'（|的贡献|对 ?ROE|对两家|对现金', label)[0]
    return re.sub(r'^可比|变化$|规模$', '', name).strip()


def effect_errors(text: Any, refs: list[str], cat: dict[str, dict[str, Any]]) -> list[str]:
    """所引用的拆解里某项贡献为正（或起抵消作用），文字却说成负贡献或没有抵消。

    同一因子出现在多个拆解里时，全部相反才报错。只看利润、现金流和回报率的拆解：
    费用、周转天数等变大不等于变好，“对费用是正贡献”和“对利润是负贡献”可以同时成立。
    """
    if not isinstance(text, str):
        return []
    parts: dict[str, list[tuple[Fraction, Fraction | None]]] = {}
    for rid in dict.fromkeys(r.split(':')[0] for r in refs if r in cat):
        total = next((cat[k]['value'] for k in (f'{rid}:delta', f'{rid}:delta_roe') if k in cat), None)
        own = {ref: e for ref, e in cat.items() if ref.startswith(f'{rid}:contributions.')}
        if not any(ref.rpartition('.')[2] in _GAIN_PARTS for ref in own):
            continue
        for e in own.values():
            if e['value']:
                name = _core(e['label'])
                if len(name) >= 2:
                    parts.setdefault(name, []).append((e['value'], total))
    errs: list[str] = []
    for sentence in _SENTENCE.split(text) if parts else []:
        carried: str | None = None
        for clause in _CLAUSE.split(sentence):
            # 长名称优先：“毛利额”不与更长的因子名重复计
            named = [n for n in parts if n in clause and not any(n != m and n in m and m in clause for m in parts)]
            if not _HYPOTHETICAL.search(clause):
                for pattern, wrong, message in _EFFECT_RULES:
                    for m in pattern.finditer(clause):
                        head = clause[:m.start()]
                        before = [n for n in named if n in head]
                        subject = None
                        if before:  # 说的是紧挨在前面的因子；中间又另起一项时不判断
                            near = max(before, key=head.rfind)
                            if not _NEXT_ITEM.search(head[head.rfind(near) + len(near):]):
                                subject = near
                        elif not named and _NO_SUBJECT.match(head):  # 分句没有自己的主语，才沿用上一分句的
                            subject = carried
                        if subject and all(wrong(v, total) for v, total in parts[subject]):
                            errs.append(f'“{subject}”{message}')
            if named:
                carried = named[0] if len(named) == 1 else None
    return list(dict.fromkeys(errs))
