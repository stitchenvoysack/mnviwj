# free signals: https://194-242-56-10.sslip.io/m/gh
from copy import deepcopy

import pytest

from finance_lab.compat.task_executor import execute_extended_dsl
from finance_lab.ops import Panel, replay_program
from finance_lab.ops.compile import check_equivalence
from finance_lab.ops.confirmed import execute
from finance_lab.samples import load_sample
from finance_lab.tasks import get_task


def _case(sample, plan, drop=()):
    blob, _, meta = load_sample(sample)
    return sample, blob, meta, plan, set(drop)


CASES = [
    _case('c15', {'task': 'company_lookup', 'year': 2024, 'industry': '酒、饮料和精制茶制造业', 'company_code': '600519',
                  'metrics': ['revenue', 'net_margin', 'gross_margin_pct'], 'years': [2021, 2023, 2024]}),
    _case('c15', {'task': 'peer_compare', 'year': 2024, 'industry': '酒、饮料和精制茶制造业', 'company_code': '600519',
                  'metric': 'net_margin', 'order': 'desc'}, ['000858']),
    _case('c15', {'task': 'screen', 'year': 2024, 'industry': '酒、饮料和精制茶制造业',
                  'conditions': [{'metric': 'gross_margin_pct', 'op': 'ge', 'threshold': 60},
                                 {'metric': 'debt_to_assets', 'op': 'le', 'threshold': 30}],
                  'sort_by': {'metric': 'net_margin', 'order': 'desc'}, 'top_n': 3}, ['600809']),
    _case('c15', {'task': 'dupont', 'year': 2024, 'base_year': 2023, 'industry': '酒、饮料和精制茶制造业',
                  'company_code': '600519'}),
    _case('c15', {'task': 'compare', 'year': 2023, 'industry': '酒、饮料和精制茶制造业',
                  'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
                  'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}, 'summary': 'event_rate'}, ['600809']),
    _case('demo', {'task': 'compare', 'year': 2023, 'industry': '制造业',
                   'group_by': {'metric': 'net_margin', 'op': 'gt', 'threshold_pp': 0},
                   'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'change_magnitude'},
                   'summary': 'mean_diff', 'permutation_seed': 42, 'n_permutations': 500}),
    _case('demo', {'task': 'compare', 'year': 2023, 'industry': '制造业',
                   'group_by': {'metric': 'net_margin', 'op': 'gt', 'threshold_pp': 5},
                   'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'change_magnitude'},
                   'summary': 'mean_diff', 'permutation_seed': 42, 'n_permutations': 500}),
]


def _change_first_fraction(value):
    if isinstance(value, dict):
        if isinstance(value.get('fraction'), str):
            value['fraction'] = '999999/1'
            return True
        return any(_change_first_fraction(v) for v in value.values())
    if isinstance(value, list):
        return any(_change_first_fraction(v) for v in value)
    return False


def _compare(case):
    sample, blob, meta, plan, drop = case
    panel = Panel.from_blob(blob, meta)
    template = (meta or {}).get('statement_template') or 'general'
    legacy = execute_extended_dsl(plan, blob=blob, db_path=None, snapshot_id=None, session_id=None,
                                  exclude_set=drop, metadata=meta)
    current, saved = execute(plan, get_task(plan['task']), blob, meta, template, '0.1', exclude=drop)
    assert current == legacy  # 快答当前结果与兼容任务路径逐字段一致
    if plan.get('summary') == 'mean_diff' and plan['group_by']['threshold_pp'] == 5:
        assert [g['n'] for g in current['groups']] == [4, 2]
        stat = current['stat_test']
        assert stat['suppressed'] is False and stat['extreme_count'] == 75
        assert stat['p_value_fraction'] == '76/501'
    assert saved['entry']['status'] == 'replayable' and saved['dataset'] == panel.dataset_sha256
    legacy_for_ops = deepcopy(legacy)
    for code in drop:
        legacy_for_ops.get('excluded', {}).pop(code, None)
    differences = check_equivalence(plan, legacy_for_ops, saved['entry']['record'])
    assert not differences, (plan, differences)
    assert replay_program(saved['entry']['record'], blob, meta)['ok']
    for value in saved['input_values']:
        assert value.get('company') or value.get('code'), value
        if value.get('value') is not None:
            assert value['value'].get('fraction'), value
    tampered = deepcopy(saved['entry']['record'])
    assert _change_first_fraction(tampered)
    assert not replay_program(tampered, blob, meta)['ok']
    return current, legacy, saved


@pytest.mark.parametrize('case', CASES, ids=lambda c: c[3]['task'] + ('_mean_diff' if c[3].get('summary') == 'mean_diff' else ''))
def test_current_confirmed_ops_matches_legacy_task_exactly(case):
    _compare(case)


def test_decimal_peer_case_preserves_precision_and_ranking_on_both_paths():
    from tests.test_g6_4c_snapshot_inputs import DECIMAL_CSV, DECIMAL_META

    case = ('decimal', DECIMAL_CSV.encode(), DECIMAL_META,
            {'task': 'peer_compare', 'year': 2024, 'industry': '制造业', 'company_code': '001',
             'metric': 'revenue', 'order': 'desc'}, set())
    current, _, _ = _compare(case)
    assert {r['code']: r['rank'] for r in current['records']} == {'001': 2, '002': 1}


def test_standard_compare_view_matches_run_v01_directly():
    from finance_lab.core import run as run_v01

    blob, _, meta = load_sample('demo')
    plan = {'task': 'compare', 'year': 2023, 'industry': '制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
            'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}, 'summary': 'event_rate'}
    current, _ = execute(plan, get_task('compare'), blob, meta, 'general', '0.1', standard=True)
    legacy = run_v01(blob, year=2023, industry='制造业', op='gt', threshold_pp=0)
    assert current == legacy


@pytest.mark.parametrize('source', ['snapshot', 'frozen'])
@pytest.mark.parametrize('case', CASES, ids=lambda c: c[3]['task'] + str(c[3].get('group_by', {}).get('threshold_pp', '')))
def test_snapshot_and_frozen_inputs_match_memory_for_every_task(case, source, tmp_path):
    from finance_lab.research_store import ensure_snapshot, load_snapshot
    from finance_lab.storage import import_snapshot

    _, _, meta, plan, drop = case
    expected, legacy_memory, _ = _compare(case)
    if source == 'snapshot':
        db = tmp_path / 'source.duckdb'
        sid = import_snapshot(db, case[1], meta, sample_key=None, owner_session='s')['snapshot_id']
        actual_legacy = execute_extended_dsl(plan, blob=None, db_path=db, snapshot_id=sid, session_id='s',
                                             exclude_set=drop, metadata=meta)
        actual, _ = execute(plan, get_task(plan['task']), case[1], meta,
                            (meta or {}).get('statement_template') or 'general', '0.1', exclude=drop)
    else:
        frozen = ensure_snapshot(case[1], meta, root=tmp_path)
        frozen_blob, frozen_meta = load_snapshot(frozen['id'], root=tmp_path)
        assert frozen_blob == case[1] and frozen_meta == meta
        actual_legacy = execute_extended_dsl(plan, blob=frozen_blob, db_path=None, snapshot_id=None, session_id=None,
                                             exclude_set=drop, metadata=frozen_meta)
        actual, _ = execute(plan, get_task(plan['task']), frozen_blob, frozen_meta,
                            (meta or {}).get('statement_template') or 'general', '0.1', exclude=drop)
    assert actual == actual_legacy == expected == legacy_memory


BOUNDARY_CSV = '''code,name,industry,year,ar,revenue,assets,profit
001,甲,制造业,2024,100,1200.123,1000,12
002,乙,制造业,2024,100,1200.124,1000,12
003,丙,制造业,2024,100,1200.124,1000,12
'''


@pytest.mark.parametrize('op,passed', [('ge', 3), ('gt', 2)])
def test_single_condition_equality_and_top_n_tie_extension_match(op, passed):
    from tests.test_g6_4c_snapshot_inputs import DECIMAL_META

    plan = {'task': 'screen', 'year': 2024, 'industry': '制造业',
            'conditions': [{'metric': 'revenue', 'op': op, 'threshold': 1200.123}],
            'sort_by': {'metric': 'revenue', 'order': 'desc'}, 'top_n': 1}
    case = ('boundary', BOUNDARY_CSV.encode(), DECIMAL_META, plan, set())
    current, legacy, _ = _compare(case)
    assert current == legacy
    assert [r['code'] for r in current['records'] if r['matched']] == ['002', '003']
    assert current['groups'][0]['cutoff_tie_extended'] is True
    assert current['groups'][0]['funnel'][0]['passed_count'] == passed


def _tamper_output(record, kind):
    changed = deepcopy(record)
    if kind == 'dupont':
        output = changed['results'][-1]['output']
        key = next(iter(output['contributions_fraction']))
        output['contributions_fraction'][key] = '999999/1'
        return changed
    output = changed['results'][-1]['output']
    if kind == 'member':
        output['members'][0]['code'] = '999999'
    elif kind == 'exclusion':
        key = next(iter(output['excluded']))
        output['excluded'][key] = '篡改后的排除原因'
    elif kind == 'rank':
        output['members'][0]['rank'] += 1
    elif kind == 'statistic':
        output['test']['p_value_fraction'] = '0/1'
    return changed


@pytest.mark.parametrize('case,kind', [(CASES[1], 'member'), (CASES[4], 'exclusion'), (CASES[1], 'rank'),
                                       (CASES[4], 'statistic'), (CASES[3], 'dupont')])
def test_each_sensitive_result_dimension_is_rejected_when_tampered(case, kind):
    _, _, saved = _compare(case)
    changed = _tamper_output(saved['entry']['record'], kind)
    assert not replay_program(changed, case[1], case[2])['ok'], kind
