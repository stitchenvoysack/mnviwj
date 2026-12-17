# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G2-13 A2：从已验证的计算结果中找出值得写的发现。

类型：拐点、区间高低点、背离（首批），贡献和抵消、持续性、同行差距、两公司逐年差距、异常值、敏感性、反证（第二批）。

纯函数，不调用模型、不改动计算结果。输入是研究记录里的 ``results``（各操作的输出），输出发现列表；
每条发现写明类型、公司、指标、期间、比较基准、方向、限制，并把文中要用到的每个数值登记为
可复算的引用值（编号 ``Xk:名称``）。引用值的来历：

- ``pick``：直接读取某个结果输出中的某个位置（例如 ``R2`` 的 ``points[2].value``）；
- ``sub`` / ``rate`` / ``sum`` / ``median`` / ``fence``：由已登记的引用值相减、求变化率、求和、取中位数或算四分位围栏。

复算时用重放得到的结果再跑一遍 :func:`extract_findings`，逐项比较，确保发现本身也可复算。

判定原则（见 G2-13 计划 A2）：
- 拐点只看连续有效年份的相邻变化；中间缺年时分段处理，不写成连续；持平的年份保留为并列的平台期。
- 区间最高点 / 最低点与趋势反转分开登记：最高点在端点时不是拐点。
- 背离只比较同一公司、同一组相邻年份、两个口径不同的指标（利润金额与利润率分开处理）。
- 所有发现描述的都是财报数字的变化，不代表经营原因。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

FINDINGS_V1 = 'g2-13-findings-v1'  # 首批：拐点、区间高低点、背离
FINDINGS_VERSION = 'g2-13-findings-v2'  # v2：补齐贡献和抵消、持续性、同行差距、异常值、敏感性、反证
MAX_FINDINGS_FOR_MODEL = 12

LIMIT_ACCOUNTING = '这是财报数字的变化，不说明经营上的原因'

# 背离：两个口径不同的指标在同一组相邻年份反向变化。(指标 A, 指标 B, 说明)
DIVERGENCE_PAIRS: tuple[tuple[str, str, str], ...] = (
    ('revenue', 'parent_profit', '营收与归母净利润反向变化'),
    ('revenue', 'profit', '营收与净利润反向变化'),
    ('parent_profit', 'net_margin', '利润金额与利润率反向变化'),
    ('profit', 'net_margin', '利润金额与利润率反向变化'),
    ('gross_margin_pct', 'net_margin', '毛利率与净利率反向变化'),
    ('parent_profit', 'operating_cash_flow', '利润与经营现金流反向变化'),
    ('profit', 'operating_cash_flow', '利润与经营现金流反向变化'),
    ('revenue', 'operating_cash_flow', '营收与经营现金流反向变化'),
)


def _frac(v: Any) -> Fraction | None:
    if v is None:
        return None
    if isinstance(v, dict):
        v = v.get('fraction', v.get('value'))
    if v is None:
        return None
    try:
        return Fraction(str(v))
    except (ValueError, ZeroDivisionError):
        return None


def _dunit(unit: str) -> str:
    return 'percentage_point' if unit in ('%', 'pp_plain') else unit


def resolve_path(results: list[dict], src: str, path: list[Any]) -> Any:
    """按 ``path`` 读取结果 ``src`` 的输出；找不到时返回 None。"""
    node: Any = next((r['output'] for r in results if r.get('result_id') == src), None)
    for key in path:
        try:
            node = node[key]
        except (KeyError, IndexError, TypeError):
            return None
    return node


# ---------------------------------------------------------------- 时间序列（轨迹）

@dataclass
class _Point:
    year: int
    value: Fraction | None
    src: str
    path: list[Any]


@dataclass
class _Track:
    src: str
    op: str
    code: str
    name: str
    metric: str
    zh: str
    unit: str
    points: list[_Point] = field(default_factory=list)


def _tracks(results: list[dict]) -> list[_Track]:
    """把 series、trend、多年份 company_compare 的输出整理成“公司 × 指标 × 年份”的轨迹。

    同一公司同一指标出现在多个结果里时，只保留年份最多的那一条（同样多时保留先出现的）。
    """
    out: list[_Track] = []
    for r in results:
        rid, op, o = r.get('result_id'), r.get('op'), r.get('output') or {}
        if op == 'series':
            for i, m in enumerate(o.get('metrics') or []):
                t = _Track(rid, op, o.get('company'), o.get('name'), m['metric_id'], m['zh_name'], m['unit'])
                for j, p in enumerate(m.get('points') or []):
                    t.points.append(_Point(p['year'], _frac(p.get('value')), rid, ['metrics', i, 'points', j, 'value']))
                out.append(t)
        elif op == 'trend':
            t = _Track(rid, op, o.get('company'), o.get('name'), o.get('metric_id'), o.get('zh_name'), o.get('unit'))
            for j, p in enumerate(o.get('points') or []):
                t.points.append(_Point(p['year'], _frac(p.get('value')), rid, ['points', j, 'value']))
            if t.metric:
                out.append(t)
        elif op == 'company_compare':
            for i, m in enumerate(o.get('metrics') or []):
                by_year = m.get('by_year') or []
                if len(by_year) < 3:
                    continue
                per: dict[str, _Track] = {}
                for j, e in enumerate(by_year):
                    for k, row in enumerate(e.get('rows') or []):
                        code = row.get('code')
                        t = per.setdefault(code, _Track(rid, op, code, row.get('name'), m['metric_id'], m['zh_name'], m['unit']))
                        t.points.append(_Point(e['year'], _frac(row.get('value')), rid,
                                               ['metrics', i, 'by_year', j, 'rows', k, 'value']))
                    for miss in e.get('missing') or []:
                        code = miss.get('code')
                        t = per.setdefault(code, _Track(rid, op, code, miss.get('name'), m['metric_id'], m['zh_name'], m['unit']))
                        t.points.append(_Point(e['year'], None, rid, []))
                out.extend(per.values())
    best: dict[tuple[str, str], _Track] = {}
    order: list[tuple[str, str]] = []
    for t in out:
        if not t.code or not t.metric:
            continue
        t.points.sort(key=lambda p: p.year)
        key = (t.code, t.metric)
        n = sum(p.value is not None for p in t.points)
        if key not in best:
            best[key] = t
            order.append(key)
        elif n > sum(p.value is not None for p in best[key].points):
            best[key] = t
    return [best[k] for k in order]


def _runs(track: _Track) -> list[list[_Point]]:
    """连续有效年份的分段：缺值或年份不相邻都会断开。"""
    runs: list[list[_Point]] = []
    cur: list[_Point] = []
    for p in track.points:
        if p.value is None:
            if cur:
                runs.append(cur)
            cur = []
            continue
        if cur and p.year != cur[-1].year + 1:
            runs.append(cur)
            cur = []
        cur.append(p)
    if cur:
        runs.append(cur)
    return runs


def _sign(a: Fraction, b: Fraction) -> int:
    return (b > a) - (b < a)


# ---------------------------------------------------------------- 登记引用值

class _Registry:
    def __init__(self, results: list[dict], currency: str):
        self.results = results
        self.currency = currency

    def pick(self, p: _Point, unit: str, label: str, names: list[str], metric: str) -> dict[str, Any]:
        return {'formula': {'op': 'pick', 'src': p.src, 'path': p.path}, 'value': p.value, 'unit': unit, 'label': label,
                'names': names, 'kind': 'level', 'years': [p.year], 'metrics': [metric]}

    @staticmethod
    def sub(a_name: str, a: dict, b_name: str, b: dict, unit: str, label: str, names: list[str], metric: str,
            kind: str = 'change') -> dict[str, Any]:
        """a − b（a 为后一期或被比较方）。"""
        return {'formula': {'op': 'sub', 'args': [a_name, b_name]}, 'value': a['value'] - b['value'], 'unit': _dunit(unit),
                'label': label, 'names': names, 'kind': kind, 'years': sorted(set(a['years']) | set(b['years'])),
                'metrics': [metric]}

    def at(self, src: str, path: list[Any], unit: str, label: str, names: list[str], years: list[int],
           metrics: list[str], kind: str = 'level', hidden: bool = False) -> dict[str, Any] | None:
        """直接读取结果 ``src`` 中 ``path`` 位置的数值；读不到时返回 None。"""
        v = _frac(resolve_path(self.results, src, path))
        if v is None:
            return None
        e = {'formula': {'op': 'pick', 'src': src, 'path': path}, 'value': v, 'unit': unit, 'label': label,
             'names': names, 'kind': kind, 'years': sorted(set(years)), 'metrics': sorted(set(metrics))}
        if hidden:
            e['hidden'] = True  # 只作为公式输入，不进入可引用清单
        return e

    @staticmethod
    def agg(op: str, keys: list[str], vals: dict[str, dict], unit: str, label: str, names: list[str], years: list[int],
            metrics: list[str], kind: str = 'level') -> dict[str, Any]:
        """对已登记的值求和（sum）或取中位数（median）。"""
        xs = [vals[k]['value'] for k in keys]
        return {'formula': {'op': op, 'args': list(keys)}, 'value': _apply(op, xs, {}), 'unit': unit, 'label': label,
                'names': names, 'kind': kind, 'years': sorted(set(years)), 'metrics': sorted(set(metrics))}

    @staticmethod
    def fence(q1: str, q3: str, vals: dict[str, dict], side: str, k: int, unit: str, label: str, years: list[int],
              metrics: list[str]) -> dict[str, Any]:
        """四分位围栏：下界 q1 − k×(q3 − q1)，上界 q3 + k×(q3 − q1)。"""
        fm = {'op': 'fence', 'args': [q1, q3], 'side': side, 'k': k}
        return {'formula': fm, 'value': _apply('fence', [vals[q1]['value'], vals[q3]['value']], fm), 'unit': unit,
                'label': label, 'names': [], 'kind': 'level', 'years': sorted(set(years)), 'metrics': sorted(set(metrics))}

    @staticmethod
    def rate(a_name: str, a: dict, b_name: str, b: dict, label: str, names: list[str], metric: str) -> dict[str, Any] | None:
        """(a − b) / b × 100；基数不为正时不计算变化率。"""
        if b['value'] <= 0:
            return None
        return {'formula': {'op': 'rate', 'args': [a_name, b_name]}, 'value': (a['value'] - b['value']) / b['value'] * 100,
                'unit': '%', 'label': label, 'names': names, 'kind': 'change',
                'years': sorted(set(a['years']) | set(b['years'])), 'metrics': [metric]}


def _median(xs: list[Fraction]) -> Fraction:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _apply(op: str, xs: list[Fraction], fm: dict) -> Fraction | None:
    """公式的统一计算（登记时与复算时用同一个函数）。"""
    if any(x is None for x in xs):
        return None
    if op == 'sub':
        return xs[0] - xs[1]
    if op == 'rate':
        return (xs[0] - xs[1]) / xs[1] * 100 if xs[1] > 0 else None
    if op == 'sum':
        return sum(xs, Fraction(0))
    if op == 'median':
        return _median(xs) if xs else None
    if op == 'fence':
        q1, q3 = xs
        return q1 - fm['k'] * (q3 - q1) if fm['side'] == 'lo' else q3 + fm['k'] * (q3 - q1)
    raise ValueError(f'未知公式：{op}')


def _years_zh(ys: list[int]) -> str:
    return '、'.join(str(y) for y in ys)


def _gap_years(track: _Track) -> list[int]:
    have = [p.year for p in track.points]
    if not have:
        return []
    valid = {p.year for p in track.points if p.value is not None}
    return [y for y in range(min(have), max(have) + 1) if y not in valid]


# ---------------------------------------------------------------- 拐点与区间高低点

def _turning_points(track: _Track, reg: _Registry) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    names = [track.name]
    gaps = _gap_years(track)
    for run in _runs(track):
        if len(run) < 3:
            continue
        steps = [_sign(run[k].value, run[k + 1].value) for k in range(len(run) - 1)]
        k = 0
        prev_dir, prev_end = 0, -1  # 上一段非持平变化的方向，及其结束点下标
        while k < len(steps):
            s = steps[k]
            if s == 0:
                k += 1
                continue
            if prev_dir and s != prev_dir:
                # 拐点：上一段方向结束于 prev_end，到本段开始 k 之间持平的年份并列
                turn = run[prev_end:k + 1]
                # 上一段持续了几期
                b = prev_end
                while b > 0 and steps[b - 1] == prev_dir:
                    b -= 1
                before = prev_end - b
                # 本段之后连续几期同方向
                e = k
                while e + 1 < len(steps) and steps[e + 1] == s:
                    e += 1
                after = e - k + 1
                kind = 'peak' if prev_dir > 0 else 'trough'
                tp, last, start = turn[0], run[e + 1], run[b]
                v = {
                    'start': reg.pick(start, track.unit, f'{track.name} {start.year} 年{track.zh}', names, track.metric),
                    'turn': reg.pick(tp, track.unit, f'{track.name} {tp.year} 年{track.zh}', names, track.metric),
                    'latest': reg.pick(last, track.unit, f'{track.name} {last.year} 年{track.zh}', names, track.metric),
                }
                v['change_before'] = _Registry.sub('turn', v['turn'], 'start', v['start'], track.unit,
                                                   f'{track.name} {track.zh} {start.year}→{tp.year} 年变化', names, track.metric)
                v['change_after'] = _Registry.sub('latest', v['latest'], 'turn', v['turn'], track.unit,
                                                  f'{track.name} {track.zh} {tp.year}→{last.year} 年变化', names, track.metric)
                # 比率类指标只给百分点变化；数值跨过零（如由盈转亏）时变化率没有意义
                crosses = (tp.value > 0) != (last.value > 0) or tp.value == 0 or last.value == 0
                rate = None
                if track.unit not in ('%', 'pp_plain', 'percentage_point') and not crosses:
                    rate = _Registry.rate('latest', v['latest'], 'turn', v['turn'],
                                          f'{track.name} {track.zh} {tp.year}→{last.year} 年变化率', names, track.metric)
                if rate is not None:
                    v['change_after_pct'] = rate
                limits = [LIMIT_ACCOUNTING]
                if len(turn) > 1:
                    limits.append(f'{_years_zh([p.year for p in turn])} 年数值相同，拐点为并列的平台期')
                if gaps:
                    limits.append(f'缺 {_years_zh(gaps)} 年数据，缺口前后不写成连续变化')
                if after == 1 and e + 1 == len(run) - 1:
                    limits.append('反转后只有一期数据，还不能说明新方向会延续')
                if crosses:
                    limits.append('前后数值正负不同（如由盈转亏），不计算变化率')
                out.append({
                    'type': 'turning_point', 'subtype': kind, 'track': track,
                    'period': {'start': start.year, 'turn': [p.year for p in turn], 'end': last.year},
                    'direction': 'down' if s < 0 else 'up', 'before_periods': before, 'after_periods': after,
                    'continues_to_end': run[e + 1] is track_last(track),
                    'baseline': f'{start.year}→{tp.year} 年的{"上升" if prev_dir > 0 else "下降"}',
                    'values': v, 'limits': limits,
                })
            prev_dir, prev_end = s, k + 1
            k += 1
    if out:
        out[-1]['latest'] = True
    return out


def track_last(track: _Track) -> _Point | None:
    valid = [p for p in track.points if p.value is not None]
    return valid[-1] if valid else None


def _extremes(track: _Track, reg: _Registry) -> list[dict[str, Any]]:
    valid = [p for p in track.points if p.value is not None]
    if len(valid) < 3:
        return []
    names = [track.name]
    out = []
    gaps = _gap_years(track)
    for sub, best in (('high', max(p.value for p in valid)), ('low', min(p.value for p in valid))):
        at = [p for p in valid if p.value == best]
        if all(p.value == valid[0].value for p in valid):
            break  # 全部相同：没有高低点可言
        p0 = at[0]
        edge = p0.year in (valid[0].year, valid[-1].year) and len(at) == 1
        v = {'value': reg.pick(p0, track.unit, f'{track.name} {p0.year} 年{track.zh}', names, track.metric)}
        limits = [LIMIT_ACCOUNTING]
        if len(at) > 1:
            limits.append(f'{_years_zh([p.year for p in at])} 年并列')
        if edge:
            limits.append('最值出现在区间端点，不是趋势反转')
        if gaps:
            limits.append(f'缺 {_years_zh(gaps)} 年数据')
        out.append({'type': 'range_extreme', 'subtype': sub, 'track': track,
                    'period': {'start': valid[0].year, 'end': valid[-1].year, 'at': [p.year for p in at]},
                    'at_edge': edge, 'values': v, 'limits': limits})
    return out


# ---------------------------------------------------------------- 背离

def _divergences(tracks: list[_Track], reg: _Registry) -> list[dict[str, Any]]:
    by_key = {(t.code, t.metric): t for t in tracks}
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for a_m, b_m, label in DIVERGENCE_PAIRS:
        for (code, m), ta in list(by_key.items()):
            if m != a_m or (code, b_m) not in by_key:
                continue
            tb = by_key[(code, b_m)]
            pa = {p.year: p for p in ta.points if p.value is not None}
            pb = {p.year: p for p in tb.points if p.value is not None}
            for y in sorted(set(pa) & set(pb)):
                y0 = y - 1
                if y0 not in pa or y0 not in pb:
                    continue
                sa, sb = _sign(pa[y0].value, pa[y].value), _sign(pb[y0].value, pb[y].value)
                if not sa or not sb or sa == sb:
                    continue
                key = (code, frozenset((a_m, b_m)), y)
                if key in seen:
                    continue
                seen.add(key)
                names = [ta.name]
                v = {
                    'a_prev': reg.pick(pa[y0], ta.unit, f'{ta.name} {y0} 年{ta.zh}', names, ta.metric),
                    'a_curr': reg.pick(pa[y], ta.unit, f'{ta.name} {y} 年{ta.zh}', names, ta.metric),
                    'b_prev': reg.pick(pb[y0], tb.unit, f'{tb.name} {y0} 年{tb.zh}', names, tb.metric),
                    'b_curr': reg.pick(pb[y], tb.unit, f'{tb.name} {y} 年{tb.zh}', names, tb.metric),
                }
                v['a_change'] = _Registry.sub('a_curr', v['a_curr'], 'a_prev', v['a_prev'], ta.unit,
                                              f'{ta.name} {ta.zh} {y0}→{y} 年变化', names, ta.metric)
                v['b_change'] = _Registry.sub('b_curr', v['b_curr'], 'b_prev', v['b_prev'], tb.unit,
                                              f'{tb.name} {tb.zh} {y0}→{y} 年变化', names, tb.metric)
                out.append({'type': 'divergence', 'subtype': f'{a_m}~{b_m}', 'track': ta, 'track_b': tb, 'label': label,
                            'period': {'start': y0, 'end': y},
                            'direction': {'a': 'up' if sa > 0 else 'down', 'b': 'up' if sb > 0 else 'down'},
                            'values': v, 'limits': [LIMIT_ACCOUNTING, '两个指标的口径不同，反向变化本身不说明哪一个更可靠']})
    return out


# ---------------------------------------------------------------- 贡献和抵消

_DUPONT_ZH = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
# 分项名称在文本中会被识别为哪个指标（核对数字时要求引用值登记了该指标）
_DUPONT_METRIC = {'net_profit_margin_parent': 'net_margin', 'asset_turnover': 'asset_turnover',
                  # G5-2R1：权益乘数已是注册指标；同名因子的关联集合须包含它，否则核验时指标对不上。
                  'equity_multiplier': 'equity_multiplier'}


def _contributions(results: list[dict], reg: _Registry) -> list[dict[str, Any]]:
    """拆解类结果：分项之和是否等于总变化、主因是哪一项、哪些项起反向作用、换顺序主因是否改变。"""
    out: list[dict[str, Any]] = []
    for r in results:
        rid, op, o = r.get('result_id'), r.get('op'), r.get('output') or {}
        if not o.get('available'):
            continue
        if op == 'decompose' and o.get('kind') == 'dupont' or op == 'dupont_gap':
            gap = op == 'dupont_gap'
            names = [o['name'], o['base_name']] if gap else [o['name']]
            years = [o['year']] if gap else [o['base_year'], o['year']]
            unit, total_zh = 'percentage_point', ('ROE 之差' if gap else 'ROE 变化')
            parts = [(k, _DUPONT_ZH.get(k, k), ['contributions_fraction', k], ['roe'])
                     for k in o.get('chain_order') or list(o.get('contributions_fraction') or {})]
            parts = [(k, zh, path, [_DUPONT_METRIC[k], 'roe'] if k in _DUPONT_METRIC else mids) for k, zh, path, mids in parts]
            total_path = ['delta_roe_fraction']
            metric = 'roe'
            order_note = None
            if o.get('order_sensitive'):
                rev = o.get('reverse_contributions_fraction') or {}
                if rev:
                    dom = max(rev, key=lambda k: abs(Fraction(rev[k])))
                    order_note = f'换一种替换顺序后，贡献最大的变为{_DUPONT_ZH.get(dom, dom)}，主因判断对顺序敏感'
                else:
                    order_note = '主因判断对替换顺序敏感'
        elif op == 'decompose' and o.get('kind') == 'profit':
            gap = False
            names, years = [o['name']], [o['base_year'], o['year']]
            unit, total_zh, metric = '元', '净利润变化', 'profit'
            parts = [('revenue_effect', '营收变化', ['revenue_effect'], ['revenue', 'profit']),
                     ('margin_effect', '净利率变化', ['margin_effect'], ['net_margin', 'profit'])]
            total_path = ['profit_change']
            order_note = '按“先营收、后净利率”的顺序替换，换顺序后两项的数值会改变'
        else:
            continue
        span = f'{years[0]}→{years[-1]} 年' if len(years) > 1 else f'{years[0]} 年'
        who = f'{o["name"]}与{o["base_name"]}' if gap else o['name']
        v: dict[str, dict] = {}
        total = reg.at(rid, total_path, unit, f'{who} {span} {total_zh}', names, years, [metric], 'diff' if gap else 'change')
        if total is None:
            continue
        v['total'] = total
        keys = []
        for k, zh, path, mids in parts:
            e = reg.at(rid, path, unit, f'{zh}对{who}{total_zh}的贡献', names, years, mids, 'diff' if gap else 'change')
            if e is not None:
                v[f'c_{k}'] = e
                keys.append((k, zh))
        if len(keys) < 2:
            continue
        v['parts_sum'] = _Registry.agg('sum', [f'c_{k}' for k, _ in keys], v, unit, f'{who} {span} 各项贡献之和', names, years,
                                       [metric], 'diff' if gap else 'change')
        tv = total['value']
        sign = (tv > 0) - (tv < 0)
        same = [(k, zh) for k, zh in keys if sign and ((v[f'c_{k}']['value'] > 0) - (v[f'c_{k}']['value'] < 0)) == sign]
        against = [(k, zh) for k, zh in keys if v[f'c_{k}']['value'] and (not sign or
                   ((v[f'c_{k}']['value'] > 0) - (v[f'c_{k}']['value'] < 0)) != sign)]
        main = max(same, key=lambda kz: abs(v[f'c_{kz[0]}']['value'])) if same else None
        if against:
            v['offset_sum'] = _Registry.agg('sum', [f'c_{k}' for k, _ in against], v, unit, f'{who} {span} 反向作用各项之和',
                                            names, years, [metric], 'diff' if gap else 'change')
        limits = [LIMIT_ACCOUNTING if not gap else '这是两家公司财务指标的会计分解，不说明经营上的原因']
        exact = v['parts_sum']['value'] == tv
        if not exact:
            limits.append('各项贡献之和与总变化不完全相等，存在交叉项')
        if order_note:
            limits.append(order_note)
        if not sign:
            limits.append('总变化为零，各项贡献相互抵消')
        out.append({'type': 'contribution', 'subtype': 'with_offset' if against else 'same_direction',
                    'subject': {'src': rid, 'code': o.get('company'), 'name': o['name'], 'metric': metric, 'zh': total_zh},
                    'period': {'start': years[0], 'end': years[-1]}, 'values': v, 'limits': limits,
                    'main': main[0] if main else None, 'main_zh': main[1] if main else None,
                    'against': [k for k, _ in against], 'against_zh': [zh for _, zh in against],
                    'identity_exact': exact, 'order_sensitive': bool(o.get('order_sensitive')),
                    'who': who, 'span': span,
                    'show': ['total', *(f'c_{k}' for k, _ in keys), 'parts_sum', *(['offset_sum'] if against else [])]})
    return out


# ---------------------------------------------------------------- 持续性

def _persistence(track: _Track, reg: _Registry, covered: set[tuple]) -> list[dict[str, Any]]:
    """最近一段连续同方向变化有几期、在哪一年中断；只有两个端点时只比较端点。"""
    valid = [p for p in track.points if p.value is not None]
    names = [track.name]
    if len(valid) < 2:
        return []
    runs = _runs(track)
    last_run = runs[-1]
    gaps = _gap_years(track)

    def pick(p: _Point) -> dict:
        return reg.pick(p, track.unit, f'{track.name} {p.year} 年{track.zh}', names, track.metric)

    if len(valid) == 2:
        a, b = valid
        if a.value == b.value:
            return []
        v = {'start': pick(a), 'end': pick(b)}
        v['change'] = _Registry.sub('end', v['end'], 'start', v['start'], track.unit,
                                    f'{track.name} {track.zh} {a.year}→{b.year} 年变化', names, track.metric)
        lim = [LIMIT_ACCOUNTING, '只有两个端点，只能比较两端，看不出中间走势']
        if b.year != a.year + 1:
            lim.append(f'两端之间缺 {_years_zh(gaps)} 年数据')
        return [{'type': 'persistence', 'subtype': 'endpoints', 'track': track, 'period': {'start': a.year, 'end': b.year},
                 'direction': 'up' if b.value > a.value else 'down', 'periods': 1, 'values': v, 'limits': lim,
                 'show': ['start', 'end', 'change']}]
    if len(last_run) < 3:
        return []
    steps = [_sign(last_run[k].value, last_run[k + 1].value) for k in range(len(last_run) - 1)]
    s = steps[-1]
    if not s:
        return []
    n = 1
    while n < len(steps) and steps[-1 - n] == s:
        n += 1
    if n < 2:
        return []
    start = last_run[-1 - n]
    end = last_run[-1]
    if (track.code, track.metric, start.year, end.year) in covered:
        return []  # 拐点已经写了“此后连续 n 年”，不重复
    v = {'start': pick(start), 'end': pick(end)}
    v['change'] = _Registry.sub('end', v['end'], 'start', v['start'], track.unit,
                                f'{track.name} {track.zh} {start.year}→{end.year} 年变化', names, track.metric)
    limits = [LIMIT_ACCOUNTING]
    brk = None
    if n < len(steps):
        prev = steps[-1 - n]
        brk = {'year': start.year, 'kind': 'flat' if prev == 0 else 'reversal'}
    elif len(runs) > 1 or gaps:
        brk = {'year': start.year, 'kind': 'gap'}
        limits.append(f'缺 {_years_zh(gaps)} 年数据，更早的走势不能连起来看')
    return [{'type': 'persistence', 'subtype': 'streak', 'track': track, 'period': {'start': start.year, 'end': end.year},
             'direction': 'up' if s > 0 else 'down', 'periods': n, 'break': brk, 'values': v, 'limits': limits,
             'show': ['start', 'end', 'change']}]


# ---------------------------------------------------------------- 两公司逐年差距

def _pair_gaps(results: list[dict], reg: _Registry) -> list[dict[str, Any]]:
    """两家公司的多年份对比：每年的差值（固定为“最近一年较高者 − 较低者”）、首尾差距变化、是否每年同一家更高。"""
    out: list[dict[str, Any]] = []
    for r in results:
        rid, op, o = r.get('result_id'), r.get('op'), r.get('output') or {}
        if op != 'company_compare' or len(o.get('companies') or []) != 2:
            continue
        cos = o['companies']
        for mi, m in enumerate(o.get('metrics') or []):
            if m.get('unit') == 'boolean_0_1':
                continue
            pts: list[tuple[int, dict[str, tuple[int, Fraction]]]] = []
            for yi, by in enumerate(m.get('by_year') or []):
                vals = {row['code']: (ri, _frac(row.get('value'))) for ri, row in enumerate(by.get('rows') or [])}
                if all(c['code'] in vals and vals[c['code']][1] is not None for c in cos):
                    pts.append((yi, by['year'], vals))
            if len(pts) < 2:
                continue
            last = pts[-1][2]
            a, b = sorted(cos, key=lambda c: last[c['code']][1], reverse=True)
            if last[a['code']][1] == last[b['code']][1]:
                continue
            names, unit, zh, mid = [a['name'], b['name']], m['unit'], m['zh_name'], m['metric_id']
            v: dict[str, dict] = {}
            gap_keys = []
            for yi, y, vals in pts:
                base = ['metrics', mi, 'by_year', yi, 'rows']
                ea = reg.at(rid, base + [vals[a['code']][0], 'value'], unit, f'{a["name"]} {y} 年{zh}', [a['name']], [y], [mid],
                            hidden=True)
                eb = reg.at(rid, base + [vals[b['code']][0], 'value'], unit, f'{b["name"]} {y} 年{zh}', [b['name']], [y], [mid],
                            hidden=True)
                v[f'a_{y}'], v[f'b_{y}'] = ea, eb
                # 逐年差值登记为水平值：方向由首尾差距变化表达，避免与“每年都更高”的措辞冲突
                v[f'gap_{y}'] = _Registry.sub(f'a_{y}', ea, f'b_{y}', eb, unit, f'{y} 年{zh}：{a["name"]}减{b["name"]}', names,
                                              mid, kind='level')
                gap_keys.append((y, f'gap_{y}'))
            (y0, k0), (y1, k1) = gap_keys[0], gap_keys[-1]
            v['gap_change'] = _Registry.sub(k1, v[k1], k0, v[k0], unit, f'{y0}→{y1} 年{zh}差距（{a["name"]}减{b["name"]}）的变化',
                                            names, mid)
            gaps = [v[k]['value'] for _, k in gap_keys]
            behind = [y for (y, k) in gap_keys if v[k]['value'] <= 0]
            ch = v['gap_change']['value']
            years = [y for y, _ in gap_keys]
            limits = [LIMIT_ACCOUNTING]
            if years != list(range(years[0], years[-1] + 1)):
                limits.append(f'缺 {_years_zh([y for y in range(years[0], years[-1] + 1) if y not in years])} 年两家都能算的数据')
            if behind:
                limits.append(f'{_years_zh(behind)} 年{a["name"]}并不更高，领先的一方换过，差值正负不同，不能说差距扩大或缩小')
            mono = all(x < y for x, y in zip(gaps, gaps[1:])) or all(x > y for x, y in zip(gaps, gaps[1:]))
            ties = [y for (y, k) in gap_keys if v[k]['value'] == 0]
            sub = ('reversed' if behind else 'widening' if ch > 0 else 'narrowing' if ch < 0 else 'unchanged')
            out.append({'type': 'pair_gap', 'subtype': sub, 'ties': ties,
                        'subject': {'src': rid, 'code': a['code'], 'name': a['name'], 'metric': mid, 'zh': zh},
                        'other': {'code': b['code'], 'name': b['name']},
                        'period': {'start': y0, 'end': y1, 'years': years}, 'leader_every_year': not behind,
                        'flip_years': behind, 'monotonic': mono and len(gaps) > 2, 'values': v, 'limits': limits,
                        'show': [k for _, k in gap_keys] + ['gap_change']})
    return out


# ---------------------------------------------------------------- 同行差距

def _peer_gaps(results: list[dict], reg: _Registry) -> list[dict[str, Any]]:
    """同行持续性结果：差距变化 = 公司自身变化 − 同行整体变化 − 样本构成变化，并检查同行名单是否改变。"""
    out: list[dict[str, Any]] = []
    for r in results:
        rid, op, o = r.get('result_id'), r.get('op'), r.get('output') or {}
        if op != 'peer_persistence' or not (o.get('decomposition') or {}).get('available'):
            continue
        rows = [(j, row) for j, row in enumerate(o.get('rows') or []) if row.get('gap_rolling') is not None]
        if len(rows) < 2:
            continue
        (j0, r0), (j1, r1) = rows[0], rows[-1]
        nm, zh, unit = o['name'], o['zh_name'], o['unit']
        du = _dunit(unit)
        y0, y1 = o['start_year'], o['end_year']
        span = [y0, y1]
        mids = [o['metric_id']]
        v: dict[str, dict] = {}
        for key, path, u, lab, nms, yrs, kind in (
            ('gap_start', ['rows', j0, 'gap_rolling'], du, f'{nm} {r0["year"]} 年{zh}与同行中位数之差', [nm], [r0['year']], 'diff'),
            ('gap_end', ['rows', j1, 'gap_rolling'], du, f'{nm} {r1["year"]} 年{zh}与同行中位数之差', [nm], [r1['year']], 'diff'),
            ('gap_change', ['decomposition', 'gap_change'], du, f'{y0}→{y1} 年{zh}与同行中位数差距的变化', [nm], span, 'change'),
            ('own_change', ['decomposition', 'own_change'], du, f'{nm} {y0}→{y1} 年{zh}自身变化', [nm], span, 'change'),
            ('peer_change', ['decomposition', 'peer_change'], du, f'{y0}→{y1} 年同行{zh}中位数变化（固定样本）', [], span, 'change'),
            ('composition_effect', ['decomposition', 'composition_effect'], du, f'{y0}→{y1} 年同行样本构成变化的影响', [], span, 'change'),
            ('years_judged', ['persistence', 'years_judged'], 'int', '可判断的年份数', [nm], span, 'level'),
            ('years_ahead', ['persistence', 'years_ahead'], 'int', f'{nm}{zh}处在同行中位数较好一侧的年份数', [nm], span, 'level'),
        ):
            e = reg.at(rid, path, u, lab, nms, yrs, mids, kind)
            if e is not None:
                v[key] = e
        if not {'gap_start', 'gap_end', 'own_change', 'peer_change', 'composition_effect'} <= set(v):
            continue
        ns = [row.get('n_rolling') for row in o['rows']]
        changed = v['composition_effect']['value'] != 0 or len(set(ns)) > 1 or len(o.get('fixed_members') or []) != max(ns or [0])
        limits = ['同行中位数不含本公司；差距的变化是财报数字的比较，不说明经营上的原因']
        if changed:
            limits.append('同行名单逐年有变化，差距变化中有一部分来自样本构成，而不是公司或同行本身')
        out.append({'type': 'peer_gap', 'subtype': 'widening' if v['gap_change']['value'] > 0 else 'narrowing'
                    if v['gap_change']['value'] < 0 else 'unchanged',
                    'subject': {'src': rid, 'code': o.get('company'), 'name': nm, 'metric': o['metric_id'], 'zh': zh},
                    'period': {'start': y0, 'end': y1}, 'composition_changed': changed, 'basis': o.get('basis'),
                    'values': v, 'limits': limits,
                    'show': [k for k in ('gap_start', 'gap_end', 'gap_change', 'own_change', 'peer_change', 'composition_effect',
                                         'years_judged', 'years_ahead') if k in v]})
    return out


# ---------------------------------------------------------------- 异常值

OUTLIER_K = 3  # 与前端同行排名图的离群判定一致：超出四分位区间 3 倍


def _outliers(results: list[dict], reg: _Registry) -> list[dict[str, Any]]:
    """同业截面中的极端值：保留原值，写明判定方法，并给出纳入与剔除后的中位数。"""
    out: list[dict[str, Any]] = []
    for r in results:
        rid, op, o = r.get('result_id'), r.get('op'), r.get('output') or {}
        if op != 'cross_section' or o.get('unit') == 'boolean_0_1':
            continue
        members = o.get('members') or []
        if len(members) < 8:
            continue
        y, zh, unit, mids = o['year'], o['zh_name'], o['unit'], [o['metric_id']]
        v: dict[str, dict] = {}
        for key, path, lab in (('q1', ['stats', 'q1'], '下四分位'), ('q3', ['stats', 'q3'], '上四分位'),
                               ('median', ['stats', 'median'], '中位数')):
            e = reg.at(rid, path, unit, f'{y} 年{zh}同业{lab}', [], [y], mids)
            if e is not None:
                v[key] = e
        if not {'q1', 'q3', 'median'} <= set(v) or v['q3']['value'] <= v['q1']['value']:
            continue
        n_e = reg.at(rid, ['n'], 'int', f'{y} 年{zh}同业家数', [], [y], mids)
        if n_e is not None:
            v['n'] = n_e
        v['fence_lo'] = _Registry.fence('q1', 'q3', v, 'lo', OUTLIER_K, unit, f'{y} 年{zh}离群下界', [y], mids)
        v['fence_hi'] = _Registry.fence('q1', 'q3', v, 'hi', OUTLIER_K, unit, f'{y} 年{zh}离群上界', [y], mids)
        lo, hi = v['fence_lo']['value'], v['fence_hi']['value']
        outs, ins = [], []
        for i, m in enumerate(members):
            mv = _frac(m.get('value'))
            if mv is None:
                continue
            (outs if mv < lo or mv > hi else ins).append((i, m, mv))
        sides = sorted({'lo' if mv < lo else 'hi' for _, _, mv in outs})
        if not outs or len(ins) < 2:
            continue
        for i, m, _ in ins:
            v[f'm_{i}'] = reg.at(rid, ['members', i, 'value'], unit, f'{m["name"]} {y} 年{zh}', [m['name']], [y], mids,
                                 hidden=True)
        v['median_excluding'] = _Registry.agg('median', [f'm_{i}' for i, _, _ in ins], v, unit,
                                              f'{y} 年{zh}同业中位数（剔除 {len(outs)} 家极端值后）', [], [y], mids)
        shown = []
        for i, m, _ in outs[:6]:
            v[f'o_{i}'] = reg.at(rid, ['members', i, 'value'], unit, f'{m["name"]} {y} 年{zh}（极端值）', [m['name']], [y], mids)
            shown.append((i, m['name'], m['code']))
        tgt = (o.get('target') or {}).get('code')
        limits = ['判定方法：低于下四分位减三倍四分位距，或高于上四分位加三倍四分位距；极端值仍保留在结果中，没有被剔除']
        if len(outs) > len(shown):
            limits.append(f'另有 {len(outs) - len(shown)} 家极端值未逐一列出')
        if tgt and any(m['code'] == tgt for _, m, _ in outs):
            limits.append('目标公司本身属于极端值')
        out.append({'type': 'outlier', 'subtype': 'cross_section',
                    'subject': {'src': rid, 'code': tgt, 'name': (o.get('target') or {}).get('name') or o.get('basis') or '同业',
                                'metric': o['metric_id'], 'zh': zh},
                    'period': {'start': y, 'end': y}, 'n': len(members), 'n_outliers': len(outs), 'outliers': shown,
                    'sides': sides, 'values': v, 'limits': limits,
                    'show': [*(['n'] if 'n' in v else []), 'median', 'median_excluding',
                             *(f'fence_{sd}' for sd in sides), *(f'o_{i}' for i, _, _ in shown)]})
    return out


# ---------------------------------------------------------------- 敏感性

# 只拦“对门槛稳健”这类说法；“财务稳健”之类的描述不在此列
ROBUST_WORDS = ('不受门槛', '对门槛不敏感', '对门槛稳健', '不随门槛', '门槛变化影响不大', '换个门槛', '换一个门槛',
                '结论稳健', '结果稳健', '筛选结果稳健')


def _sensitivity(results: list[dict], reg: _Registry) -> list[dict[str, Any]]:
    """只引用已执行的门槛扫描：门槛在扫描范围内变动时，通过家数怎样变化。"""
    out: list[dict[str, Any]] = []
    for r in results:
        rid, op, o = r.get('result_id'), r.get('op'), r.get('output') or {}
        if op != 'threshold_sweep' or len(o.get('rows') or []) < 2:
            continue
        rows = o['rows']
        y, zh, unit, mids = o['year'], o['zh_name'], o['unit'], [o['metric_id']]
        v: dict[str, dict] = {}
        idx = [0, len(rows) - 1]
        cur = o.get('current')
        cur_i = None
        if cur:
            ct = _frac(cur.get('threshold'))
            cur_i = next((i for i, row in enumerate(rows) if _frac(row['threshold']) == ct), None)
            v['current_threshold'] = reg.at(rid, ['current', 'threshold'], unit, f'当前门槛', [], [y], mids)
            v['current_count'] = reg.at(rid, ['current', 'passed_count'], 'int', f'{y} 年当前门槛下通过的家数', [], [y], mids)
            if cur_i is not None:
                idx += [i for i in (cur_i - 1, cur_i + 1) if 0 <= i < len(rows)]
        for i in sorted(set(idx)):
            v[f't_{i}'] = reg.at(rid, ['rows', i, 'threshold'], unit, f'门槛 {i + 1}', [], [y], mids)
            v[f'n_{i}'] = reg.at(rid, ['rows', i, 'passed_count'], 'int', f'{y} 年第 {i + 1} 个门槛下通过的家数', [], [y], mids)
        v = {k: e for k, e in v.items() if e is not None}
        last = len(rows) - 1
        v['swing'] = _Registry.sub(f'n_{last}', v[f'n_{last}'], 'n_0', v['n_0'], 'int', f'{y} 年门槛从最低调到最高，通过家数的变化',
                                   [], mids[0], 'change')
        v['swing']['years'] = [y]
        counts = [row['passed_count'] for row in rows]
        stable = len(set(counts)) == 1
        limits = ['只检查了扫描过的门槛；扫描范围以外的门槛没有检查']
        out.append({'type': 'sensitivity', 'subtype': 'stable' if stable else 'varies',
                    'subject': {'src': rid, 'code': None, 'name': o.get('basis') or '同业', 'metric': o['metric_id'], 'zh': zh},
                    'period': {'start': y, 'end': y}, 'op': o['op'], 'eligible_n': o.get('eligible_n'),
                    'current_index': cur_i, 'values': v, 'limits': limits,
                    'show': [k for k in v if k.startswith(('t_', 'n_', 'current_'))] + ['swing']})
    return out


# ---------------------------------------------------------------- 反证（复用假设判定）

def _counter(hypotheses: list[dict] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for h in hypotheses or []:
        st = h.get('status')
        refs = [r for e in (h.get('contradicting') or []) for r in e.get('refs') or []]
        if h.get('premise') and st == 'contradicted':
            sub = 'premise_false'
        elif st == 'contradicted':
            sub = 'contradicted'
        elif st == 'insufficient' and h.get('missing'):
            sub = 'evidence_missing'
        elif st == 'out_of_scope':
            sub = 'out_of_data'
        else:
            continue
        out.append({'type': 'counter', 'subtype': sub, 'hypothesis': h.get('id'), 'hyp_text': h.get('text'),
                    'subject': {'src': None, 'code': None, 'name': '', 'metric': None, 'zh': ''},
                    'period': {}, 'values': {}, 'ext_refs': list(dict.fromkeys(refs)),
                    'checks': [e.get('desc') for e in (h.get('contradicting') if sub in ('premise_false', 'contradicted')
                                                         else h.get('missing') or [])],
                    'reasons': [e.get('reason') for e in h.get('missing') or [] if e.get('reason')],
                    'note': h.get('note'),
                    'limits': ['反证只说明这个解释与数据不符或缺少证据，不等于找到了真正的原因']})
    return out


# ---------------------------------------------------------------- 文本与输出

def _disp(entry: dict, currency: str) -> str:
    from .conclusion import _disp as disp

    return disp(entry['value'], entry['unit'], currency)


def _text(f: dict[str, Any], currency: str, v1: bool = False) -> str:
    v = f['values']
    d = lambda k: _disp(v[k], currency)  # noqa: E731
    ab = lambda k: d(k).lstrip('-')  # noqa: E731
    t = f.get('track')
    if f['type'] == 'turning_point':
        p = f['period']
        turn = _years_zh(p['turn'])
        up = f['direction'] == 'up'
        head = (f'{t.name}{t.zh}在 {p["start"]}–{turn} 年{"上升" if f["subtype"] == "peak" else "下降"}，'
                f'{turn} 年为{"高点" if f["subtype"] == "peak" else "低点"} {d("turn")}，'
                f'此后{"连续 " + str(f["after_periods"]) + " 年" if f["after_periods"] > 1 else ""}{"回升" if up else "下降"}，'
                f'{p["end"]} 年为 {d("latest")}，比 {p["turn"][0]} 年{"增加" if up else "减少"} {ab("change_after")}')
        if 'change_after_pct' in v:
            head += f'（{"+" if up else "-"}{ab("change_after_pct")}）'
        return head + '。'
    if f['type'] == 'range_extreme':
        p = f['period']
        word = '最高' if f['subtype'] == 'high' else '最低'
        if v1:
            return f'{p["start"]}–{p["end"]} 年间，{t.name}{t.zh}在 {_years_zh(p["at"])} 年{word}，为 {d("value")}。'
        # v2：区间起止年份不在引用值里，正文不写，只说“所列年份中”（起止见 period）
        return f'所列年份中，{t.name}{t.zh}在 {_years_zh(p["at"])} 年{word}，为 {d("value")}。'
    if f['type'] == 'divergence':
        tb = f['track_b']
        p, dr = f['period'], f['direction']
        zh = {'up': '增加', 'down': '减少'}
        return (f'{p["start"]}→{p["end"]} 年，{t.name}{t.zh}{zh[dr["a"]]} {ab("a_change")}，'
                f'{tb.zh}却{zh[dr["b"]]} {ab("b_change")}（{f["label"]}）。')
    if f['type'] == 'contribution':
        zh_of = dict(zip(f['against'], f['against_zh']))
        parts = '，'.join(f'{e["label"].split("对")[0]} {d(k)}' for k, e in v.items() if k.startswith('c_'))
        s = f'{f["who"]} {f["span"]}的{f["subject"]["zh"]}为 {d("total")}，分项为：{parts}'
        if f['main_zh']:
            s += f'；贡献最大的是{f["main_zh"]}'
        if f['against']:
            s += f'；{"、".join(zh_of[k] for k in f["against"])}起反向作用，合计 {d("offset_sum")}'
        s += '；各项相加等于总变化。' if f['identity_exact'] else '。'
        return s
    if f['type'] == 'persistence':
        p = f['period']
        up = f['direction'] == 'up'
        if f['subtype'] == 'endpoints':
            return (f'{t.name}{t.zh}只有 {p["start"]}、{p["end"]} 两年数据：{p["end"]} 年为 {d("end")}，'
                    f'比 {p["start"]} 年{"增加" if up else "减少"} {ab("change")}，只能比较两端。')
        s = (f'{t.name}{t.zh}从 {p["start"]} 年的 {d("start")} 连续 {f["periods"]} 年{"上升" if up else "下降"}到 {p["end"]} 年的 '
             f'{d("end")}，累计{"增加" if up else "减少"} {ab("change")}')
        brk = f.get('break')
        if brk and brk['kind'] == 'reversal':
            s += f'；{brk["year"]} 年之前方向相反'
        elif brk and brk['kind'] == 'flat':
            s += f'；{brk["year"]} 年之前持平'
        return s + '。'
    if f['type'] == 'pair_gap':
        sj, ob, p = f['subject'], f['other'], f['period']
        ys = p['years']
        span = f'{ys[0]}–{ys[-1]} 年' if len(ys) > 2 else f'{_years_zh(ys)} 年'
        s = f'{span}，{sj["name"]}与{ob["name"]}的{sj["zh"]}之差（前者减后者）依次为 ' + '、'.join(d(f'gap_{y}') for y in ys)
        if f['leader_every_year']:
            s += f'，每年都是{sj["name"]}更高'
        if f['subtype'] == 'reversed':
            lead_b = [y for y in f['flip_years'] if y not in f['ties']]
            parts = []
            if lead_b:
                parts.append(f'{_years_zh(lead_b)} 年是{ob["name"]}更高')
            if f['ties']:
                parts.append(f'{_years_zh(f["ties"])} 年两家相同')
            return s + '；' + '，'.join(parts) + f'，{ys[-1]} 年是{sj["name"]}更高。'
        if f['subtype'] == 'unchanged':
            return s + '。'
        word = '扩大' if f['subtype'] == 'widening' else '缩小'
        s += f'；{ys[-1]} 年的差距比 {ys[0]} 年{word} {ab("gap_change")}'
        if f['monotonic']:
            s += f'，逐年{word}'
        return s + '。'
    if f['type'] == 'peer_gap':
        sj, p = f['subject'], f['period']
        s = (f'{p["start"]}→{p["end"]} 年，{sj["name"]}{sj["zh"]}与同行中位数之差从 {d("gap_start")} 变为 {d("gap_end")}；'
             f'拆开看：公司自身变化 {d("own_change")}，同行整体（固定样本）变化 {d("peer_change")}，样本构成变化影响 '
             f'{d("composition_effect")}')
        if 'years_judged' in v and 'years_ahead' in v:
            s += f'；可判断的 {d("years_judged")} 个年份中有 {d("years_ahead")} 个处在中位数较好一侧'
        return s + '。'
    if f['type'] == 'outlier':
        sj, y = f['subject'], f['period']['start']
        names = '、'.join(f'{nm} {d(f"o_{i}")}' for i, nm, _ in f['outliers'])
        bounds = '，'.join({'lo': f'下界 {d("fence_lo")}', 'hi': f'上界 {d("fence_hi")}'}[sd] for sd in f['sides'])
        head = f'{y} 年{sj["zh"]}同业' + (f' {d("n")} 家' if 'n' in v else '')
        return (f'{head}中，超出四分位距三倍界限（{bounds}）的有：{names}{"等" if f["n_outliers"] > len(f["outliers"]) else ""}。'
                f'全部纳入时中位数为 {d("median")}，剔除这些公司后为 {d("median_excluding")}；极端值仍保留在结果中。')
    if f['type'] == 'sensitivity':
        sj, y = f['subject'], f['period']['start']
        sym = {'gt': '>', 'ge': '≥', 'lt': '<', 'le': '≤'}.get(f['op'], '')
        ts = sorted(int(k[2:]) for k in v if k.startswith('t_'))
        first, last = ts[0], ts[-1]
        if f['subtype'] == 'stable':
            s = (f'{y} 年{sj["zh"]}门槛在 {sym}{d(f"t_{first}")} 到 {sym}{d(f"t_{last}")} 之间变动时，'
                 f'通过的公司都是 {d(f"n_{first}")} 家')
        else:
            s = (f'{y} 年{sj["zh"]}门槛从 {sym}{d(f"t_{first}")} 调到 {sym}{d(f"t_{last}")}，通过的公司从 {d(f"n_{first}")} 家'
                 f'变为 {d(f"n_{last}")} 家')
        if 'current_threshold' in v and 'current_count' in v:
            s += f'；当前门槛 {sym}{d("current_threshold")} 下为 {d("current_count")} 家'
            ci = f.get('current_index')
            nb = [i for i in ts if ci is not None and i in (ci - 1, ci + 1)]
            if nb:
                s += '，相邻门槛下为 ' + '、'.join(f'{sym}{d(f"t_{i}")}：{d(f"n_{i}")} 家' for i in nb)
        return s + '。'
    # counter
    checks = '；'.join(c for c in f['checks'] if c)
    if f['subtype'] == 'premise_false':
        return f'问题的前提“{f["hyp_text"]}”与数据不符（预期“{checks}”，实际不成立），应先纠正前提，不再解释原因。'
    if f['subtype'] == 'contradicted':
        return f'解释“{f["hyp_text"]}”与数据不符（未通过的检验，预期为：{checks}）。'
    if f['subtype'] == 'evidence_missing':
        why = '；'.join(r for r in f['reasons'] if r)
        return f'解释“{f["hyp_text"]}”证据不足：缺少{checks}' + (f'（{why}）' if why else '') + '。'
    return f'解释“{f["hyp_text"]}”需要财报以外的证据：{f.get("note") or ""}'


_RANK = {('counter', 'premise_false'): 0, 'turning_point': 1, 'contribution': 2, 'peer_gap': 3, 'pair_gap': 3, 'divergence': 4,
         'sensitivity': 5, 'outlier': 6, 'counter': 7, 'persistence': 8, 'range_extreme': 9}


def _priority(f: dict[str, Any]) -> tuple:
    rank = _RANK.get((f['type'], f['subtype']), _RANK[f['type']])
    return (rank, 0 if f.get('latest') else 1, -(f['period'].get('end') or 0))


def _subject(f: dict[str, Any]) -> dict[str, Any]:
    if 'subject' in f:
        return f['subject']
    t = f['track']
    return {'src': t.src, 'code': t.code, 'name': t.name, 'metric': t.metric, 'zh': t.zh}


_DEFAULT_SHOW = {'turning_point': ['start', 'turn', 'latest', 'change_before', 'change_after', 'change_after_pct'],
                 'range_extreme': ['value'], 'divergence': ['a_change', 'b_change', 'a_curr', 'b_curr']}

_PASS_KEYS = ('direction', 'baseline', 'before_periods', 'after_periods', 'continues_to_end', 'latest', 'label', 'at_edge',
              'main', 'against', 'identity_exact', 'order_sensitive', 'periods', 'break', 'composition_changed', 'basis',
              'n', 'n_outliers', 'outliers', 'sides', 'leader_every_year', 'flip_years', 'ties', 'monotonic', 'op', 'eligible_n', 'current_index', 'hypothesis', 'note')


def extract_findings(results: list[dict], currency: str = 'CNY', hypotheses: list[dict] | None = None,
                     version: str = FINDINGS_VERSION) -> list[dict[str, Any]]:
    """从计算结果（及假设判定）中提取发现。返回可 JSON 序列化的列表（数值以分数字符串保存）。

    ``version`` 为保存时的发现版本：复算旧结论时按当时的规则重新提取（v1 只有拐点、区间高低点、背离）。
    """
    if version not in (FINDINGS_V1, FINDINGS_VERSION):
        raise ValueError(f'未知的发现版本：{version}')
    v1 = version == FINDINGS_V1
    from .period_values import period_shaped
    # B4-R：按期间结构输出的结果（季度、变化率）这一轮不提取发现，只写程序事实
    results = [r for r in results if r.get('op') != 'quarter_series' and not period_shaped(r.get('output'))]
    reg = _Registry(results, currency)
    tracks = _tracks(results)
    raw: list[dict[str, Any]] = []
    covered: set[tuple] = set()
    for t in tracks:
        tps = _turning_points(t, reg)
        raw += tps
        for tp in tps:
            if tp['after_periods'] >= 2:
                covered.add((t.code, t.metric, tp['period']['turn'][-1], tp['period']['end']))
        raw += _extremes(t, reg)
    raw += _divergences(tracks, reg)
    if not v1:
        for t in tracks:
            raw += _persistence(t, reg, covered)
        raw += _contributions(results, reg)
        raw += _peer_gaps(results, reg)
        raw += _pair_gaps(results, reg)
        raw += _outliers(results, reg)
        raw += _sensitivity(results, reg)
        raw += _counter(hypotheses)
    raw.sort(key=_priority)
    out: list[dict[str, Any]] = []
    for i, f in enumerate(raw, 1):
        f['id'] = f'X{i}'
        sj = _subject(f)
        show = f.get('show') or _DEFAULT_SHOW.get(f['type'], [])
        item = {
            'id': f['id'], 'type': f['type'], 'subtype': f['subtype'], 'source': sj['src'],
            'company': sj['code'], 'name': sj['name'], 'metric': sj['metric'], 'zh_name': sj['zh'],
            'period': f['period'], 'limits': f['limits'], 'text': _text(f, currency, v1),
            'refs': [f'{f["id"]}:{k}' for k in show if k in f['values']],
            'values': {k: _serial(e) for k, e in f['values'].items()},
        }
        for k in _PASS_KEYS:
            if k in f:
                item[k] = f[k]
        if f['type'] == 'pair_gap':
            item['other'] = f['other']
        if f['type'] == 'counter':
            # 反证描述的是假设与数据的关系，不能当作数字事实引用；证据编号供查证
            item['citable'] = False
            item['evidence_refs'] = list(f.get('ext_refs') or [])
        if f['type'] == 'divergence':
            item['metric_b'] = f['track_b'].metric
            item['zh_name_b'] = f['track_b'].zh
            item['source_b'] = f['track_b'].src
        out.append(item)
    return out


def _serial(e: dict) -> dict:
    return {**{k: v for k, v in e.items() if k != 'value'}, 'fraction': str(e['value'])}


def findings_catalog(findings: list[dict], currency: str = 'CNY') -> dict[str, dict[str, Any]]:
    """把发现中的数值登记成与 ``build_catalog`` 同形的可引用项（编号 ``Xk:名称``）。只作公式输入的值不登记。"""
    from .conclusion import _disp as disp

    cat: dict[str, dict[str, Any]] = {}
    for f in findings:
        for k, e in f['values'].items():
            if e.get('hidden'):
                continue
            v = Fraction(e['fraction'])
            cat[f'{f["id"]}:{k}'] = {'value': v, 'unit': e['unit'], 'label': e['label'], 'display': disp(v, e['unit'], currency),
                                     'names': e['names'], 'kind': e['kind'], 'currency': currency,
                                     'years': e['years'], 'metrics': e['metrics'], 'formula': e['formula'],
                                     'finding_type': f['type']}
    return cat


def recompute_values(findings: list[dict], results: list[dict]) -> list[str]:
    """按登记的公式从结果重新计算每个发现数值；返回不一致的编号说明。

    存储层可能重排字段顺序，所以先算直接读取的值，再按依赖关系算差额、比率、合计、中位数与围栏。
    """
    errs: list[str] = []
    for f in findings:
        todo = dict(f['values'])
        vals: dict[str, Fraction | None] = {}
        while todo:
            ready = [k for k, e in todo.items()
                     if e['formula']['op'] == 'pick' or all(x in vals for x in e['formula']['args'])]
            if not ready:  # 引用了不存在的值
                for k in todo:
                    errs.append(f'{f["id"]}:{k} 的公式引用了不存在的值')
                break
            for k in ready:
                fm = todo.pop(k)['formula']
                if fm['op'] == 'pick':
                    got = _frac(resolve_path(results, fm['src'], fm['path']))
                else:
                    try:
                        got = _apply(fm['op'], [vals.get(x) for x in fm['args']], fm)
                    except (ValueError, KeyError, ZeroDivisionError):
                        got = None
                vals[k] = got
                if got is None or got != Fraction(f['values'][k]['fraction']):
                    errs.append(f'{f["id"]}:{k} 重算结果与登记值不一致')
    return errs


def findings_digest(findings: list[dict]) -> str:
    return hashlib.sha256(json.dumps(findings, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def findings_for_model(findings: list[dict]) -> list[dict[str, Any]]:
    out = []
    for f in findings[:MAX_FINDINGS_FOR_MODEL]:
        item = {'id': f['id'], 'type': f['type'], 'subtype': f['subtype'], 'text': f['text'], 'refs': f['refs'],
                'limits': f['limits']}
        if f.get('citable') is False:
            item['note'] = '反证不是数字事实，不要把这句原文写进 facts；按 hypotheses 的状态说明即可'
        out.append(item)
    return out


def verify_findings(stored: dict, results: list[dict], currency: str, hypotheses: list[dict] | None = None) -> list[str]:
    """复算核对：重新提取发现应与保存的一致，登记的公式应能从结果重算出相同数值。"""
    items = stored.get('items') or []
    errs = recompute_values(items, results)
    try:
        again = extract_findings(results, currency, hypotheses, version=stored.get('version') or FINDINGS_V1)
    except ValueError as e:
        return errs + [str(e)]
    if findings_digest(again) != findings_digest(items):
        errs.append('重新提取的发现与保存的不一致')
    return errs


def robust_claim_errors(text: str, refs: list[str], cat: dict[str, dict[str, Any]]) -> list[str]:
    """声称“稳健 / 不受门槛影响”必须引用已执行的门槛扫描（敏感性发现）。"""
    hits = [w for w in ROBUST_WORDS if w in (text or '')]
    if not hits:
        return []
    if any((cat.get(r) or {}).get('finding_type') == 'sensitivity' for r in refs):
        return []
    return [f'使用了“{hits[0]}”，但没有引用已执行的门槛扫描，不能声称结果稳健']
