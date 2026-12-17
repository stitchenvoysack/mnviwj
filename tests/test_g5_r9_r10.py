# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import csv
import io
from fractions import Fraction as F

from finance_lab.ops import Panel, run_program
from finance_lab.samples import load_sample


def _panel(rows: list[dict]) -> Panel:
    fields = sorted({k for r in rows for k in r} - {'code', 'name', 'industry', 'year'})
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['code', 'name', 'industry', 'year', *fields])
    for row in rows:
        writer.writerow([row['code'], row['name'], row.get('industry', '测试行业'), row['year'],
                         *[row.get(f, '') for f in fields]])
    return Panel.from_blob(buf.getvalue().encode(), None)


def _compare(panel: Panel, codes=('A', 'B'), years=(2023, 2024), version=None):
    prog = {'steps': [{'id': 'R1', 'op': 'company_compare',
                       'args': {'companies': list(codes), 'metrics': ['revenue'], 'years': list(years)}}]}
    kwargs = {'version': version, 'replay': True} if version else {}
    return run_program(prog, panel, **kwargs)['results'][0]['output']


def _fraction(value):
    return F(value['fraction'])


def test_industry_quantiles_are_not_limited_to_selected_companies():
    rows = []
    for code, base, curr in [('A', 10, 20), ('B', 20, 30), ('C', 30, 40), ('D', 40, 50)]:
        rows.extend([{'code': code, 'name': code, 'year': 2023, 'revenue': base},
                     {'code': code, 'name': code, 'year': 2024, 'revenue': curr}])
    out = _compare(_panel(rows))
    metric = out['metrics'][0]
    first = metric['by_year'][0]
    assert first['n'] == 2
    assert first['sample'] == {'scope': 'selected_companies', 'label': '所选 2 家', 'n': 2, 'excluded_n': 0}
    assert first['reference']['n'] == 4 and first['reference']['scope'] == 'industry'
    assert _fraction(first['reference']['median']) == 25
    assert first['rows'][0]['code'] == 'B' and first['rows'][0]['rank'] == 1
    assert first['rows'][0]['industry_rank'] == 3 and first['rows'][0]['industry_n'] == 4


def test_company_compare_supplies_exact_view_values():
    rows = []
    for code, base, curr in [('A', 10, 20), ('B', 20, 30), ('C', 30, 40), ('D', 40, 50)]:
        rows.extend([{'code': code, 'name': code, 'year': 2023, 'revenue': base},
                     {'code': code, 'name': code, 'year': 2024, 'revenue': curr}])
    metric = _compare(_panel(rows))['metrics'][0]
    a, b = metric['indexed_series']
    assert _fraction(a['base_value']) == 10
    assert [_fraction(p['value']) for p in a['points']] == [100, 200]
    assert [_fraction(p['value']) for p in b['points']] == [100, 150]
    assert _fraction(metric['slope_changes'][0]['change']) == 10
    assert _fraction(metric['latest_comparison']['difference']) == 10


def test_index_requires_common_positive_base():
    rows = [
        {'code': 'A', 'name': 'A', 'year': 2023, 'revenue': 10},
        {'code': 'A', 'name': 'A', 'year': 2024, 'revenue': 20},
        {'code': 'B', 'name': 'B', 'year': 2023, 'revenue': 0},
        {'code': 'B', 'name': 'B', 'year': 2024, 'revenue': 30},
    ]
    metric = _compare(_panel(rows))['metrics'][0]
    assert metric['indexed_series'][0]['available']
    assert not metric['indexed_series'][1]['available']
    assert all(p['value'] is None for p in metric['indexed_series'][1]['points'])
    assert '基期非正' in metric['indexed_series'][1]['reason']


def test_expense_composition_excludes_cost_and_deduplicates_sga():
    panel = _panel([{'code': 'A', 'name': 'A', 'year': 2024, 'revenue': 1000, 'cost_of_revenue': 400,
                     'sales_expense': 50, 'admin_expense': 50, 'sga_expense': 100,
                     'rd_expense': 30, 'finance_expense': 20}])
    out = run_program({'steps': [{'id': 'R1', 'op': 'decompose',
                                  'args': {'company': 'A', 'kind': 'expense_structure', 'year': 2024}}]}, panel
                      )['results'][0]['output']
    items = {i['field']: i for i in out['items']}
    assert 'sga_expense' not in items
    assert _fraction(out['disclosed_expense_total']) == 150
    assert items['cost_of_revenue']['share_of_disclosed_expenses_pct'] is None
    assert sum((_fraction(items[f]['share_of_disclosed_expenses_pct'])
                for f in ('sales_expense', 'admin_expense', 'rd_expense', 'finance_expense')), F(0)) == 100


def test_expense_composition_keeps_missing_and_negative_values():
    panel = _panel([{'code': 'A', 'name': 'A', 'year': 2024, 'revenue': 1000,
                     'sales_expense': 50, 'admin_expense': 50, 'finance_expense': -20}])
    out = run_program({'steps': [{'id': 'R1', 'op': 'decompose',
                                  'args': {'company': 'A', 'kind': 'expense_structure', 'year': 2024}}]}, panel
                      )['results'][0]['output']
    items = {i['field']: i for i in out['items']}
    assert items['rd_expense']['share_of_disclosed_expenses_pct'] is None
    assert _fraction(items['finance_expense']['share_of_disclosed_expenses_pct']) < 0


def test_factor_tree_has_backend_formula_values_and_units():
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    for kind in ('ccc', 'fcf_change', 'dupont'):
        out = run_program({'steps': [{'id': 'R1', 'op': 'decompose',
                                      'args': {'company': '600519', 'kind': kind, 'year': 2024, 'base_year': 2023}}]}, panel
                          )['results'][0]['output']
        assert out['available'] and out['factor_tree']
        tree = out['factor_tree']
        assert tree['base'] is not None and tree['curr'] is not None
        assert all(child['base'] is not None and child['curr'] is not None for child in tree['children'])
        assert all('value_unit' in child and 'contribution_unit' in child for child in tree['children'])
        if kind == 'ccc':
            assert tree['children'][0]['id'] == 'operating_cycle'
            assert len(tree['children'][0]['children']) == 2
            assert tree['children'][1]['op'] == 'sub'


def test_quick_view_stat_tampering_is_rejected():
    from finance_lab.tasks.peer_compare import PeerCompareTask
    task = PeerCompareTask()
    expected = {'groups': [{'n': 0}], 'view_stats': {'min_fraction': '1/1', 'max_fraction': '2/1'}}
    saved = {'groups': [{'n': 0}], 'view_stats': {'min_fraction': '9/1', 'max_fraction': '2/1'}}
    mismatches = []
    task.compare_groups(saved, expected, {}, None, lambda field, *args: mismatches.append(field))
    assert 'view_stats.min_fraction' in mismatches


def test_v6_outputs_do_not_gain_current_view_fields():
    rows = [{'code': c, 'name': c, 'year': y, 'revenue': v}
            for c, vals in [('A', (10, 20)), ('B', (20, 30))] for y, v in zip((2023, 2024), vals)]
    out = _compare(_panel(rows), version='g3-ops-v6')
    metric = out['metrics'][0]
    assert 'indexed_series' not in metric and 'latest_comparison' not in metric
    assert 'reference' not in metric['by_year'][0]
    blob, _, meta = load_sample('c15')
    old = run_program({'steps': [{'id': 'R1', 'op': 'decompose',
                                  'args': {'company': '600519', 'kind': 'fcf_change', 'year': 2024, 'base_year': 2023}}]},
                      Panel.from_blob(blob, meta), version='g3-ops-v6', replay=True)['results'][0]['output']
    assert 'factor_tree' not in old and 'factor_values_fraction' not in old
