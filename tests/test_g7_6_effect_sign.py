# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G7-6 B-49：拆解里的抵消项不能写成负贡献；名称改写不影响旧复算包。"""
import copy

import pytest

from finance_lab.conclusion import build_catalog, reverify_conclusion, write_conclusion
from finance_lab.content_report import render_report
from finance_lab.direction_check import effect_errors, plain_effect_names


def bridge(expense: int = 5012, rid: str = 'R1') -> dict:
    """福特 2023→2025 的营业利润桥接：毛利额 −128.40 亿，期间费用 +50.12 亿（抵消项）。"""
    f = lambda v: {'value': float(v), 'fraction': f'{v}/1'}  # noqa: E731
    return {'result_id': rid, 'op': 'decompose', 'signals': [], 'args': {}, 'summary': [f'{rid} 测试公司：贡献：期间费用变化（负向） 50.12 亿元'],
            'output': {'company': 'F', 'name': '测试公司', 'kind': 'operating_profit_bridge', 'year': 2025, 'base_year': 2023, 'unit': '元',
                       'available': True, 'start': f(5458), 'end': f(5458 - 12840 + expense), 'delta': f(-12840 + expense),
                       'contributions': {'gross_profit': f(-12840), 'period_expense': f(expense)},
                       'labels': {'gross_profit': '毛利额变化', 'period_expense': '期间费用变化（负向）'}}}


CAT = build_catalog([bridge()])
REFS = ['R1:contributions.period_expense', 'R1:contributions.gross_profit']


@pytest.mark.parametrize('text', [
    '营业利润的下滑主要对应毛利额的下降，期间费用变化一项被标记为负向贡献，没有起到抵消作用。',  # 在线原句
    '毛利大幅减少把营业利润从盈利拉到亏损；期间费用这一项被标记为负向贡献，没帮上忙。',
    '期间费用没有抵消毛利额的下降。',
    '期间费用的贡献为负。',
    '毛利额是正向贡献。',
    '毛利额和期间费用都是负向贡献。',
])
def test_reversed_effect_is_rejected(text) -> None:
    assert effect_errors(text, REFS, CAT)


@pytest.mark.parametrize('text', [
    '期间费用减少抵消了一部分毛利额的下降。',
    '期间费用未能完全抵消毛利额的下降。',
    '期间费用不足以抵消毛利额的下降。',
    '毛利额是负向贡献，期间费用是正向贡献。',
    '毛利额没有起到抵消作用。',
    '期间费用是抵消还是加剧了下滑，需要进一步核实。',
    '期间费用不是负向贡献。',
    '期间费用对应正贡献，净利率小幅下降对应负贡献。',
    '期间费用为正、净利率为负贡献。',
    '期间费用减少抵消了毛利额的负向贡献。',
    '期间费用率 2025 年为 5.79%。',
])
def test_correct_or_unclear_wording_passes(text) -> None:
    assert effect_errors(text, REFS, CAT) == []


def test_only_cited_results_count_and_all_must_disagree() -> None:
    text = '期间费用是负向贡献。'
    assert effect_errors(text, [], CAT) == []
    both = build_catalog([bridge(), bridge(-300, 'R2')])
    assert effect_errors(text, ['R1:delta', 'R2:delta'], both) == []
    assert effect_errors(text, ['R1:delta'], both)


def test_expense_growth_is_not_judged_by_profit_effect() -> None:
    """销售费用推高期间费用（正贡献），对利润率却是负贡献：两句都对。"""
    r = bridge()
    r['output'] |= {'kind': 'expense_change', 'contributions': {'sales_expense': r['output']['contributions']['period_expense']},
                    'labels': {'sales_expense': '销售费用'}}
    cat = build_catalog([r])
    assert 'R1:contributions.sales_expense' in cat
    assert effect_errors('销售费用占营收抬升是负贡献。', list(cat), cat) == []


def test_gain_parts_match_the_registered_methods() -> None:
    from finance_lab.direction_check import _GAIN_PARTS
    from finance_lab.methods_g5 import _PARTS

    covered = {k for k, parts in _PARTS.items() if _GAIN_PARTS & set(parts)}
    assert covered == {'fcf_change', 'roa_two_factor', 'gross_profit_change', 'operating_profit_bridge'}


def test_names_are_plain_for_readers_but_results_keep_the_original() -> None:
    r = bridge()
    before = copy.deepcopy(r)
    shown = plain_effect_names(r)
    assert '负向' not in str(shown) and r == before
    assert plain_effect_names('期间费用变化（负向）的贡献') == '期间费用变化对结果的影响'
    assert plain_effect_names('R5 甲公司 dupont 拆解无法计算：缺数据') == 'R5 甲公司的杜邦三因素分解无法计算：缺数据'
    assert plain_effect_names('R5 甲公司 unknown 拆解无法计算') == 'R5 甲公司 unknown 拆解无法计算'


def test_conclusion_drops_it_and_old_versions_replay_as_before() -> None:
    from tests.test_conclusion_scope_v7 import _FakeClient

    r = bridge()
    record = {'question': '营业利润为什么下降', 'sub_questions': [], 'results': [r], 'limitations': [], 'currency': 'CNY',
              'budget': {'model_calls': 5}, 'usage': {}}
    fact = {'id': 'F1', 'text': '测试公司 {R1:contributions.period_expense}。', 'refs': REFS}
    bad = {'id': 'I1', 'text': '期间费用没有起到抵消作用。', 'based_on': ['F1']}
    good = {'id': 'I2', 'text': '期间费用减少抵消了一部分毛利额的下降。', 'based_on': ['F1']}
    client = _FakeClient([{'facts': [fact], 'interpretations': [bad, good], 'answers': [], 'takeaway': None}] * 6)
    out = write_conclusion(record, client, ['测试公司'])
    assert [i['id'] for i in out['interpretations']] == ['I2'], out['dropped']
    assert reverify_conclusion(out, record, ['测试公司']) == []
    forged = {k: v for k, v in out.items() if k != 'blocks'} | {'interpretations': [bad, good]}
    assert any('抵消作用' in e for x in reverify_conclusion(forged, record, ['测试公司']) for e in x['errors'])
    old = {**forged, 'version': 'g2-13-conclusion-v8'}
    assert reverify_conclusion(old, record, ['测试公司']) == []
    assert '（负向）' in render_report({**record, 'conclusion': old})
    assert '（负向）' not in render_report({**record, 'conclusion': out})
