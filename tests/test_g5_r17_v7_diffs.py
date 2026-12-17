# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from finance_lab.ops import OPS_VERSION, replay_program
from finance_lab.samples import load_sample

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'g5_history'


def _load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


@pytest.mark.parametrize('seed', (1, 2, 3))
def test_early_v7_ccc_diff_replays_across_hash_seeds(seed):
    blob, _, meta = load_sample('c15')
    verdict = replay_program(_load(f'v7_diff_seed{seed}.json'), blob, meta)
    assert verdict['ok'], verdict


def test_early_v7_other_result_shapes_remain_compatible():
    blob, _, meta = load_sample('c15')
    for name, record in _load('1065ca2.json')['records'].items():
        verdict = replay_program(record, blob, meta)
        assert verdict['ok'], (name, verdict)


def test_v7_adapter_rejects_duplicate_missing_and_changed_items():
    blob, _, meta = load_sample('c15')
    original = _load('v7_diff_seed2.json')
    variants = []
    duplicate = deepcopy(original)
    duplicate['results'][-1]['output']['items'].append(deepcopy(duplicate['results'][-1]['output']['items'][-1]))
    variants.append(duplicate)
    missing = deepcopy(original)
    missing['results'][-1]['output']['items'].pop()
    variants.append(missing)
    changed = deepcopy(original)
    item = changed['results'][-1]['output']['items'][-1]
    item['delta']['fraction'] = '999/1'
    variants.append(changed)
    for record in variants:
        verdict = replay_program(record, blob, meta)
        assert not verdict['ok']


def test_order_only_tampering_cannot_reuse_original_digest():
    blob, _, meta = load_sample('c15')
    record = deepcopy(_load('v7_diff_seed1.json'))
    items = record['results'][-1]['output']['items']
    items[3], items[4] = items[4], items[3]
    verdict = replay_program(record, blob, meta)
    assert not verdict['ok']


def test_current_contract_is_v9():
    assert OPS_VERSION == 'g3-ops-v9'
