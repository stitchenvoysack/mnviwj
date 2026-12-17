# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G3-1 统一财务数值与可比性：数值记录、共用的可比性判断与版本化复算。

对应执行计划 G3-1 的验收：同币种子集通过、跨币种金额拒绝、跨币种可比比率通过、单期不生成趋势、
零期不抛异常、改币种复算失败、切换年度与季度后截止日仍有效。跨市场用例用手写合成样本，不依赖本机日韩数据。
"""
from __future__ import annotations

import pytest

from finance_lab.fin_values import comparability_error
from finance_lab.ops import OPS_VERSION, OpsValidationError, Panel, replay_program, run_program, validate_program
from finance_lab.ops.values import values_index
from tests.test_g2_13_b7_review import MIXED_META, _mixed_blob, _panel, _prog

FIELDS = ('id', 'company', 'metric_id', 'unit', 'currency', 'value', 'missing_reason', 'period', 'basis',
          'available_on', 'accounting_standard', 'evidence')


def _cn():
    from finance_lab.period_store import attach
    from finance_lab.samples import load_sample
    blob, _, meta = load_sample('cn_1858ffc4')
    return Panel.from_blob(blob, attach('cn_1858ffc4', blob, meta)), blob, meta


def _q(periods, basis='single', **kw):
    return {'frequency': 'quarter', 'basis': basis, 'range': {'type': 'list', 'periods': periods}, **kw}


# ---------------------------------------------------------------- 数值记录

def test_quarter_value_binds_metric_unit_currency_period_basis_date_standard_and_evidence():
    panel, _, _ = _cn()
    r = run_program(_prog(('series', {'company': '002594', 'metrics': ['revenue'], 'period': _q(['2024Q2'])})), panel)
    assert r['ops_version'] == OPS_VERSION == 'g3-ops-v9'
    (v,) = r['results'][0]['output']['values']
    assert set(FIELDS) <= set(v)
    assert v['metric_id'] == 'revenue' and v['unit'] == '元' and v['currency'] == 'CNY' and v['company'] == '002594'
    assert v['period'] == {'key': '2024Q2', 'label': '2024 财年第二季度', 'fiscal_year': 2024, 'quarter': 2,
                           'start': '2024-04-01', 'end': '2024-06-30'}
    assert v['basis']['frequency'] == 'quarter' and v['basis']['basis'] == 'single'
    assert v['available_on'] and v['accounting_standard'] == '中国企业会计准则' and v['evidence']
    assert v['value']['fraction'] and v['missing_reason'] is None


def test_missing_value_states_reason_and_ratio_has_no_currency():
    blob = _mixed_blob().decode().replace('F,福特汽车,汽车整车（跨市场）,2023,,300,', 'F,福特汽车,汽车整车（跨市场）,2023,,,').encode()
    r = run_program(_prog(('series', {'company': 'F', 'metrics': ['revenue', 'net_margin'], 'years': [2022, 2023]})),
                    Panel.from_blob(blob, MIXED_META))
    vals = {(v['metric_id'], v['period']['key']): v for v in r['results'][0]['output']['values']}
    miss = vals[('revenue', '2023')]
    assert miss['value'] is None and miss['missing_reason'] and miss['evidence'] == []
    assert vals[('revenue', '2022')]['currency'] == 'USD' and vals[('revenue', '2022')]['evidence'] == ['row:F:2022']
    assert vals[('net_margin', '2022')]['currency'] is None  # 比率不带币种
    summ = r['results'][0]['output']['comparability']
    assert summ['currency'] == 'USD' and summ['n_missing'] == 2 and summ['units'] == ['%', '元']


def test_value_ids_are_stable_and_indexed_across_results():
    panel = _panel()
    prog = _prog(('series', {'company': 'GM', 'metrics': ['revenue'], 'years': [2023, 2024]}),
                 ('series', {'company': 'GM', 'metrics': ['revenue'], 'years': [2024]}))
    r = run_program(prog, panel)
    idx = values_index(r['results'])
    a, b = r['results'][0]['output']['values'], r['results'][1]['output']['values']
    assert b[0]['id'] == a[1]['id'] and idx[b[0]['id']]['result_id'] == 'R1'


# ---------------------------------------------------------------- 可比性（校验与执行共用）

def test_same_currency_subset_passes_after_resolving_size_near_members():
    """规模相近名单要按数据算出实际成员再判断：F 与 GM 都是美元，可以按营收排名。"""
    prog = _prog(('peer_set', {'year': 2024, 'size_near': {'company': 'F', 'k': 1}}),
                 ('cross_section', {'metric': 'revenue', 'year': 2024, 'peers': {'ref': 'R1'}, 'target': 'F'}))
    panel = _panel()
    assert validate_program(prog, panel) == []
    r = run_program(prog, panel)
    assert [m['code'] for m in r['results'][0]['output']['members']] == ['F', 'GM']
    assert r['results'][1]['output']['comparability']['currency'] == 'USD'
    assert r['results'][1]['currency'] == 'USD'


def test_cross_currency_amount_rejected_and_ratio_passes():
    panel = _panel()
    errs = validate_program(_prog(('cross_section', {'metric': 'revenue', 'year': 2024})), panel)
    assert [e['code'] for e in errs] == ['mixed_currency'] and '不做汇率换算' in errs[0]['message']
    r = run_program(_prog(('cross_section', {'metric': 'net_margin', 'year': 2024})), panel)
    out = r['results'][0]['output']
    assert out['n'] == 4 and out['comparability']['currency'] is None and out['comparability']['units'] == ['%']


def test_comparability_rule_is_shared_by_rank_diff_and_trend():
    def v(cur, unit='元', basis='single', val=1):
        return {'metric_id': 'revenue', 'unit': unit, 'currency': cur, 'value': {'value': val, 'fraction': f'{val}/1'},
                'basis': {'frequency': 'quarter', 'basis': basis, 'alignment': 'fiscal', 'transform': 'level', 'as_of': None}}
    for purpose in ('rank', 'diff', 'trend'):
        assert comparability_error([v('USD'), v('JPY')], purpose)['code'] == 'mixed_currency'
        assert comparability_error([v('USD'), v('JPY'), ], purpose)['currencies'] == ['JPY', 'USD']
        assert comparability_error([v(None, '%'), v(None, '%')], purpose) is None
        assert comparability_error([v('USD'), v('USD', basis='ytd')], purpose)['code'] == 'basis_mismatch'
        assert comparability_error([v('USD'), v(None, '%')], purpose)['code'] == 'unit_mismatch'
    # 缺值不参与判断
    assert comparability_error([v('USD'), {**v('JPY'), 'value': None}], 'rank') is None


def test_runtime_check_rejects_mixed_currency_even_if_static_scope_missed(monkeypatch):
    """执行时按实际成员再判断一次：即使校验没有拦住（这里模拟校验漏判），金额也不会跨币种排名。"""
    import finance_lab.ops.engine as E
    monkeypatch.setattr(E._Validator, 'currency_checks', lambda self, op, args: None)
    with pytest.raises(OpsValidationError) as exc:
        run_program(_prog(('cross_section', {'metric': 'revenue', 'year': 2024})), _panel())
    assert exc.value.errors[0]['code'] == 'mixed_currency'


def test_accounting_standard_switch_and_mixed_standards_are_flagged():
    meta = {**MIXED_META, 'periods': {'7203.JP': {'2022': {'accounting_standard': 'Japan GAAP'},
                                                  '2023': {'accounting_standard': 'IFRS'},
                                                  '2024': {'accounting_standard': 'IFRS'}}}}
    panel = Panel.from_blob(_mixed_blob(), meta)
    r = run_program(_prog(('series', {'company': '7203.JP', 'metrics': ['net_margin'], 'years': [2022, 2023, 2024]}),
                          ('cross_section', {'metric': 'net_margin', 'year': 2024})), panel)
    assert [s['code'] for s in r['results'][0]['signals']] == ['standard_switch']
    assert 'Japan GAAP → IFRS' in r['results'][0]['signals'][0]['message']
    assert 'mixed_standards' in [s['code'] for s in r['results'][1]['signals']]
    assert r['results'][1]['output']['comparability']['accounting_standards'] == ['IFRS', 'K-IFRS', 'US GAAP']


# ---------------------------------------------------------------- 期间不足

def test_single_period_has_no_trend_and_zero_periods_do_not_raise():
    panel, _, _ = _cn()
    one = {'frequency': 'annual', 'range': {'type': 'latest', 'count': 3}, 'as_of': '2017-05-01'}
    none = {'frequency': 'annual', 'range': {'type': 'latest', 'count': 1}, 'as_of': '2016-01-01'}
    r = run_program(_prog(('trend', {'company': '002594', 'metric': 'net_margin', 'period': one}),
                          ('cross_section', {'metric': 'net_margin', 'target': '002594', 'period': none})), panel)
    t, c = (x['output'] for x in r['results'])
    assert t['change'] is None and t['pattern'] == '期数不足' and len(t['values']) == 1
    assert t['values'][0]['basis']['as_of'] == '2017-05-01'
    assert c['n'] == 0 and c['values'] == [] and c['comparability']['n_values'] == 0


# ---------------------------------------------------------------- 复算

def test_changed_currency_fails_replay_and_old_versions_replay_unchanged():
    blob = _mixed_blob()
    prog = _prog(('series', {'company': 'GM', 'metrics': ['revenue'], 'years': [2023, 2024]}))
    rec = run_program(prog, Panel.from_blob(blob, MIXED_META))
    assert replay_program(rec, blob, MIXED_META)['ok']
    other = {**MIXED_META, 'company_currency': {**MIXED_META['company_currency'], 'GM': 'CAD'}}
    bad = replay_program(rec, blob, other)
    assert not bad['ok'] and {'currency', 'digest', 'output'} <= {m.get('field') for m in bad['mismatches']}
    old = run_program(prog, Panel.from_blob(blob, MIXED_META), version='g1c-ops-v5')
    assert 'values' not in old['results'][0]['output'] and replay_program(old, blob, MIXED_META)['ok']


def test_follow_up_reuse_from_old_version_is_reregistered():
    """追问复用父研究的结果时，若父研究是旧版本（没有数值记录），复用后同样补上数值记录。"""
    panel = _panel()
    prog = _prog(('series', {'company': 'GM', 'metrics': ['revenue', 'net_margin'], 'years': [2023, 2024]}))
    old = run_program(prog, panel, version='g1c-ops-v5')
    sub = _prog(('series', {'company': 'GM', 'metrics': ['revenue'], 'years': [2023, 2024]}))
    new = run_program(sub, panel, prior=old['results'])
    assert new.get('reused') and [v['metric_id'] for v in new['results'][0]['output']['values']] == ['revenue', 'revenue']
    assert new['results'][0]['output'] == run_program(sub, panel)['results'][0]['output']


def test_switching_quarter_and_annual_keeps_as_of(tmp_path):
    from tests.g3_baseline import environment, research_chain
    with environment() as env:
        runs = research_chain(env, 'cn_1858ffc4', ['比亚迪2024年第二季度营收', '截至2024年10月31日', '切回年度'], export=False)
    last = runs[-1]
    assert last['status'] == 'done'
    period = last['steps'][-1]['args']['period']
    assert period['frequency'] == 'annual' and period['as_of'] == '2024-10-31'
    assert all(v['basis']['as_of'] == '2024-10-31' and (v['available_on'] or '') <= '2024-10-31'
               for r in last['results'] for v in r['output'].get('values') or [] if v['value'] is not None)
