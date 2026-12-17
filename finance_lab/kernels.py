"""G2-7 统一计算内核：快速回答（任务插件）与深入研究（操作层）共用的计算步骤。

两条路径以前各自实现同一套计算（逐年取值与变化、同业排名与分位、多条件筛选漏斗、
分组事件与组间检验），只在输出格式上不同。这里把计算部分收拢为一份实现：

- 取数通过 ``MetricOf(code, metric_id, year) -> (值, 原因)`` 传入。两条路径的取数方式不同
  （任务层按基准年行业预先选出的年度表，操作层读整张面板），缺数原因的措辞也不同，
  因此由调用方提供，内核不改变任何一条路径已有的输出；
- 输出是精确分数的中间结果，各路径再按自己的格式写出（旧研究包、旧复算包因此保持可复算）；
- 杜邦拆解两条路径早已共用 ``stats_engine.evaluate_dupont_change``，这里不再重复。

``tests/test_g2_unified_kernel.py`` 用冻结前的结果摘要（约 3,700 个方案）证明重构前后输出逐项相同。
"""
from __future__ import annotations

from fractions import Fraction
from typing import Any, Callable, Iterable

from . import semantics as _sem
from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id, get_metric
from .stats_engine import fisher_exact_two_sided, permutation_mean_diff_test
from .tasks.ranking import exact_quantiles, rank_metric_items


MetricOf = Callable[[str, str, int], 'tuple[Fraction | None, str | None]']
Entry = tuple[str, str]  # (公司代码, 名称)

CMP: dict[str, Callable[[Fraction, Fraction], bool]] = {
    'gt': lambda a, b: a > b,
    'ge': lambda a, b: a >= b,
    'lt': lambda a, b: a < b,
    'le': lambda a, b: a <= b,
}


# ---------------------------------------------------------------- 统一校验：指标可用性（G2-7 第二步）

def metric_admissible(metric: Any, template: Any, *, has_data: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """两条路径共用的指标可用性判断：已登记 → 适用于报表模板 → 所需字段在样本中有数据。

    ``has_data`` 为 None 时不检查数据（调用方另有更细的年份检查时使用）。
    返回 ``{'ok', 'code', 'metric_id', 'message', 'alternatives', 'missing_fields'}``；
    code 为 unknown_metric / not_applicable / missing_data。
    """
    if not isinstance(metric, str) or canonical_metric_id(metric) not in INDICATOR_DICTIONARY:
        return {'ok': False, 'code': 'unknown_metric', 'metric_id': metric, 'message': f'未登记的指标：{metric!r}',
                'alternatives': [], 'missing_fields': []}
    mid = canonical_metric_id(metric)
    chk = _sem.applicability(mid, template)
    if not chk['ok']:
        return {'ok': False, 'code': 'not_applicable', 'metric_id': mid, 'message': _sem.not_applicable_message(chk),
                'alternatives': list(chk['alternatives']), 'missing_fields': [], 'applicability': chk}
    if has_data is not None:
        deps = INDICATOR_DICTIONARY[mid].get('depends_on') or [mid]
        miss = [f for f in deps if not has_data(f)]
        if miss:
            alts = [a for a in INDICATOR_DICTIONARY[mid].get('alternatives', [])
                    if metric_admissible(a, template, has_data=has_data)['ok']]
            names = '、'.join(get_metric(f)['zh_name'] if f in INDICATOR_DICTIONARY else f for f in miss)
            return {'ok': False, 'code': 'missing_data', 'metric_id': mid, 'alternatives': alts, 'missing_fields': miss,
                    'message': f'样本没有计算{get_metric(mid)["zh_name"]}所需的数据（缺少：{names}）'}
    return {'ok': True, 'code': None, 'metric_id': mid, 'message': None, 'alternatives': [], 'missing_fields': []}


def missing_window_years(metric: str, year: int, available_years: Iterable[int], *, horizon: int = 0) -> list[int]:
    """在 ``year``（及 ``year + horizon``）计算指标所需、但样本里没有的年份（如三年连续增长需要前三年）。"""
    mid = canonical_metric_id(metric)
    offs = INDICATOR_DICTIONARY[mid].get('window_offsets') or [0]
    need = {year + o for o in offs} | ({year + horizon + o for o in offs} if horizon else set())
    have = set(available_years)
    return sorted(y for y in need if y not in have)


def _value(metric_of: MetricOf, code: str, mid: str, year: int) -> tuple[Fraction | None, str | None]:
    v, err = metric_of(code, mid, year)
    if err is not None or v is None:
        return None, err
    return v, None


# ---------------------------------------------------------------- 逐年取值与变化

def series_points(metric_of: MetricOf, code: str, metric_id: str, years: Iterable[int]) -> list[dict[str, Any]]:
    """逐年取值；变化量相对上一个“有值”的年份。"""
    pts: list[dict[str, Any]] = []
    prev: tuple[int, Fraction] | None = None
    for y in years:
        v, err = _value(metric_of, code, metric_id, y)
        p: dict[str, Any] = {'year': y, 'value': v, 'reason': err, 'delta': None, 'prev_year': None, 'direction': None}
        if v is not None:
            if prev is not None:
                d = v - prev[1]
                p.update(delta=d, prev_year=prev[0], direction='increase' if d > 0 else 'decrease' if d < 0 else 'flat')
            prev = (y, v)
        pts.append(p)
    return pts


# ---------------------------------------------------------------- 同业截面：排名、分位、四分位

def cross_section(entries: Iterable[Entry], metric_of: MetricOf, metric_id: str, year: int, order: str, *,
                  excluded: dict[str, str], skip: dict[str, str] | None = None,
                  missing: str = '缺少必要字段') -> dict[str, Any]:
    """按精确分数排名。``skip`` 中的公司按遍历顺序记入 ``excluded``（不计算）。"""
    items: list[dict[str, Any]] = []
    for code, name in entries:
        if skip and code in skip:
            excluded[code] = skip[code]
            continue
        v, err = _value(metric_of, code, metric_id, year)
        if v is None:
            excluded[code] = err or missing
            continue
        items.append({'code': code, 'name': name, 'value_frac': v})
    ranked = rank_metric_items(items, order=order)
    q = exact_quantiles([r['value_frac'] for r in ranked]) if ranked else None
    return {'ranked': ranked, 'quantiles': q}


# ---------------------------------------------------------------- 多条件筛选（顺序 AND 漏斗）

def screen_funnel(entries: Iterable[Entry], metric_of: MetricOf, conditions: list[dict[str, Any]], year: int, *,
                  sort_by: dict[str, Any] | None, top_n: int | None, excluded: dict[str, str],
                  skip: dict[str, str] | None = None, missing: str = '缺少必要字段') -> dict[str, Any]:
    conds = [{'metric': canonical_metric_id(str(c['metric'])), 'op': str(c['op']),
              'threshold': Fraction(str(c['threshold']))} for c in conditions]
    sb = sort_by or {}
    sort_m = canonical_metric_id(str(sb.get('metric') or conds[0]['metric']))
    sort_o = str(sb.get('order') or 'desc')
    eval_ms = list(dict.fromkeys([c['metric'] for c in conds] + [sort_m]))
    eligible: list[dict[str, Any]] = []
    for code, name in entries:
        if skip and code in skip:
            excluded[code] = skip[code]
            continue
        vals: dict[str, Fraction] = {}
        miss = None
        for m in eval_ms:
            v, err = _value(metric_of, code, m, year)
            if v is None:
                miss = f"{get_metric(m)['zh_name']}: {err or missing}"
                break
            vals[m] = v
        if miss is not None:
            excluded[code] = miss
            continue
        eligible.append({'code': code, 'name': name, 'vals': vals})
    pool, steps = list(eligible), []
    for i, c in enumerate(conds):
        fn = CMP[c['op']]
        passed = [r for r in pool if fn(r['vals'][c['metric']], c['threshold'])]
        failed = [r for r in pool if r not in passed]
        steps.append({'step': i + 1, **c, 'input': pool, 'passed': passed, 'failed': failed})
        pool = passed
    ranked = rank_metric_items([{'code': r['code'], 'name': r['name'], 'value_frac': r['vals'][sort_m], 'vals': r['vals']}
                                for r in pool], order=sort_o)
    tie_ext = False
    if top_n is not None and len(ranked) > top_n:
        cut = ranked[top_n - 1]['rank']
        sel = [r for r in ranked if r['rank'] <= cut]
        tie_ext = len(sel) > top_n
    else:
        sel = ranked
    return {'conditions': conds, 'sort_metric': sort_m, 'sort_order': sort_o, 'eligible': eligible, 'steps': steps,
            'ranked': ranked, 'selected': sel, 'cutoff_tie_extended': tie_ext}


def threshold_split(entries: Iterable[Entry], metric_of: MetricOf, metric_id: str, op: str, threshold: Any, year: int, *,
                    excluded: dict[str, str], skip: dict[str, str] | None = None,
                    missing: str = '缺少必要字段') -> list[dict[str, Any]]:
    """单条件分组（旧版筛选）：每家公司的指标值与是否满足条件。"""
    fn, th = CMP[op], Fraction(str(threshold))
    rows = []
    for code, name in entries:
        if skip and code in skip:
            excluded[code] = skip[code]
            continue
        v, err = _value(metric_of, code, metric_id, year)
        if v is None:
            excluded[code] = err or missing
            continue
        rows.append({'code': code, 'name': name, 'value': v, 'in_group': fn(v, th)})
    return rows


# ---------------------------------------------------------------- 分组事件率 / 均值差

def outcome_rows(entries: Iterable[Entry], metric_of: MetricOf, *, group_metric: str, op: str, threshold: Any,
                 outcome_metric: str, horizon: int, event: str, year: int, excluded: dict[str, str],
                 skip: dict[str, str] | None = None, missing: str = '缺少必要字段',
                 outcome_missing: str = '缺次年结果字段') -> list[dict[str, Any]]:
    fn, th = CMP[op], Fraction(str(threshold))
    gm, om = canonical_metric_id(group_metric), canonical_metric_id(outcome_metric)
    rows = []
    for code, name in entries:
        if skip and code in skip:
            excluded[code] = skip[code]
            continue
        g, gerr = _value(metric_of, code, gm, year)
        if g is None:
            excluded[code] = gerr or missing
            continue
        now, e1 = _value(metric_of, code, om, year)
        later, e2 = _value(metric_of, code, om, year + int(horizon))
        if now is None or later is None:
            excluded[code] = e1 or e2 or outcome_missing
            continue
        hit = later > now if event == 'increase' else later < now
        rows.append({'code': code, 'name': name, 'group_value': g, 'in_group': fn(g, th), 'now': now, 'later': later,
                     'change': later - now, 'hit': hit})
    return rows


def group_summary(rows: list[dict[str, Any]], summary: str, *, seed: int = 42, n_permutations: int = 2000) -> dict[str, Any]:
    """两组（满足条件 / 不满足）的样本数、事件数、变化合计与组间检验（Fisher 或置换均值差）。"""
    groups = []
    for flag in (True, False):
        sub = [r for r in rows if r['in_group'] is flag]
        groups.append({'in_group': flag, 'n': len(sub), 'event_count': sum(1 for r in sub if r['hit']),
                       'change_sum': sum((r['change'] for r in sub), Fraction(0)), 'codes': sorted(r['code'] for r in sub)})
    g0, g1 = groups
    if summary == 'mean_diff':
        by_code = sorted(rows, key=lambda r: str(r['code']))
        test = permutation_mean_diff_test([r['change'] for r in by_code if r['in_group']],
                                          [r['change'] for r in by_code if not r['in_group']],
                                          seed=seed, n_permutations=n_permutations)
        method = 'permutation_mean_diff'
    else:
        test = fisher_exact_two_sided(g0['event_count'], g0['n'] - g0['event_count'],
                                      g1['event_count'], g1['n'] - g1['event_count'])
        method = 'fisher_exact'
    return {'groups': groups, 'method': method, 'test': test}


def dupont_contributions(output: dict) -> list[tuple[str, Any]]:
    """杜邦三项贡献按连环替代顺序排列。研究包按键名排序写出，摘要与结论文字不能依赖字典顺序。"""
    c = output['contributions_fraction']
    order = [k for k in output.get('chain_order') or [] if k in c]
    return [(k, c[k]) for k in order + sorted(k for k in c if k not in order)]


# ---------------------------------------------------------------- G5-2B 现金转换周期变化分解

CCC_METHOD_VERSION = 'g5-ccc-v1'
CCC_PARTS = ('ar_turnover_days', 'inventory_turnover_days', 'ap_turnover_days')


def ccc_contributions(ar0: Fraction, ar1: Fraction, inv0: Fraction, inv1: Fraction,
                      ap0: Fraction, ap1: Fraction) -> dict[str, Any]:
    """CCC 变化 = 应收天数变化 + 存货天数变化 − 应付天数变化（应付上升为负贡献）。

    独立纯函数，全部精确 Fraction。起点、终点、差额、带符号贡献、恒等式、单位与方法版本。
    手算锚点：40+60−30=70 → 45+74−35=84，贡献 +5、+14、−5（合计 +14 = 差额）。
    """
    start = ar0 + inv0 - ap0
    end = ar1 + inv1 - ap1
    contributions = {
        'ar_turnover_days': ar1 - ar0,
        'inventory_turnover_days': inv1 - inv0,
        'ap_turnover_days': -(ap1 - ap0),
    }
    delta = end - start
    total = sum(contributions.values())
    return {
        'ok': True, 'unit': '天', 'method_version': CCC_METHOD_VERSION,
        'ccc_base_fraction': str(start), 'ccc_curr_fraction': str(end), 'delta_fraction': str(delta),
        'contributions_fraction': {k: str(v) for k, v in contributions.items()},
        'identity_exact': total == delta,
        'dominant_part': max(contributions, key=lambda k: abs(contributions[k])),
        'formula': 'CCC变化 = Δ应收天数 + Δ存货天数 − Δ应付天数（应付天数上升对应负贡献）',
    }


def ccc_change(year_map: dict[int, dict[str, Fraction | None]], base_year: int, year: int) -> dict[str, Any]:
    """从两期原始字段计算 CCC 变化；任一项缺期或分母失效时返回缺失原因，不补零。"""
    from .metrics_engine import evaluate_metric
    values: dict[str, tuple[Fraction, Fraction]] = {}
    for m in CCC_PARTS:
        v0, e0 = evaluate_metric(m, year_map, base_year)
        v1, e1 = evaluate_metric(m, year_map, year)
        if v0 is None or v1 is None:
            zh = get_metric(m)['zh_name']
            return {'ok': False, 'reason': f'{zh}两期不全：{e0 or e1}', 'missing_part': m}
        values[m] = (v0, v1)
    out = ccc_contributions(values['ar_turnover_days'][0], values['ar_turnover_days'][1],
                            values['inventory_turnover_days'][0], values['inventory_turnover_days'][1],
                            values['ap_turnover_days'][0], values['ap_turnover_days'][1])
    out['base_year'] = base_year
    out['year'] = year
    out['factor_values_fraction'] = {
        m: {'base': str(values[m][0]), 'curr': str(values[m][1]), 'change': str(values[m][1] - values[m][0])}
        for m in CCC_PARTS
    }
    return out
