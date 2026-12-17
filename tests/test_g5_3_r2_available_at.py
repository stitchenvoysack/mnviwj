from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from finance_lab.disclosure import disclosure_entry, legacy_v8_disclosure_entry, summarize
from finance_lab.ops import OPS_VERSION, Panel, replay_program, run_program
from tests.test_g5_3_coverage import CSV, META, _panel
from tests.test_g5_3_restatements import _book, _raw


def test_em_update_has_separate_available_time_for_historical_calculation():
    original = _raw(100, '2024-04-30', 'A', revision='em@2024-04-30')
    updated = _raw(120, '2024-04-30', 'B', revision='em@2024-07-01')
    out = _book([original, updated], '2024-05-01').window('revenue', 2024, 1, 'single')
    assert out.value == 100 and not out.reason
    assert [v['value'] for v in out.evidence[0]['revision_history']['versions']] == ['100']
    current = _book([original, updated]).window('revenue', 2024, 1, 'single')
    assert current.value == 120 and current.filed == '2024-07-01'
    versions = current.evidence[0]['revision_history']['versions']
    assert versions[1]['filed_at'] == '2024-04-30'
    assert versions[1]['available_at'] == '2024-07-01'


def test_em_update_availability_applies_to_ytd_and_period_calendar():
    updated = _raw(120, '2024-04-30', 'B', revision='em@2024-07-01')
    book = _book([updated])
    assert book.window('revenue', 2024, 1, 'ytd').filed == '2024-07-01'
    assert book.first_filed(2024, 1) == '2024-07-01'


def test_updated_only_value_cannot_reconstruct_historical_original():
    updated = _raw(120, '2024-04-30', 'B', revision='em@2024-07-01')
    out = _book([updated], '2024-05-01').window('revenue', 2024, 1, 'single')
    assert out.value is None and '无法确认当时原值' in out.reason
    assert 'revision_history' not in out.evidence


def test_multiple_future_em_updates_use_earliest_availability_without_conflict():
    rows = [_raw(120, '2024-04-30', 'B', revision='em@2024-07-01'),
            _raw(140, '2024-04-30', 'C', revision='em@2024-08-01')]
    out = _book(rows, '2024-05-01').window('revenue', 2024, 1, 'single')
    assert out.value is None and '同日披露数值冲突' not in out.reason
    assert '后续版本于 2024-07-01 才可用' in out.reason
    assert '2024-08-01' not in out.reason


def test_v8_period_replay_keeps_original_dates_while_v9_rejects_updated_only_value():
    updated = _raw(120, '2024-04-30', 'B', revision='em@2024-07-01')
    meta = {'quarter_v2': {'manifest': {'currency': 'CNY'}, 'entities': {'X': {'company_id': 'X', 'currency': 'CNY'}},
                          'companies': {'X': {'2024': [updated]}}}}
    panel = Panel.from_blob(CSV.encode(), meta)
    program = {'steps': [{'id': 'R1', 'op': 'series', 'args': {
        'company': 'X', 'metrics': ['revenue'],
        'period': {'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'list', 'periods': ['2024Q1']},
                   'as_of': '2024-05-01'}}}]}
    old = run_program(program, panel, version='g3-ops-v8', replay=True)['results'][0]['output']['metrics'][0]['points'][0]
    assert old['value']['fraction'] == '120/1' and old['filed'] == '2024-04-30'
    assert 'filed_at' not in old['evidence'][0] and old['evidence'][0]['updated_after_as_of'] == '2024-07-01'
    current = run_program(program, panel)['results'][0]['output']['metrics'][0]['points'][0]
    assert current['value'] is None and '无法确认当时原值' in current['reason']


def test_disclosure_uses_available_at_and_hides_future_em_version():
    meta = dict(META)
    meta['quarter_v2'] = {'manifest': {'currency': 'CNY'}, 'entities': {'X': {'company_id': 'X'}},
                          'companies': {'X': {'2023': [_raw(120, '2024-04-30', 'B', revision='em@2024-07-01')]}}}
    out = disclosure_entry(Panel.from_blob(CSV.encode(), meta), 'X', 2023, '2024-05-01')
    assert out['version_ids'] == ['A23/A23']
    assert out['last_filed'] == '2024-03-31'
    assert 'em@2024-07-01' not in str(out)


def test_not_yet_disclosed_is_not_unknown_and_metric_hides_future_filed_date():
    out = disclosure_entry(_panel(), 'X', 2024, '2024-12-31', metric='revenue')
    assert out['status'] == 'not_yet_disclosed'
    assert out['unknown_date'] is False
    assert out['metric']['filed'] is None
    assert summarize([out])['unknown_date_n'] == 0


def test_known_filing_date_does_not_require_accession_number():
    meta = {'periods': {'X': {'2023': {'period_end': '2023-12-31', 'filed': '2024-03-31'}}}}
    out = disclosure_entry(Panel.from_blob(CSV.encode(), meta), 'X', 2023, '2024-05-01')
    assert out['status'] == 'available' and out['last_filed'] == '2024-03-31'
    assert out['version_n'] == 0


def test_legacy_v8_summary_retains_unknown_flag_without_as_of():
    meta = {'periods': {'X': {'2023': {'period_end': '2023-12-31'}}}}
    panel = Panel.from_blob(CSV.encode(), meta)
    entry = legacy_v8_disclosure_entry(panel, 'X', 2023)
    out = summarize([entry])
    assert entry['status'] == 'available' and entry['unknown_date'] is True
    assert out['unknown_date_n'] == 1 and 'restatement_pending_n' not in out


def _v8_history():
    path = Path(__file__).resolve().parent / 'fixtures' / 'g5_history' / 'v8_coverage.json'
    return json.loads(path.read_text(encoding='utf-8'))


@pytest.mark.parametrize('name', ('disclosure', 'balanced'))
def test_v8_coverage_records_replay_with_their_original_contract(name):
    history = _v8_history()
    verdict = replay_program(history['records'][name], history['csv'].encode(), history['meta'])
    assert verdict['ok'], verdict


@pytest.mark.parametrize('name', ('disclosure', 'balanced'))
def test_v8_coverage_replay_still_rejects_output_tampering(name):
    history = _v8_history()
    record = deepcopy(history['records'][name])
    record['results'][0]['output']['available_cells'] += 1
    verdict = replay_program(record, history['csv'].encode(), history['meta'])
    assert not verdict['ok']
    assert 'output' in {m['field'] for m in verdict['mismatches']}


def test_current_v9_coverage_replays_and_balanced_uses_disclosure_cutoff():
    from tests.test_g5_3_coverage import _program

    record = run_program(_program('2024-12-31'), _panel())
    assert record['ops_version'] == OPS_VERSION == 'g3-ops-v9'
    assert replay_program(record, CSV.encode(), META)['ok']

    history = _v8_history()
    panel = Panel.from_blob(history['csv'].encode(), history['meta'])
    program = deepcopy(history['records']['balanced']['program'])
    program['steps'][0]['args']['as_of'] = '2024-12-31'
    out = run_program(program, panel)['results'][0]['output']
    assert out['n_companies'] == 0
    assert out['cohort']['candidates'] == []
