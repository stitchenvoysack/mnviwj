# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2B：现金转换周期变化分解。

手算锚点（G5 计划）：70 → 84 天，贡献 +5 / +14 / −5，恒等式成立。
边界：缺期、两期相同、负值、对调方向、篡改分项后恒等式失效、ops 集成与复算。
"""
from __future__ import annotations

from fractions import Fraction as F

from finance_lab.kernels import CCC_METHOD_VERSION, ccc_change, ccc_contributions
from finance_lab.ops import Panel, run_program, validate_program
from tests.g3_baseline import environment


def test_hand_computed_anchor_70_to_84():
    r = ccc_contributions(F(40), F(45), F(60), F(74), F(30), F(35))
    assert r['ccc_base_fraction'] == '70' and r['ccc_curr_fraction'] == '84'
    assert r['delta_fraction'] == '14'
    assert r['contributions_fraction'] == {'ar_turnover_days': '5', 'inventory_turnover_days': '14',
                                           'ap_turnover_days': '-5'}
    assert r['identity_exact'] is True
    assert r['dominant_part'] == 'inventory_turnover_days'
    assert r['unit'] == '天' and r['method_version'] == CCC_METHOD_VERSION


def test_identical_periods_have_zero_contributions():
    r = ccc_contributions(F(40), F(40), F(60), F(60), F(30), F(30))
    assert r['delta_fraction'] == '0'
    assert all(F(v) == 0 for v in r['contributions_fraction'].values())
    assert r['identity_exact']


def test_negative_ccc_and_reversed_direction():
    # 负 CCC 合法；对调比较方向时贡献反号且恒等式仍成立
    r = ccc_contributions(F(10), F(5), F(10), F(5), F(200), F(100))
    assert F(r['ccc_base_fraction']) < 0 and F(r['ccc_curr_fraction']) < 0
    rev = ccc_contributions(F(5), F(10), F(5), F(10), F(100), F(200))
    for k in r['contributions_fraction']:
        assert F(rev['contributions_fraction'][k]) == -F(r['contributions_fraction'][k])
    assert rev['identity_exact']


def test_tampered_part_breaks_identity():
    r = ccc_contributions(F(40), F(45), F(60), F(74), F(30), F(35))
    tampered = dict(r['contributions_fraction'], **{'ar_turnover_days': '6'})
    total = sum(F(v) for v in tampered.values())
    assert total != F(r['delta_fraction'])  # 篡改分项后合计不等于差额，重算可发现


def test_ccc_change_missing_period():
    ym = {2023: {'ar': F(100)}, 2024: {'ar': F(200)}}
    out = ccc_change(ym, 2023, 2024)
    assert out['ok'] is False and '两期不全' in out['reason']


def test_ccc_decompose_op_on_real_sample():
    with environment() as env:
        c = env.client
        program = {'steps': [{'op': 'decompose', 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024}}],
                   'dataset': None}
        # 经 HTTP 操作接口执行（与页面同一执行器）
        r = c.post('/api/v1/ops/run', json={'sample': 'c15', 'program': {
                    'steps': [{'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024}}]}})
        assert r.status_code == 200, r.text
        out = r.json()['results'][-1]['output']
        assert out['available'] is True, out.get('reason')
        assert out['unit'] == '天'
        assert out['identity_exact'] is True
        # 贡献合计等于差额（精确值）
        total = sum(F(v['fraction']) for v in out['contributions'].values())
        assert total == F(out['delta']['fraction'])
        assert out['method_version'] == CCC_METHOD_VERSION
