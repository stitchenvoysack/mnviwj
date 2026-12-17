"""G5-2R0：分解方法注册表。

每种分解/结构分析方法注册一个 DecomposeMethod：kind、名称、公式、单位、参数约束、
适用场景说明、执行器、结果摘要、Fact Ledger 条目与视图类型。
执行（ops/engine.op_decompose）、摘要（research）、事实（conclusion）、结论与视图共用同一份注册，
新增方法只需新增一个注册条目，禁止把未知 kind 兜底成 expense_structure。
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Callable

from .kernels import CCC_PARTS, ccc_change

Runner = Any  # ops.engine._Runner（避免循环导入）


@dataclass(frozen=True)
class DecomposeMethod:
    kind: str
    zh_name: str
    formula: str
    unit: str
    uses_base_year: bool
    description: str  # 适用场景与参数约束（模型操作目录与方法指南共用）
    view: str  # waterfall | share_bars
    run: Callable[[Runner, dict], tuple[dict, list]]
    summarize: Callable[[dict], str]  # 结果摘要（数值已由程序格式化）
    facts: Callable[[dict, Any], None]  # 通过 conclusion.put 回调登记事实
    parts: tuple[str, ...] = ()  # 贡献项的书写顺序，与计算时一致；导出包按键名排序，文字不能依赖字典顺序


_REGISTRY: dict[str, DecomposeMethod] = {}


def register(m: DecomposeMethod) -> None:
    _REGISTRY[m.kind] = m


def get_method(kind: Any) -> DecomposeMethod:
    if not isinstance(kind, str) or kind not in _REGISTRY:
        raise ValueError(f'不支持的分解类型：{kind!r}（已注册：{sorted(_REGISTRY)}）')
    return _REGISTRY[kind]


def contribution_items(o: dict) -> list[tuple[str, Any]]:
    """按方法声明的顺序列出贡献项。未声明的键排在最后，保证重算时文字逐字一致。"""
    c = o.get('contributions') or {}
    parts = get_method(o['kind']).parts
    return [(k, c[k]) for k in parts if k in c] + [(k, c[k]) for k in sorted(c) if k not in parts]


def all_methods() -> list[DecomposeMethod]:
    return [_REGISTRY[k] for k in sorted(_REGISTRY)]


# ---------------------------------------------------------------- 执行器

def _run_dupont(runner: Runner, a: dict) -> tuple[dict, list]:
    from .ops.engine import DEFAULT_DUPONT_CHAIN_ORDER, _signal
    from .stats_engine import evaluate_dupont_change
    from .ops.engine import num

    code, year = a['company'], a['year']
    ymap = runner.panel.year_map(code)
    out: dict[str, Any] = {'company': code, 'name': runner.nm(code, year), 'kind': 'dupont', 'year': year}
    sig = []
    by = a.get('base_year', year - 1)
    order = list(a.get('chain_order') or DEFAULT_DUPONT_CHAIN_ORDER)
    dec = evaluate_dupont_change(ymap, by, year, chain_order=order)
    if runner.capture is not None:
        runner.capture['dupont'] = dec
    out['base_year'] = by
    out['available'] = bool(dec.get('ok'))
    if not dec.get('ok'):
        out['reason'] = dec.get('reason')
        sig.append(_signal('target_missing', f'杜邦拆解无法计算：{dec.get("reason")}'))
        return out, sig
    keys = ('chain_order', 'reverse_order', 'roe_base_fraction', 'roe_curr_fraction', 'delta_roe_fraction',
            'base_factors_fraction', 'curr_factors_fraction', 'contributions_fraction',
            'reverse_contributions_fraction', 'dominant_factors', 'order_sensitive', 'identity_exact')
    for k in keys:
        out[k] = deepcopy(dec[k])
    out['roe_base'] = num(Fraction(dec['roe_base_fraction']))
    out['roe_curr'] = num(Fraction(dec['roe_curr_fraction']))
    out['delta_roe'] = num(Fraction(dec['delta_roe_fraction']))
    if dec.get('order_sensitive'):
        sig.append(_signal('order_sensitive', '正序与逆序替代的主导因素不同，归因对顺序敏感'))
    return out, sig


def _run_profit(runner: Runner, a: dict) -> tuple[dict, list]:
    from .ops.engine import _signal
    from .ops.engine import num

    code, year = a['company'], a['year']
    out: dict[str, Any] = {'company': code, 'name': runner.nm(code, year), 'kind': 'profit', 'year': year}
    sig = []
    by = a.get('base_year', year - 1)
    r0, r1 = runner.panel.raw(code, 'revenue', by), runner.panel.raw(code, 'revenue', year)
    p0, p1 = runner.panel.raw(code, 'profit', by), runner.panel.raw(code, 'profit', year)
    out['base_year'] = by
    if None in (r0, r1, p0, p1) or r0 <= 0 or r1 <= 0:
        out['available'] = False
        out['reason'] = '缺营业收入或净利润，或营业收入非正'
        sig.append(_signal('target_missing', '净利润拆解无法计算：' + out['reason']))
        return out, sig
    m0, m1 = p0 / r0, p1 / r1
    rev_effect = (r1 - r0) * m0
    margin_effect = r1 * (m1 - m0)
    out.update({'available': True, 'profit_base': num(p0), 'profit_curr': num(p1), 'profit_change': num(p1 - p0),
                'revenue_base': num(r0), 'revenue_curr': num(r1),
                'net_margin_base_pct': num(100 * m0), 'net_margin_curr_pct': num(100 * m1),
                'revenue_effect': num(rev_effect), 'margin_effect': num(margin_effect),
                'identity_exact': rev_effect + margin_effect == p1 - p0,
                'formula': '净利润变化 = (营收₁ − 营收₀) × 净利率₀ + 营收₁ × (净利率₁ − 净利率₀)'})
    return out, sig


def _run_expense(runner: Runner, a: dict) -> tuple[dict, list]:
    from .ops.engine import _signal
    from .ops.engine import num
    from . import semantics as _sem

    code, year = a['company'], a['year']
    out: dict[str, Any] = {'company': code, 'name': runner.nm(code, year), 'kind': 'expense_structure', 'year': year}
    rev = runner.panel.raw(code, 'revenue', year)
    if rev is None or rev <= 0:
        out['available'] = False
        out['reason'] = '缺营业收入或营业收入非正'
        return out, [_signal('target_missing', '费用结构无法计算：' + out['reason'])]
    items = []
    from .dictionary import INDICATOR_DICTIONARY
    for f in ('cost_of_revenue', 'sga_expense', 'sales_expense', 'admin_expense', 'rd_expense', 'finance_expense'):
        if f == 'sga_expense' and runner.panel.raw(code, 'sales_expense', year) is not None:
            continue  # 已单独披露销售、管理费用时不再列合计，避免重复
        v = runner.panel.raw(code, f, year)
        zh = INDICATOR_DICTIONARY[f]['zh_name'] if f in INDICATOR_DICTIONARY else f
        items.append({'field': f, 'zh_name': zh, 'amount': num(v),
                      'share_of_revenue_pct': num(100 * v / rev) if v is not None else None,
                      'applicable': _sem.applicability(f, runner.template)['ok']})
    out.update(available=True, revenue=num(rev), items=items)
    from .ops.engine import G5_FIELD_VERSIONS
    if runner.version in G5_FIELD_VERSIONS:
        expense_items = [i for i in items if i['field'] != 'cost_of_revenue' and i['applicable']]
        total = sum((runner.panel.raw(code, i['field'], year) for i in expense_items
                     if runner.panel.raw(code, i['field'], year) is not None), Fraction(0))
        for i in items:
            value = runner.panel.raw(code, i['field'], year) if i['field'] != 'cost_of_revenue' and i['applicable'] else None
            i['share_of_disclosed_expenses_pct'] = num(100 * value / total) if value is not None and total > 0 else None
        out['disclosed_expense_total'] = num(total)
        out['composition_scope'] = '已披露期间费用内部构成（不含营业成本；SG&A 不与单列销售、管理费用重复计入）'
        if total <= 0:
            out['composition_note'] = '已披露期间费用合计非正，不计算内部构成比例'
    miss = [i['zh_name'] for i in items if i['amount'] is None and i['applicable']]
    if miss:
        return out, [_signal('high_missing', '未披露：' + '、'.join(miss))]
    return out, []


def _run_ccc(runner: Runner, a: dict) -> tuple[dict, list]:
    from .ops.engine import _signal
    from .ops.engine import num

    code, year = a['company'], a['year']
    ymap = runner.panel.year_map(code)
    out: dict[str, Any] = {'company': code, 'name': runner.nm(code, year), 'kind': 'ccc', 'year': year}
    by = a.get('base_year', year - 1)
    dec = ccc_change(ymap, by, year)
    out['base_year'] = by
    out['available'] = bool(dec.get('ok'))
    if not dec.get('ok'):
        out['reason'] = dec.get('reason')
        return out, [_signal('target_missing', f'现金转换周期拆解无法计算：{dec.get("reason")}')]
    for k in ('ccc_base_fraction', 'ccc_curr_fraction', 'delta_fraction',
              'contributions_fraction', 'identity_exact', 'dominant_part', 'formula', 'method_version'):
        out[k] = deepcopy(dec[k])
    from .ops.engine import G5_FIELD_VERSIONS
    if runner.version in G5_FIELD_VERSIONS:
        out['factor_values_fraction'] = deepcopy(dec['factor_values_fraction'])
    out['ccc_base'] = num(Fraction(dec['ccc_base_fraction']))
    out['ccc_curr'] = num(Fraction(dec['ccc_curr_fraction']))
    out['delta'] = num(Fraction(dec['delta_fraction']))
    out['contributions'] = {k: num(Fraction(v)) for k, v in dec['contributions_fraction'].items()}
    out['unit'] = '天'
    return out, []


# ---------------------------------------------------------------- 摘要（research.py 结果摘要共用）

def _fmt_days(x: Any) -> str:
    return f'{float(Fraction(x["fraction"])):+.1f} 天' if isinstance(x, dict) and x.get('fraction') else '无法计算'


def _sum_dupont(o: dict, fmt) -> str:
    from .kernels import dupont_contributions
    labels = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
    contrib = '，'.join(f'{labels[k]} {float(Fraction(v)):+.2f} 个百分点' for k, v in dupont_contributions(o))
    return (f'{o["name"]} ROE {o["base_year"]}→{o["year"]}：{fmt(o["roe_base"], "%")} → '
            f'{fmt(o["roe_curr"], "%")}；贡献：{contrib}')


def _sum_profit(o: dict, fmt) -> str:
    return (f'{o["name"]} 净利润 {o["base_year"]}→{o["year"]} 变化 {fmt(o["profit_change"], "元")}：'
            f'营收变化贡献 {fmt(o["revenue_effect"], "元")}，净利率变化贡献 {fmt(o["margin_effect"], "元")}')


def _sum_expense(o: dict, fmt) -> str:
    items = '，'.join(f'{i["zh_name"]} {float(Fraction(i["share_of_revenue_pct"]["fraction"])):.2f}%'
                      for i in o['items'] if i.get('share_of_revenue_pct') is not None)
    return f'{o["name"]} {o["year"]} 年成本费用占营收：{items or "均未披露"}'


def _sum_ccc(o: dict, fmt) -> str:
    c = o['contributions']
    return (f'{o["name"]} 现金转换周期 {o["base_year"]}→{o["year"]}：'
            f'{fmt(o["ccc_base"], "天")} → {fmt(o["ccc_curr"], "天")}'
            f'（{fmt(o["delta"], "天")}）；贡献：应收 {_fmt_days(c["ar_turnover_days"])}，'
            f'存货 {_fmt_days(c["inventory_turnover_days"])}，应付 {_fmt_days(c["ap_turnover_days"])}（应付为负向贡献）'
            f'；恒等式核对：{"通过" if o.get("identity_exact") else "不通过"}')


# ---------------------------------------------------------------- Fact Ledger（conclusion.py 的 put 回调共用）

def _facts_ccc(o: dict, put: Any) -> None:
    nm = [o['name']]
    span = [o['base_year'], o['year']]
    put('ccc_base', o.get('ccc_base'), '天', f'{o["name"]} {o["base_year"]} 年现金转换周期', nm, years=[o['base_year']])
    put('ccc_curr', o.get('ccc_curr'), '天', f'{o["name"]} {o["year"]} 年现金转换周期', nm, years=[o['year']])
    put('delta', o.get('delta'), '天', f'{o["name"]} 现金转换周期变化', nm, 'change', years=span)
    labels = {'ar_turnover_days': '应收账款周转天数', 'inventory_turnover_days': '存货周转天数', 'ap_turnover_days': '应付账款周转天数'}
    for k, v in contribution_items(o):
        put(f'contributions.{k}', v, '天', f'{labels.get(k, k)}对现金转换周期变化的贡献', nm, 'change', years=span,
            metrics={k})


def _noop_facts(o: dict, put: Any) -> None:
    return None


def factor_tree(out: dict) -> dict | None:
    """把已计算结果适配为递归公式树；原值、贡献和单位均来自后端结果。"""
    from .ops.engine import num

    def value(v):
        return v if isinstance(v, dict) or v is None else num(Fraction(v))

    def node(fid, label, op, base, curr, contribution, value_unit, contribution_unit, children=None):
        return {'id': fid, 'label': label, 'op': op, 'base': value(base), 'curr': value(curr),
                'contribution': value(contribution), 'value_unit': value_unit,
                'contribution_unit': contribution_unit, 'children': children or []}

    kind = out.get('kind')
    if kind == 'dupont':
        labels = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
        bf, cf, contribs = out['base_factors_fraction'], out['curr_factors_fraction'], out['contributions_fraction']
        children = [node(k, labels[k], 'mul', bf[k], cf[k], contribs[k], '%' if k == 'net_profit_margin_parent' else '次',
                         'percentage_point') for k in out.get('chain_order') or labels]
        return node('roe', 'ROE（归母）', 'mul', out.get('roe_base') or out['roe_base_fraction'],
                    out.get('roe_curr') or out['roe_curr_fraction'], out.get('delta_roe') or out['delta_roe_fraction'],
                    '%', 'percentage_point', children)
    if kind == 'profit':
        return node('profit', '合并净利润', 'mul', out['profit_base'], out['profit_curr'], out['profit_change'], '元', '元', [
            node('revenue', '营业收入', 'mul', out['revenue_base'], out['revenue_curr'], out['revenue_effect'], '元', '元'),
            node('net_margin', '合并净利率', 'mul', out['net_margin_base_pct'], out['net_margin_curr_pct'], out['margin_effect'], '%', '元'),
        ])
    values = out.get('factor_values_fraction') or {}
    contribs = out.get('contributions_fraction') or {}
    if not values or not contribs:
        return None
    labels = out.get('labels') or {}
    if kind == 'ccc':
        ar = values['ar_turnover_days']
        inv = values['inventory_turnover_days']
        ap = values['ap_turnover_days']
        cycle = node('operating_cycle', '营业周期', 'add', Fraction(ar['base']) + Fraction(inv['base']),
                     Fraction(ar['curr']) + Fraction(inv['curr']),
                     Fraction(contribs['ar_turnover_days']) + Fraction(contribs['inventory_turnover_days']), '天', '天', [
            node('ar_turnover_days', '应收账款周转天数', 'add', ar['base'], ar['curr'], contribs['ar_turnover_days'], '天', '天'),
            node('inventory_turnover_days', '存货周转天数', 'add', inv['base'], inv['curr'], contribs['inventory_turnover_days'], '天', '天'),
        ])
        return node('ccc', '现金转换周期', 'add', out['ccc_base'], out['ccc_curr'], out['delta'], '天', '天', [
            cycle,
            node('ap_turnover_days', '应付账款周转天数', 'sub', ap['base'], ap['curr'], contribs['ap_turnover_days'], '天', '天'),
        ])
    if kind in ('inventory_days_change', 'ar_days_change'):
        return None
    negative = {'capex', 'current_liabilities', 'cash', 'operating_cash_flow_change', 'period_expense'}
    multiplicative = kind in ('roa_two_factor', 'gross_profit_change', 'rd_change')
    units = out.get('factor_units') or {}
    children = [node(k, labels.get(k, k), 'sub' if k in negative else ('mul' if multiplicative else 'add'),
                     values[k]['base'], values[k]['curr'], contribs.get(k), units.get(k, out.get('unit') or ''), out.get('unit') or '')
                for k in contribs if k in values]
    return node(kind, out.get('formula') or kind, 'mul' if multiplicative else 'add', out.get('start'), out.get('end'),
                out.get('delta'), out.get('unit') or '', out.get('unit') or '', children)


# ---------------------------------------------------------------- 注册

register(DecomposeMethod(
    kind='dupont', zh_name='杜邦三因素分解', formula='ROE = 归母净利率 × 总资产周转率 × 权益乘数',
    unit='percentage_point', uses_base_year=True, view='waterfall',
    description='杜邦三因子连环替代（base_year→year）：回答 ROE 变化来自盈利、周转还是杠杆。需要 base_year 与 year。',
    run=_run_dupont, summarize=_sum_dupont, facts=_noop_facts))
register(DecomposeMethod(
    kind='profit', zh_name='净利润变化分解', formula='净利润变化 = (营收₁−营收₀)×净利率₀ + 营收₁×(净利率₁−净利率₀)',
    unit='元', uses_base_year=True, view='waterfall',
    description='净利润变化分解为营收规模与净利率贡献。需要 base_year 与 year。',
    run=_run_profit, summarize=_sum_profit, facts=_noop_facts))
register(DecomposeMethod(
    kind='expense_structure', zh_name='成本费用结构', formula='各项成本费用 ÷ 当年营业收入',
    unit='%', uses_base_year=False, view='share_bars',
    description='费用结构描述（不是变化归因）：各项成本费用占当年营收比例。只需要 year，不需要 base_year。',
    run=_run_expense, summarize=_sum_expense, facts=_noop_facts))
register(DecomposeMethod(
    kind='ccc', zh_name='现金转换周期变化分解', formula='CCC变化 = Δ应收天数 + Δ存货天数 − Δ应付天数',
    unit='天', uses_base_year=True, view='waterfall',
    description='现金转换周期（CCC）变化分解：回答现金周转变慢/变快来自回款（应收）、存货还是付款（应付）。需要 base_year 与 year。'
                '当问题提到现金转换周期、现金周期、CCC、回款/存货/付款谁拖慢现金周转时使用 kind=ccc，不要用 expense_structure。',
    run=_run_ccc, summarize=_sum_ccc, facts=_facts_ccc, parts=CCC_PARTS))


# G5-2R2：新增分解方法在 methods_g5.py 注册（导入即完成注册；engine 的 OP_SPECS 同源）。
from . import methods_g5  # noqa: E402,F401
