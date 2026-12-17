
import pytest

from finance_lab.intent import interpret_question
from finance_lab.query import execute_confirmed_plan
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot


def _setup_snapshot(tmp_path, sample_key: str):
    db = tmp_path / f'{sample_key}.duckdb'
    blob, _, meta = load_sample(sample_key)
    snap = import_snapshot(db, blob, meta, sample_key=sample_key)
    ctx = get_snapshot_coverage(db, snap['snapshot_id'])
    return db, snap['snapshot_id'], blob, ctx


def test_unconfirmed_or_invalid_plan_refused(tmp_path):
    db, sid, blob, ctx = _setup_snapshot(tmp_path, 'demo')
    intent_res = interpret_question('制造业里，应收账款比营收涨得快的公司，第二年盈利能力更容易下降吗？', ctx)
    assert intent_res['requires_confirmation'] is True

    with pytest.raises(ValueError, match='未经用户确认'):
        execute_confirmed_plan(intent_res, confirmed=False, context=ctx, db_path=db, snapshot_id=sid)

    clarify_res = interpret_question('帮我筛选制造业里更安全的企业', ctx)
    with pytest.raises(ValueError, match='未通过校验'):
        execute_confirmed_plan(clarify_res, confirmed=True, context=ctx, db_path=db, snapshot_id=sid)


def test_section8_demo_initial_followup_and_remove_bing(tmp_path):
    db, sid, _, ctx = _setup_snapshot(tmp_path, 'demo')

    # 1. Initial question (>0 pp) -> 2/3 vs 1/3, +33.33 pp, id ea6adbd58d620bf1
    q1 = interpret_question('制造业里，应收账款比营收涨得快的公司，第二年盈利能力更容易下降吗？', ctx)
    ex1 = execute_confirmed_plan(q1, confirmed=True, context=ctx, db_path=db, snapshot_id=sid)
    assert ex1['result']['id'] == 'ea6adbd58d620bf1'
    assert [(g['down'], g['n']) for g in ex1['result']['groups']] == [(2, 3), (1, 3)]
    assert ex1['group_diff_pp'] == pytest.approx(100 / 3)

    # 2. Follow-up (>=10 pp) -> only 丙 moves, 1/2 vs 2/4, 0 pp, universe_digest unchanged
    q2 = interpret_question('至少快十个百分点呢？', ctx, parent_plan=ex1['plan'], parent_plan_id=ex1['result']['id'])
    ex2 = execute_confirmed_plan(q2, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, parent_execution=ex1)
    assert ex2['result']['id'] == 'bd5fbc9266b3ae57'
    assert [(g['down'], g['n']) for g in ex2['result']['groups']] == [(1, 2), (2, 4)]
    assert ex2['group_diff_pp'] == 0.0
    assert ex2['universe_digest'] == ex1['universe_digest']
    assert [m['name'] for m in ex2['moved_companies']] == ['丙']

    # 3. Follow-up (>=5 pp) -> 丙 stays in observed group (2/3 vs 1/3)
    q3 = interpret_question('至少快五个百分点呢？', ctx, parent_plan=ex1['plan'], parent_plan_id=ex1['result']['id'])
    ex3 = execute_confirmed_plan(q3, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, parent_execution=ex1)
    assert [(g['down'], g['n']) for g in ex3['result']['groups']] == [(2, 3), (1, 3)]
    assert ex3['moved_companies'] == []

    # 4. Remove 丙 (code '003') in initial comparison -> 1/2 vs 1/3, ~16.67 pp
    ex_no_bing = execute_confirmed_plan(
        q1, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, exclude_codes=['003']
    )
    assert [(g['down'], g['n']) for g in ex_no_bing['result']['groups']] == [(1, 2), (1, 3)]
    assert ex_no_bing['group_diff_pp'] == pytest.approx(100 / 6)
    assert '003' in ex_no_bing['result']['excluded']


def test_section8_annual_and_empty_group(tmp_path):
    db, sid, _, ctx = _setup_snapshot(tmp_path, 'annual')

    q1 = interpret_question('2023年白酒样本中，应收增速减营收增速大于0个百分点的企业，次年ROA更容易下降吗？', ctx)
    ex1 = execute_confirmed_plan(q1, confirmed=True, context=ctx, db_path=db, snapshot_id=sid)
    assert ex1['result']['id'] == 'bbaea5a9811bed40'
    assert [(g['down'], g['n']) for g in ex1['result']['groups']] == [(0, 1), (1, 1)]
    assert ex1['group_diff_pp'] == pytest.approx(-100.0)

    q2 = interpret_question('至少快170个百分点呢？', ctx, parent_plan=ex1['plan'], parent_plan_id=ex1['result']['id'])
    ex2 = execute_confirmed_plan(q2, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, parent_execution=ex1)
    assert ex2['result']['groups'][0] == {'n': 0, 'down': 0, 'rate': None}
    assert ex2['result']['groups'][1] == {'n': 2, 'down': 1, 'rate': 0.5}
    assert ex2['group_diff_pp'] is None
    assert [m['name'] for m in ex2['moved_companies']] == ['贵州茅台']


def test_extended_dsl_net_margin_increase_magnitude_and_screen(tmp_path):
    db, sid, blob, ctx = _setup_snapshot(tmp_path, 'demo')

    # Switch outcome to net_margin (same_universe=False, rebuilds eligibility table)
    q_base = interpret_question('2023年制造业里，应收增速减营收增速大于0个百分点的公司，次年ROA更容易下降吗？', ctx)
    ex_base = execute_confirmed_plan(q_base, confirmed=True, context=ctx, db_path=db, snapshot_id=sid)

    q_nm = interpret_question('换成销售净利率再看一遍', ctx, parent_plan=ex_base['plan'], parent_plan_id=ex_base['result']['id'])
    ex_nm = execute_confirmed_plan(q_nm, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, parent_execution=ex_base)
    assert ex_nm['same_universe'] is False
    assert len(ex_nm['result']['records']) == 6

    # Event increase
    q_inc = interpret_question('改看次年ROA更容易上升吗？', ctx, parent_plan=ex_base['plan'], parent_plan_id=ex_base['result']['id'])
    ex_inc = execute_confirmed_plan(q_inc, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, parent_execution=ex_base)
    # In demo: 甲(8->6,False), 乙(4.5->5.45,True), 丙(7->3.63,False) -> 1/3 observed; 丁(6->5.45,False), 戊(9->7.27,False), 己(3->4.54,True) -> 1/3 control
    assert [(g['down'], g['n']) for g in ex_inc['result']['groups']] == [(1, 3), (1, 3)]

    # Magnitude comparison (mean_diff)
    q_mag = interpret_question('2023年制造业里，应收增速减营收增速大于0个百分点的公司，次年ROA降得更多吗？', ctx)
    ex_mag = execute_confirmed_plan(q_mag, confirmed=True, context=ctx, blob=blob)
    assert ex_mag['plan']['summary'] == 'mean_diff'
    assert ex_mag['group_diff_pp'] is not None

    # Screen revenue_growth_pct > 10%
    q_scr = interpret_question('筛选2023年制造业里营业收入增速超过10%的公司', ctx)
    ex_scr = execute_confirmed_plan(q_scr, confirmed=True, context=ctx, db_path=db, snapshot_id=sid)
    assert ex_scr['plan']['task'] == 'screen'
    # In demo.csv, every company has revenue 1000 -> 1100 (10.0% exactly), so > 10% matches 0 companies.
    assert ex_scr['result']['groups'][0]['n'] == 0
