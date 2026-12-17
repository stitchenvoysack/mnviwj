"""G5-2R2：10 种新增分解/结构分析方法的手算锚点与边界。

每个方法：合成手算案例 + 恒等式 + 真实样本可执行 + 统一输出结构。
"""
from __future__ import annotations

from fractions import Fraction as F

import pytest

from finance_lab.decompose_methods import get_method
from finance_lab.ops import Panel, run_program, validate_program
from finance_lab.samples import load_sample


class _FakeRunner:
    def __init__(self, panel):
        self.panel = panel
        self.template = 'general'
        self.capture = None

    def nm(self, code, year):
        return code


def _panel(ym: dict) -> Panel:
    """从年份×字段合成 Panel（通过样本 CSV 构造太重，直接用内存面板）。"""
    import io
    import csv
    companies = {'X'}
    years = sorted(ym)
    fields = sorted({f for row in ym.values() for f in row})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['code', 'name', 'industry', 'year', *fields])
    for y in years:
        w.writerow(['X', '测试公司', '测试行业', y, *[str(float(ym[y][f])) if isinstance(ym[y].get(f), F) else str(ym[y].get(f, '')) for f in fields]])
    return Panel.from_blob(buf.getvalue().encode('utf-8'), None)


def _run(kind, ym, by=None, y=None):
    panel = _panel(ym)
    years = sorted(ym)
    by = by if by is not None else years[-2]
    y = y if y is not None else years[-1]
    prog = {'steps': [{'id': 'R1', 'op': 'decompose', 'args': {'company': 'X', 'kind': kind, 'year': y, 'base_year': by}}]}
    errs = validate_program(prog, panel)
    assert not errs, errs
    rec = run_program(prog, panel)
    return rec['results'][-1]['output']


def _contrib(out, key):
    return float(F(out['contributions'][key]['fraction']))


def test_fcf_change_anchor():
    # ocf 100→120、capex 30→65 → FCF 70→55，贡献 +20、−35
    ym = {2023: {'operating_cash_flow': 100, 'cash_for_long_term_assets': 30},
          2024: {'operating_cash_flow': 120, 'cash_for_long_term_assets': 65}}
    out = _run('fcf_change', ym)
    assert out['available'] and out['identity_exact']
    assert float(F(out['start']['fraction'])) == 70 and float(F(out['end']['fraction'])) == 55
    assert _contrib(out, 'ocf') == 20 and _contrib(out, 'capex') == -35


def test_roa_two_factor_anchor():
    # 计划锚点：净利率 10%→12%、周转率 1→1.5 → ROA 10%→18%，贡献 +2.5、+5.5 个百分点
    ym = {2022: {'assets': 100}, 2023: {'profit': 10, 'revenue': 100, 'assets': 100},
          2024: {'profit': 12, 'revenue': 100, 'assets': F(100, 3)}}
    # avg0=(100+100)/2=100 → turnover=1；avg1=(100+100/3)/2=200/3 → turnover=1.5
    ym[2023]['assets'] = 100
    ym[2024]['assets'] = F(100, 3)
    out = _run('roa_two_factor', ym, by=2023, y=2024)
    assert out['available'], out.get('reason')
    assert abs(_contrib(out, 'margin') - 2.5) < 0.001
    assert abs(_contrib(out, 'turnover') - 5.5) < 0.001
    assert out['identity_exact'] and out['order_sensitive'] is False


def test_gross_profit_change_anchor():
    # 营收 1000→1200、成本 600→600 → 毛利额 400→600，贡献 +90、+110
    ym = {2023: {'revenue': 1000, 'cost_of_revenue': 600}, 2024: {'revenue': 1200, 'cost_of_revenue': 600}}
    out = _run('gross_profit_change', ym)
    assert out['identity_exact']
    assert _contrib(out, 'revenue') == 90 and _contrib(out, 'gross_margin') == 110
    assert '销量' in get_method('gross_profit_change').description or '销量' in out['formula']


def test_nwc_change_anchor():
    ym = {2023: {'current_assets': 500, 'current_liabilities': 300},
          2024: {'current_assets': 600, 'current_liabilities': 360}}
    out = _run('nwc_change', ym)
    assert out['identity_exact']
    assert _contrib(out, 'current_assets') == 100 and _contrib(out, 'current_liabilities') == -60


def test_expense_change_anchor():
    ym = {2023: {'sales_expense': 50, 'admin_expense': 40, 'rd_expense': 30, 'finance_expense': 10},
          2024: {'sales_expense': 60, 'admin_expense': 45, 'rd_expense': 40, 'finance_expense': 5}}
    out = _run('expense_change', ym)
    assert out['identity_exact']
    assert [_contrib(out, k) for k in ('sales_expense', 'admin_expense', 'rd_expense', 'finance_expense')] == [10, 5, 10, -5]


def test_asset_growth_structure_with_unexplained():
    # 已解释 160 + 剩余 40 = 总 200；剩余项明确列出
    ym = {2023: {'current_assets': 400, 'fixed_assets': 200, 'intangible_assets': 30, 'goodwill': 50, 'assets': 1800},
          2024: {'current_assets': 500, 'fixed_assets': 250, 'intangible_assets': 40, 'goodwill': 50, 'assets': 2000}}
    out = _run('asset_growth_structure', ym)
    assert not out['identity_exact']  # 含剩余项，恒等式不完整
    assert float(F(out['unexplained_fraction'])) == 40
    assert out['unexplained'] is not None
    assert '剩余项' in out['formula']


def test_net_borrowings_change_anchor():
    ym = {2023: {'short_term_debt': 100, 'long_term_debt': 200, 'cash': 250},
          2024: {'short_term_debt': 120, 'long_term_debt': 250, 'cash': 300}}
    out = _run('net_borrowings_change', ym)
    assert out['identity_exact']
    assert _contrib(out, 'short_term_debt') == 20 and _contrib(out, 'long_term_debt') == 50
    assert _contrib(out, 'cash') == -50


def test_inventory_days_change_anchor():
    # 平均存货 100→200、成本 500→400 → 73→182.5 天，贡献 +82.125、+27.375
    ym = {2022: {'inventory': 100},
          2023: {'inventory': 100, 'cost_of_revenue': 500},
          2024: {'inventory': 300, 'cost_of_revenue': 400}}
    out = _run('inventory_days_change', ym, by=2023, y=2024)
    assert out['available'], out.get('reason')
    assert abs(float(F(out['start']['fraction'])) - 73) < 0.001
    assert abs(float(F(out['end']['fraction'])) - 182.5) < 0.001
    assert abs(_contrib(out, 'stock') - 82.125) < 0.001
    assert abs(_contrib(out, 'denom_inv') - 27.375) < 0.001
    assert out['identity_exact']


def test_ar_days_change_real_mechanism():
    ym = {2022: {'ar': 100}, 2023: {'ar': 100, 'revenue': 500}, 2024: {'ar': 300, 'revenue': 400}}
    out = _run('ar_days_change', ym, by=2023, y=2024)
    assert out['available'] and out['identity_exact']


def test_rd_change_anchor():
    # 营收 1000→1200、研发 30→60 → 强度 3%→5%，贡献 +8、+22
    ym = {2023: {'revenue': 1000, 'rd_expense': 30}, 2024: {'revenue': 1200, 'rd_expense': 60}}
    out = _run('rd_change', ym)
    assert out['identity_exact']
    assert _contrib(out, 'revenue') == 8 and _contrib(out, 'rd_intensity') == 22


def test_missing_data_is_explicit():
    ym = {2023: {'revenue': 1000}, 2024: {'revenue': 1200}}
    out = _run('fcf_change', ym)
    assert out['available'] is False and out.get('reason')


def test_unified_output_shape():
    ym = {2023: {'operating_cash_flow': 100, 'cash_for_long_term_assets': 30},
          2024: {'operating_cash_flow': 120, 'cash_for_long_term_assets': 65}}
    out = _run('fcf_change', ym)
    for k in ('start', 'end', 'delta', 'contributions', 'contributions_fraction', 'identity_exact',
              'dominant_part', 'offsetting_parts', 'method', 'method_version', 'unit', 'formula', 'order_sensitive'):
        assert k in out, k
    # 事实与摘要经注册表生成
    s = get_method('fcf_change').summarize(out, lambda v, u: f'{float(F(v["fraction"])):.1f}{u}')
    assert '贡献' in s
    entries = []
    get_method('fcf_change').facts(out, lambda *a, **kw: entries.append(a[0]))
    assert 'start' in entries and 'delta' in entries and 'contributions.ocf' in entries


def test_real_sample_executable():
    blob, _, meta = load_sample('c15')
    p = Panel.from_blob(blob, meta)
    prog = {'steps': [{'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'fcf_change', 'year': 2024}}]}
    assert not validate_program(prog, p)
    out = run_program(prog, p)['results'][-1]['output']
    assert out['available'] and out['identity_exact']


# ---------------------------------------------------------------- G5-2B 补全：桥接与差额分析

def test_operating_profit_bridge_anchor():
    # 毛利 400→500、期间费用 140→160、营业利润 260→340 → 贡献 +100、−20，剩余项 0
    ym = {2023: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 260,
                 'sales_expense': 50, 'admin_expense': 40, 'rd_expense': 30, 'finance_expense': 20},
          2024: {'revenue': 1100, 'cost_of_revenue': 600, 'operating_profit': 340,
                 'sales_expense': 60, 'admin_expense': 45, 'rd_expense': 40, 'finance_expense': 15}}
    out = _run('operating_profit_bridge', ym)
    assert out['available'] and out['identity_exact']
    assert _contrib(out, 'gross_profit') == 100 and _contrib(out, 'period_expense') == -20
    assert float(F(out['start']['fraction'])) == 260 and float(F(out['end']['fraction'])) == 340
    assert float(F(out['unexplained_fraction'])) == 0


def test_operating_profit_bridge_with_unexplained():
    # 营业利润含其他经营项变化：剩余项明确列出，不作经营解释
    ym = {2023: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 260,
                 'sales_expense': 50, 'admin_expense': 40, 'rd_expense': 30, 'finance_expense': 20},
          2024: {'revenue': 1100, 'cost_of_revenue': 600, 'operating_profit': 360,
                 'sales_expense': 60, 'admin_expense': 45, 'rd_expense': 40, 'finance_expense': 15}}
    out = _run('operating_profit_bridge', ym)
    assert not out['identity_exact']
    assert float(F(out['unexplained_fraction'])) == 20  # 其他经营项 +20，剩余项明确


def test_operating_profit_bridge_missing_expense_is_not_zero():
    ym = {2023: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 260,
                 'sales_expense': 50, 'admin_expense': 40, 'rd_expense': 30, 'finance_expense': 20},
          2024: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 260,
                 'sales_expense': 50, 'admin_expense': 40, 'finance_expense': 20}}
    out = _run('operating_profit_bridge', ym)
    assert out['available'] and out['analysis_status'] == 'partial'
    assert out['identity_exact'] is False
    assert out['missing_expense_fields'] == ['rd_expense']
    assert _contrib(out, 'gross_profit') == 0
    assert _contrib(out, 'period_expense') == 0
    assert float(F(out['unexplained_fraction'])) == 0
    assert '未按零处理' in ' '.join(out['notes'])


def test_operating_profit_bridge_explicit_zero_is_comparable():
    ym = {2023: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 260,
                 'sales_expense': 50, 'admin_expense': 40, 'rd_expense': 0, 'finance_expense': 20},
          2024: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 230,
                 'sales_expense': 50, 'admin_expense': 40, 'rd_expense': 30, 'finance_expense': 20}}
    out = _run('operating_profit_bridge', ym)
    assert out['analysis_status'] == 'complete'
    assert _contrib(out, 'period_expense') == -30


def test_operating_profit_bridge_sga_not_double_counted():
    ym = {2023: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 260,
                 'sales_expense': 50, 'admin_expense': 40, 'sga_expense': 90, 'rd_expense': 30, 'finance_expense': 20},
          2024: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 250,
                 'sales_expense': 55, 'admin_expense': 45, 'sga_expense': 100, 'rd_expense': 30, 'finance_expense': 20}}
    out = _run('operating_profit_bridge', ym)
    assert 'sga_expense' not in out['comparable_expense_fields']
    assert _contrib(out, 'period_expense') == -10


def test_operating_profit_bridge_combined_sga_is_comparable():
    ym = {2023: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 260,
                 'sga_expense': 90, 'rd_expense': 30, 'finance_expense': 20},
          2024: {'revenue': 1000, 'cost_of_revenue': 600, 'operating_profit': 250,
                 'sga_expense': 100, 'rd_expense': 30, 'finance_expense': 20}}
    out = _run('operating_profit_bridge', ym)
    assert out['comparable_expense_fields'] == ['sga_expense', 'rd_expense', 'finance_expense']
    assert out['missing_expense_fields'] == []
    assert _contrib(out, 'period_expense') == -10


def test_ocf_profit_gap_descriptive():
    # Δ差额 = Δ净利润 − Δ经营现金流：+20 − (+30) = −10
    ym = {2023: {'profit': 100, 'operating_cash_flow': 80}, 2024: {'profit': 120, 'operating_cash_flow': 110}}
    out = _run('ocf_profit_gap', ym)
    assert out['available'] and out['identity_exact']
    assert float(F(out['start']['fraction'])) == 20 and float(F(out['end']['fraction'])) == 10
    assert _contrib(out, 'profit_change') == 20
    assert _contrib(out, 'operating_cash_flow_change') == -30
    assert 'gap_change' not in out['contributions']
    assert any('净现比' in note for note in out['notes'])
    assert '不作经营归因' in get_method('ocf_profit_gap').description or '不作经营' in out['formula']
    out2 = _run('ocf_profit_gap', {2023: {'profit': 100}, 2024: {'profit': 120}})
    assert out2['available'] is False
