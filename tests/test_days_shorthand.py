# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B-30：拆解现金转换周期时，“应收账款贡献 -2.5 天”这类简写不应被当成余额而误拒。"""
from __future__ import annotations

import pytest

from finance_lab.conclusion import build_catalog, verify_fact
from finance_lab.ops import run_program
from tests.test_conclusion_scope_v7 import panel  # noqa: F401  复用同一份测试数据

PARTS = {'应收账款': 'ar_turnover_days', '存货': 'inventory_turnover_days', '应付账款': 'ap_turnover_days'}


@pytest.fixture(scope='module')
def env(panel):  # noqa: F811
    results = run_program({'steps': [
        {'id': 'R1', 'op': 'decompose', 'args': {'company': 'X', 'kind': 'ccc', 'year': 2024, 'base_year': 2023}},
        {'id': 'R2', 'op': 'series', 'args': {'company': 'X', 'metrics': [*PARTS.values(), 'ar', 'inventory', 'ap'],
                                              'years': [2023, 2024]}},
    ]}, panel)['results']
    cat = build_catalog(results, 'CNY')
    shown = {zh: cat[f'R1:contributions.{m}']['display'] for zh, m in PARTS.items()}
    assert len(set(shown.values())) == 3, shown  # 三个贡献互不相同，张冠李戴才测得出来
    return results, cat, shown


def _errors(env, text: str, prefix: str = 'R1:') -> list[str]:
    results, cat, _ = env
    refs = [r for r in cat if r.startswith(prefix)]
    return verify_fact({'id': 'F1', 'text': text, 'refs': refs}, cat, results, ['测试公司'])['errors']


def _level(env, metric: str) -> dict:
    return next(e for e in env[1].values() if e['metrics'] == [metric] and e['years'] == [2024] and e['kind'] == 'level')


@pytest.mark.parametrize('form', ['{zh}贡献 {v}', '{zh}对现金转换周期变化的贡献为 {v}', '{zh}天数贡献 {v}', '{zh}周转天数贡献 {v}'])
def test_contribution_shorthand_is_accepted(env, form: str) -> None:
    text = '2023→2024 年测试公司' + '，'.join(form.format(zh=zh, v=v) for zh, v in env[2].items()) + '。'
    assert _errors(env, text) == []


def test_swapped_or_wrong_contributions_are_rejected(env) -> None:
    v = env[2]
    for text in (f'应收账款贡献 {v["存货"]}', f'存货贡献 {v["应付账款"]}', f'应付账款贡献 {v["应收账款"]}',
                 '应收账款贡献 99.9 天', '存货贡献 99.9 天'):
        assert _errors(env, f'2024 年测试公司{text}。'), text


def test_days_are_not_accepted_as_balances(env) -> None:
    v = env[2]['应收账款']
    assert _errors(env, f'2024 年测试公司应收账款余额贡献 {v}。')
    assert _errors(env, f'2024 年测试公司应收账款为 {v}。')
    level = _level(env, 'ar_turnover_days')['display']
    assert _errors(env, f'2024 年测试公司应收账款为 {level}。', 'R2:')
    assert _errors(env, f'2024 年测试公司应收账款为 {level.replace("天", "元")}。', 'R2:')


def test_level_days_shorthand(env) -> None:
    for zh, metric in PARTS.items():
        v = _level(env, metric)['display']
        assert _errors(env, f'2024 年测试公司{zh}天数为 {v}。', 'R2:') == [], zh
    ar, inv = _level(env, 'ar_turnover_days')['display'], _level(env, 'inventory_turnover_days')['display']
    assert ar != inv
    assert _errors(env, f'2024 年测试公司存货天数为 {ar}。', 'R2:')
    assert _errors(env, f'2024 年测试公司存货天数为 {env[2]["存货"]}。')  # 贡献值不能写成天数水平


def test_balances_still_match_their_own_values(env) -> None:
    e = _level(env, 'ar')
    assert _errors(env, f'2024 年测试公司应收账款为 {e["display"]}。', 'R2:') == []


def test_contribution_carries_within_one_sentence(env) -> None:
    v = env[2]
    ok = f'2024 年测试公司分解中应付账款项贡献 {v["应付账款"]}，存货和应收项分别为 {v["存货"]} 和 {v["应收账款"]}。'
    assert _errors(env, ok) == []
    swapped = f'2024 年测试公司分解中应付账款项贡献 {v["应付账款"]}，存货和应收项分别为 {v["应收账款"]} 和 {v["存货"]}。'
    assert _errors(env, swapped)  # “分别”按先后顺序对应，写反会被拦
    assert _errors(env, ok.replace(v['存货'], '99.9 天'))


def test_contribution_does_not_carry_too_far(env) -> None:
    v = env[2]
    head = f'2024 年测试公司应付账款贡献 {v["应付账款"]}'
    assert _errors(env, f'{head}。存货为 {v["存货"]}。')  # 换了一句话
    assert _errors(env, f'{head}，存货变化 {v["存货"]}。')  # 改说变动
    assert _errors(env, f'{head}，存货余额为 {v["存货"]}。')
