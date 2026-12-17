# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import json
from dataclasses import asdict
from decimal import Decimal
from types import SimpleNamespace

import pytest

from finance_lab.period_values import QuarterBook
from finance_lab.sources.base import CompanyPeriod, Disclosure


def _raw(value: int, filed: str | None, accession: str, *, revision='r1', basis='reported', quarter=1,
         period_type='YTD', end='2024-03-31'):
    period = CompanyPeriod('X', 2024, quarter, period_type, '2024-01-01', end)
    fact = Disclosure(period, 'revenue', 'flow', Decimal(value), 'test', accession, filed, revision,
                      'CNY', 'CNY', 'revenue', basis, 'report')
    return json.loads(json.dumps(asdict(fact), default=str))


def _book(rows, as_of=None):
    panel = SimpleNamespace(quarter_data={'X': {'2024': rows}}, quarter_entities={'X': {'company_id': 'X', 'currency': 'CNY'}},
                            quarter_blocked={})
    return QuarterBook(panel, 'X', as_of)


def test_latest_restatement_and_point_in_time_original():
    rows = [_raw(100, '2024-04-30', 'A'), _raw(120, '2024-05-10', 'B', revision='r2', basis='amendment')]
    latest = _book(rows).window('revenue', 2024, 1, 'single')
    assert latest.value == 120
    history = latest.evidence[0]['revision_history']
    assert [v['value'] for v in history['versions']] == ['100', '120']
    original = _book(rows, '2024-05-01').window('revenue', 2024, 1, 'single')
    assert original.value == 100 and original.evidence[0]['revision_history']['versions']
    before = _book(rows, '2024-04-01').window('revenue', 2024, 1, 'single')
    assert before.value is None and '尚未披露' in before.reason


def test_same_day_conflict_is_rejected():
    out = _book([_raw(100, '2024-04-30', 'A'), _raw(110, '2024-04-30', 'B')]).window('revenue', 2024, 1, 'single')
    assert out.value is None and '同日披露数值冲突' in out.reason


def test_unknown_filing_date_is_explicitly_not_point_in_time_evidence():
    out = _book([_raw(100, None, 'A')]).window('revenue', 2024, 1, 'single')
    assert out.value is None and '披露日期未知' in out.reason


def test_exact_duplicate_is_idempotent_without_fake_revision_history():
    row = _raw(100, '2024-04-30', 'A')
    out = _book([row, row]).window('revenue', 2024, 1, 'single')
    assert out.value == 100
    assert 'revision_history' not in out.evidence[0]


def test_same_amended_version_can_difference_and_mixed_versions_cannot():
    q1 = _raw(100, '2024-05-10', 'A', revision='same', basis='amendment', period_type='YTD')
    q2 = _raw(180, '2024-07-10', 'A', revision='same', basis='amendment', quarter=2, period_type='YTD', end='2024-06-30')
    out = _book([q1, q2]).window('revenue', 2024, 2, 'single')
    assert out.value == 80
    bad_q2 = _raw(180, '2024-07-10', 'B', revision='other', basis='amendment', quarter=2, period_type='YTD', end='2024-06-30')
    bad = _book([q1, bad_q2]).window('revenue', 2024, 2, 'single')
    assert bad.value is None and '不同修订版本' in bad.reason
