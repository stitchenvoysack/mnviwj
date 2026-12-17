# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G1-C 受控操作集：每个操作的单测与复算、非法组合拒绝、与旧任务逐项等价。"""
from __future__ import annotations

import tempfile
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finance_lab.ops import OP_SPECS, OpsValidationError, Panel, op_catalog, replay_program, run_program, validate_program
from finance_lab.ops.compile import compile_task_plan
from finance_lab.ops.equivalence import run_equivalence
from finance_lab.samples import load_sample

C15 = '酒、饮料和精制茶制造业'


@pytest.fixture(scope='module')
def c15() -> tuple[bytes, Panel]:
    blob = load_sample('c15')[0]
    return blob, Panel.from_blob(blob)


def F(x: dict | None) -> Fraction | None:
    return None if x is None else Fraction(x['fraction'])


def _run(panel: Panel, *steps: dict, template: str = 'general') -> dict:
    prog = {'steps': [{'id': f'R{i + 1}', **s} for i, s in enumerate(steps)]}
    return run_program(prog, panel, template=template)


ALL_OPS_PROGRAM = [
    {'op': 'peer_set', 'args': {'year': 2024, 'industry': C15}},
    {'op': 'series', 'args': {'company': '600519', 'metrics': ['gross_margin_pct', 'roe'], 'years': [2021, 2022, 2023, 2024]}},
    {'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'peers': {'ref': 'R1'}, 'target': '600519'}},
    {'op': 'trend', 'args': {'company': '600519', 'metric': 'revenue', 'start_year': 2021, 'end_year': 2024}},
    {'op': 'decompose', 'args': {'company': '600519', 'kind': 'dupont', 'year': 2024}},
    {'op': 'decompose', 'args': {'company': '600519', 'kind': 'profit', 'year': 2024, 'base_year': 2022}},
    {'op': 'screen', 'args': {'year': 2024, 'peers': {'ref': 'R1'},
                              'conditions': [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 50}],
                              'sort_by': {'metric': 'roe', 'order': 'desc'}, 'top_n': 5}},
    {'op': 'group_compare', 'args': {'year': 2022, 'peers': {'ref': 'R1'},
                                     'group_by': {'metric': 'revenue_growth_pct', 'op': 'gt', 'threshold': 10},
                                     'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}}},
    {'op': 'derive', 'args': {'name': 'cost_ratio', 'year': 2024,
                              'expr': {'op': 'div', 'left': {'op': 'field', 'field': 'cost_of_revenue'},
                                       'right': {'op': 'field', 'field': 'revenue'}}}},
    {'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2023, 'peers': {'ref': 'R1'}, 'target': '600519'}},
    {'op': 'diff_results', 'args': {'base': {'ref': 'R10'}, 'target': {'ref': 'R3'}}},
]


# ---------------- 每个操作 ----------------

def test_catalog_lists_all_ops() -> None:
    cat = op_catalog()
    # quarter_series 只用于复算 B4 试点的旧研究，不再出现在给模型的目录里（B4-R7）
    assert set(cat['ops']) == set(OP_SPECS) - {'quarter_series'}
    assert set(OP_SPECS) == {
        'peer_set', 'series', 'quarter_series', 'cross_section', 'trend', 'decompose', 'screen', 'group_compare', 'derive', 'diff_results',
        'company_compare', 'cash_quality', 'peer_persistence',  # G2-3 新增
        'dupont_gap', 'metric_pair', 'threshold_sweep', 'coverage'}  # G2-12 阶段 3 新增
    assert 'single_point' in cat['signals']


def test_all_ops_execute_and_replay(c15) -> None:
    blob, panel = c15
    res = _run(panel, *ALL_OPS_PROGRAM)
    assert [r['result_id'] for r in res['results']] == [f'R{i}' for i in range(1, 12)]
    assert all(len(r['digest']) == 64 for r in res['results'])
    rep = replay_program(deepcopy(res), blob)
    assert rep == {'ok': True, 'mismatches': [], 'results_checked': 11}
    # 篡改任何一个数都会被复算发现
    bad = deepcopy(res)
    bad['results'][2]['output']['target']['rank'] += 1
    rep2 = replay_program(bad, blob)
    assert rep2['ok'] is False and rep2['mismatches'][0]['result_id'] == 'R3'
    bad2 = deepcopy(res)
    bad2['results'][1]['signals'].append({'code': 'small_sample', 'message': 'x'})
    assert replay_program(bad2, blob)['ok'] is False


def test_peer_set_modes(c15) -> None:
    _, panel = c15
    r = _run(panel,
             {'op': 'peer_set', 'args': {'year': 2024}},
             {'op': 'peer_set', 'args': {'year': 2024, 'codes': ['600519', '000858', '600809']}},
             {'op': 'peer_set', 'args': {'year': 2024, 'size_near': {'company': '600519', 'metric': 'revenue', 'k': 3}}})
    full, lst, near = (x['output'] for x in r['results'])
    assert full['n'] == len(panel.members(2024, C15)) and full['basis'] == C15
    assert [m['code'] for m in lst['members']] == ['000858', '600519', '600809']
    assert near['n'] == 4 and '600519' in [m['code'] for m in near['members']]
    rev = {c: panel.raw(c, 'revenue', 2024) for c in panel.members(2024, C15) if panel.raw(c, 'revenue', 2024) is not None}
    anchor = rev.pop('600519')
    closest = sorted(rev, key=lambda c: (abs(rev[c] - anchor), c))[:3]
    assert sorted(closest + ['600519']) == [m['code'] for m in near['members']]


def test_series_and_trend_exact(c15) -> None:
    _, panel = c15
    r = _run(panel,
             {'op': 'series', 'args': {'company': '600519', 'metrics': ['revenue'], 'years': [2021, 2022, 2023, 2024]}},
             {'op': 'trend', 'args': {'company': '600519', 'metric': 'revenue', 'start_year': 2021, 'end_year': 2024}})
    ser, tr = r['results'][0]['output'], r['results'][1]['output']
    pts = ser['metrics'][0]['points']
    for prev, cur in zip(pts, pts[1:]):
        assert F(cur['delta_from_prev']) == F(cur['value']) - F(prev['value'])
    v0, v1 = panel.raw('600519', 'revenue', 2021), panel.raw('600519', 'revenue', 2024)
    assert F(tr['change']) == v1 - v0
    assert F(tr['change_rate_pct']) == 100 * (v1 - v0) / v0
    assert abs(tr['cagr_pct_approx'] - ((float(v1 / v0)) ** (1 / 3) - 1) * 100) < 1e-6
    assert tr['consecutive_increase'] is True and tr['pattern'] == '持续上升'


def test_cross_section_default_order_follows_direction(c15) -> None:
    _, panel = c15
    r = _run(panel, {'op': 'cross_section', 'args': {'metric': 'debt_to_assets', 'year': 2024, 'target': '600519'}},
             {'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'target': '600519'}})
    debt, roe = r['results'][0]['output'], r['results'][1]['output']
    assert debt['order'] == 'asc' and debt['order_default'] is True
    assert roe['order'] == 'desc'
    vals = [F(m['value']) for m in debt['members']]
    assert vals == sorted(vals)
    assert debt['stats']['median'] is not None


def test_decompose_identities(c15) -> None:
    _, panel = c15
    r = _run(panel,
             {'op': 'decompose', 'args': {'company': '600519', 'kind': 'dupont', 'year': 2024}},
             {'op': 'decompose', 'args': {'company': '600519', 'kind': 'profit', 'year': 2024}},
             {'op': 'decompose', 'args': {'company': '600519', 'kind': 'expense_structure', 'year': 2024}})
    du, pr, ex = (x['output'] for x in r['results'])
    assert du['identity_exact'] is True
    assert sum(Fraction(v) for v in du['contributions_fraction'].values()) == Fraction(du['delta_roe_fraction'])
    assert pr['identity_exact'] is True
    assert F(pr['revenue_effect']) + F(pr['margin_effect']) == F(pr['profit_change'])
    rev = panel.raw('600519', 'revenue', 2024)
    cost = next(i for i in ex['items'] if i['field'] == 'cost_of_revenue')
    assert F(cost['share_of_revenue_pct']) == 100 * panel.raw('600519', 'cost_of_revenue', 2024) / rev


def test_screen_and_group_compare(c15) -> None:
    _, panel = c15
    r = _run(panel,
             {'op': 'screen', 'args': {'year': 2024, 'conditions': [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 999}]}},
             {'op': 'group_compare', 'args': {'year': 2022, 'summary': 'mean_diff', 'n_permutations': 500,
                                              'group_by': {'metric': 'roa', 'op': 'gt', 'threshold': 10},
                                              'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'change_magnitude'}}})
    sc, gc = r['results'][0], r['results'][1]
    assert sc['output']['matched_n'] == 0 and 'empty_result' in [s['code'] for s in sc['signals']]
    g0, g1 = gc['output']['groups']
    assert F(gc['output']['diff']) == F(g0['mean_change']) - F(g1['mean_change'])
    assert gc['output']['test']['method'] == 'permutation_mean_diff'


def test_signals(c15) -> None:
    _, panel = c15
    annual = Panel.from_blob(load_sample('annual')[0])
    r = _run(annual,
             {'op': 'series', 'args': {'company': '600519', 'metrics': ['roa'], 'years': [2024]}},
             {'op': 'cross_section', 'args': {'metric': 'roa', 'year': 2024, 'target': '600519'}})
    assert [s['code'] for s in r['results'][0]['signals']] == ['single_point']
    assert 'small_sample' in [s['code'] for s in r['results'][1]['signals']]
    # 目标处在同业极端位置
    best = _run(panel, {'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024}})['results'][0]['output']['members'][0]['code']
    r2 = _run(panel, {'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'target': best}})
    assert 'outlier_target' in [s['code'] for s in r2['results'][0]['signals']]
    assert r2['signals'][0]['result_id'] == 'R1'


# ---------------- 非法组合 ----------------

@pytest.mark.parametrize(
    ('steps', 'code'),
    [
        ([{'id': 'R1', 'op': 'run_sql', 'args': {}}], 'unknown_op'),
        ([{'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['roa'], 'years': [2024], 'sql': 'x'}}], 'unknown_arg'),
        ([{'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['roa']}}], 'missing_arg'),
        ([{'id': 'R1', 'op': 'series', 'args': {'company': '999999', 'metrics': ['roa'], 'years': [2024]}}], 'unknown_company'),
        ([{'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['赚钱'], 'years': [2024]}}], 'unknown_metric'),
        ([{'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['roa'], 'years': [2030]}}], 'year_out_of_range'),
        ([{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'roa', 'year': 2024, 'peers': {'ref': 'R2'}}}], 'ref_missing'),
        ([{'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['roa'], 'years': [2024]}},
          {'id': 'R2', 'op': 'cross_section', 'args': {'metric': 'roa', 'year': 2024, 'peers': {'ref': 'R1'}}}], 'ref_type'),
        ([{'id': 'R2', 'op': 'peer_set', 'args': {'year': 2024}}], 'bad_id'),
        ([{'id': 'R1', 'op': 'peer_set', 'args': {'year': 2024}}, {'id': 'R2', 'op': 'peer_set', 'args': {'year': 2024}}], 'duplicate_step'),
        ([{'id': 'R1', 'op': 'derive', 'args': {'name': 'x', 'year': 2023, 'role': 'group',
                                                'expr': {'op': 'field', 'field': 'revenue', 'offset': 1}}}], 'lookahead'),
        ([{'id': 'R1', 'op': 'derive', 'args': {'name': 'x', 'year': 2023, 'expr': {'op': 'field', 'field': 'secret'}}}], 'bad_expr'),
        ([{'id': 'R1', 'op': 'group_compare', 'args': {'year': 2022, 'group_by': {'metric': 'roa', 'op': 'gt', 'threshold': 0},
                                                      'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'change_magnitude'}}}], 'bad_args'),
        ([{'id': 'R1', 'op': 'group_compare', 'args': {'year': 2024, 'group_by': {'metric': 'roa', 'op': 'gt', 'threshold': 0},
                                                      'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}}}], 'year_out_of_range'),
        ([{'id': 'R1', 'op': 'trend', 'args': {'company': '600519', 'metric': 'roa', 'start_year': 2024, 'end_year': 2022}}], 'bad_value'),
        ([{'id': f'R{i}', 'op': 'peer_set', 'args': {'year': 2024, 'codes': ['600519'] * i}} for i in range(1, 26)],
         'too_many_steps'),
    ],
)
def test_illegal_programs_rejected_with_reason(c15, steps: list, code: str | None) -> None:
    _, panel = c15
    errors = validate_program({'steps': steps}, panel)
    assert errors, steps
    assert all(e['message'] for e in errors)
    if code:
        assert code in {e['code'] for e in errors}, errors
    with pytest.raises(OpsValidationError):
        run_program({'steps': steps}, panel)


def test_lookahead_and_template_rejections(c15) -> None:
    _, panel = c15
    future = {'steps': [{'id': 'R1', 'op': 'derive', 'args': {
        'name': 'x', 'year': 2022, 'role': 'group',
        'expr': {'op': 'lag', 'k': -1, 'arg': {'op': 'field', 'field': 'revenue'}}}}]}
    assert validate_program(future, panel)[0]['code'] == 'lookahead'
    # 作为结果变量（role=outcome）可以用未来年份
    ok = {'steps': [{'id': 'R1', 'op': 'derive', 'args': {
        'name': 'x', 'year': 2022, 'role': 'outcome',
        'expr': {'op': 'lag', 'k': -1, 'arg': {'op': 'field', 'field': 'revenue'}}}}]}
    assert validate_program(ok, panel) == []
    bank = validate_program({'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'gross_margin_pct', 'year': 2024}}]},
                            panel, template='bank')
    assert bank[0]['code'] == 'not_applicable' and '不适用于银行' in bank[0]['message']
    assert bank[0]['alternatives'] == ['net_margin', 'roa', 'roe']


# ---------------- 旧任务 = 操作组合 ----------------

@pytest.mark.parametrize('sample', ['demo', 'annual', 'c15'])
def test_tasks_equal_compiled_programs(sample: str) -> None:
    from finance_lab.compat.task_executor import execute_extended_dsl
    blob = load_sample(sample)[0]
    rep = run_equivalence(blob, sample, legacy_execute=execute_extended_dsl)
    assert rep['checked'] >= 140, rep
    assert set(rep['by_task']) == {'peer_compare', 'company_lookup', 'dupont', 'screen', 'compare'}
    assert rep['failures'] == [], rep['failures'][:3]


def test_compile_shapes() -> None:
    p = compile_task_plan({'task': 'peer_compare', 'year': 2024, 'industry': C15, 'company_code': '600519',
                           'metric': 'debt_to_asset_pct', 'order': 'asc'})
    assert [s['op'] for s in p['steps']] == ['peer_set', 'cross_section']
    assert p['steps'][1]['args']['metric'] == 'debt_to_assets' and p['steps'][1]['args']['peers'] == {'ref': 'R1'}
    d = compile_task_plan({'task': 'dupont', 'year': 2024, 'industry': C15, 'company_code': '600519'})
    assert d['steps'][0]['args']['base_year'] == 2023
    with pytest.raises(ValueError):
        compile_task_plan({'task': 'nope', 'year': 2024})


# ---------------- 接口 ----------------

def test_ops_api_roundtrip() -> None:
    from finance_lab.api import create_app

    client = TestClient(create_app(Path(tempfile.mkdtemp()) / 'ops.duckdb'))
    assert 'cross_section' in client.get('/api/v1/ops/catalog').json()['ops']
    prog = {'steps': [{'id': f'R{i + 1}', **s} for i, s in enumerate(ALL_OPS_PROGRAM)]}
    assert client.post('/api/v1/ops/validate', json={'sample': 'c15', 'program': prog}).json() == {'ok': True, 'errors': []}
    res = client.post('/api/v1/ops/run', json={'sample': 'c15', 'program': prog}).json()
    assert len(res['results']) == 11
    assert client.post('/api/v1/ops/replay', json={'sample': 'c15', 'recorded': res}).json()['ok'] is True
    bad = client.post('/api/v1/ops/run', json={'sample': 'c15', 'program': {'steps': [{'id': 'R1', 'op': 'drop_table', 'args': {}}]}})
    assert bad.status_code == 422 and bad.json()['detail']['errors'][0]['code'] == 'unknown_op'
    plan = {'task': 'peer_compare', 'year': 2024, 'industry': C15, 'company_code': '600519', 'metric': 'roe', 'order': 'desc'}
    comp = client.post('/api/v1/ops/compile', json={'sample': 'c15', 'plan': plan}).json()
    assert [s['op'] for s in comp['program']['steps']] == ['peer_set', 'cross_section']


def test_tasks_equal_compiled_programs_on_built_us_samples() -> None:
    """已构建的美股样本（含银行模板）上，旧任务与操作组合逐项相等；无样本时跳过。"""
    from finance_lab.samples import SAMPLES, sample_metadata

    keys = [k for k in SAMPLES if k.startswith('us_')]
    if not keys:
        pytest.skip('未构建美股样本')
    from finance_lab.compat.task_executor import execute_extended_dsl
    total = 0
    for key in keys:
        rep = run_equivalence(load_sample(key)[0], key, sample_metadata(key).get('statement_template') or 'general',
                              legacy_execute=execute_extended_dsl)
        assert rep['failures'] == [], (key, rep['failures'][:3])
        total += rep['checked']
    assert total >= 500
