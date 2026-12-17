# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G5-0：题库结构校验。冻结前必须全部通过。"""
from __future__ import annotations

import json
from pathlib import Path

from finance_lab.samples import SAMPLES

FIXTURE = Path(__file__).parent / 'fixtures' / 'g5_eval' / 'cases_dev.json'
CATEGORIES = ('single_change', 'peer_gap', 'cash_quality', 'anomaly', 'quarter_ttm', 'followups')
FACT_KINDS = {'trend', 'decomposition', 'attribution', 'rank', 'percentile', 'comparison', 'group_compare',
              'cash_quality', 'fcf', 'screen', 'premise_check', 'anomaly_context', 'outlier', 'period_basis',
              'period_switch', 'quarter_series', 'as_of', 'reconciliation', 'context_inheritance',
              'threshold_followup', 'method_switch', 'clarify_or_plan', 'no_fabrication', 'units',
              'interpretation_guard', 'causal_guard', 'plain_language', 'period_followup'}
REQUIRED = ('id', 'category', 'group', 'sample', 'question', 'period', 'currency',
            'expected_facts', 'acceptable_scopes', 'must_clarify', 'unsupported_judgments')


def _cases():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))['cases']


def test_counts_and_groups():
    cases = _cases()
    assert len(cases) == 36  # 开发题：六类各 6；留出 24 题在本机隔离文件
    for cat in CATEGORIES:
        assert sum(1 for c in cases if c['category'] == cat) == 6
    assert all(c['group'] == 'dev' for c in cases)
    assert len({c['id'] for c in cases}) == 36


def test_required_fields_and_shapes():
    for c in _cases():
        for k in REQUIRED:
            assert k in c, (c.get('id'), k)
        assert c['category'] in CATEGORIES
        assert c['sample'] in SAMPLES, (c['id'], c['sample'])
        assert c['currency'] in ('CNY', 'USD')
        assert isinstance(c['must_clarify'], list) and isinstance(c['unsupported_judgments'], list)
        for f in c['expected_facts']:
            assert f['kind'] in FACT_KINDS, (c['id'], f['kind'])
            assert f.get('note')
        # 同一问题的改写与追问放在同一组
        for q in c.get('variants', []) + c.get('followups', []):
            assert isinstance(q, str) and q.strip()


def test_samples_have_years_or_quarters():
    for c in _cases():
        p = c['period']
        assert p.get('years') or p.get('quarters'), c['id']
        if c['category'] == 'quarter_ttm':
            assert p.get('quarters'), c['id']
