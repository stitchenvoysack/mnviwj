# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from finance_lab.disclosure import available_at, disclosure_entry
from finance_lab.ops import Panel, replay_program, run_program
from finance_lab.period_values import QuarterBook
from finance_lab.periods import decode, encode
from tests.test_g5_3_restatements import _book, _raw

CSV = '''code,name,industry,year,revenue,profit
X,公司X,测试行业,2023,100,10
'''


def _annual_panel(available='2024-07-01'):
    meta = {'periods': {'X': {'2023': {'period_end': '2023-12-31', 'filed': '2024-03-31',
                                          'available_at': available, 'accn': 'A23'}}}}
    return Panel.from_blob(CSV.encode(), meta)


def test_annual_metric_derived_metric_and_coverage_share_available_at():
    panel = _annual_panel()
    assert panel.field_availability('X', 2023, ['revenue', 'net_margin']) == '2024-07-01'
    out = disclosure_entry(panel, 'X', 2023, '2024-05-01', metric='net_margin')
    assert out['status'] == 'not_yet_disclosed'
    assert out['by_report']['annual']['status'] == 'not_yet_disclosed'
    assert out['metric']['status'] == 'not_yet_disclosed' and out['metric']['filed'] is None
    program = {'steps': [{'id': 'R1', 'op': 'coverage', 'args': {
        'metric': 'net_margin', 'start_year': 2023, 'end_year': 2023, 'companies': ['X'],
        'sample_mode': 'balanced', 'as_of': '2024-05-01', 'include_disclosure': True}}]}
    result = run_program(program, panel)['results'][0]
    assert result['output']['n_companies'] == 0 and result['output']['available_cells'] == 0
    later = disclosure_entry(panel, 'X', 2023, '2024-07-01', metric='net_margin')
    assert later['status'] == 'available' and later['metric']['filed'] == '2024-07-01'
    series = {'steps': [{'id': 'R1', 'op': 'series', 'args': {
        'company': 'X', 'metrics': ['net_margin'],
        'period': {'frequency': 'annual', 'range': {'type': 'list', 'periods': ['2023']}, 'as_of': '2024-05-01'}}}]}
    point = run_program(series, panel)['results'][0]['output']['metrics'][0]['points'][0]
    assert point['value'] is None and '尚未披露' in point['reason']
    series['steps'][0]['args']['period']['as_of'] = '2024-07-01'
    point = run_program(series, panel)['results'][0]['output']['metrics'][0]['points'][0]
    assert point['value']['fraction'] == '10/1' and point['filed'] == '2024-07-01'


def test_field_level_original_dates_use_the_same_availability_rule():
    panel = _annual_panel()
    period = panel.period('X', 2023)
    period['field_filed'] = {'revenue': '2024-04-01', 'profit': '2024-04-02'}
    assert panel.field_availability('X', 2023, ['net_margin']) == '2024-07-01'
    out = disclosure_entry(panel, 'X', 2023, '2024-05-01')
    assert out['status'] == 'not_yet_disclosed' and out['first_filed'] is None


def test_explicit_quarter_available_at_survives_encode_and_decode():
    row = _raw(120, '2024-04-30', 'B')
    row['available_at'] = '2024-07-01'
    fact = decode(json.dumps(row))
    assert fact.available_at == '2024-07-01'
    assert decode(encode(fact)).available_at == '2024-07-01'
    historical = _book([row], '2024-05-01').window('revenue', 2024, 1, 'single')
    assert historical.value is None and '无法确认当时原值' in historical.reason
    current = _book([row]).window('revenue', 2024, 1, 'single')
    assert current.value == 120 and current.filed == '2024-07-01'


def test_availability_before_original_filing_is_rejected_for_explicit_and_em_versions():
    row = _raw(120, '2024-04-30', 'B')
    row['available_at'] = '2024-03-01'
    with pytest.raises(ValueError, match='不得早于原始披露日'):
        decode(json.dumps(row))
    row.pop('available_at')
    row['revision_id'] = 'em@2024-03-01'
    with pytest.raises(ValueError, match='不得早于原始披露日'):
        available_at(row)
    with pytest.raises(ValueError, match='不得早于原始披露日'):
        disclosure_entry(_annual_panel('2024-03-01'), 'X', 2023)


def test_correct_historical_original_has_no_current_version_warning():
    original = _raw(100, '2024-04-30', 'A', revision='em@2024-04-30')
    updated = _raw(120, '2024-04-30', 'A', revision='em@2024-07-01')
    value = _book([original, updated], '2024-05-01').window('revenue', 2024, 1, 'single')
    assert value.value == 100 and 'updated_after_as_of' not in value.evidence[0]
    meta = {'quarter_v2': {'manifest': {'currency': 'CNY'},
                          'entities': {'X': {'company_id': 'X', 'currency': 'CNY'}},
                          'companies': {'X': {'2024': [original, updated]}}}}
    panel = Panel.from_blob(CSV.encode(), meta)
    program = {'steps': [{'id': 'R1', 'op': 'series', 'args': {
        'company': 'X', 'metrics': ['revenue'],
        'period': {'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'list', 'periods': ['2024Q1']},
                   'as_of': '2024-05-01'}}}]}
    out = run_program(program, panel)['results'][0]['output']
    assert out['metrics'][0]['points'][0]['value']['fraction'] == '100/1'
    assert 'version_note' not in out


def test_optional_available_at_does_not_change_existing_encoded_records():
    row = _raw(100, '2024-04-30', 'A')
    fact = decode(json.dumps(row))
    assert row.pop('available_at') is None
    assert 'available_at' not in json.loads(encode(fact))
    assert json.loads(encode(fact)) == row


def _v8_history(filename):
    path = Path(__file__).resolve().parent / 'fixtures' / 'g5_history' / filename
    return json.loads(path.read_text(encoding='utf-8'))


@pytest.mark.parametrize('filename', ('v8_coverage.json', 'v8_late_coverage.json'))
@pytest.mark.parametrize('name', ('disclosure', 'balanced'))
def test_early_and_late_v8_coverage_records_replay(filename, name):
    history = _v8_history(filename)
    verdict = replay_program(history['records'][name], history['csv'].encode(), history['meta'])
    assert verdict['ok'], verdict


@pytest.mark.parametrize('filename', ('v8_coverage.json', 'v8_late_coverage.json'))
@pytest.mark.parametrize('name', ('disclosure', 'balanced'))
def test_early_and_late_v8_coverage_tampering_is_rejected(filename, name):
    history = _v8_history(filename)
    record = deepcopy(history['records'][name])
    record['results'][0]['output']['available_cells'] += 1
    verdict = replay_program(record, history['csv'].encode(), history['meta'])
    assert not verdict['ok']
    assert 'output' in {m['field'] for m in verdict['mismatches']}


def _v8_extended():
    return _v8_history('v8_extended_coverage.json')


@pytest.mark.parametrize('kind', ('early', 'late'))
@pytest.mark.parametrize('name', ('disclosure', 'balanced', 'fixed_as_of', 'dynamic_as_of', 'balanced_as_of', 'multi_step'))
def test_all_v8_coverage_contracts_use_full_replay_fallback(kind, name):
    history = _v8_extended()
    record = history['sources'][kind]['records'][name]
    verdict = replay_program(record, history['csv'].encode(), history['meta'])
    assert verdict['ok'], verdict


@pytest.mark.parametrize('kind', ('early', 'late'))
@pytest.mark.parametrize('name', ('disclosure', 'balanced', 'fixed_as_of', 'dynamic_as_of', 'balanced_as_of', 'multi_step'))
def test_v8_full_replay_fallback_still_rejects_tampering(kind, name):
    history = _v8_extended()
    record = deepcopy(history['sources'][kind]['records'][name])
    record['results'][0]['output']['available_cells'] += 1
    verdict = replay_program(record, history['csv'].encode(), history['meta'])
    assert not verdict['ok']
    assert 'output' in {m['field'] for m in verdict['mismatches']}
