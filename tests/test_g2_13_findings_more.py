# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-13 A2 第二批：贡献和抵消、持续性、同行差距、异常值、敏感性、反证，以及与第一批结论的兼容。"""
from __future__ import annotations

import copy
from fractions import Fraction

import pytest

from finance_lab.conclusion import build_catalog, reverify_conclusion, verify_fact, write_conclusion
from finance_lab.findings import (FINDINGS_V1, FINDINGS_VERSION, extract_findings, findings_catalog, recompute_values,
                                  robust_claim_errors)


def _v(x):
    if x is None:
        return None
    f = Fraction(str(x))
    return {'value': float(f), 'fraction': str(f)}


def _series(values: dict[int, float | None], mid: str = 'revenue', unit: str = '元') -> dict:
    pts = [{'year': y, 'value': _v(v), 'reason': None if v is not None else '缺字段'} for y, v in sorted(values.items())]
    return {'result_id': 'R1', 'op': 'series', 'output': {
        'company': 'A01', 'name': '甲公司', 'years': sorted(values),
        'metrics': [{'metric_id': mid, 'zh_name': '营业收入', 'unit': unit, 'points': pts,
                     'available_n': sum(v is not None for v in values.values())}]}}


def _types(fs, t):
    return [f for f in fs if f['type'] == t]


def _fr(f, k):
    return Fraction(f['values'][k]['fraction'])


# ---------------- 真实样本：贵州茅台 ----------------

@pytest.fixture(scope='module')
def maotai():
    from finance_lab.ops.engine import run_program
    from finance_lab.ops.panel import Panel
    from finance_lab.samples import load_sample

    blob, _, meta = load_sample('c15')
    p = Panel.from_blob(blob, meta)
    rec = run_program({'steps': [
        {'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'dupont', 'year': 2024, 'base_year': 2023}},
        {'id': 'R2', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'profit', 'year': 2024, 'base_year': 2023}},
        {'id': 'R3', 'op': 'peer_persistence',
         'args': {'company': '600519', 'metric': 'gross_margin_pct', 'start_year': 2021, 'end_year': 2024}},
        {'id': 'R4', 'op': 'cross_section', 'args': {'metric': 'net_margin', 'year': 2024, 'target': '600519'}},
        {'id': 'R5', 'op': 'series', 'args': {'company': '600519', 'metrics': ['revenue', 'profit'], 'years': [2021, 2022, 2023, 2024]}},
        {'id': 'R6', 'op': 'threshold_sweep',
         'args': {'metric': 'roe', 'year': 2024, 'op': 'gt', 'thresholds': [5, 10, 15, 20, 25], 'current': 15}},
        {'id': 'R7', 'op': 'dupont_gap', 'args': {'company': '600519', 'base_company': '000858', 'year': 2024}},
        {'id': 'R8', 'op': 'company_compare', 'args': {'companies': ['600519', '000858'], 'metrics': ['roe', 'asset_turnover'],
                                                       'years': [2022, 2023, 2024]}},
    ]}, p)
    names = sorted({p.name(c) for c in p.codes} if hasattr(p, 'codes') else
                   {m['name'] for m in rec['results'][3]['output']['members']})
    return rec['results'], names


def test_every_citable_finding_passes_fact_check_and_recomputes(maotai):
    results, names = maotai
    fs = extract_findings(results, 'CNY')
    assert {f['type'] for f in fs} >= {'contribution', 'peer_gap', 'pair_gap', 'outlier', 'sensitivity', 'persistence'}
    assert recompute_values(fs, results) == []
    cat = build_catalog(results, 'CNY')
    cat.update(findings_catalog(fs, 'CNY'))
    for f in fs:
        chk = verify_fact({'text': f['text'], 'refs': f['refs']}, cat, results, names)
        assert chk['ok'], (f['id'], f['type'], f['text'], chk['errors'])


def test_dupont_contribution_names_main_factor_and_offsets(maotai):
    results, _ = maotai
    c = next(f for f in _types(extract_findings(results, 'CNY'), 'contribution') if f['source'] == 'R1')
    assert _fr(c, 'parts_sum') == _fr(c, 'total') and c['identity_exact']
    assert c['main'] == 'asset_turnover'
    assert set(c['against']) == {'net_profit_margin_parent', 'equity_multiplier'}
    assert _fr(c, 'offset_sum') == _fr(c, 'c_net_profit_margin_parent') + _fr(c, 'c_equity_multiplier')
    assert '贡献最大的是总资产周转率' in c['text'] and '起反向作用' in c['text']


def test_profit_decomposition_states_order_dependence(maotai):
    results, _ = maotai
    c = next(f for f in _types(extract_findings(results, 'CNY'), 'contribution') if f['source'] == 'R2')
    assert c['main'] == 'revenue_effect' and c['against'] == ['margin_effect']
    assert any('换顺序' in x for x in c['limits'])


def test_order_sensitive_dupont_names_the_other_main_factor():
    out = {'company': 'A01', 'name': '甲公司', 'kind': 'dupont', 'year': 2024, 'base_year': 2023, 'available': True,
           'chain_order': ['net_profit_margin_parent', 'asset_turnover', 'equity_multiplier'],
           'delta_roe_fraction': '3', 'order_sensitive': True,
           'contributions_fraction': {'net_profit_margin_parent': '2', 'asset_turnover': '3/2', 'equity_multiplier': '-1/2'},
           'reverse_contributions_fraction': {'net_profit_margin_parent': '1', 'asset_turnover': '5/2', 'equity_multiplier': '-1/2'}}
    c = _types(extract_findings([{'result_id': 'R1', 'op': 'decompose', 'output': out}]), 'contribution')[0]
    assert c['main'] == 'net_profit_margin_parent' and c['order_sensitive']
    assert any('总资产周转率' in x and '顺序敏感' in x for x in c['limits'])


def test_peer_gap_splits_own_peer_and_composition(maotai):
    results, _ = maotai
    g = _types(extract_findings(results, 'CNY'), 'peer_gap')[0]
    assert _fr(g, 'gap_end') - _fr(g, 'gap_start') == _fr(g, 'gap_change')
    assert _fr(g, 'own_change') - _fr(g, 'peer_change') - _fr(g, 'composition_effect') == _fr(g, 'gap_change')
    assert not g['composition_changed'] and g['subtype'] == 'narrowing'
    assert '公司自身变化' in g['text'] and '样本构成' in g['text']


def test_peer_gap_flags_changed_peer_list(maotai):
    results, _ = maotai
    changed = copy.deepcopy(results)
    pp = next(r for r in changed if r['op'] == 'peer_persistence')['output']
    pp['decomposition']['composition_effect'] = _v('1/2')
    pp['rows'][-1]['n_rolling'] -= 1
    g = _types(extract_findings(changed, 'CNY'), 'peer_gap')[0]
    assert g['composition_changed'] and any('同行名单逐年有变化' in x for x in g['limits'])


def test_outlier_is_kept_and_median_without_it_is_recomputable(maotai):
    results, _ = maotai
    fs = extract_findings(results, 'CNY')
    o = _types(fs, 'outlier')[0]
    assert [nm for _, nm, _ in o['outliers']] == ['兰州黄河'] and o['sides'] == ['lo']
    members = next(r for r in results if r['op'] == 'cross_section')['output']['members']
    assert any(m['name'] == '兰州黄河' for m in members)  # 原值仍在结果中
    assert '极端值仍保留在结果中' in o['text'] and _fr(o, 'median_excluding') != _fr(o, 'median')
    # 只作公式输入的成员值不进入可引用清单
    assert not any(k.split(':')[1].startswith('m_') for k in findings_catalog([o]))
    bad = copy.deepcopy([o])
    bad[0]['values']['median_excluding']['fraction'] = '14'
    assert recompute_values(bad, results)


def test_sensitivity_reports_neighbouring_thresholds(maotai):
    results, _ = maotai
    s = _types(extract_findings(results, 'CNY'), 'sensitivity')[0]
    assert s['subtype'] == 'varies' and s['current_index'] == 2
    assert {'t_1', 't_3', 'n_1', 'n_3', 'current_count'} <= set(s['values'])
    assert '相邻门槛下为' in s['text']


def test_robust_wording_requires_a_threshold_sweep(maotai):
    results, _ = maotai
    fs = extract_findings(results, 'CNY')
    cat = build_catalog(results, 'CNY')
    cat.update(findings_catalog(fs, 'CNY'))
    s = _types(fs, 'sensitivity')[0]
    text = '换个门槛结果也一样'
    assert robust_claim_errors(text, ['R4:target.value'], cat)
    assert robust_claim_errors(text, [s['refs'][0]], cat) == []
    assert robust_claim_errors('贵州茅台财务稳健', ['R4:target.value'], cat) == []  # 一般描述不拦


# ---------------- 持续性 ----------------

def test_streak_after_flat_year_is_reported_with_break():
    fs = extract_findings([_series({2021: 10, 2022: 10, 2023: 12, 2024: 14})])
    p = _types(fs, 'persistence')[0]
    assert p['subtype'] == 'streak' and p['periods'] == 2 and p['break'] == {'year': 2022, 'kind': 'flat'}
    assert '连续 2 年上升' in p['text']


def test_streak_already_told_by_turning_point_is_not_repeated():
    fs = extract_findings([_series({2021: 10, 2022: 8, 2023: 9, 2024: 11, 2025: 14})])
    assert _types(fs, 'turning_point') and not _types(fs, 'persistence')


def test_two_endpoints_only_compare_the_ends():
    fs = extract_findings([_series({2021: 10, 2024: 15})])
    p = _types(fs, 'persistence')[0]
    assert p['subtype'] == 'endpoints' and any('只有两个端点' in x for x in p['limits'])
    assert any('缺 2022、2023 年' in x for x in p['limits'])


# ---------------- 反证 ----------------

def _hyp(hid, status, premise=False, **kw):
    return {'id': hid, 'text': f'假设{hid}', 'status': status, 'premise': premise, 'supporting': [],
            'contradicting': kw.get('contradicting', []), 'missing': kw.get('missing', []), 'note': kw.get('note')}


def test_counter_findings_follow_hypothesis_status_and_are_not_citable():
    ev = {'desc': '甲公司营业收入 2021→2024 年下降', 'refs': ['R1:points[0].value']}
    hyps = [_hyp('H1', 'contradicted', premise=True, contradicting=[ev]),
            _hyp('H2', 'insufficient', missing=[{'desc': '同行毛利率中位数', 'reason': '步骤没有执行'}]),
            _hyp('H3', 'supported'), _hyp('H4', 'out_of_scope', note='需要价格数据')]
    fs = extract_findings([_series({2021: 10, 2022: 12, 2023: 15})], hypotheses=hyps)
    cs = _types(fs, 'counter')
    assert [c['subtype'] for c in cs] == ['premise_false', 'evidence_missing', 'out_of_data']
    assert fs[0]['subtype'] == 'premise_false'  # 前提不成立排在最前
    assert all(c['citable'] is False and c['refs'] == [] for c in cs)
    assert cs[0]['evidence_refs'] == ['R1:points[0].value']
    assert '应先纠正前提' in cs[0]['text'] and '步骤没有执行' in cs[1]['text']


# ---------------- 与第一批结论兼容 ----------------

def test_v1_findings_are_reextracted_with_v1_rules():
    r = _series({2021: 10, 2022: 10, 2023: 12, 2024: 14})
    v1 = extract_findings([r], version=FINDINGS_V1)
    assert {f['type'] for f in v1} <= {'turning_point', 'range_extreme', 'divergence'}
    assert '–' in v1[0]['text']  # v1 文本保持原样
    record = {'question': 'q', 'results': [r], 'currency': 'CNY', 'sub_questions': []}
    c = write_conclusion(record, None, ['甲公司'])
    assert c['findings']['version'] == FINDINGS_VERSION and _types(c['findings']['items'], 'persistence')
    old = copy.deepcopy(c)
    old['findings'] = {'version': FINDINGS_V1, 'items': v1}
    old['facts'] = [f for f in old['facts'] if not any(x.startswith('X') for x in f['refs'])]
    assert reverify_conclusion(old, record, ['甲公司']) == []
    assert reverify_conclusion(c, record, ['甲公司']) == []
    unknown = copy.deepcopy(old)
    unknown['findings']['version'] = 'g2-13-findings-v9'
    assert any('未知的发现版本' in e for x in reverify_conclusion(unknown, record, ['甲公司']) for e in x['errors'])


# ---------------- 两公司逐年差距 ----------------

def test_pair_gap_lists_each_year_and_the_change(maotai):
    results, _ = maotai
    g = next(f for f in _types(extract_findings(results, 'CNY'), 'pair_gap') if f['metric'] == 'roe')
    assert (g['name'], g['other']['name']) == ('贵州茅台', '五粮液')
    assert g['subtype'] == 'widening' and g['leader_every_year'] and g['monotonic']
    assert _fr(g, 'gap_change') == _fr(g, 'gap_2024') - _fr(g, 'gap_2022')
    assert '依次为 7.36 个百分点、11.37 个百分点、14.19 个百分点' in g['text'] and '逐年扩大' in g['text']
    # 每家公司的原值只作公式输入
    assert not any(k.split(':')[1][:2] in ('a_', 'b_') for k in findings_catalog([g]))


def test_pair_gap_with_a_change_of_leader_does_not_say_widening(maotai):
    results, _ = maotai
    g = next(f for f in _types(extract_findings(results, 'CNY'), 'pair_gap') if f['metric'] == 'asset_turnover')
    assert g['subtype'] == 'reversed' and g['flip_years'] == [2022]
    assert '扩大' not in g['text'] and '2022 年是五粮液更高' in g['text']


def _compare(rows_by_year: dict[int, tuple[float | None, float | None]]) -> dict:
    by_year = []
    for y, (a, b) in sorted(rows_by_year.items()):
        rows = [{'code': c, 'name': n, 'value': _v(x)} for c, n, x in (('A01', '甲公司', a), ('B01', '乙公司', b))]
        by_year.append({'year': y, 'rows': rows})
    return {'result_id': 'R1', 'op': 'company_compare', 'output': {
        'companies': [{'code': 'A01', 'name': '甲公司'}, {'code': 'B01', 'name': '乙公司'}], 'years': sorted(rows_by_year),
        'metrics': [{'metric_id': 'net_margin', 'zh_name': '销售净利率', 'unit': '%', 'by_year': by_year}]}}


def test_pair_gap_narrowing_and_missing_year():
    r = _compare({2021: (20, 10), 2022: (None, 11), 2023: (18, 12), 2024: (16, 13)})
    g = _types(extract_findings([r]), 'pair_gap')[0]
    assert g['subtype'] == 'narrowing' and g['period']['years'] == [2021, 2023, 2024]
    assert any('缺 2022 年' in x for x in g['limits']) and '缩小 7.00 个百分点' in g['text']
    cat = findings_catalog([g])
    assert verify_fact({'text': g['text'], 'refs': g['refs']}, cat, [r], ['甲公司', '乙公司'])['ok']


def test_single_year_or_equal_latest_gives_no_pair_gap():
    assert not _types(extract_findings([_compare({2024: (20, 10)})]), 'pair_gap')
    assert not _types(extract_findings([_compare({2023: (20, 10), 2024: (12, 12)})]), 'pair_gap')


# ---------------- 列举共用单位 ----------------

def test_enumerated_numbers_share_the_trailing_unit(maotai):
    results, names = maotai
    cat = build_catalog(results, 'CNY')
    refs = [f'R8:metrics[0].by_year[{i}].spread' for i in range(3)]
    ok = '2022、2023、2024 年贵州茅台与五粮液的 ROE 差距分别为 7.36、11.37、14.19 个百分点'
    assert verify_fact({'text': ok, 'refs': refs}, cat, results, names)['ok']
    assert not verify_fact({'text': ok.replace('11.37', '11.47'), 'refs': refs}, cat, results, names)['ok']
    # 量级也随末尾数字：“121.80、118.13 亿元”
    money = '贵州茅台 2023→2024 年营收变化贡献与净利润变化分别为 121.80、118.13 亿元'
    assert verify_fact({'text': money, 'refs': ['R2:revenue_effect', 'R2:profit_change']}, cat, results, names)['ok']
    # 单位不对仍然拒绝：百分比数值写成“个百分点”
    pct = '贵州茅台 2023、2024 年 ROE 为 36.18、38.43 个百分点'
    assert not verify_fact({'text': pct, 'refs': ['R8:metrics[0].by_year[1].rows[0].value',
                                                  'R8:metrics[0].by_year[2].rows[0].value']}, cat, results, names)['ok']
