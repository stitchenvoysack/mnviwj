# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""D-01：财年错位提示、按期末距离筛选、披露截止日过滤；旧版本研究包按 v1 复算。"""
from __future__ import annotations

import pytest

from finance_lab.ops import Panel, replay_program, run_program
from finance_lab.ops.engine import OPS_VERSION
from finance_lab.research import summarize_result
from finance_lab.samples import SAMPLES, load_sample


def _panel(key):
    if key not in SAMPLES:
        pytest.skip(f'{key} 未构建')
    blob, _, meta = load_sample(key)
    if not (meta or {}).get('periods'):
        pytest.skip(f'{key} 没有期末日期')
    return blob, meta, Panel.from_blob(blob, meta)


def _cs(panel, year, args):
    prog = {'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'net_margin', 'year': year, **args}}]}
    return run_program(prog, panel)['results'][0]


def test_restaurants_flag_misalignment_and_window_filter() -> None:
    blob, meta, panel = _panel('us_sic5812')
    r = _cs(panel, 2025, {})
    p = r['output']['periods']
    assert p['available'] and p['span']['days'] > 300
    assert 'fiscal_misaligned' in [s['code'] for s in r['signals']]
    assert any('相差' in line for line in summarize_result(r, 'USD'))
    # 以某家 12 月期末公司为目标，只保留期末相差 31 天内的同业
    target = next(c for c in panel.codes if (panel.period(c, 2025) or {}).get('period_end', '').endswith('-12-31')
                  and panel.metric(c, 'net_margin', 2025)[0] is not None)
    f = _cs(panel, 2025, {'target': target, 'period_window_days': 31})
    fp = f['output']['periods']
    assert fp['n_after'] < fp['n_before'] and fp['span']['days'] <= 62
    assert fp['target_rank_before'] is not None and fp['valid_n_before'] >= f['output']['n']
    assert all('相差' in why for why in fp['excluded_by_period'].values())
    assert any('调整后比较对象' in line for line in summarize_result(f, 'USD'))
    # 复算一致（含期末信息）
    rec = run_program({'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'net_margin', 'year': 2025,
                                                                              'target': target, 'period_window_days': 31}}]}, panel)
    assert replay_program(rec, blob, meta)['ok'] is True


def test_utilities_aligned_no_signal() -> None:
    _, _, panel = _panel('us_sic4911')
    r = _cs(panel, 2025, {})
    assert r['output']['periods']['span']['days'] == 0
    assert 'fiscal_misaligned' not in [s['code'] for s in r['signals']]


def test_as_of_excludes_not_yet_disclosed() -> None:
    _, _, panel = _panel('us_sic5812')
    filed = sorted(v[2025]['filed'] for v in panel.periods.values() if 2025 in v and v[2025].get('filed'))
    cutoff = filed[len(filed) // 2]
    r = _cs(panel, 2025, {'as_of': cutoff})
    p = r['output']['periods']
    assert p['n_after'] < p['n_before']
    assert all('尚未披露' in why or '披露日未知' in why for why in p['excluded_by_period'].values())
    kept = {m['code'] for m in r['output']['members']}
    assert all(str(panel.period(c, 2025)['filed'])[:10] <= cutoff for c in kept)


def test_builtin_sample_without_periods_and_v1_replay() -> None:
    blob = load_sample('c15')[0]
    panel = Panel.from_blob(blob)
    r = _cs(panel, 2024, {'period_window_days': 30})
    assert r['output']['periods']['available'] is False and '未生效' in r['output']['periods']['note']
    # 旧版（v1）研究结果仍按 v1 复算，输出中没有期末字段
    prog = {'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024}}]}
    v1 = run_program(prog, panel, version='g1c-ops-v1')
    assert v1['ops_version'] == 'g1c-ops-v1' and 'periods' not in v1['results'][0]['output']
    assert replay_program(v1, blob)['ok'] is True
    assert OPS_VERSION in ('g1c-ops-v2', 'g1c-ops-v3', 'g1c-ops-v4', 'g1c-ops-v5', 'g3-ops-v6', 'g3-ops-v7', 'g3-ops-v8', 'g3-ops-v9')


def test_validation_of_new_args() -> None:
    from finance_lab.ops import validate_program

    panel = Panel.from_blob(load_sample('c15')[0])
    bad = {'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'period_window_days': 0,
                                                                  'as_of': '2025/04/30'}}]}
    codes = {e['code'] for e in validate_program(bad, panel)}
    assert codes == {'bad_value'}
