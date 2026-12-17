"""G2-3：多公司同口径对比与三个研究专题。

手算样例（合成样本，营收均为 100，毛利率 = 100 − 营业成本）：

| 公司 | 2021 | 2022 | 2023 | 2024 |
|---|---|---|---|---|
| 青松电子（目标） | 40 | 42 | 45 | 44 |
| 红杉材料 | 30 | 31 | 33 | 32 |
| 白桦机械 | 20 | 22 | 21 | 24 |
| 黑石能源 | — | 50 | 10 | 60 |

- 固定样本（每年都有数据、不含目标）= 红杉、白桦：中位数 2021 年 25，2024 年 28。
- 逐年样本：2021 年 {30, 20} → 25；2024 年 {32, 24, 60} → 32。
- 自身变化 44−40 = 4；同行整体变化 28−25 = 3；样本构成变化 (32−28)−(25−25) = 4；
  差距变化 (44−32)−(40−25) = −3 = 4 − 3 − 4。

青松电子净利润 / 经营现金流：2021 10/12，2022 15/9，2023 16/−2，2024 8/10；
应收 2021 20 → 2022 30（增速 50% 快于营收 0%）。
"""
from __future__ import annotations

import csv
import io
import json
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from finance_lab.conclusion import build_catalog, rule_draft, verify_fact, verify_interpretation
from finance_lab.ops import OPS_VERSION, OpsValidationError, Panel, run_program
from finance_lab.ops.engine import replay_program
from finance_lab.research import company_names, summarize_result
from finance_lab.topics import detect_topic

IND = '测试行业'
GM = {
    ('600001', '青松电子'): {2021: 40, 2022: 42, 2023: 45, 2024: 44},
    ('600002', '红杉材料'): {2021: 30, 2022: 31, 2023: 33, 2024: 32},
    ('600003', '白桦机械'): {2021: 20, 2022: 22, 2023: 21, 2024: 24},
    ('600004', '黑石能源'): {2022: 50, 2023: 10, 2024: 60},
}
CASH = {2021: (10, 12, 20, 10), 2022: (15, 9, 30, 10), 2023: (16, -2, 30, 12), 2024: (8, 10, 28, 12)}  # 净利润、经营现金流、应收、存货
LOW_BASE = {2021: -1, 2022: 5, 2023: 6, 2024: 6}  # 白桦机械净利润：2022 年上年为负 → 低基数


def _blob() -> bytes:
    cols = ['code', 'name', 'industry', 'year', 'ar', 'inventory', 'assets', 'total_equity', 'parent_equity',
            'revenue', 'cost_of_revenue', 'profit', 'parent_profit', 'operating_cash_flow']
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for (code, name), ys in GM.items():
        for y, gm in ys.items():
            if code == '600001':
                p, ocf, ar, inv = CASH[y]
            else:
                p = LOW_BASE[y] if code == '600003' else 5
                ocf, ar, inv = 6, 10, 10
            w.writerow([code, name, IND, y, ar, inv, 200, 100, 100, 100, 100 - gm, p, p, ocf])
    return buf.getvalue().encode('utf-8')


@pytest.fixture(scope='module')
def panel() -> Panel:
    return Panel.from_blob(_blob(), {'periods': {
        '600001': {'2024': {'period_end': '2024-12-31'}}, '600002': {'2024': {'period_end': '2024-06-30'}}}})


def _run(panel: Panel, *steps: dict) -> dict:
    return run_program({'steps': [{'id': f'R{i + 1}', **s} for i, s in enumerate(steps)]}, panel)


def F(x: dict | None) -> Fraction | None:
    return None if x is None else Fraction(x['fraction'])


# ---------------- 多公司对比 ----------------

def test_company_compare_hand_values(panel: Panel) -> None:
    r = _run(panel, {'op': 'company_compare', 'args': {'companies': ['600001', '600002', '600004'],
                                                        'metrics': ['gross_margin_pct'], 'years': [2021, 2024]}})['results'][0]
    m = r['output']['metrics'][0]
    y21, y24 = m['by_year']
    assert [(x['code'], F(x['value'])) for x in y24['rows']] == [('600004', 60), ('600001', 44), ('600002', 32)]
    assert y24['highest']['code'] == '600004' and y24['lowest']['code'] == '600002' and F(y24['spread']) == 28
    assert [x['code'] for x in y21['missing']] == ['600004'] and F(y21['spread']) == 10
    codes = [s['code'] for s in r['signals']]
    assert 'target_missing' in codes
    assert 'fiscal_misaligned' in codes  # 2024 年期末相差 184 天
    assert r['output']['periods']['2024'] == {'600001': '2024-12-31', '600002': '2024-06-30'}


@pytest.mark.parametrize('companies, msg', [(['600001'], '2–5'), (['600001', '600001'], '不重复'),
                                            (['600001', 'XXXX'], '不在当前数据集')])
def test_company_compare_validation(panel: Panel, companies: list[str], msg: str) -> None:
    with pytest.raises(OpsValidationError, match=msg):
        _run(panel, {'op': 'company_compare', 'args': {'companies': companies, 'metrics': ['gross_margin_pct'], 'years': [2024]}})


# ---------------- 专题一：利润与现金流 ----------------

def test_cash_quality_hand_values(panel: Panel) -> None:
    r = _run(panel, {'op': 'cash_quality', 'args': {'company': '600001', 'start_year': 2021, 'end_year': 2024}})['results'][0]
    o = r['output']
    rows = {x['year']: x for x in o['rows']}
    assert o['divergence_years'] == [2022, 2023]
    assert rows[2022]['flags'] == ['ocf_below_profit', 'profit_up_cash_down'] and F(rows[2022]['ocf_minus_profit']) == -6
    assert rows[2023]['flags'] == ['negative_ocf', 'profit_up_cash_down']
    assert rows[2021]['flags'] == ['ocf_covers_profit'] and F(rows[2021]['ocf_to_profit']) == Fraction(12, 10)
    assert F(rows[2022]['ar_growth_pct']) == 50 and F(rows[2022]['revenue_growth_pct']) == 0
    assert [e['code'] for e in rows[2022]['explanations']] == ['receivables', 'other']
    assert '快于营收' in rows[2022]['explanations'][0]['text']
    assert [e['code'] for e in rows[2023]['explanations']] == ['inventory', 'other']
    cum = o['cumulative']
    assert F(cum['profit']) == 49 and F(cum['operating_cash_flow']) == 29 and F(cum['ocf_to_profit']) == Fraction(29, 49)
    assert o['pending_materials'] and o['low_base_years'] == []
    low = _run(panel, {'op': 'cash_quality', 'args': {'company': '600003', 'start_year': 2021, 'end_year': 2024}})['results'][0]
    assert low['output']['low_base_years'] == [2022] and any(s['code'] == 'low_base' for s in low['signals'])


def test_cash_quality_not_for_banks(panel: Panel) -> None:
    with pytest.raises(OpsValidationError, match='银行'):
        run_program({'steps': [{'id': 'R1', 'op': 'cash_quality', 'args': {'company': '600001', 'start_year': 2021, 'end_year': 2024}}]},
                    panel, template='bank')


# ---------------- 专题三：相对同行的持续性 ----------------

def test_peer_persistence_decomposition_adds_up(panel: Panel) -> None:
    r = _run(panel, {'op': 'peer_persistence', 'args': {'company': '600001', 'metric': 'gross_margin_pct',
                                                         'start_year': 2021, 'end_year': 2024}})['results'][0]
    o = r['output']
    assert [x['code'] for x in o['fixed_members']] == ['600002', '600003']
    rows = {x['year']: x for x in o['rows']}
    assert F(rows[2021]['median_rolling']) == 25 and F(rows[2024]['median_rolling']) == 32
    assert F(rows[2021]['median_fixed']) == 25 and F(rows[2024]['median_fixed']) == 28
    assert F(rows[2023]['median_rolling']) == 21 and rows[2024]['n_rolling'] == 3 and rows[2021]['n_rolling'] == 2
    d = o['decomposition']
    assert (F(d['own_change']), F(d['peer_change']), F(d['composition_effect']), F(d['gap_change'])) == (4, 3, 4, -3)
    assert d['identity_exact'] is True
    assert o['persistence'] == {'years_judged': 4, 'years_ahead': 4, 'pattern': 'every_year_ahead'}
    codes = [s['code'] for s in r['signals']]
    assert 'sample_changed' in codes and 'small_sample' in codes


def test_new_ops_replay_and_old_versions_reject(panel: Panel) -> None:
    blob = _blob()
    p = Panel.from_blob(blob)
    rec = _run(p, {'op': 'company_compare', 'args': {'companies': ['600001', '600002'], 'metrics': ['gross_margin_pct'], 'years': [2024]}},
               {'op': 'cash_quality', 'args': {'company': '600001', 'start_year': 2021, 'end_year': 2024}},
               {'op': 'peer_persistence', 'args': {'company': '600001', 'metric': 'gross_margin_pct', 'start_year': 2021, 'end_year': 2024}})
    assert rec['ops_version'] == OPS_VERSION
    assert replay_program(rec, blob)['ok']
    with pytest.raises(OpsValidationError, match='不存在'):
        run_program(rec['program'], p, version='g1c-ops-v2')


# ---------------- 结论：程序生成的事实全部通过核对 ----------------

def test_rule_conclusions_verify(panel: Panel) -> None:
    rec = _run(panel, {'op': 'company_compare', 'args': {'companies': ['600001', '600002'], 'metrics': ['gross_margin_pct'], 'years': [2021, 2024]}},
               {'op': 'cash_quality', 'args': {'company': '600001', 'start_year': 2021, 'end_year': 2024}},
               {'op': 'peer_persistence', 'args': {'company': '600001', 'metric': 'gross_margin_pct', 'start_year': 2021, 'end_year': 2024}})
    cat = build_catalog(rec['results'], 'CNY')
    d = rule_draft({'results': rec['results']}, cat)
    names = company_names(panel)
    ok = {}
    for f in d['facts']:
        v = verify_fact(f, cat, rec['results'], names)
        assert v['ok'], (f['text'], v['errors'])
        ok[f['id']] = f
    for i in d['interpretations']:
        assert verify_interpretation(i, ok, cat, names)['ok'], i['text']
    text = ' '.join(f['text'] for f in d['facts']) + ' '.join(i['text'] for i in d['interpretations'])
    assert '2022 年净利润 15 元，经营现金流 9 元，经营现金流低于净利润 6 元' in text
    assert '2023 年净利润 16 元，经营现金流 -2 元，经营现金流低于净利润 18 元' in text  # 现金流为负：按“低于利润”写
    assert '公司自身变化 4.00 个百分点' in text and '样本构成变化的影响 4.00 个百分点' in text
    assert '利润没有完全变成现金' in text
    lines = [l for r in rec['results'] for l in summarize_result(r, 'CNY')]
    assert any('待查资料' in l for l in lines) and any('可能的解释' in l for l in lines)


def test_wrong_claims_rejected(panel: Panel) -> None:
    rec = _run(panel, {'op': 'peer_persistence', 'args': {'company': '600001', 'metric': 'gross_margin_pct', 'start_year': 2021, 'end_year': 2024}})
    cat = build_catalog(rec['results'], 'CNY')
    names = company_names(panel)
    refs = ['R1:decomposition.own_change', 'R1:decomposition.peer_change']
    good = {'text': '青松电子的毛利率 2021→2024 年自身变化 4.00 个百分点。', 'refs': refs}
    assert verify_fact(good, cat, rec['results'], names)['ok']
    for bad in ('青松电子的毛利率 2021→2024 年自身变化 3.00 个百分点。',     # 数值不对
                '红杉材料的毛利率 2021→2024 年自身变化 4.00 个百分点。',     # 公司不对
                '青松电子的毛利率 2021→2024 年自身变化 4.00%。'):           # 单位不对
        assert not verify_fact({'text': bad, 'refs': refs}, cat, rec['results'], names)['ok'], bad


# ---------------- 规则通道识别 ----------------

@pytest.mark.parametrize('q, topic, status, ops', [
    ('青松电子和红杉材料谁的毛利率更高？', 'company_compare', 'plan', ['company_compare', 'company_compare']),
    ('青松电子和红杉材料2024年谁的毛利率更高', 'company_compare', 'plan', ['company_compare', 'company_compare']),
    ('青松电子、红杉材料、白桦机械近三年毛利率对比', 'company_compare', 'plan', ['company_compare']),
    ('青松电子和红杉材料比较一下', 'company_compare', 'clarify', None),
    ('青松电子利润增长，钱收回来了吗', 'cash_quality', 'plan', ['cash_quality', 'series', 'cross_section']),
    ('青松电子2024年ROE上升靠什么', 'roe_drivers', 'plan', ['decompose', 'series', 'decompose', 'decompose']),
    ('青松电子比同行强在哪里，能持续吗', 'peer_edge', 'plan', ['peer_persistence'] * 3),
    ('钱收回来了吗', 'cash_quality', 'clarify', None),
])
def test_detect_topic(panel: Panel, q: str, topic: str, status: str, ops: list[str] | None) -> None:
    t = detect_topic(q, panel, 'general')
    assert t is not None and t['topic'] == topic and t['status'] == status, t
    if ops is not None:
        assert [s['op'] for s in t['plan']['steps']] == ops


def test_detect_topic_defaults_are_visible_and_never_industry_rank(panel: Panel) -> None:
    t = detect_topic('青松电子和红杉材料谁的毛利率更高？', panel, 'general')
    assert t['plan']['defaults_used'] == ['未指定年份，默认比较 2024 年（所选公司都有数据的最近一年）']
    assert all(s['op'] == 'company_compare' and s['args']['companies'] == ['600001', '600002'] for s in t['plan']['steps'])
    assert detect_topic('青松电子2024年毛利率是多少', panel, 'general') is None
    assert detect_topic('青松电子利润增长，钱收回来了吗', panel, 'bank')['status'] == 'reject'
    t = detect_topic('青松电子和红杉材料2030年谁的毛利率更高', panel, 'general')
    assert t['status'] == 'missing_data' and '2030' in t['reason']


# ---------------- 研究引擎：规则模式端到端 ----------------

def _engine(panel: Panel, client: Any = None):
    from finance_lab.research import ResearchEngine

    return ResearchEngine(panel, template='general', currency='CNY', client=client)


@pytest.mark.parametrize('q', ['青松电子和红杉材料谁的毛利率更高？', '青松电子利润增长，钱收回来了吗',
                               '青松电子比同行强在哪里，能持续吗', '青松电子2024年ROE上升靠什么'])
def test_rule_research_end_to_end(panel: Panel, q: str) -> None:
    eng = _engine(panel)
    rec = eng.new_record(q, 'synthetic', 'auto', None)
    rec['dataset'] = panel.dataset_sha256
    eng.plan(rec, {})
    assert rec['status'] == 'awaiting_confirmation' and rec['understanding']['source'] == 'rule_topic'
    eng.confirm(rec)
    assert rec['status'] == 'done', rec.get('understanding')
    concl = rec['conclusion']
    assert concl['facts'] and not concl['dropped'], concl['dropped']
    assert rec['usage']['model_calls'] == 0


class _FailingPlanner:
    """模型给出不合法的计划：模型请求里带着专题提示；重试仍失败则停止。"""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def complete_json(self, system: str, payload: dict, **kw: Any) -> dict:
        self.payloads.append(payload)
        return {'parsed': {'status': 'plan', 'intent': 'x', 'steps': [{'op': 'nope', 'args': {}, 'reason': 'r'}]},
                'meta': {'raw_text': '{}', 'model': 'fake'}}


def test_model_mode_gets_topic_hint_and_stops_after_retry(panel: Panel) -> None:
    """模型计划不合法：带逐条原因重试一次，仍失败则停止并说明，不改用专题规则（B4-R4）。"""
    fake = _FailingPlanner()
    eng = _engine(panel, client=fake)
    rec = eng.new_record('青松电子利润增长，钱收回来了吗', 'synthetic', 'auto', None)
    eng.plan(rec, {})
    assert fake.payloads and fake.payloads[0]['topic_hint']['topic'] == 'cash_quality'
    assert fake.payloads[0]['topic_hint']['suggested_steps'][0]['op'] == 'cash_quality'
    assert len(fake.payloads) == 2 and fake.payloads[1]['validation_feedback']
    assert rec['status'] == 'failed' and not rec['pending'] and rec['understanding']['source'] == 'model'


def test_cash_falls_but_still_covers_profit_is_not_called_uncollected() -> None:
    """利润增加、现金流减少但仍高于利润（如比亚迪 2024 年）：只说反向变化，不说“利润没有变成现金”。"""
    rows = 'code,name,industry,year,revenue,profit,operating_cash_flow\n' + \
           '600001,青松电子,测试行业,2023,100,10,50\n600001,青松电子,测试行业,2024,100,12,40\n'
    p = Panel.from_blob(rows.encode('utf-8'))
    rec = _run(p, {'op': 'cash_quality', 'args': {'company': '600001', 'start_year': 2023, 'end_year': 2024}})
    assert rec['results'][0]['output']['rows'][1]['flags'] == ['ocf_covers_profit', 'profit_up_cash_down']
    cat = build_catalog(rec['results'], 'CNY')
    d = rule_draft({'results': rec['results']}, cat)
    text = ' '.join(i['text'] for i in d['interpretations'])
    assert '没有完全变成现金' not in text and '仍不低于净利润' in text
    assert any('比上年减少 10 元' in f['text'] for f in d['facts'])
