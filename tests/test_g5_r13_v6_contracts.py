from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from finance_lab.ops import replay_program
from finance_lab.samples import load_sample

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'g5_history'
COMMITS = ('9a18b64', '4db7829', 'fb49796')


def _record(commit: str, name: str):
    return json.loads((FIXTURES / f'{commit}.json').read_text(encoding='utf-8'))['records'][name]


@pytest.mark.parametrize('commit', COMMITS)
@pytest.mark.parametrize('name', ('cross_section', 'company_compare'))
def test_three_real_historical_commits_replay(commit, name):
    blob, _, meta = load_sample('c15')
    verdict = replay_program(_record(commit, name), blob, meta)
    assert verdict['ok'], verdict


def test_late_v6_histogram_tampering_is_rejected():
    record = deepcopy(_record('4db7829', 'cross_section'))
    record['results'][0]['output']['stats']['histogram'][0]['count'] += 1
    blob, _, meta = load_sample('c15')
    verdict = replay_program(record, blob, meta)
    assert not verdict['ok']
    assert any(m.get('field') in ('digest', 'output') for m in verdict['mismatches'])


def test_late_v6_quantile_tampering_is_rejected():
    record = deepcopy(_record('fb49796', 'company_compare'))
    old = record['results'][0]['output']['metrics'][0]['by_year'][0]['q25']
    old['fraction'] = '0/1'
    blob, _, meta = load_sample('c15')
    verdict = replay_program(record, blob, meta)
    assert not verdict['ok']


def test_early_record_cannot_gain_an_unverified_histogram():
    record = deepcopy(_record('9a18b64', 'cross_section'))
    record['results'][0]['output']['stats']['histogram'] = [{'lo': 0, 'hi': 1, 'count': 36}]
    blob, _, meta = load_sample('c15')
    verdict = replay_program(record, blob, meta)
    assert not verdict['ok']
