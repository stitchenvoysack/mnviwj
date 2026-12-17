# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""D-02：选样漏斗逐层对账，并说明使用了后续年度信息。"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finance_lab.samples import BUILTIN_SAMPLES, SAMPLES, sample_metadata
from finance_lab.sources.selection import selection_funnel


def test_funnel_reconciles_for_every_built_sample() -> None:
    keys = [k for k in SAMPLES if k not in BUILTIN_SAMPLES]
    if not keys:
        pytest.skip('没有按需构建的样本')
    for k in keys:
        f = selection_funnel(k, sample_metadata(k))
        assert f['available'] and f['reconciled'], k
        assert f['initial'] - sum(s['excluded'] for s in f['stages']) == f['final']
        assert f['uses_later_info'] is True and f['notes']
        for a, b in zip(f['stages'], f['stages'][1:]):
            assert a['count_out'] == b['count_in']


def test_synthetic_and_builtin() -> None:
    meta = {'exclusions_summary': {'listed_count': 10, 'member_count': 3, 'by_reason': {'no_ticker': 4, 'below_size': 2, 'weird': 1}}}
    f = selection_funnel('us_sic0001', meta)
    assert f['reconciled'] and [s['code'] for s in f['stages']] == ['no_ticker', 'below_size', 'weird']
    assert any('幸存者偏差' in n for n in f['notes'])
    assert selection_funnel('c15', {})['available'] is False


def test_catalog_exposes_selection() -> None:
    from finance_lab.api import create_app

    keys = [k for k in SAMPLES if k.startswith('us_')]
    if not keys:
        pytest.skip('没有美股样本')
    c = TestClient(create_app(Path(tempfile.mkdtemp()) / 'sel.duckdb'))
    cat = c.get('/api/v1/catalog', params={'sample': keys[0]}).json()
    assert cat['selection']['available'] and cat['selection']['reconciled']
    assert c.get('/api/v1/catalog', params={'sample': 'c15'}).json()['selection']['available'] is False
