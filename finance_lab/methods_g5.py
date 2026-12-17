# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R2：新增分解与结构分析方法（10 种，注册到 decompose_methods）。

每种方法：独立恒等式或明确的结构描述；完整恒等式 / 部分可计算 + 剩余项 /
描述性结构分析 / 数据不足分别标注。全部经 attribution.py 的通用算法与精确 Fraction。
"""
from __future__ import annotations

from fractions import Fraction
from typing import Any

from .attribution import Factor, additive, symmetric_two_factor
from .decompose_methods import DecomposeMethod, contribution_items, register

Runner = Any


def _f(mid: str, name: str, base, curr) -> Factor:
    if base is None or curr is None:
        raise _Missing(f'{name} 两期不全')
    return Factor(mid, name, base, curr)


class _Missing(Exception):
    pass


def _finish(runner, a, kind, build):
    """统一执行骨架：缺数据返回 available=False 与原因；成功返回统一归因输出。"""
    code, year = a['company'], a['year']
    out: dict[str, Any] = {'company': code, 'name': runner.nm(code, year), 'kind': kind, 'year': year}
    by = a.get('base_year', year - 1)
    out['base_year'] = by
    try:
        out.update(build(by, year))
        from .ops.engine import G5_FIELD_VERSIONS
        if runner.version not in G5_FIELD_VERSIONS:
            out.pop('factor_values_fraction', None)
            out.pop('factor_units', None)
    except _Missing as exc:
        out.update(available=False, reason=str(exc))
        return out, []
    out['available'] = True
    return out, []


def _result_fields(res, unit: str, formula: str, method_version: str, notes=None) -> dict:
    """统一归因输出字段（与 CCC 输出同构，供视图复用）。"""
    d = res.as_dict()
    contribs = d['contributions']
    return {
        'start_fraction': d['start'], 'end_fraction': d['end'], 'delta_fraction': d['total_change'],
        'contributions_fraction': contribs, 'factor_values_fraction': d['factor_values'], 'identity_exact': d['identity_exact'],
        'dominant_part': d['dominant'], 'offsetting_parts': d['offsetting'],
        'order_sensitive': d['order_sensitive'], 'unexplained_fraction': d['unexplained'],
        'unexplained': _num(Fraction(d['unexplained'])) if d['unexplained'] is not None else None,
        'method': d['method'], 'method_version': method_version, 'unit': unit, 'formula': formula,
        'notes': notes or [],
        'start': _num(Fraction(d['start'])), 'end': _num(Fraction(d['end'])), 'delta': _num(Fraction(d['total_change'])),
        'contributions': {k: _num(Fraction(v)) for k, v in contribs.items()},
    }


def _num(v):
    from .ops.engine import num
    return num(v)


def _summary_generic(o: dict, fmt) -> str:
    labels = o.get('labels') or {}
    parts = '，'.join(f'{labels.get(k, k)} {fmt(v, o["unit"])}' for k, v in contribution_items(o))
    return (f'{o["name"]} {o["kind"]} {o.get("base_year")}→{o["year"]}：{fmt(o["start"], o["unit"])} → '
            f'{fmt(o["end"], o["unit"])}（{fmt(o["delta"], o["unit"])}）；贡献：{parts}'
            f'；恒等式：{"通过" if o.get("identity_exact") else "含未解释剩余项"}')


def _facts_generic(o: dict, put) -> None:
    nm = [o['name']]
    span = [o['base_year'], o['year']]
    labels = o.get('labels') or {}
    put('start', o.get('start'), o['unit'], f'{o["name"]} {o["base_year"]} 期初值', nm, years=[o['base_year']])
    put('end', o.get('end'), o['unit'], f'{o["name"]} {o["year"]} 期末值', nm, years=[o['year']])
    put('delta', o.get('delta'), o['unit'], f'{o["name"]} 总变化', nm, 'change', years=span)
    for k, v in contribution_items(o):
        put(f'contributions.{k}', v, o['unit'], f'{labels.get(k, k)}的贡献', nm, 'change', years=span)
    if o.get('unexplained_fraction') is not None:
        put('unexplained', o.get('unexplained'), o['unit'], f'{o["name"]} 未解释剩余项', nm, 'change', years=span)


# ---------------------------------------------------------------- 各方法

def _fcf_change(runner, a):
    """自由现金流变化 = Δ经营现金流 − Δ购建支出（加法恒等式）。
    手算：100→120、30→65 → 70→55，贡献 +20、−35。"""
    def build(by, y):
        ocf0, ocf1 = runner.panel.raw(a['company'], 'operating_cash_flow', by), runner.panel.raw(a['company'], 'operating_cash_flow', y)
        cx0, cx1 = runner.panel.raw(a['company'], 'cash_for_long_term_assets', by), runner.panel.raw(a['company'], 'cash_for_long_term_assets', y)
        f0, f1 = _f('ocf', '经营现金流变化', ocf0, ocf1), _f('capex', '购建长期资产支出变化', cx0, cx1)
        start, end = ocf0 - cx0, ocf1 - cx1
        res = additive([f0, Factor('capex', '购建长期资产支出变化（负向）', -cx0, -cx1)],
                       start=start, end=end, method_version='g5-fcf-v1')
        return _result_fields(res, '元', 'Δ自由现金流 = Δ经营现金流 − Δ购建支出', 'g5-fcf-v1') | {
            'labels': {'ocf': '经营现金流变化', 'capex': '购建支出变化（负向）'}}
    return _finish(runner, a, 'fcf_change', build)


def _roa_two_factor(runner, a):
    """ROA = 合并净利率 × 总资产周转率（对称分摊，输出百分点）。
    手算锚点：10%→12%、1→1.5 → 10%→18%，贡献 +2.5、+5.5 个百分点。"""
    def build(by, y):
        code = a['company']
        p0, p1 = runner.panel.raw(code, 'profit', by), runner.panel.raw(code, 'profit', y)
        r0, r1 = runner.panel.raw(code, 'revenue', by), runner.panel.raw(code, 'revenue', y)
        a0, a1 = runner.panel.raw(code, 'assets', by), runner.panel.raw(code, 'assets', y)
        am0, am1 = runner.panel.raw(code, 'assets', by - 1), runner.panel.raw(code, 'assets', y - 1)
        if None in (p0, p1, r0, r1, a0, a1, am0, am1) or r0 <= 0 or r1 <= 0:
            raise _Missing('缺两年净利润、营收或相邻期初期末总资产')
        avg0, avg1 = (a0 + am0) / 2, (a1 + am1) / 2
        if avg0 <= 0 or avg1 <= 0:
            raise _Missing('平均总资产非正')
        m = _f('margin', '合并净利率', p0 / r0, p1 / r1)
        t = _f('turnover', '总资产周转率', r0 / avg0, r1 / avg1)
        evaluate = lambda v: v['margin'] * v['turnover']
        res = symmetric_two_factor(m, t, evaluate, method_version='g5-roa-v1')
        # 内部按小数；输出转百分点（×100）
        for k in res.contributions:
            res.contributions[k] *= 100
        res.start *= 100
        res.end *= 100
        for k in res.factor_values['margin']:
            res.factor_values['margin'][k] *= 100
        return _result_fields(res, 'percentage_point', 'ROA = 合并净利率 × 总资产周转率（对称分摊）', 'g5-roa-v1') | {
            'labels': {'margin': '合并净利率', 'turnover': '总资产周转率'},
            'factor_units': {'margin': '%', 'turnover': '次'}}
    return _finish(runner, a, 'roa_two_factor', build)


def _gross_profit_change(runner, a):
    """毛利额 = 营收 × 毛利率（对称分摊，输出金额）。禁止将营收贡献解释为销量贡献。
    手算：营收 1000→1200、毛利率 40%→50% → 400→600，贡献 +90、+110。"""
    def build(by, y):
        code = a['company']
        r0, r1 = runner.panel.raw(code, 'revenue', by), runner.panel.raw(code, 'revenue', y)
        c0, c1 = runner.panel.raw(code, 'cost_of_revenue', by), runner.panel.raw(code, 'cost_of_revenue', y)
        if None in (r0, r1, c0, c1) or r0 <= 0 or r1 <= 0:
            raise _Missing('缺两年营收或营业成本，或营收非正')
        gm0, gm1 = (r0 - c0) / r0, (r1 - c1) / r1
        rf = _f('revenue', '营收规模', r0, r1)
        gf = _f('gross_margin', '毛利率', gm0, gm1)
        evaluate = lambda v: v['revenue'] * v['gross_margin']
        res = symmetric_two_factor(rf, gf, evaluate, method_version='g5-gp-v1')
        return _result_fields(res, '元', '毛利额 = 营收 × 毛利率（对称分摊；营收贡献不等于销量贡献）', 'g5-gp-v1') | {
            'labels': {'revenue': '营收规模', 'gross_margin': '毛利率'}}
    return _finish(runner, a, 'gross_profit_change', build)


def _nwc_change(runner, a):
    """净营运资本变化 = Δ流动资产 − Δ流动负债。手算：500→600、300→360 → 200→240，+100、−60。"""
    def build(by, y):
        code = a['company']
        ca0, ca1 = runner.panel.raw(code, 'current_assets', by), runner.panel.raw(code, 'current_assets', y)
        cl0, cl1 = runner.panel.raw(code, 'current_liabilities', by), runner.panel.raw(code, 'current_liabilities', y)
        fca = _f('current_assets', '流动资产变化', ca0, ca1)
        fcl = _f('current_liabilities', '流动负债变化（负向）', -cl0, -cl1)
        res = additive([fca, fcl], start=ca0 - cl0, end=ca1 - cl1, method_version='g5-nwc-v1')
        return _result_fields(res, '元', 'Δ净营运资本 = Δ流动资产 − Δ流动负债', 'g5-nwc-v1') | {
            'labels': {'current_assets': '流动资产变化', 'current_liabilities': '流动负债变化（负向）'}}
    return _finish(runner, a, 'nwc_change', build)


def _expense_change(runner, a):
    """期间费用变化 = Δ销售 + Δ管理 + Δ研发 + Δ财务（加法恒等式）。
    手算：50→60、40→45、30→40、10→5 → 140→150，贡献 +10、+5、+10、−5。"""
    def build(by, y):
        code = a['company']
        parts = [('sales_expense', '销售费用'), ('admin_expense', '管理费用'),
                 ('rd_expense', '研发费用'), ('finance_expense', '财务费用')]
        factors = [_f(f, name, runner.panel.raw(code, f, by), runner.panel.raw(code, f, y)) for f, name in parts]
        res = additive(factors, start=sum(f.base for f in factors), end=sum(f.curr for f in factors),
                       method_version='g5-exp-v1')
        return _result_fields(res, '元', '期间费用变化 = Δ销售 + Δ管理 + Δ研发 + Δ财务', 'g5-exp-v1') | {
            'labels': dict(parts)}
    return _finish(runner, a, 'expense_change', build)


def _asset_growth_structure(runner, a):
    """资产增长结构：Δ总资产 = Δ流动资产 + Δ固定资产 + Δ无形资产 + Δ商誉 + Δ其他（剩余项明确）。
    手算：+100、+50、+10、0 → 已解释 160，剩余 +40，总 +200。"""
    def build(by, y):
        code = a['company']
        parts = [('current_assets', '流动资产'), ('fixed_assets', '固定资产'),
                 ('intangible_assets', '无形资产'), ('goodwill', '商誉')]
        factors = [_f(f, name, runner.panel.raw(code, f, by) or Fraction(0), runner.panel.raw(code, f, y) or Fraction(0))
                   for f, name in parts]
        t0, t1 = runner.panel.raw(code, 'assets', by), runner.panel.raw(code, 'assets', y)
        if t0 is None or t1 is None:
            raise _Missing('缺两年总资产')
        res = additive(factors, start=t0, end=t1, method_version='g5-assets-v1')
        return _result_fields(res, '元', 'Δ总资产 = Δ流动资产 + Δ固定资产 + Δ无形资产 + Δ商誉 + Δ其他（剩余项）',
                              'g5-assets-v1', notes=['未解释剩余项为其他资产与抵销项，不是已知经营原因']) | {
            'labels': dict(parts)}
    return _finish(runner, a, 'asset_growth_structure', build)


def _net_borrowings_change(runner, a):
    """借款净额变化 = Δ短借 + Δ长借 − Δ货币资金。手算：+20、+50、−50 → 净借款 50→70。"""
    def build(by, y):
        code = a['company']
        sd = _f('short_term_debt', '短期借款变化', runner.panel.raw(code, 'short_term_debt', by),
                runner.panel.raw(code, 'short_term_debt', y))
        ld = _f('long_term_debt', '长期借款变化', runner.panel.raw(code, 'long_term_debt', by),
                runner.panel.raw(code, 'long_term_debt', y))
        cash = _f('cash', '货币资金变化（负向）',
                  runner.panel.raw(code, 'cash', by), runner.panel.raw(code, 'cash', y))
        cash_neg = Factor('cash', '货币资金变化（负向）', -cash.base, -cash.curr)
        start = sd.base + ld.base - cash.base
        end = sd.curr + ld.curr - cash.curr
        res = additive([sd, ld, cash_neg], start=start, end=end, method_version='g5-nb-v1')
        return _result_fields(res, '元', 'Δ借款净额 = Δ短借 + Δ长借 − Δ货币资金（不代表完整净债务）', 'g5-nb-v1') | {
            'labels': {'short_term_debt': '短期借款变化', 'long_term_debt': '长期借款变化', 'cash': '货币资金变化（负向）'}}
    return _finish(runner, a, 'net_borrowings_change', build)


def _days_change(runner, a, field, denom, kind, zh):
    """周转天数变化：天数 = 365 × 平均存量 × (1/分母)（对称两因素分摊）。
    手算（存货）：平均存货 100→200、成本 500→400 → 73→182.5 天，贡献 +82.125、+27.375。"""
    def build(by, y):
        code = a['company']
        v0, v1 = runner.panel.raw(code, field, by), runner.panel.raw(code, field, y)
        vp0, vp1 = runner.panel.raw(code, field, by - 1), runner.panel.raw(code, field, y - 1)
        d0, d1 = runner.panel.raw(code, denom, by), runner.panel.raw(code, denom, y)
        if None in (v0, v1, vp0, vp1, d0, d1) or d0 <= 0 or d1 <= 0:
            raise _Missing('缺相邻两期存量或两年分母，或分母非正')
        avg0, avg1 = (vp0 + v0) / 2, (vp1 + v1) / 2
        if avg0 < 0 or avg1 < 0:
            raise _Missing('平均存量为负')
        sf = _f('stock', '平均存量', avg0, avg1)
        df = _f('denom_inv', '分母倒数（成本/营收规模）', 1 / d0, 1 / d1)
        evaluate = lambda v: v['stock'] * v['denom_inv']
        res = symmetric_two_factor(sf, df, evaluate, method_version=f'g5-{kind}-v1')
        # 天数 = 365 × 平均存量 × 分母倒数：365 为常数因子，结果统一乘回（贡献与起终点同乘）
        res.start *= 365
        res.end *= 365
        for k in res.contributions:
            res.contributions[k] *= 365
        return _result_fields(res, '天', f'{zh}变化 = Δ平均存量与Δ分母规模的对称分摊（365 天口径）', f'g5-{kind}-v1') | {
            'labels': {'stock': '平均存量变化', 'denom_inv': '分母规模变化'}}
    return _finish(runner, a, kind, build)


def _inventory_days_change(runner, a):
    return _days_change(runner, a, 'inventory', 'cost_of_revenue', 'inventory_days_change', '存货周转天数')


def _ar_days_change(runner, a):
    return _days_change(runner, a, 'ar', 'revenue', 'ar_days_change', '应收账款周转天数')


def _rd_change(runner, a):
    """研发投入变化 = 营收规模 × 研发强度（对称分摊）。
    手算：营收 1000→1200、研发强度 3%→5% → 30→60，贡献 +8、+22。"""
    def build(by, y):
        code = a['company']
        r0, r1 = runner.panel.raw(code, 'revenue', by), runner.panel.raw(code, 'revenue', y)
        rd0, rd1 = runner.panel.raw(code, 'rd_expense', by), runner.panel.raw(code, 'rd_expense', y)
        if None in (r0, r1, rd0, rd1) or r0 <= 0 or r1 <= 0:
            raise _Missing('缺两年营收或研发支出，或营收非正')
        rf = _f('revenue', '营收规模', r0, r1)
        df = _f('rd_intensity', '研发强度', rd0 / r0, rd1 / r1)
        evaluate = lambda v: v['revenue'] * v['rd_intensity']
        res = symmetric_two_factor(rf, df, evaluate, method_version='g5-rd-v1')
        return _result_fields(res, '元', '研发投入 = 营收 × 研发强度（对称分摊）', 'g5-rd-v1') | {
            'labels': {'revenue': '营收规模', 'rd_intensity': '研发强度'}}
    return _finish(runner, a, 'rd_change', build)


# ---------------------------------------------------------------- 注册（新增 10 种）

# 贡献项的书写顺序，与各方法构造因子的顺序一致
_PARTS = {
    'fcf_change': ('ocf', 'capex'),
    'roa_two_factor': ('margin', 'turnover'),
    'gross_profit_change': ('revenue', 'gross_margin'),
    'nwc_change': ('current_assets', 'current_liabilities'),
    'expense_change': ('sales_expense', 'admin_expense', 'rd_expense', 'finance_expense'),
    'asset_growth_structure': ('current_assets', 'fixed_assets', 'intangible_assets', 'goodwill'),
    'net_borrowings_change': ('short_term_debt', 'long_term_debt', 'cash'),
    'inventory_days_change': ('stock', 'denom_inv'),
    'ar_days_change': ('stock', 'denom_inv'),
    'rd_change': ('revenue', 'rd_intensity'),
    'operating_profit_bridge': ('gross_profit', 'period_expense'),
    'ocf_profit_gap': ('profit_change', 'operating_cash_flow_change', 'gap_change'),
}

_NEW = [
    ('fcf_change', '自由现金流变化分解', 'ΔFCF = Δ经营现金流 − Δ购建支出', '元', _fcf_change),
    ('roa_two_factor', 'ROA 两因素分解', 'ROA = 合并净利率 × 总资产周转率（对称分摊）', 'percentage_point', _roa_two_factor),
    ('gross_profit_change', '毛利额变化分解', '毛利额 = 营收 × 毛利率（对称分摊；营收贡献不等于销量贡献）', '元', _gross_profit_change),
    ('nwc_change', '净营运资本变化分解', 'ΔNWC = Δ流动资产 − Δ流动负债', '元', _nwc_change),
    ('expense_change', '期间费用变化贡献分析', 'Δ期间费用 = Δ销售 + Δ管理 + Δ研发 + Δ财务', '元', _expense_change),
    ('asset_growth_structure', '资产增长结构分解', 'Δ总资产 = 各项资产变化 + 其他（剩余项明确）', '元', _asset_growth_structure),
    ('net_borrowings_change', '借款净额变化分解', 'Δ净借款 = Δ短借 + Δ长借 − Δ货币资金', '元', _net_borrowings_change),
    ('inventory_days_change', '存货周转天数变化分解', '存货天数 = 365 × 平均存货 ÷ 营业成本（对称分摊）', '天', _inventory_days_change),
    ('ar_days_change', '应收周转天数变化分解', '应收天数 = 365 × 平均应收 ÷ 营收（对称分摊）', '天', _ar_days_change),
    ('rd_change', '研发投入变化分解', '研发投入 = 营收 × 研发强度（对称分摊）', '元', _rd_change),
]

for kind, zh, formula, unit, run in _NEW:
    register(DecomposeMethod(
        kind=kind, zh_name=zh, formula=formula, unit=unit, uses_base_year=True, view='waterfall',
        description=f'{zh}：{formula}。需要 base_year 与 year。',
        run=run, summarize=_summary_generic, facts=_facts_generic, parts=_PARTS[kind]))


# ---------------------------------------------------------------- 追加：桥接与差额分析（G5-2B 补全）

def _operating_profit_bridge(runner, a):
    """营业利润桥接：只使用两期可比费用；缺失费用不填零，也不解释为经营改善。"""
    def build(by, y):
        code = a['company']
        r0, r1 = runner.panel.raw(code, 'revenue', by), runner.panel.raw(code, 'revenue', y)
        c0, c1 = runner.panel.raw(code, 'cost_of_revenue', by), runner.panel.raw(code, 'cost_of_revenue', y)
        op0, op1 = runner.panel.raw(code, 'operating_profit', by), runner.panel.raw(code, 'operating_profit', y)
        if None in (r0, r1, c0, c1, op0, op1) or r0 <= 0 or r1 <= 0:
            raise _Missing('缺两年营收、营业成本或营业利润，或营收非正')
        parts = [('sales_expense', '销售费用'), ('admin_expense', '管理费用'),
                 ('rd_expense', '研发费用'), ('finance_expense', '财务费用')]
        from .ops.engine import G5_FIELD_VERSIONS
        if runner.version not in G5_FIELD_VERSIONS:
            exp0 = sum((runner.panel.raw(code, f, by) or Fraction(0)) for f, _ in parts)
            exp1 = sum((runner.panel.raw(code, f, y) or Fraction(0)) for f, _ in parts)
            missing = []
            comparable = [f for f, _ in parts]
        else:
            if runner.template != 'general':
                raise _Missing('营业利润桥接仅适用于一般企业；金融业费用口径不适用')
            values = {f: (runner.panel.raw(code, f, by), runner.panel.raw(code, f, y))
                      for f in ('sales_expense', 'admin_expense', 'rd_expense', 'finance_expense', 'sga_expense')}
            separate_complete = all(None not in values[f] for f in ('sales_expense', 'admin_expense'))
            sga_complete = None not in values['sga_expense']
            comparable = []
            if separate_complete:
                comparable.extend(('sales_expense', 'admin_expense'))
            elif sga_complete:
                comparable.append('sga_expense')
            else:
                comparable.extend(f for f in ('sales_expense', 'admin_expense') if None not in values[f])
            comparable.extend(f for f in ('rd_expense', 'finance_expense') if None not in values[f])
            if not comparable:
                raise _Missing('两年没有可比较的费用披露，无法进行营业利润桥接')
            exp0 = sum((values[f][0] for f in comparable), Fraction(0))
            exp1 = sum((values[f][1] for f in comparable), Fraction(0))
            covered = {'sales_expense', 'admin_expense'} if separate_complete or sga_complete else set(comparable)
            covered.update(set(('rd_expense', 'finance_expense')) & set(comparable))
            missing = [f for f, _ in parts if f not in covered]
        gross0, gross1 = r0 - c0, r1 - c1
        factors = [Factor('gross_profit', '毛利额变化', gross0, gross1),
                   Factor('period_expense', '可比期间费用变化（负向）' if missing else '期间费用变化（负向）', -exp0, -exp1)]
        version = 'g5-opb-v2' if runner.version in G5_FIELD_VERSIONS else 'g5-opb-v1'
        res = additive(factors, start=op0, end=op1, method_version=version)
        if missing:
            res.identity_exact = False
        labels = dict(parts) | {'sga_expense': '销售及管理费用合计'}
        notes = ['其他经营项（其他收益、投资收益、减值等）为剩余项，不作已知原因']
        if missing:
            notes.append('部分可计算：' + '、'.join(labels[f] for f in missing) +
                         '缺少年度或披露口径不可比，未按零处理；相关差额留在未解释部分，不作经营归因')
        if 'sga_expense' in comparable:
            notes.append('销售及管理费用采用两年可比 SG&A 合并披露，不重复计入单列费用')
        current = runner.version in G5_FIELD_VERSIONS
        formula = ('Δ营业利润 = Δ毛利额 − Δ可比期间费用 + Δ其他经营项（剩余项明确，不作经营解释）' if current else
                   'Δ营业利润 = Δ毛利额 − Δ期间费用 + Δ其他经营项（剩余项明确，不作经营解释）')
        result = _result_fields(res, '元', formula, version, notes=notes) | {
            'labels': {'gross_profit': '毛利额变化', 'period_expense': '可比期间费用变化（负向）' if missing else '期间费用变化（负向）'}}
        if current:
            result.update(analysis_status='partial' if missing else 'complete', comparable_expense_fields=comparable,
                          missing_expense_fields=missing)
        return result
    return _finish(runner, a, 'operating_profit_bridge', build)


def _ocf_profit_gap(runner, a):
    """Δ（净利润 − 经营现金流）= Δ净利润 − Δ经营现金流；不进一步虚构经营原因。"""
    def build(by, y):
        code = a['company']
        p0, p1 = runner.panel.raw(code, 'profit', by), runner.panel.raw(code, 'profit', y)
        o0, o1 = runner.panel.raw(code, 'operating_cash_flow', by), runner.panel.raw(code, 'operating_cash_flow', y)
        if None in (p0, p1, o0, o1):
            raise _Missing('缺两年合并净利润或经营现金流')
        from .ops.engine import G5_FIELD_VERSIONS
        gap0, gap1 = p0 - o0, p1 - o1
        current = runner.version in G5_FIELD_VERSIONS
        factors = [Factor('profit_change', '合并净利润变化', p0, p1),
                   Factor('operating_cash_flow_change', '经营现金流变化（负向）', -o0, -o1)] if current else [
                      Factor('gap_change', '差额变化（净利润 − 经营现金流）', gap0, gap1)]
        version = 'g5-gap-v2' if current else 'g5-gap-v1'
        res = additive(factors, start=gap0, end=gap1, method_version=version)
        ratio0 = o0 / p0 if p0 else None
        ratio1 = o1 / p1 if p1 else None
        formula = ('Δ差额 = Δ合并净利润 − Δ经营现金流；差额 = 合并净利润 − 经营现金流（具体经营原因需年报附注）' if current else
                   '差额 = 合并净利润 − 经营现金流（应计与营运资金变化的合计；具体原因需年报附注，不作经营解释）')
        note = '两因素仅解释差额的算术来源，不将差额变化归因为已知经营原因' if current else '描述性结构分析：不将差额变化归因为已知经营原因'
        labels = {'profit_change': '合并净利润变化', 'operating_cash_flow_change': '经营现金流变化（负向）'} if current else {'gap_change': '差额变化'}
        return _result_fields(res, '元', formula, version,
                              notes=[f'净现比（经营现金流 ÷ 净利润）：{float(ratio0):.2f} → {float(ratio1):.2f}' if ratio0 is not None and ratio1 is not None else '净利润为零时净现比不适用',
                                     note]) | {'labels': labels}
    return _finish(runner, a, 'ocf_profit_gap', build)


for kind, zh, formula, unit, run in [
    ('operating_profit_bridge', '营业利润变化桥接分析', 'Δ营业利润 = Δ毛利额 − Δ可比期间费用 + Δ其他经营项；缺失费用不填零，部分可计算时明确标注', '元', _operating_profit_bridge),
    ('ocf_profit_gap', '经营现金流与净利润差额分析', 'Δ差额 = Δ合并净利润 − Δ经营现金流（两因素算术分解，不作经营归因）', '元', _ocf_profit_gap),
]:
    register(DecomposeMethod(
        kind=kind, zh_name=zh, formula=formula, unit=unit, uses_base_year=True, view='waterfall',
        description=f'{zh}：{formula}。需要 base_year 与 year。',
        run=run, summarize=_summary_generic, facts=_facts_generic, parts=_PARTS[kind]))
