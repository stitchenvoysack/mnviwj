# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import pytest

from finance_lab.disclosure import disclosure_entry
from finance_lab.ops import OpsValidationError, Panel, replay_program, run_program, validate_program

CSV = '''code,name,industry,year,revenue\nX,测试公司,测试行业,2023,100\nX,测试公司,测试行业,2024,120\n'''
META = {'periods': {'X': {
    '2023': {'period_end': '2023-12-31', 'filed': '2024-03-31', 'accn': 'A23', 'accounting_standard': '测试准则'},
    '2024': {'period_end': '2024-12-31', 'filed': '2025-04-30', 'accn': 'A24', 'accounting_standard': '测试准则'},
}}}


def _panel():
    return Panel.from_blob(CSV.encode(), META)


def _program(as_of, include=True):
    return {'steps': [{'id': 'R1', 'op': 'coverage', 'args': {'metric': 'revenue', 'start_year': 2023, 'end_year': 2024,
                                                                  'companies': ['X'], 'as_of': as_of,
                                                                  'include_disclosure': include}}]}


def test_coverage_as_of_filters_values_and_reports_disclosure_status():
    out = run_program(_program('2024-12-31'), _panel())['results'][0]['output']
    cells = out['rows'][0]['cells']
    assert cells[0]['available'] and not cells[1]['available']
    assert cells[0]['disclosure']['status'] == 'available'
    assert cells[1]['disclosure']['status'] == 'not_yet_disclosed'
    assert out['disclosure']['by_status'] == {'available': 1, 'not_yet_disclosed': 1}
    assert cells[0]['disclosure']['version_ids'] == ['A23/A23']
    record = run_program(_program('2024-12-31'), _panel())
    assert replay_program(record, CSV.encode(), META)['ok']


def test_later_as_of_restores_newly_disclosed_year():
    out = run_program(_program('2025-05-01'), _panel())['results'][0]['output']
    assert out['available_cells'] == 2
    assert out['disclosure']['by_status'] == {'available': 2}


def test_disclosure_entry_distinguishes_unknown_and_missing_records():
    panel = _panel()
    assert disclosure_entry(panel, 'X', 2022)['status'] == 'no_disclosure'
    no_date = Panel.from_blob(CSV.encode(), {'periods': {'X': {'2023': {'period_end': '2023-12-31'}}}})
    assert disclosure_entry(no_date, 'X', 2023, '2024-12-31')['status'] == 'unknown_date'


def test_restatement_is_counted_per_period_slot_not_per_quarter():
    from types import SimpleNamespace

    def raw(accession, quarter, period_type):
        return {'accession': accession, 'revision_id': 'r1', 'filed_at': '2024-06-30', 'basis': 'reported',
                'source': 'test', 'period': {'fiscal_year': 2024, 'fiscal_quarter': quarter,
                                             'period_type': period_type, 'period_end': f'2024-{quarter * 3:02d}-30'}}
    panel = SimpleNamespace(quarter_data={'X': {'2024': [raw('A', 1, 'YTD'), raw('B', 2, 'YTD')]}},
                            accounting_standard='测试准则', period=lambda code, year: {})
    out = disclosure_entry(panel, 'X', 2024)
    assert out['period_n'] == 2 and not out['restated']
    panel.quarter_data['X']['2024'].append(raw('C', 2, 'YTD'))
    out = disclosure_entry(panel, 'X', 2024)
    assert out['multiple_versions'] and not out['restated'] and out['restated_period_n'] == 1


def test_annual_quarter_and_metric_statuses_are_not_collapsed():
    from tests.test_g5_3_restatements import _raw
    meta = dict(META)
    meta['quarter_v2'] = {'manifest': {'currency': 'CNY'}, 'entities': {'X': {'company_id': 'X'}},
                          'companies': {'X': {'2023': [_raw(100, '2024-06-30', 'Q1')]}}}
    out = disclosure_entry(Panel.from_blob(CSV.encode(), meta), 'X', 2023, '2024-05-01', metric='revenue')
    assert out['status'] == 'partial'
    assert out['by_report']['annual']['status'] == 'available'
    assert out['by_report']['quarterly']['status'] == 'not_yet_disclosed'
    assert out['metric']['status'] == 'available'


def test_numeric_restatement_requires_explicit_review():
    meta = dict(META)
    meta['disclosure_events'] = {'X': [{'event_id': 'AM', 'accession': 'AM', 'revision_id': 'AM', 'fiscal_year': 2023,
                                       'period_end': '2023-12-31', 'filed_at': '2024-05-01', 'basis': 'amendment',
                                       'numeric_restatement': True, 'review_status': 'numeric_restatement'}]}
    out = disclosure_entry(Panel.from_blob(CSV.encode(), meta), 'X', 2023)
    assert out['restated'] and out['amendment_n'] == 1 and out['restatement_pending_n'] == 0


def test_include_disclosure_is_strict_boolean():
    program = _program('2024-12-31')
    program['steps'][0]['args']['include_disclosure'] = 1
    errors = validate_program(program, _panel())
    assert errors and errors[0]['code'] == 'bad_type'
    with pytest.raises(OpsValidationError):
        run_program(program, _panel())
