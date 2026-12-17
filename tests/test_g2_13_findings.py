# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G2-13 A2：拐点、区间高低点与背离（纯函数），以及发现进入结论后的核验与复算。"""
from __future__ import annotations

import copy
from fractions import Fraction

import pytest

from finance_lab.conclusion import reverify_conclusion, verify_fact, write_conclusion
from finance_lab.findings import extract_findings, findings_catalog, recompute_values


def _v(x):
    if x is None:
        return None
    f = Fraction(str(x))
    return {'value': float(f), 'fraction': str(f)}


def _series(values: dict[str, dict[int, float | None]], *, units: dict[str, str] | None = None, rid: str = 'R1') -> dict:
    zh = {'parent_profit': '归母净利润', 'revenue': '营业收入', 'net_margin': '销售净利率', 'operating_cash_flow': '经营活动现金流净额'}
    metrics = []
    for mid, ys in values.items():
        pts = [{'year': y, 'value': _v(v), 'reason': None if v is not None else '缺字段'} for y, v in sorted(ys.items())]
        metrics.append({'metric_id': mid, 'zh_name': zh[mid], 'unit': (units or {}).get(mid, '元'), 'points': pts,
                        'available_n': sum(v is not None for v in ys.values())})
    years = sorted({y for ys in values.values() for y in ys})
    return {'result_id': rid, 'op': 'series', 'output': {'company': 'A01', 'name': '甲公司', 'years': years, 'metrics': metrics}}


def _types(fs, t):
    return [f for f in fs if f['type'] == t]


# ---------------- 拐点 ----------------

def test_peak_then_two_declines_is_a_turning_point_with_exact_values():
    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30, 2024: 18, 2025: 12}})
    tp = _types(extract_findings([r]), 'turning_point')
    assert len(tp) == 1
    f = tp[0]
    assert f['subtype'] == 'peak' and f['period'] == {'start': 2021, 'turn': [2023], 'end': 2025}
    assert f['before_periods'] == 2 and f['after_periods'] == 2 and f['continues_to_end'] and f['latest']
    assert Fraction(f['values']['change_after']['fraction']) == -18
    assert Fraction(f['values']['change_after_pct']['fraction']) == -60
    assert '此后连续 2 年下降' in f['text']
    assert not recompute_values(tp, [r])


def test_monotonic_series_has_no_turning_point_and_extreme_is_marked_as_edge():
    r = _series({'parent_profit': {2021: 10, 2022: 12, 2023: 15, 2024: 19}})
    fs = extract_findings([r])
    assert not _types(fs, 'turning_point')
    high = next(f for f in _types(fs, 'range_extreme') if f['subtype'] == 'high')
    assert high['at_edge'] and any('不是趋势反转' in x for x in high['limits'])


def test_missing_year_breaks_continuity():
    # 2023 年缺值：2021–2022 与 2024–2025 各只有两期，不能拼成“先升后降”
    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: None, 2024: 15, 2025: 12}})
    fs = extract_findings([r])
    assert not _types(fs, 'turning_point')
    assert all(any('缺 2023 年' in x for x in f['limits']) for f in _types(fs, 'range_extreme'))


def test_plateau_is_kept_as_tied_turn_years():
    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 20, 2024: 15}})
    f = _types(extract_findings([r]), 'turning_point')[0]
    assert f['period']['turn'] == [2022, 2023]
    assert any('并列' in x for x in f['limits'])


def test_single_period_reversal_is_flagged_and_sign_crossing_drops_rate():
    r = _series({'parent_profit': {2021: 5, 2022: 8, 2023: 9, 2024: -3}})
    f = _types(extract_findings([r]), 'turning_point')[0]
    assert f['after_periods'] == 1
    assert any('只有一期' in x for x in f['limits'])
    assert 'change_after_pct' not in f['values'] and any('正负不同' in x for x in f['limits'])


def test_ratio_metric_gets_points_change_not_rate():
    r = _series({'net_margin': {2021: 10, 2022: 12, 2023: 9}}, units={'net_margin': '%'})
    f = _types(extract_findings([r]), 'turning_point')[0]
    assert 'change_after_pct' not in f['values']
    assert f['values']['change_after']['unit'] == 'percentage_point'


# ---------------- 背离 ----------------

def test_divergence_holds_only_for_opposite_moves_in_the_same_year_pair():
    r = _series({'revenue': {2022: 100, 2023: 120, 2024: 130},
                 'parent_profit': {2022: 10, 2023: 8, 2024: 9}})
    dv = _types(extract_findings([r]), 'divergence')
    assert [(d['period']['start'], d['period']['end']) for d in dv] == [(2022, 2023)]  # 2023→2024 同向，不算
    d = dv[0]
    assert d['direction'] == {'a': 'up', 'b': 'down'}
    assert Fraction(d['values']['a_change']['fraction']) == 20 and Fraction(d['values']['b_change']['fraction']) == -2


def test_divergence_needs_both_years_for_both_metrics():
    r = _series({'revenue': {2022: 100, 2023: 120}, 'parent_profit': {2022: None, 2023: 8}})
    assert not _types(extract_findings([r]), 'divergence')


def test_profit_amount_and_margin_are_compared_as_different_metrics():
    r = _series({'parent_profit': {2022: 10, 2023: 12}, 'net_margin': {2022: 10, 2023: 9}}, units={'net_margin': '%'})
    d = _types(extract_findings([r]), 'divergence')
    assert len(d) == 1 and d[0]['label'] == '利润金额与利润率反向变化'


# ---------------- 进入结论：核验与复算 ----------------

def test_findings_pass_fact_check_and_replay_detects_tampering():
    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30, 2024: 18, 2025: 12}})
    record = {'question': '甲公司利润从什么时候开始下滑', 'results': [r], 'currency': 'CNY', 'sub_questions': []}
    c = write_conclusion(record, None, ['甲公司'])
    assert c['findings']['items'] and c['facts'][0].get('finding') == 'X1'
    cat = findings_catalog(c['findings']['items'])
    assert verify_fact(c['facts'][0], cat, [r], ['甲公司'])['ok']
    assert reverify_conclusion(c, record, ['甲公司']) == []
    bad = copy.deepcopy(record)
    bad['results'][0]['output']['metrics'][0]['points'][2]['value'] = _v(31)
    errs = reverify_conclusion(c, bad, ['甲公司'])
    assert any(e['id'] == 'FINDINGS' for e in errs)


def test_old_conclusions_without_findings_still_reverify():
    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30}})
    record = {'question': 'q', 'results': [r], 'currency': 'CNY', 'sub_questions': []}
    c = write_conclusion(record, None, ['甲公司'])
    old = {k: v for k, v in c.items() if k != 'findings'}
    old['facts'] = [f for f in old['facts'] if not any(x.startswith('X') for x in f['refs'])]
    assert reverify_conclusion(old, record, ['甲公司']) == []


# ---------------- 真实样本：首批固定例子 ----------------

@pytest.fixture(scope='module')
def tesla():
    from finance_lab.ops.engine import run_program
    from finance_lab.ops.panel import Panel
    from finance_lab.samples import load_sample

    blob, _, meta = load_sample('us_sic3711')
    p = Panel.from_blob(blob, meta)
    return run_program({'steps': [{'id': 'R1', 'op': 'series',
                                   'args': {'company': 'TSLA', 'metrics': ['parent_profit'], 'years': p.years}}]}, p)


def test_tesla_profit_peaks_in_2023_then_falls_two_years(tesla):
    fs = extract_findings(tesla['results'], 'USD')
    f = fs[0]
    assert f['type'] == 'turning_point' and f['period']['turn'] == [2023] and f['after_periods'] == 2
    assert f['continues_to_end'] and '149.97 亿美元' in f['text'] and '37.94 亿美元' in f['text']
    assert not recompute_values(fs, tesla['results'])


def test_recompute_does_not_depend_on_stored_key_order():
    import json

    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30, 2024: 18, 2025: 12}})
    fs = extract_findings([r])
    shuffled = json.loads(json.dumps(fs, sort_keys=True))
    assert recompute_values(shuffled, [r]) == []


def test_research_export_with_findings_replays(tmp_path):
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app
    from finance_lab.research_store import verify_research_bundle

    with TestClient(create_app(tmp_path / 't.duckdb')) as c:
        c.get('/api/v1/workspace', params={'sample': 'us_sic3711'})
        rec = c.post('/api/v1/research/start', json={'sample': 'us_sic3711', 'question': '特斯拉的利润从什么时候开始下滑',
                                                      'engine': 'rule', 'mode': 'auto'}).json()
        assert rec['conclusion']['findings']['items']
        assert any(r.startswith('X') for f in rec['conclusion']['facts'] for r in f['refs'])
        rep = verify_research_bundle(c.get(f'/api/v1/research/{rec["run_id"]}/export.zip').content)
        assert rep['ok'], rep.get('mismatches')


def test_plain_accepted_earlier_is_rechecked_when_a_fact_id_is_rewritten():
    """改写轮沿用编号改写事实后，先前通过的大白话若引用旧数字，必须在保存前剔除，保存与复算一致。"""
    import json

    class Fake:
        def __init__(self, responses):
            self.responses = list(responses)

        def complete_json(self, system, payload, *, prompt_version, timeout_s=None):
            return {'parsed': self.responses.pop(0), 'meta': {'model': 'fake', 'latency_ms': 1, 'raw_text': '{}'}}

    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30}})
    p = 'R1:metrics[0].points'
    first = {'facts': [{'id': 'F1', 'text': '甲公司 2021 年归母净利润为 10.00 元。', 'refs': [f'{p}[0].value']},
                       {'id': 'F2', 'text': '甲公司 2023 年归母净利润为 99 元。', 'refs': [f'{p}[2].value']}],
             'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'plain': {'text': '2021 年只有 10.00 元。', 'based_on': ['F1']}}]}
    second = {'facts': [{'id': 'F1', 'text': '甲公司 2023 年归母净利润为 30.00 元。', 'refs': [f'{p}[2].value']}],
              'answers': [{'sub_question': 'Q1', 'facts': ['F1']}]}
    record = {'question': 'q', 'results': [r], 'currency': 'CNY', 'sub_questions': [{'id': 'Q1', 'text': 'x'}]}
    stale = {'text': '2021 年归母净利润只有 10.00 元。', 'based_on': ['F1']}  # 单独写总述时引用旧数字同样被拒
    fresh = {'text': '2023 年归母净利润为 30.00 元。', 'based_on': ['F1']}
    c = write_conclusion(record, Fake([first, second, stale, fresh]), ['甲公司'])
    assert c['takeaway'] == fresh and c['takeaway_writer']['calls'] == 2
    assert c['source'] == 'model'
    assert 'Q1' not in c['plain']  # 依据的 F1 已被改写成 2023 年，原大白话里的 2021 年数字不再成立
    assert reverify_conclusion(json.loads(json.dumps(c, sort_keys=True)), record, ['甲公司']) == []
