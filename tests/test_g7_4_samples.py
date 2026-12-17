# free signals: https://194-242-56-10.sslip.io/m/gh
"""G7-4：六类固定样例。首段直接回答所问，页面、图表、报告与复算包的数值一致，改错一个数字会被发现。"""
from __future__ import annotations

import copy
import io
import json
import re
import zipfile

import pytest

from finance_lab.conclusion import build_catalog, report_catalog, reverify_conclusion, verify_fact
from finance_lab.intent import RuleIntentBackend
from finance_lab.ops.panel import Panel
from finance_lab.ops.quick_record import build_ops_file, quick_answer, verify_ops_file
from finance_lab.replay import verify_bundle
from tests.g3_baseline import environment
from tests.test_g2_13_export import _quick

CASES = {
    'rank': ('c15', '2024年贵州茅台的资产负债率在同业中排第几', ['贵州茅台', '2024 年', '19.04%', '同业中位数', '第 7 位']),
    'screen': ('c15', '2024年毛利率大于60%且资产负债率小于30%的公司有哪些', ['2024 年', '7 家满足', '贵州茅台']),
    'trend': ('c15', '贵州茅台2021到2024年毛利率走势', ['贵州茅台毛利率', '2021–2023 年', '个百分点']),
    'dupont': ('c15', '贵州茅台2024年ROE变化做杜邦分解', ['贵州茅台 ROE', '2023 年', '2024 年', '总资产周转率 2.42 个百分点']),
    'group': ('c15', '2023年净利率大于20%的公司，次年净利率更容易上升吗', ['2023 年按销售净利率分组', '15 家中有 5 家上升', '21 家中有 11 家上升']),
    'deep': ('us_sic3711', '福特2021到2025年现金转换周期为什么变长', ['福特', '现金转换周期', '2021 年的 -5.9 天', '2025 年的 8.7 天']),
}


@pytest.fixture(scope='module')
def runs():
    out = {}
    with environment() as env:
        for key, (sample, question, _) in CASES.items():
            r = env.client.post('/api/v1/research/start', json={'sample': sample, 'question': question, 'mode': 'auto', 'engine': 'rule'})
            rec = r.json()
            if rec['status'] == 'awaiting_confirmation':
                rec = env.client.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision']}).json()
            assert rec['status'] == 'done', rec
            base = f"/api/v1/research/{rec['run_id']}"
            out[key] = rec, env.client.get(base + '/report.md').text, env.client.get(base + '/export.zip').content
    return out


@pytest.mark.parametrize('key', CASES)
def test_first_paragraph_answers_the_question(runs, key: str) -> None:
    lead = next(b for b in runs[key][0]['conclusion']['blocks']['items'] if b['type'] == 'answer')
    assert all(part in lead['text'] for part in CASES[key][2]), lead['text']


@pytest.mark.parametrize('key', CASES)
def test_page_figures_report_and_bundle_agree(runs, key: str, tmp_path) -> None:
    rec, report, blob = runs[key]
    concl = rec['conclusion']
    full = build_catalog(rec['results'], rec.get('currency') or 'CNY')
    cat = report_catalog(full, {x for f in concl['facts'] for x in f['refs']})
    for b in concl['blocks']['items']:  # 页面正文逐字出现在报告里
        if b['type'] in ('answer', 'paragraph'):
            assert b['text'] in report
        if b['type'] == 'figure':  # 图所用结果的数值与报告表格同源
            shown = [e for k, e in cat.items() if k.startswith(b['result'] + ':') and (not b.get('metric') or b['metric'] in e['metrics'])]
            assert shown and f'| {shown[0]["display"]} |' in report
    for f in concl['facts']:
        assert f['text'] in report
        for ref, display in f['values'].items():
            assert ref.startswith('X') or cat[ref]['display'] == display
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        assert zf.read('report.md').decode() == report
        assert json.loads(zf.read('research.json'))['conclusion']['facts'] == concl['facts']
    path = tmp_path / 'b.zip'
    path.write_bytes(blob)
    assert verify_bundle(path)['ok']


@pytest.mark.parametrize('key', CASES)
def test_one_wrong_number_blocks_it_and_what_depends_on_it(runs, key: str) -> None:
    rec = runs[key][0]
    names = sorted({n for e in build_catalog(rec['results'], rec.get('currency') or 'CNY').values() for n in e['names']}, key=len, reverse=True)
    concl = {k: v for k, v in rec['conclusion'].items() if k != 'blocks'}
    assert reverify_conclusion(concl, rec, names) == []
    bad = copy.deepcopy(concl)
    fact = next(f for f in bad['facts'] if not f.get('finding'))
    num = re.search(r'\d+(?:\.\d+)?(?=%| 天| 家| 个百分点)', fact['text'])
    fact['text'] = fact['text'][:num.start()] + str(float(num.group()) + 7) + fact['text'][num.end():]
    failed = {e['id'] for e in reverify_conclusion(bad, rec, names)}
    dependants = {i['id'] for i in bad['interpretations'] if fact['id'] in i['based_on']}
    assert fact['id'] in failed and dependants <= failed
    assert not failed & {f['id'] for f in bad['facts'] if f is not fact}  # 其他独立事实仍然可读


def test_event_wording_must_match_the_counted_event(runs) -> None:
    rec = runs['group'][0]
    cat = build_catalog(rec['results'], 'CNY')
    fact = next(f for f in rec['conclusion']['facts'] if '15 家' in f['text'])
    assert verify_fact(fact, cat, rec['results'], [])['ok']
    wrong = {**fact, 'text': fact['text'].replace('上升', '下降')}
    assert any('变化措辞' in e for e in verify_fact(wrong, cat, rec['results'], [])['errors'])


def _parse(question: str) -> dict:
    ctx = {'sample': 'c15', 'industries': ['酒、饮料和精制茶制造业'], 'years': [2021, 2022, 2023, 2024]}
    return RuleIntentBackend().parse(question, ctx)


@pytest.mark.parametrize('question,group,outcome', [
    ('2023年净利率大于20%的公司，次年净利率更容易上升吗', ('net_margin', 'gt', 20), ('net_margin', 'increase')),
    ('2023年酒业里，净利率大于20%的公司，次年净利率更容易上升吗', ('net_margin', 'gt', 20), ('net_margin', 'increase')),
    ('2023年净利率低于5%的公司，次年ROA更容易上升吗', ('net_margin', 'lt', 5), ('roa', 'increase')),
    ('2023年ROA大于10%的公司次年净利率更容易下降吗', ('roa', 'gt', 10), ('net_margin', 'decrease')),
    ('2023年应收增速高于营收增速的公司，次年ROA更容易下降吗', ('ar_minus_revenue_growth_pp', 'gt', 0), ('roa', 'decrease')),
])
def test_stated_grouping_condition_is_used(question: str, group: tuple, outcome: tuple) -> None:
    """B-39：写明的净利率、ROA 条件曾被换成默认的应收增速差。"""
    plan = _parse(question)['plan']
    assert (plan['group_by']['metric'], plan['group_by']['op'], plan['group_by']['threshold_pp']) == group
    assert (plan['outcome']['metric'], plan['outcome']['event']) == outcome


@pytest.mark.parametrize('question', [
    '2023年营业收入大于100亿的公司次年ROA更容易下降吗',
    '2023年净利率大于20%的公司，次年营业收入更容易增长吗',
    '2023年规模大的公司次年ROA更容易下降吗',
])
def test_unsupported_condition_or_outcome_asks_instead_of_guessing(question: str) -> None:
    out = _parse(question)
    assert out['status'] == 'clarify' and not out.get('plan')


def test_old_group_wording_still_replays_but_edits_are_caught(tmp_path) -> None:
    """G7-4 改过分组比较的文案：旧包里的快速回答仍可复核，改动一个数字仍会被发现。"""
    _, c, blob, meta = _quick(tmp_path, '2023年净利率大于20%的公司，次年净利率更容易上升吗')
    ex = c['execution']
    plans = [{'plan_id': ex['e1']['plan_id'], 'params': ex['plan']}]
    results = [{'result_id': ex['e1']['result_id'], 'plan_id': ex['e1']['plan_id'], 'exclude_codes': [], 'result': ex['result']}]
    ops = build_ops_file(plans, results, blob, meta, 'general')
    entry = ops['entries'][0]
    assert '5 家上升' in json.dumps(entry['answer'], ensure_ascii=False)
    entry['answer'] = quick_answer(entry, Panel.from_blob(blob, meta), 'CNY', old_text=True)
    assert '发生该事件' in json.dumps(entry['answer'], ensure_ascii=False)
    assert verify_ops_file(ops, plans, results, blob, meta)[0] == []
    fact = entry['answer']['facts'][0]
    fact['text'] = fact['text'].replace('15 家', '16 家')
    assert [m['field'] for m in verify_ops_file(ops, plans, results, blob, meta)[0]] == ['answer']


@pytest.mark.parametrize('sample,question,parts,notes', [
    ('us_sic3711', '通用汽车2024年毛利率在同业中排第几', ['通用汽车（General Motors） 2024 年毛利率缺少数据，无法排名', '7 家同业中位数为 17.86%'], ['target_missing']),
    ('c15', '2023年净利率大于95%的公司，次年净利率更容易上升吗', ['没有公司符合条件', '其余 36 家中有 16 家上升'], ['small_sample']),
    ('c15', '2023年净利率大于95%的公司，次年净利率降得更多吗', ['没有公司符合条件', '其余 36 家平均变化'], ['small_sample']),
    ('c15', '2023年净利率大于50%的公司，次年净利率更容易上升吗', ['符合条件的 1 家中有 0 家上升'], ['small_sample', 'inconclusive']),
    ('us_sic3711', '2021到2025年通用汽车毛利率走势', ['通用汽车', '2021 年毛利率为 20.83%'], ['single_point']),
])
def test_boundary_samples_say_what_is_missing(sample: str, question: str, parts: list[str], notes: list[str]) -> None:
    with environment() as env:
        rec = env.client.post('/api/v1/research/start', json={'sample': sample, 'question': question, 'mode': 'auto', 'engine': 'rule'}).json()
        if rec['status'] == 'awaiting_confirmation':
            rec = env.client.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision']}).json()
    lead = next(b['text'] for b in rec['conclusion']['blocks']['items'] if b['type'] == 'answer')
    assert all(p in lead for p in parts), lead
    assert set(notes) <= {x['code'] for x in rec['limitations']}


def test_tied_companies_share_the_rank() -> None:
    from fractions import Fraction

    from finance_lab.ops import run_program
    from finance_lab.samples import load_sample

    blob, _, meta = load_sample('c15')
    lines = blob.decode('utf-8-sig').splitlines()
    i_code, i_name = lines[0].split(',').index('code'), lines[0].split(',').index('name')
    twin = [x.split(',') for x in lines[1:] if x.split(',')[i_code] == '600519']
    for x in twin:
        x[i_code], x[i_name] = '699999', '并列测试公司'
    raw = '\n'.join(lines + [','.join(x) for x in twin]).encode()
    out = run_program({'steps': [
        {'id': 'R1', 'op': 'peer_set', 'args': {'year': 2024, 'industry': '酒、饮料和精制茶制造业'}},
        {'id': 'R2', 'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'peers': {'ref': 'R1'}, 'target': '600519'}}]}, Panel.from_blob(raw, meta))
    mem = {m['code']: m for m in out['results'][1]['output']['members']}
    assert mem['600519']['rank'] == mem['699999']['rank'] and Fraction(mem['600519']['value']['fraction']) == Fraction(mem['699999']['value']['fraction'])
