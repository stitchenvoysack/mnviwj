# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G2-12 阶段 3：新增操作 dupont_gap、metric_pair、threshold_sweep、coverage（g1c-ops-v5）。"""
from __future__ import annotations

from fractions import Fraction

import pytest

from finance_lab.conclusion import build_catalog, rule_draft
from finance_lab.ops.engine import OPS_VERSION, OpsValidationError, replay_program, run_program
from finance_lab.ops.panel import Panel
from finance_lab.research import summarize_result
from finance_lab.samples import load_sample


@pytest.fixture(scope='module')
def c15():
    blob, _, meta = load_sample('c15')
    return blob, meta, Panel.from_blob(blob, meta)


def _run(panel, *steps):
    return run_program({'steps': [{'id': f'R{i + 1}', **s} for i, s in enumerate(steps)]}, panel)


def test_dupont_gap_sums_exactly_and_matches_single_company_roe(c15):
    _, _, p = c15
    rec = _run(p, {'op': 'dupont_gap', 'args': {'company': '600519', 'base_company': '000858', 'year': 2024}})
    o = rec['results'][0]['output']
    assert o['available'] and o['identity_exact']
    contrib = [Fraction(v) for v in o['contributions_fraction'].values()]
    assert sum(contrib) == Fraction(o['delta_roe_fraction'])
    # 与单公司杜邦拆解里各自的 ROE 一致（同一年份的两次单公司拆解）
    for code, key in (('600519', 'roe_curr_fraction'), ('000858', 'roe_base_fraction')):
        single = _run(p, {'op': 'decompose', 'args': {'company': code, 'kind': 'dupont', 'year': 2024}})['results'][0]['output']
        assert Fraction(single['roe_curr_fraction']) == Fraction(o[key])
    assert Fraction(o['delta_roe_fraction']) == Fraction(o['roe_curr_fraction']) - Fraction(o['roe_base_fraction'])


def test_metric_pair_quadrants_and_target(c15):
    _, _, p = c15
    o = _run(p, {'op': 'metric_pair', 'args': {'x_metric': 'gross_margin_pct', 'y_metric': 'roe', 'year': 2024,
                                               'target': '600519'}})['results'][0]['output']
    assert sum(o['quadrant_counts'].values()) == o['n'] == len(o['points'])
    xm, ym = Fraction(o['x_median']['fraction']), Fraction(o['y_median']['fraction'])
    for pt in o['points']:
        x, y = Fraction(pt['x']['fraction']), Fraction(pt['y']['fraction'])
        if pt['quadrant'] != 'on_median':
            assert pt['quadrant'] == f"{'high' if x > xm else 'low'}_x_{'high' if y > ym else 'low'}_y"
    assert o['target']['available'] and 'correlation' not in o


def test_threshold_sweep_is_monotone_and_marks_current(c15):
    _, _, p = c15
    o = _run(p, {'op': 'threshold_sweep', 'args': {'year': 2024, 'metric': 'gross_margin_pct', 'op': 'ge',
                                                   'thresholds': [20, 40, 60, 80], 'current': 50}})['results'][0]['output']
    counts = [r['passed_count'] for r in o['rows']]
    assert counts == sorted(counts, reverse=True) and all(len(r['passed_codes']) == r['passed_count'] for r in o['rows'])
    assert 0 < o['current']['passed_count'] <= o['eligible_n']


def test_coverage_counts_and_reasons(c15):
    _, _, p = c15
    o = _run(p, {'op': 'coverage', 'args': {'metric': 'roe', 'start_year': 2021, 'end_year': 2024}})['results'][0]['output']
    assert o['total_cells'] == o['n_companies'] * 4
    assert o['available_cells'] == sum(py['available_n'] for py in o['per_year'])
    miss = [c for r in o['rows'] for c in r['cells'] if not c['available']]
    assert miss and all(c.get('reason') for c in miss)


def test_new_ops_replay_catalog_draft_and_summaries(c15):
    blob, meta, p = c15
    rec = _run(p,
               {'op': 'dupont_gap', 'args': {'company': '600519', 'base_company': '000858', 'year': 2024}},
               {'op': 'metric_pair', 'args': {'x_metric': 'gross_margin_pct', 'y_metric': 'roe', 'year': 2024, 'target': '600519'}},
               {'op': 'threshold_sweep', 'args': {'year': 2024, 'metric': 'gross_margin_pct', 'op': 'ge', 'thresholds': [20, 50, 80]}},
               {'op': 'coverage', 'args': {'metric': 'roe', 'start_year': 2021, 'end_year': 2024}})
    assert rec['ops_version'] == OPS_VERSION
    assert replay_program(rec, blob, meta)['ok'] is True
    cat = build_catalog(rec['results'])
    assert 'R1:delta_roe' in cat and 'R2:quadrant_counts.high_x_high_y' in cat and 'R3:rows[0].passed_count' in cat
    assert 'R4:available_cells' in cat
    draft = rule_draft({'results': rec['results'], 'question': 'q', 'plan': {}}, cat)
    refs = {ref for f in draft.get('facts', []) for ref in f['refs']}
    assert refs <= set(cat)
    for r in rec['results']:
        assert summarize_result(r)


def test_new_ops_reject_bad_args_and_old_versions(c15):
    _, _, p = c15
    bad = [
        {'op': 'dupont_gap', 'args': {'company': '600519', 'base_company': '600519', 'year': 2024}},
        {'op': 'metric_pair', 'args': {'x_metric': 'roe', 'y_metric': 'roe', 'year': 2024}},
        {'op': 'threshold_sweep', 'args': {'year': 2024, 'metric': 'roe', 'op': 'ge', 'thresholds': [10, 5]}},
        {'op': 'threshold_sweep', 'args': {'year': 2024, 'metric': 'roe', 'op': 'ge', 'thresholds': [5]}},
        {'op': 'coverage', 'args': {'metric': 'roe', 'start_year': 2024, 'end_year': 2021}},
    ]
    for st in bad:
        with pytest.raises(OpsValidationError):
            _run(p, st)
    with pytest.raises(OpsValidationError):
        run_program({'steps': [{'id': 'R1', 'op': 'coverage', 'args': {'metric': 'roe', 'start_year': 2022, 'end_year': 2024}}]},
                    p, version='g1c-ops-v4')


def test_roe_gap_question_routes_to_dupont_gap(c15):
    from finance_lab.topics import detect_topic
    _, _, p = c15
    r = detect_topic('2024年贵州茅台的ROE为什么比五粮液高？毛利率和ROE在同行里处在什么位置？', p, 'general')
    ops = [s['op'] for s in r['plan']['steps']]
    assert ops[0] == 'dupont_gap' and 'metric_pair' in ops
    assert r['plan']['steps'][0]['args'] == {'company': '600519', 'base_company': '000858', 'year': 2024}
    # 问随时间的变化时仍按原专题逐家拆解
    r2 = detect_topic('茅台和五粮液2024年ROE上升靠什么', p, 'general')
    assert 'dupont_gap' not in [s['op'] for s in r2['plan']['steps']]
