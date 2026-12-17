# free signals: https://194-242-56-10.sslip.io/m/gh
"""B-25：导出包按键名排序写出 JSON，摘要、报告与事实目录不能依赖字典顺序。"""
from __future__ import annotations

import csv
import io
import json
from fractions import Fraction

import pytest

from finance_lab.conclusion import build_catalog
from finance_lab.decompose_methods import all_methods
from finance_lab.ops import Panel, run_program, validate_program
from finance_lab.research import ResearchEngine, build_limitations, summarize_result
from finance_lab.research_store import build_research_bundle, verify_research_bundle
from finance_lab.samples import load_sample

KINDS = [m.kind for m in all_methods()]
FIELDS = {  # 两年数值各不相同，全部分解方法都能算出
    'revenue': (900, 1000, 1200), 'cost_of_revenue': (500, 600, 650), 'profit': (80, 100, 90),
    'parent_profit': (78, 95, 88), 'operating_profit': (110, 130, 120), 'assets': (1800, 2000, 2300),
    'parent_equity': (900, 1000, 1100), 'total_equity': (920, 1020, 1130), 'current_assets': (700, 800, 950),
    'current_liabilities': (300, 350, 420), 'fixed_assets': (500, 550, 580), 'intangible_assets': (60, 70, 90),
    'goodwill': (20, 25, 22), 'ar': (100, 120, 160), 'inventory': (90, 110, 150), 'ap': (70, 80, 95), 'cash': (200, 210, 170),
    'short_term_debt': (50, 60, 85), 'long_term_debt': (100, 130, 140), 'sales_expense': (50, 55, 70),
    'admin_expense': (40, 45, 48), 'rd_expense': (30, 35, 60), 'finance_expense': (5, 8, 6),
    'operating_cash_flow': (95, 105, 70), 'cash_for_long_term_assets': (30, 40, 65),
}


@pytest.fixture(scope='module')
def sample():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['code', 'name', 'industry', 'year', *FIELDS])
    for i, year in enumerate((2022, 2023, 2024)):
        w.writerow(['X', '测试公司', '测试行业', year, *[v[i] for v in FIELDS.values()]])
    blob = buf.getvalue().encode('utf-8')
    return blob, Panel.from_blob(blob, None)


def _run(panel, op, args):
    prog = {'steps': [{'id': 'R1', 'op': op, 'args': args}]}
    assert not validate_program(prog, panel)
    return run_program(prog, panel)


def _assert_stable(results):
    again = json.loads(json.dumps(results, sort_keys=True))
    assert summarize_result(results[0], 'CNY') == summarize_result(again[0], 'CNY')
    # 报告表格按事实目录的顺序逐行写出
    assert list(build_catalog(results, 'CNY').items()) == list(build_catalog(again, 'CNY').items())


def _decompose_args(kind):
    by = {} if kind == 'expense_structure' else {'base_year': 2023}
    return {'company': 'X', 'kind': kind, 'year': 2024, **by}


@pytest.mark.parametrize('kind', KINDS)
def test_decompose_text_survives_key_sorting(sample, kind):
    results = _run(sample[1], 'decompose', _decompose_args(kind))['results']
    assert results[0]['output']['available'], results[0]['output'].get('reason')
    _assert_stable(results)


@pytest.mark.parametrize('op,args', [
    ('series', {'company': '000858', 'metrics': ['roe', 'net_margin', 'gross_margin_pct'], 'years': [2022, 2023, 2024]}),
    ('screen', {'year': 2024, 'conditions': [{'metric': 'roe', 'op': 'gt', 'threshold': 0},
                                             {'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 5},
                                             {'metric': 'debt_to_assets', 'op': 'lt', 'threshold': 90}]}),
    ('company_compare', {'companies': ['000858', '600519'], 'metrics': ['roe', 'gross_margin_pct'], 'years': [2023, 2024]}),
    ('dupont_gap', {'company': '000858', 'base_company': '600519', 'year': 2024}),
    ('cash_quality', {'company': '000858', 'start_year': 2022, 'end_year': 2024}),
])
def test_other_ops_survive_key_sorting(op, args):
    blob, _, meta = load_sample('c15')
    _assert_stable(_run(Panel.from_blob(blob, meta), op, args)['results'])


@pytest.mark.parametrize('kind', KINDS)
def test_decompose_bundle_replays(sample, kind):
    blob, panel = sample
    engine = ResearchEngine(panel, template='general', currency='CNY', client=None)
    record = engine.new_record('测试公司这一年发生了什么变化', 'sample', 'confirm', None)
    args = _decompose_args(kind)
    record['steps'] = [{'op': 'decompose', 'args': args, 'actor': 'program', 'round': 0}]
    run = _run(panel, 'decompose', args)
    record['program_run'] = {k: v for k, v in run.items() if k not in ('results', 'signals', 'reused')}
    record['results'] = [{**r, 'summary': summarize_result(r, 'CNY')} for r in run['results']]
    record['status'] = 'done'
    record['limitations'] = build_limitations(record)
    from finance_lab.filing_evidence import VERSION, collect
    record['filing_evidence'] = {'version': VERSION, 'reports': collect(record['results'], panel)}
    engine.conclude(record)
    out = verify_research_bundle(build_research_bundle(record, blob, None))
    assert out['ok'], out['mismatches']


def test_contribution_order_covers_every_method(sample):
    """新增分解方法必须声明贡献项顺序，且与计算时的顺序一致，旧包的文字才能逐字重现。"""
    from finance_lab.decompose_methods import get_method

    for kind in KINDS:
        out = _run(sample[1], 'decompose', _decompose_args(kind))['results'][0]['output']
        keys = list(out.get('contributions') or {})
        assert keys == [k for k in get_method(kind).parts if k in keys], kind
        if keys and out.get("identity_exact"):
            assert sum(Fraction(v) for v in out['contributions_fraction'].values()) == Fraction(out['delta_fraction'])
