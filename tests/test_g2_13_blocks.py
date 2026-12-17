# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-13 A3：由已核对结论排出的内容块（纯函数），以及进入结论后的复算核对。"""
from __future__ import annotations

import copy
from fractions import Fraction

from finance_lab.blocks import BLOCKS_VERSION, compose_blocks, verify_blocks
from finance_lab.conclusion import reverify_conclusion, write_conclusion


def _v(x):
    f = Fraction(str(x))
    return {'value': float(f), 'fraction': str(f)}


def _series(values: dict[str, dict[int, float]], rid: str = 'R1') -> dict:
    zh = {'parent_profit': '归母净利润', 'revenue': '营业收入'}
    metrics = [{'metric_id': m, 'zh_name': zh[m], 'unit': '元',
                'points': [{'year': y, 'value': _v(v)} for y, v in sorted(ys.items())], 'available_n': len(ys)}
               for m, ys in values.items()]
    return {'result_id': rid, 'op': 'series', 'output': {'company': 'A01', 'name': '甲公司', 'metrics': metrics,
                                                          'years': sorted({y for ys in values.values() for y in ys})}}


def _types(b):
    return [x['type'] for x in b['items']]


def _fact(fid, refs, text='甲公司数字', finding=None):
    f = {'id': fid, 'refs': refs, 'text': text}
    if finding:
        f['finding'] = finding
    return f


# ---------------- 排版规则 ----------------

def test_answer_first_then_sections_with_plain_figure_and_evidence():
    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30, 2024: 18, 2025: 12}, 'revenue': {2021: 1, 2022: 2, 2023: 3, 2024: 4, 2025: 5}})
    record = {'question': '甲公司利润从什么时候开始下滑', 'results': [r], 'currency': 'CNY',
              'sub_questions': [{'id': 'Q1', 'text': '利润何时开始下滑'}]}
    c = write_conclusion(record, None, ['甲公司'])
    b = c['blocks']
    assert b['version'] == BLOCKS_VERSION and b['items'][0]['type'] == 'answer'
    fig = next(x for x in b['items'] if x['type'] == 'figure')
    # 拐点发现：画利润折线并标出 2023 年高点（不是营收）
    assert (fig['result'], fig['component'], fig['metric']) == ('R1', 'line', 'parent_profit')
    assert fig['mark'] == {'years': [2023], 'label': '高点'}
    assert 'evidence' in _types(b)
    assert reverify_conclusion(c, record, ['甲公司']) == []


def test_plain_used_as_lead_is_not_repeated_and_interps_go_to_evidence():
    conclusion = {
        'facts': [_fact('F1', ['R1:metrics[0].points[0].value'])],
        'interpretations': [{'id': 'I1', 'text': '解读一', 'based_on': ['F1']}],
        'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': ['I1'],
                     'plain': {'text': '大白话一', 'based_on': ['F1']}}],
        'plain': {'Q1': {'text': '大白话一', 'based_on': ['F1']}}, 'takeaway': None,
    }
    record = {'results': [_series({'revenue': {2023: 1, 2024: 2}})], 'sub_questions': [{'id': 'Q1', 'text': '问题一'}]}
    b = compose_blocks(conclusion, record)
    assert b['items'][0] == {'id': 'B1', 'type': 'answer', 'source': 'plain', 'sub_question': 'Q1', 'text': '大白话一', 'based_on': ['F1']}
    assert not [x for x in b['items'] if x['type'] == 'paragraph']  # 不重复同一句
    ev = next(x for x in b['items'] if x['type'] == 'evidence')
    assert ev['facts'] == ['F1'] and ev['interpretations'] == ['I1']


def test_without_plain_interpretations_become_paragraphs():
    conclusion = {
        'facts': [_fact('F1', ['R1:metrics[0].points[0].value'])],
        'interpretations': [{'id': f'I{i}', 'text': f'解读{i}', 'based_on': ['F1']} for i in (1, 2, 3)],
        'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': ['I1', 'I2', 'I3']}],
        'takeaway': {'text': '总结', 'based_on': ['I1']},
    }
    record = {'results': [_series({'revenue': {2023: 1, 2024: 2}})], 'sub_questions': [{'id': 'Q1', 'text': '问题一'}]}
    b = compose_blocks(conclusion, record)
    paras = [x for x in b['items'] if x['type'] == 'paragraph']
    # 总结已经依据 I1，不再单独成段；其余解读最多两段
    assert [p['text'] for p in paras] == ['解读2', '解读3']
    assert next(x for x in b['items'] if x['type'] == 'evidence')['interpretations'] == ['I1']
    # 只有一个子问题时不出标题
    assert 'section' not in _types(b)


def test_unanswered_sub_question_and_premise_notice():
    findings = {'version': 'g2-13-findings-v2', 'items': [
        {'id': 'X1', 'type': 'counter', 'subtype': 'premise_false', 'text': '问题的前提与数据不符', 'limits': ['反证说明'],
         'refs': [], 'source': None, 'metric': None, 'period': {}}]}
    conclusion = {'facts': [_fact('F1', ['R1:metrics[0].points[0].value'])], 'interpretations': [],
                  'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': []},
                              {'sub_question': 'Q2', 'facts': [], 'interpretations': []}],
                  'takeaway': {'text': '总结', 'based_on': ['F1']}, 'findings': findings}
    record = {'results': [_series({'revenue': {2023: 1, 2024: 2}})],
              'sub_questions': [{'id': 'Q1', 'text': '问题一'}, {'id': 'Q2', 'text': '问题二'}]}
    b = compose_blocks(conclusion, record)
    assert _types(b)[:2] == ['answer', 'notice']
    lim = b['items'][-1]
    assert lim['type'] == 'limits' and any('问题二' in x['text'] for x in lim['items'])
    assert 'section' not in _types(b)  # 实际只有一个子问题有内容


def test_figure_follows_the_most_cited_metric_and_other_group_has_no_figure():
    cmp_out = {'companies': [{'code': 'A', 'name': '甲'}, {'code': 'B', 'name': '乙'}], 'years': [2023, 2024],
               'metrics': [{'metric_id': 'net_margin'}, {'metric_id': 'roe'}]}
    r = {'result_id': 'R1', 'op': 'company_compare', 'output': cmp_out}
    conclusion = {
        # 按事实计数：ROE 两条事实，净利率一条（一条事实引用多个值也只算一次）
        'facts': [_fact('F1', ['R1:metrics[1].by_year[0].rows[0].value', 'R1:metrics[1].by_year[1].rows[0].value']),
                  _fact('F2', ['R1:metrics[0].by_year[0].rows[0].value', 'R1:metrics[0].by_year[0].rows[1].value',
                               'R1:metrics[0].by_year[1].rows[0].value']),
                  _fact('F3', ['R1:metrics[0].by_year[1].rows[0].value']),
                  _fact('F4', ['R1:metrics[1].by_year[1].rows[1].value'])],
        'interpretations': [],
        'answers': [{'sub_question': 'Q1', 'facts': ['F1', 'F2', 'F4'], 'interpretations': []}],
        'takeaway': {'text': '总结', 'based_on': ['F1']},
    }
    b = compose_blocks(conclusion, {'results': [r], 'sub_questions': [{'id': 'Q1', 'text': '问题一'}]})
    figs = [x for x in b['items'] if x['type'] == 'figure']
    assert len(figs) == 1 and figs[0]['metric'] == 'roe' and figs[0]['component'] == 'multi_line'
    # F3 未分配到子问题，进入“其他”：只放依据
    assert b['items'][-1]['type'] == 'evidence' and b['items'][-1]['facts'] == ['F3']


def test_decomposition_is_preferred_over_a_turning_point_for_the_figure():
    series = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30, 2024: 18}})
    gap = {'result_id': 'R2', 'op': 'dupont_gap', 'output': {}}
    findings = {'version': 'g2-13-findings-v2', 'items': [
        {'id': 'X1', 'type': 'turning_point', 'subtype': 'peak', 'source': 'R1', 'metric': 'parent_profit',
         'period': {'start': 2021, 'turn': [2023], 'end': 2024}, 'limits': [], 'refs': ['X1:turn']}]}
    conclusion = {'facts': [_fact('F1', ['X1:turn'], finding='X1'), _fact('F2', ['R2:delta_roe'])], 'interpretations': [],
                  'answers': [], 'takeaway': {'text': '总结', 'based_on': ['F1']}, 'findings': findings}
    b = compose_blocks(conclusion, {'results': [series, gap], 'sub_questions': []})
    fig = next(x for x in b['items'] if x['type'] == 'figure')
    assert (fig['result'], fig['component']) == ('R2', 'diff_bridge')


def test_result_without_chart_gives_no_figure():
    conclusion = {'facts': [_fact('F1', ['R1:x'])], 'interpretations': [],
                  'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': []}], 'takeaway': None}
    b = compose_blocks(conclusion, {'results': [{'result_id': 'R1', 'op': 'peer_set', 'output': {}}],
                                    'sub_questions': [{'id': 'Q1', 'text': '问题一'}]})
    assert 'figure' not in _types(b) and b['items'][0]['source'] == 'fact'


# ---------------- 复算 ----------------

def test_tampered_blocks_are_detected_and_old_conclusions_still_verify():
    r = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30, 2024: 18}})
    record = {'question': 'q', 'results': [r], 'currency': 'CNY', 'sub_questions': []}
    c = write_conclusion(record, None, ['甲公司'])
    # 排版换了（顺序不同）也照常通过：复算只核对块里没有未经核对的内容
    moved = copy.deepcopy(c)
    moved['blocks']['items'].reverse()
    assert reverify_conclusion(moved, record, ['甲公司']) == []
    for tamper, want in (
        (lambda b: next(x for x in b if x['type'] == 'answer').update(text='利润大涨'), '不是已核对的内容'),
        (lambda b: next(x for x in b if x['type'] == 'figure').update(component='scatter'), '不是该结果能画的图'),
        (lambda b: next(x for x in b if x['type'] == 'figure')['mark'].update(years=[2019]), '不在结果中'),
        (lambda b: b.append({'id': 'B99', 'type': 'limits', 'items': [{'text': '管理层失误导致'}]}), '不是程序登记的限制'),
        (lambda b: b.append({'id': 'B98', 'type': 'evidence', 'facts': ['F99'], 'interpretations': []}), '编号不存在'),
    ):
        bad = copy.deepcopy(c)
        tamper(bad['blocks']['items'])
        errs = [e for x in reverify_conclusion(bad, record, ['甲公司']) if x['id'] == 'BLOCKS' for e in x['errors']]
        assert any(want in e for e in errs), (want, errs)
    assert verify_blocks({'version': 'g2-13-blocks-v9', 'items': []}, c, record)
    old = {k: v for k, v in c.items() if k != 'blocks'}
    assert reverify_conclusion(old, record, ['甲公司']) == []


def test_rule_conclusion_leads_with_the_finding_and_charts_its_series():
    """程序生成的结论：总结只是解读的拼接；开头用带发现的事实，图画该发现的序列并标出高点。"""
    series = _series({'parent_profit': {2021: 10, 2022: 20, 2023: 30, 2024: 18}})
    cs = {'result_id': 'R2', 'op': 'cross_section', 'output': {}}
    findings = {'version': 'g2-13-findings-v2', 'items': [
        {'id': 'X1', 'type': 'turning_point', 'subtype': 'peak', 'source': 'R1', 'metric': 'parent_profit',
         'period': {'start': 2021, 'turn': [2023], 'end': 2024}, 'limits': [], 'refs': ['X1:turn', 'X1:latest'],
         'values': {'turn': {'formula': {'op': 'pick', 'src': 'R1', 'path': ['metrics', 0, 'points', 2, 'value']}},
                    'latest': {'formula': {'op': 'pick', 'src': 'R1', 'path': ['metrics', 0, 'points', 3, 'value']}}}}]}
    conclusion = {'source': 'rule', 'facts': [_fact('F1', ['X1:turn', 'X1:latest'], '利润 2023 年见顶', finding='X1'),
                                              _fact('F2', ['R2:target.value']), _fact('F3', ['R2:stats.median'])],
                  'interpretations': [{'id': 'I1', 'text': '处于同业前列', 'based_on': ['F2']}], 'answers': [],
                  'takeaway': {'text': '简单说：处于同业前列。', 'based_on': ['I1']}, 'findings': findings}
    b = compose_blocks(conclusion, {'results': [series, cs], 'sub_questions': []})
    assert b['items'][0]['text'] == '利润 2023 年见顶' and b['items'][0]['source'] == 'fact'
    fig = next(x for x in b['items'] if x['type'] == 'figure')
    assert (fig['result'], fig['component'], fig['mark']) == ('R1', 'line', {'years': [2023], 'label': '高点'})
    # 模型撰写的结论仍以模型的总结开头
    b2 = compose_blocks({**conclusion, 'source': 'model'}, {'results': [series, cs], 'sub_questions': []})
    assert b2['items'][0]['source'] == 'takeaway'
