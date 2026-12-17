"""B4-R：统一期间契约、统一取值、通用操作迁移、模型规划与图文核对。"""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction

import pytest

from finance_lab.conclusion import build_catalog, rule_draft, verify_fact
from finance_lab.ops import Panel, replay_program, run_program, validate_program
from finance_lab.periods import PERIOD_ERRORS, PeriodError, normalize_period, normalize_transform
from tests.legacy_quarter import attach_pilot
from finance_lab.research import company_names
from finance_lab.samples import load_sample
from tests.test_g1_research import FakeModel, _client, _confirm, _start

SAMPLE = 'us_sic3711'
Q8 = {'frequency': 'quarter', 'range': {'type': 'latest', 'count': 8}}
YOY = {'type': 'growth_rate', 'comparison': 'yoy'}


@pytest.fixture(scope='module')
def pilot():
    b, _, m = load_sample(SAMPLE)
    m = attach_pilot(SAMPLE, b, m)
    return b, m, Panel.from_blob(b, m)


def _run(panel, op, **args):
    rec = run_program({'steps': [{'id': 'R1', 'op': op, 'args': args}]}, panel)
    return rec, rec['results'][0]


# ---------------------------------------------------------------- R1 契约

@pytest.mark.parametrize('raw,kinds,code', [
    ('quarter', {'flow'}, 'bad_period'),
    ({'frequency': 'month'}, {'flow'}, 'bad_frequency'),
    ({'frequency': 'quarter', 'basis': 'ttm'}, {'stock'}, 'basis_not_for_stock'),
    ({'frequency': 'annual', 'basis': 'ttm'}, {'flow'}, 'bad_basis'),
    ({'frequency': 'quarter'}, {'flow', 'stock'}, 'mixed_kinds'),
    ({'frequency': 'quarter', 'range': {'type': 'latest', 'count': 21}}, {'flow'}, 'range_too_long'),
    ({'frequency': 'quarter', 'range': {'type': 'latest', 'count': 0}}, {'flow'}, 'bad_range'),
    ({'frequency': 'quarter', 'range': {'type': 'list', 'periods': ['2025-Q2']}}, {'flow'}, 'bad_period_key'),
    ({'frequency': 'annual', 'range': {'type': 'list', 'periods': ['2025Q2']}}, {'flow'}, 'bad_period_key'),
    ({'frequency': 'quarter', 'range': {'type': 'span', 'start': '2025Q4', 'end': '2025Q1'}}, {'flow'}, 'bad_range'),
    ({'frequency': 'annual', 'alignment': 'calendar'}, {'flow'}, 'bad_alignment'),
    ({'frequency': 'quarter', 'as_of': '2025/06/30'}, {'flow'}, 'bad_as_of'),
    ({'frequency': 'quarter', 'extra': 1}, {'flow'}, 'bad_period'),
])
def test_illegal_periods_have_stable_codes(raw, kinds, code):
    with pytest.raises(PeriodError) as e:
        normalize_period(raw, kinds=kinds)
    assert e.value.code == code and code in PERIOD_ERRORS


def test_legal_period_defaults_and_transforms():
    p = normalize_period({'frequency': 'quarter', 'range': {'type': 'latest', 'count': 8}}, kinds={'flow'})
    assert p == {'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': 8}, 'alignment': 'fiscal'}
    assert normalize_period({'frequency': 'quarter'}, kinds={'stock'})['basis'] == 'reported'
    assert normalize_transform(YOY, period=p, unit='元') == YOY
    with pytest.raises(PeriodError) as e:
        normalize_transform(YOY, period=p, unit='%')
    assert e.value.code == 'growth_of_ratio' and e.value.options == ['difference']
    with pytest.raises(PeriodError) as e:
        normalize_transform({'type': 'difference', 'comparison': 'base_period'}, period=p, unit='元')
    assert e.value.code == 'base_requires_period'
    annual = normalize_period({'frequency': 'annual'}, kinds={'flow'})
    assert normalize_transform(YOY, period=annual, unit='元')['comparison'] == 'previous'  # 年度上一期即上年同期


@pytest.mark.parametrize('op,args,code', [
    ('series', {'company': 'TSLA', 'metrics': ['revenue'], 'years': [2025], 'period': Q8}, 'period_conflict'),
    ('series', {'company': 'TSLA', 'metrics': ['revenue'], 'years': [2025], 'transform': YOY}, 'bad_transform'),
    ('series', {'company': 'TSLA', 'metrics': ['roe'], 'period': Q8}, 'metric_not_quarterly'),
    ('series', {'company': 'TSLA', 'metrics': ['revenue_growth_pct'], 'period': Q8}, 'metric_not_quarterly'),
    ('series', {'company': 'TSLA', 'metrics': ['revenue', 'assets'], 'period': Q8}, 'mixed_kinds'),
    ('series', {'company': 'TSLA', 'metrics': ['net_margin'], 'period': Q8, 'transform': YOY}, 'growth_of_ratio'),
    ('cross_section', {'metric': 'revenue', 'period': Q8}, 'single_period_only'),
    ('trend', {'company': 'TSLA', 'metric': 'revenue', 'period': {**Q8, 'range': {'type': 'latest', 'count': 1}}}, 'bad_range'),
    ('screen', {'year': 2025, 'conditions': [], 'period': Q8}, 'unknown_arg'),
])
def test_ops_validate_period_combinations(pilot, op, args, code):
    errs = validate_program({'steps': [{'id': 'R1', 'op': op, 'args': args}]}, pilot[2])
    assert code in {e['code'] for e in errs}, errs


def test_quarter_period_needs_quarter_data():
    b, _, m = load_sample(SAMPLE)
    errs = validate_program({'steps': [{'id': 'R1', 'op': 'series', 'args': {
        'company': 'TSLA', 'metrics': ['revenue'], 'period': Q8}}]}, Panel.from_blob(b, m))
    assert [e['code'] for e in errs] == ['no_quarter_data']


def test_metric_error_points_to_quarter_alternative(pilot):
    errs = validate_program({'steps': [{'id': 'R1', 'op': 'series', 'args': {
        'company': 'TSLA', 'metrics': ['revenue_growth_pct'], 'period': Q8}}]}, pilot[2])
    assert 'revenue' in errs[0]['message'] and 'growth_rate' in errs[0]['message']


# ---------------------------------------------------------------- R2 取值

def _synthetic(panel, cik: str, drop: set[str] = frozenset(), direct: dict[str, int] | None = None) -> dict:
    """单季营收 s(i)=(100+10i) 百万美元，i=0 为 2022Q1；披露年初至今累计和全年值。"""
    out: dict[str, list] = {}
    for fy in range(2022, 2026):
        cum = 0
        for q in range(1, 5):
            i = (fy - 2022) * 4 + q - 1
            cum += (100 + 10 * i) * 10**6
            key = f'{fy}Q{q}'
            end = ['03-31', '06-30', '09-30', '12-31'][q - 1]
            filed = f'{fy + (q == 4)}-{["05-01", "08-01", "11-01", "02-01"][q - 1]}'
            if key in drop:
                continue
            row = {'accession': f'acc-{key}', 'basis': 'reported', 'currency': 'USD', 'field': 'revenue',
                   'filed_at': filed, 'form': '10-K' if q == 4 else '10-Q', 'kind': 'flow',
                   'period': {'company_id': cik, 'fiscal_quarter': None if q == 4 else q, 'fiscal_year': fy,
                              'period_end': f'{fy}-{end}', 'period_start': f'{fy}-01-01',
                              'period_type': 'FY' if q == 4 else 'YTD'},
                   'revision_id': f'acc-{key}', 'scope': 'consolidated', 'source': 'SEC', 'tag': 'Revenues',
                   'unit': 'USD', 'value': str(cum)}
            out.setdefault(str(fy), []).append(row)
            if direct and key in direct:
                start = f'{fy}-{["01-01", "04-01", "07-01", "10-01"][q - 1]}'
                out[str(fy)].append({**row, 'value': str(direct[key]),
                                     'period': {**row['period'], 'period_type': 'Q', 'period_start': start}})
    return out


def _syn_panel(pilot, **kw):
    b, m, panel = pilot
    cik = f'SEC:{int(panel.edgar_ciks["TSLA"]):010d}'
    meta = {**m, 'quarter_v1': {'TSLA': _synthetic(panel, cik, **kw)}}
    return b, meta, Panel.from_blob(b, meta)


def _values(res):
    return {p['key']: (Fraction(p['value']['fraction']) if p['value'] else None, p['reason'])
            for p in res['output']['metrics'][0]['points']}


def test_ttm_yoy_needs_fifteen_quarters_and_matches_hand_calculation(pilot):
    _, _, p = _syn_panel(pilot)
    _, res = _run(p, 'series', company='TSLA', metrics=['revenue'], period={**Q8, 'basis': 'ttm'}, transform=YOY)
    vals = _values(res)
    assert list(vals) == [f'{y}Q{q}' for y in (2024, 2025) for q in range(1, 5)]
    # TTM(k)=340+40k（百万），同比＝160/(180+40k)；2025Q4 为 k=15
    for key, (v, _) in vals.items():
        k = (int(key[:4]) - 2022) * 4 + int(key[-1]) - 1
        assert v == Fraction(100 * 160, 180 + 40 * k), key
    # 单季同比只需要十二季
    _, res = _run(p, 'series', company='TSLA', metrics=['revenue'], period=Q8, transform=YOY)
    assert _values(res)['2025Q4'][0] == Fraction(100 * (250 - 210), 210)


def test_deleting_a_middle_quarter_blanks_only_affected_windows(pilot):
    _, _, full = _syn_panel(pilot)
    _, _, gap = _syn_panel(pilot, drop={'2023Q2'})
    args = dict(company='TSLA', metrics=['revenue'], period={**Q8, 'basis': 'ttm'}, transform=YOY)
    a, b = _values(_run(full, 'series', **args)[1]), _values(_run(gap, 'series', **args)[1])
    blank = {'2024Q1', '2024Q2', '2024Q3', '2024Q4', '2025Q1', '2025Q2'}  # 窗口含 2023Q2 或 2023Q3（缺前期累计）
    for key in a:
        if key in blank:
            assert b[key][0] is None and b[key][1], key
        else:
            assert b[key] == a[key], key


def test_conflict_beyond_rounding_is_not_auto_selected(pilot):
    _, _, p = _syn_panel(pilot, direct={'2025Q2': 233 * 10**6})  # 差分为 230 百万，直接披露差 3 个取整单位
    _, res = _run(p, 'series', company='TSLA', metrics=['revenue'],
                  period={'frequency': 'quarter', 'range': {'type': 'list', 'periods': ['2025Q2']}})
    v, reason = _values(res)['2025Q2']
    assert v is None and '冲突' in reason
    _, _, p = _syn_panel(pilot, direct={'2025Q2': 230 * 10**6})  # 一致时取直接披露
    _, res = _run(p, 'series', company='TSLA', metrics=['revenue'],
                  period={'frequency': 'quarter', 'range': {'type': 'list', 'periods': ['2025Q2']}})
    assert _values(res)['2025Q2'][0] == 230 * 10**6


def test_as_of_hides_later_filings(pilot):
    _, _, p = _syn_panel(pilot)
    _, res = _run(p, 'series', company='TSLA', metrics=['revenue'],
                  period={**Q8, 'range': {'type': 'latest', 'count': 2}, 'as_of': '2025-10-15'})
    vals = _values(res)
    # B5 起“最近 N 期”按截止日时已披露的财季取：2025Q3 已结束但 11-01 才披露，不占位
    assert list(vals) == ['2025Q1', '2025Q2']
    assert vals['2025Q2'][0] == 230 * 10**6
    _, res = _run(p, 'series', company='TSLA', metrics=['revenue'],
                  period={**Q8, 'range': {'type': 'list', 'periods': ['2025Q3']}, 'as_of': '2025-10-15'})
    v = _values(res)['2025Q3']
    assert v[0] is None and '尚未披露' in v[1]  # 明确点名时说明尚未披露


def test_real_pilot_values_match_b4_quarter_series(pilot):
    b, m, p = pilot
    old = run_program({'steps': [{'id': 'R1', 'op': 'quarter_series', 'args': dict(
        company='GM', metric='revenue', year=2025, quarter='all', mode='level')}]}, p, version='g1c-ops-v5')['results'][0]['output']
    _, new = _run(p, 'series', company='GM', metrics=['revenue'],
                  period={'frequency': 'quarter', 'range': {'type': 'span', 'start': '2025Q1', 'end': '2025Q4'}})
    assert [x['value'] for x in old['metrics'][0]['points']] == [x['value'] for x in new['output']['metrics'][0]['points']]
    _, ttm = _run(p, 'series', company='GM', metrics=['net_margin'],
                  period={'frequency': 'quarter', 'basis': 'ttm', 'range': {'type': 'list', 'periods': ['2025Q4']}})
    assert round(ttm['output']['metrics'][0]['points'][0]['value']['value'], 2) == 1.50


def test_common_calendar_does_not_mix_latest_quarters(pilot):
    _, res = _run(pilot[2], 'company_compare', companies=['TSLA', 'F', 'GM'], metrics=['revenue'],
                  period={'frequency': 'quarter', 'range': {'type': 'latest', 'count': 2}})
    keys = res['output']['keys']
    assert keys == ['2025Q3', '2025Q4'] and all(e['key'] in keys for e in res['output']['metrics'][0]['by_period'])


# ---------------------------------------------------------------- R3 通用操作

@pytest.mark.parametrize('op,old,new', [
    ('series', {'company': 'TSLA', 'metrics': ['revenue', 'net_margin'], 'years': [2023, 2024, 2025]},
     {'company': 'TSLA', 'metrics': ['revenue', 'net_margin']}),
    ('company_compare', {'companies': ['TSLA', 'F'], 'metrics': ['revenue'], 'years': [2023, 2024, 2025]},
     {'companies': ['TSLA', 'F'], 'metrics': ['revenue']}),
    ('trend', {'company': 'TSLA', 'metric': 'revenue', 'start_year': 2023, 'end_year': 2025},
     {'company': 'TSLA', 'metric': 'revenue'}),
])
def test_annual_level_period_matches_legacy_output(pilot, op, old, new):
    _, a = _run(pilot[2], op, **old)
    _, b = _run(pilot[2], op, **new, period={'frequency': 'annual', 'range': {'type': 'latest', 'count': 3}})
    out = dict(b['output'])
    assert out.pop('period')['engine'] == 'annual'
    assert out == a['output']


def test_replay_and_tampered_input(pilot):
    b, m, p = pilot
    rec, _ = _run(p, 'company_compare', companies=['TSLA', 'F'], metrics=['revenue'], period=Q8, transform=YOY)
    assert replay_program(rec, b, m)['ok']
    alt = deepcopy(m)
    row = next(f for f in alt['quarter_v1']['TSLA']['2025'] if f['field'] == 'revenue' and f['form'] == '10-K')
    row['value'] = '1'
    assert not replay_program(rec, b, alt)['ok']


# ---------------------------------------------------------------- R6 事实核对的五组反例

def test_period_facts_reject_counterexamples(pilot):
    p = pilot[2]
    rec, _ = _run(p, 'company_compare', companies=['TSLA', 'F'], metrics=['revenue'], period=Q8, transform=YOY)
    rec['results'][0]['result_id'] = 'R1'
    cat = build_catalog(rec['results'], 'USD')
    fact = rule_draft(rec, cat, [])['facts'][0]
    names = company_names(p)
    assert verify_fact(fact, cat, rec['results'], names)['ok']
    t = fact['text']
    first, second = t.split('：')[1].split('，')[:2]
    swapped = t.replace(first, first[:first.index('度') + 1] + second[second.index('度') + 1:], 1)
    bad = {
        '改错财季': swapped,
        '互换公司': t.replace('特斯拉（Tesla）', '福特汽车（Ford Motor）', 1),
        '同比换环比': t.replace('同比', '环比'),
        '错置单位': t.replace('%', ' 亿美元', 1),
        '单季冒充滚动四季': t.replace('单季', '滚动四季'),
    }
    for k, text in bad.items():
        assert not verify_fact({**fact, 'text': text}, cat, rec['results'], names)['ok'], k


# ---------------------------------------------------------------- R4/R5 规划

_MODEL_STEP = {'op': 'company_compare', 'reason': '比较两家最近八季单季营收同比增速', 'sub_question': 'Q1',
               'args': {'companies': ['TSLA', 'F'], 'metrics': ['revenue'], 'period': Q8, 'transform': YOY}}


def _mplan(*steps):
    return {'status': 'plan', 'intent': '季度比较', 'sub_questions': [{'id': 'Q1', 'text': '季度比较'}], 'steps': list(steps)}


def test_quarter_question_goes_to_model_with_period_contract():
    fake = FakeModel(planner=[_mplan(_MODEL_STEP)])
    c = _client(fake)
    rec = _start(c, '特斯拉和福特最近八季营收同比增速', sample=SAMPLE)
    assert rec['understanding']['source'] == 'model' and rec['status'] == 'awaiting_confirmation'
    body = fake.payloads[0][1]
    assert body['period_contract']['version'] == 'period-v1' and 'quarter_series' not in body['op_catalog']
    assert 'TSLA' in body['quarters']['companies'] and 'revenue' in body['quarters']['metrics']
    done = _confirm(c, rec)
    assert done['status'] == 'done' and done['results'][0]['output']['period']['engine'] == 'period'
    assert done['conclusion']['facts']


def test_model_cannot_use_legacy_quarter_series():
    legacy = {'op': 'quarter_series', 'reason': 'x', 'args': dict(company='TSLA', metric='revenue', year=2025, quarter='all', mode='level')}
    fake = FakeModel(planner=[_mplan(legacy), _mplan(legacy)])
    c = _client(fake)
    rec = _start(c, '特斯拉2025年各季度营收', sample=SAMPLE)
    assert rec['status'] == 'failed' and not rec['pending']
    assert any('旧版操作' in e for e in rec['understanding']['errors'])


def test_model_followup_gets_previous_plan_and_changes_only_basis():
    ttm = deepcopy(_MODEL_STEP)
    ttm['args']['period'] = {**Q8, 'basis': 'ttm'}
    fake = FakeModel(planner=[_mplan(_MODEL_STEP), _mplan(ttm)])
    c = _client(fake)
    root = _confirm(c, _start(c, '特斯拉和福特最近八季营收同比增速', sample=SAMPLE))
    r = _start(c, '换成滚动四季', sample=SAMPLE, parent_run_id=root['run_id'])
    body = fake.payloads[-1][1]
    assert body['previous_plan']['steps'][0]['args']['period'] == Q8
    assert r['understanding']['source'] == 'model'
    changes = {x['key']: x['status'] for x in r['continuation']['changes']}
    assert changes == {'companies': 'kept', 'metrics': 'kept', 'period': 'changed', 'transform': 'kept'}


def test_rule_fallback_three_turns_and_back_to_annual():
    c = _client()
    r1 = _confirm(c, _start(c, '特斯拉和福特最近八季营收同比增速', sample=SAMPLE, engine='rule'))
    a1 = r1['steps'][0]['args']
    assert r1['steps'][0]['op'] == 'company_compare' and a1['period']['basis'] == 'single' and a1['transform'] == YOY
    r2 = _confirm(c, _start(c, '换成滚动四季', sample=SAMPLE, engine='rule', parent_run_id=r1['run_id']))
    assert r2['steps'][0]['args'] == {**a1, 'period': {**a1['period'], 'basis': 'ttm'}}
    r3 = _confirm(c, _start(c, '再加上通用', sample=SAMPLE, engine='rule', parent_run_id=r2['run_id']))
    assert r3['steps'][0]['args']['companies'] == ['TSLA', 'F', 'GM']
    r4 = _confirm(c, _start(c, '切回年度', sample=SAMPLE, engine='rule', parent_run_id=r3['run_id']))
    a4 = r4['steps'][0]['args']
    assert a4['period']['frequency'] == 'annual' and a4['companies'] == ['TSLA', 'F', 'GM'] and a4['transform'] == YOY
    for r in (r1, r2, r3, r4):
        assert r['status'] == 'done' and r['conclusion']['facts'] and all(s['op'] != 'quarter_series' for s in r['steps'])
