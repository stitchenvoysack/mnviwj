# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Closed-loop tests for Q3b-1 (`peer_compare`) and Q3b-2 (multi-condition `screen`)."""
from __future__ import annotations

import io
import json
import zipfile
from fractions import Fraction

import pytest

from finance_lab.intent import RuleIntentBackend, interpret_question, validate_plan
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import verify_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StudyService
from finance_lab.tasks import allowed_task_ids, get_task_contracts
from tests.bundle_tools import rehash_manifest


def _make_synthetic_v2_csv() -> tuple[bytes, dict]:
    header = 'code,name,industry,year,revenue,cost_of_revenue,assets,total_liabilities,profit,ar\n'
    # 5 companies in 2024:
    # A(001): GM=80%, D/A=20%, ROA/profit=80
    # B(002): GM=70%, D/A=25%, profit=70 (tie on GM with C!)
    # C(003): GM=70%, D/A=25%, profit=70 (tie on GM with B!)
    # D(004): GM=60% (boundary for >60 vs >=60), D/A=30% (boundary for <30 vs <=30), profit=60
    # E(005): GM=50%, D/A=10%, profit=50
    # F(006): missing cost_of_revenue -> excluded
    rows = [
        '001,甲酒,测试酒业,2023,1000,200,1000,200,100,10',
        '001,甲酒,测试酒业,2024,1000,200,1000,200,100,10',
        '002,乙酒,测试酒业,2023,1000,300,1000,250,90,10',
        '002,乙酒,测试酒业,2024,1000,300,1000,250,90,10',
        '003,丙酒,测试酒业,2023,1000,300,1000,250,80,10',
        '003,丙酒,测试酒业,2024,1000,300,1000,250,80,10',
        '004,丁酒,测试酒业,2023,1000,400,1000,300,60,10',
        '004,丁酒,测试酒业,2024,1000,400,1000,300,60,10',
        '005,戊酒,测试酒业,2023,1000,500,1000,100,50,10',
        '005,戊酒,测试酒业,2024,1000,500,1000,100,50,10',
        '006,己酒,测试酒业,2023,1000,,1000,100,40,10',
        '006,己酒,测试酒业,2024,1000,,1000,100,40,10',
    ]
    blob = (header + '\n'.join(rows) + '\n').encode('utf-8')
    meta = {
        'schema_version': '2.0',
        'kind': 'manual',
        'source': 'Q3b 合成边界测试样本',
        'as_of': '2024-12-31',
        'unit': '元',
        'scope': '合并',
        'industry_version': '2024-12-31',
        'fields': ['revenue', 'cost_of_revenue', 'assets', 'total_liabilities', 'profit', 'ar'],
        'columns': {
            'revenue': 'OPERATE_INCOME',
            'cost_of_revenue': 'OPERATE_COST',
            'assets': 'TOTAL_ASSETS',
            'total_liabilities': 'TOTAL_LIABILITIES',
            'profit': 'NETPROFIT',
            'ar': 'ACCOUNTS_RECE',
        },
    }
    return blob, meta


def test_q3b1_peer_compare_c15_reference_and_replay(tmp_path):
    assert 'peer_compare' in allowed_task_ids()
    assert get_task_contracts()['peer_compare']['task_id'] if 'task_id' in get_task_contracts()['peer_compare'] else get_task_contracts()['peer_compare']['task'] == 'peer_compare'

    blob, _, meta = load_sample('c15')
    db = tmp_path / 'c15_peer.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_pc')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_pc')

    svc = StudyService(DuckDBStudyStore(db))
    parsed = svc.parse_question(
        's_pc',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        question='汾酒的毛利率在行业里排第几？',
        mode='rule',
    )
    plan = parsed['candidate']['plan']
    assert plan['task'] == 'peer_compare'
    assert plan['company_code'] == '600809'
    assert plan['metric'] == 'gross_margin_pct'
    assert plan['year'] == 2024

    conf = svc.confirm_and_execute(
        's_pc',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        candidate_digest=parsed['candidate_digest'],
        operation_id=parsed['operation_id'],
        expected_revision=parsed['expected_revision'],
    )
    g0 = conf['execution']['result']['groups'][0]
    assert g0['n'] == 36
    assert g0['rank'] == 6
    assert g0['tie_count'] == 1
    assert g0['low_sample_warning'] is False
    assert abs(g0['target_value'] - 76.202608) < 1e-4
    assert abs(g0['median'] - 55.279661) < 1e-4

    exp = svc.export_study('s_pc', study_id=conf['study_id'])
    assert '第 `6` 名' in exp['report_md']
    assert '仅适用于本次同业快照' in exp['report_md']
    zip_path = tmp_path / 'peer_c15.zip'
    zip_path.write_bytes(exp['zip_bytes'])
    assert verify_bundle(zip_path)['ok'] is True

    # Tamper tests on peer_compare bundle
    for tamper_field in ('rank', 'median', 'zh_name', 'claim'):
        tdir = tmp_path / f'tamper_{tamper_field}'
        with zipfile.ZipFile(io.BytesIO(exp['zip_bytes'])) as zf:
            zf.extractall(tdir)
        if tamper_field == 'claim':
            cobj = json.loads((tdir / 'claims.json').read_text(encoding='utf-8'))
            cobj['verified_claims'][0]['claim']['rank'] = 1
            rehash_manifest(tdir, 'claims.json', json.dumps(cobj, ensure_ascii=False, indent=2).encode('utf-8'))
        else:
            robj = json.loads((tdir / 'results.json').read_text(encoding='utf-8'))
            g = robj['results'][0]['result']['groups'][0]
            if tamper_field == 'rank':
                g['rank'] = 1
            elif tamper_field == 'median':
                g['median'] = 12.34
            else:
                g['zh_name'] = '资产负债率'
            rehash_manifest(tdir, 'results.json', json.dumps(robj, ensure_ascii=False, indent=2).encode('utf-8'))
        v = verify_bundle(tdir)
        expected_field = 'rank' if tamper_field == 'claim' else tamper_field
        assert v['ok'] is False and v['first_mismatch']['field'] == expected_field


def test_q3b1_peer_compare_ties_low_sample_and_rule_prompts(tmp_path):
    blob, meta = _make_synthetic_v2_csv()
    db = tmp_path / 'syn_peer.duckdb'
    sid = import_snapshot(db, blob, meta, owner_session='s_syn')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_syn')

    # Target 003 (丙酒) ties with 002 (乙酒) at GM=70% -> rank=2, tie_count=2, next(004) would be rank=4
    plan = {
        'task': 'peer_compare',
        'sample': sid,
        'year': 2024,
        'industry': '测试酒业',
        'company_code': '003',
        'metric': 'gross_margin_pct',
        'order': 'desc',
    }
    ex = execute_confirmed_plan(
        {'status': 'executable', 'validation': validate_plan(plan, ctx), 'plan': plan},
        confirmed=True,
        context=ctx,
        db_path=db,
        snapshot_id=sid,
        session_id='s_syn',
    )
    res = ex['result']
    g0 = res['groups'][0]
    assert g0['n'] == 5
    assert g0['rank'] == 2 and g0['tie_count'] == 2
    assert g0['low_sample_warning'] is True
    assert res['excluded'] == {'006': '缺当年营业收入或营业成本'}
    ranks_by_code = {r['code']: r['rank'] for r in res['records']}
    assert ranks_by_code == {'001': 1, '002': 2, '003': 2, '004': 4, '005': 5}

    # RuleIntentBackend prompts on C15
    c15_blob, _, c15_meta = load_sample('c15')
    c15_db = tmp_path / 'c15_pc_rules.duckdb'
    c15_sid = import_snapshot(c15_db, c15_blob, c15_meta, sample_key='c15', owner_session='s_pr')['snapshot_id']
    c15_ctx = get_snapshot_coverage(c15_db, c15_sid, session_id='s_pr')
    rb = RuleIntentBackend()

    p1 = interpret_question('茅台的应收周转天数比行业中位数高多少', c15_ctx, backend=rb)
    assert p1['plan']['task'] == 'peer_compare' and p1['plan']['company_code'] == '600519'
    assert p1['plan']['metric'] == 'ar_turnover_days'

    p2 = interpret_question('2024年青岛啤酒的ROE在行业里排第几', c15_ctx, backend=rb)
    assert p2['plan']['task'] == 'peer_compare' and p2['plan']['company_code'] == '600600'
    assert p2['plan']['metric'] == 'roe' and p2['plan']['year'] == 2024

    fu = interpret_question('换成五粮液', c15_ctx, parent_plan=p2['plan'], parent_plan_id='PL1', backend=rb)
    assert fu['plan']['task'] == 'peer_compare' and fu['plan']['company_code'] == '000858'


def test_q3b2_multi_screen_c15_reference_and_replay(tmp_path):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'c15_screen.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_sc')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_sc')

    svc = StudyService(DuckDBStudyStore(db))
    parsed = svc.parse_question(
        's_sc',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        question='毛利率高于60%且资产负债率低于30%的公司有哪些',
        mode='rule',
    )
    plan = parsed['candidate']['plan']
    assert plan['task'] == 'screen'
    assert plan['year'] == 2024
    assert len(plan['conditions']) == 2

    conf = svc.confirm_and_execute(
        's_sc',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        candidate_digest=parsed['candidate_digest'],
        operation_id=parsed['operation_id'],
        expected_revision=parsed['expected_revision'],
    )
    res = conf['execution']['result']
    g0 = res['groups'][0]
    assert g0['funnel'][0]['passed_count'] == 16
    assert g0['funnel'][1]['passed_count'] == 7
    matched_names = [r['name'] for r in res['records'] if r['observed']]
    assert matched_names == ['贵州茅台', '五粮液', '口子窖', '迎驾贡酒', '洋河股份', '酒鬼酒', '金徽酒']

    exp = svc.export_study('s_sc', study_id=conf['study_id'])
    assert '多条件交集命中' in exp['report_md']
    assert '临界公司' in exp['report_md']
    zip_path = tmp_path / 'screen_c15.zip'
    zip_path.write_bytes(exp['zip_bytes'])
    assert verify_bundle(zip_path)['ok'] is True

    # Tamper tests on multi-condition screen
    for tamper_kind in ('condition_values', 'funnel', 'rank', 'claim'):
        tdir = tmp_path / f'tamper_sc_{tamper_kind}'
        with zipfile.ZipFile(io.BytesIO(exp['zip_bytes'])) as zf:
            zf.extractall(tdir)
        if tamper_kind == 'claim':
            cobj = json.loads((tdir / 'claims.json').read_text(encoding='utf-8'))
            cobj['verified_claims'][0]['claim']['matched_count'] = 99
            rehash_manifest(tdir, 'claims.json', json.dumps(cobj, ensure_ascii=False, indent=2).encode('utf-8'))
        else:
            robj = json.loads((tdir / 'results.json').read_text(encoding='utf-8'))
            r_inner = robj['results'][0]['result']
            if tamper_kind == 'condition_values':
                r_inner['records'][0]['condition_values']['gross_margin_pct']['value'] = 1.0
            elif tamper_kind == 'funnel':
                r_inner['groups'][0]['funnel'][0]['passed_count'] = 99
            else:
                r_inner['records'][0]['rank'] = 99
            rehash_manifest(tdir, 'results.json', json.dumps(robj, ensure_ascii=False, indent=2).encode('utf-8'))
        v = verify_bundle(tdir)
        assert v['ok'] is False


def test_q3b2_multi_screen_boundaries_top_n_ties_and_rule_prompts(tmp_path):
    blob, meta = _make_synthetic_v2_csv()
    db = tmp_path / 'syn_screen.duckdb'
    sid = import_snapshot(db, blob, meta, owner_session='s_ss')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_ss')

    # Boundary: GM >= 60 and D/A <= 30 and net_margin > 7, top_n=2 -> 002 & 003 tie at GM=70 (rank 2), so top_n=2 expands to include both!
    plan = {
        'task': 'screen',
        'sample': sid,
        'year': 2024,
        'industry': '测试酒业',
        'conditions': [
            {'metric': 'gross_margin_pct', 'op': 'ge', 'threshold': 60},
            {'metric': 'debt_to_assets', 'op': 'le', 'threshold': 30},
            {'metric': 'net_margin', 'op': 'gt', 'threshold': 7},
        ],
        'sort_by': {'metric': 'gross_margin_pct', 'order': 'desc'},
        'top_n': 2,
    }
    ex = execute_confirmed_plan(
        {'status': 'executable', 'validation': validate_plan(plan, ctx), 'plan': plan},
        confirmed=True,
        context=ctx,
        db_path=db,
        snapshot_id=sid,
        session_id='s_ss',
    )
    res = ex['result']
    g0 = res['groups'][0]
    assert g0['cutoff_tie_extended'] is True
    matched_codes = [r['code'] for r in res['records'] if r['observed']]
    assert matched_codes == ['001', '002', '003']
    assert g0['funnel'][0]['passed_count'] == 4  # 001,002,003,004 (ge 60 includes 004=60)
    assert g0['funnel'][2]['filtered_out_codes'] == ['004']  # 004 net_margin=6 <= 7

    # RuleIntentBackend checks on C15
    c15_blob, _, c15_meta = load_sample('c15')
    c15_db = tmp_path / 'c15_sc_rules.duckdb'
    c15_sid = import_snapshot(c15_db, c15_blob, c15_meta, sample_key='c15', owner_session='s_sr')['snapshot_id']
    c15_ctx = get_snapshot_coverage(c15_db, c15_sid, session_id='s_sr')
    rb = RuleIntentBackend()

    q_top = interpret_question('2024年毛利率高于60%且资产负债率低于30%的前3名', c15_ctx, backend=rb)
    assert q_top['plan']['task'] == 'screen' and q_top['plan']['top_n'] == 3 and q_top['plan']['year'] == 2024

    q_or = interpret_question('毛利率高于60%或资产负债率低于30%的公司有哪些', c15_ctx, backend=rb)
    assert q_or['status'] == 'clarify' and q_or['clarification']['kind'] == 'unsupported_or_screen'

    # Legacy single-condition screen on demo remains unchanged
    d_blob, _, d_meta = load_sample('demo')
    d_db = tmp_path / 'demo_leg.duckdb'
    d_sid = import_snapshot(d_db, d_blob, d_meta, sample_key='demo', owner_session='s_dl')['snapshot_id']
    d_ctx = get_snapshot_coverage(d_db, d_sid, session_id='s_dl')
    q_leg = interpret_question('筛选应收比营收增速快超过10个百分点的公司', d_ctx, backend=rb)
    assert q_leg['plan']['task'] == 'screen' and 'group_by' in q_leg['plan']


def test_q3b_review_fixes_and_clarification_continuations(tmp_path):
    c15_blob, _, c15_meta = load_sample('c15')
    db = tmp_path / 'c15_fixes.duckdb'
    sid = import_snapshot(db, c15_blob, c15_meta, sample_key='c15', owner_session='s_fix')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_fix')
    rb = RuleIntentBackend()
    svc = StudyService(DuckDBStudyStore(db))

    # 1. Currency unit conversion & foreign currency clarify
    q_rev = interpret_question('筛选营业收入高于100亿元且毛利率高于60%的公司', ctx, backend=rb)
    assert q_rev['status'].startswith('executable')
    assert q_rev['plan']['conditions'][0] == {'metric': 'revenue', 'op': 'gt', 'threshold': 10**10}
    assert '100 亿元' in q_rev['summary_zh'] and '10,000,000,000 元' in q_rev['summary_zh']
    assert '降序排序' in q_rev['summary_zh']

    q_usd = interpret_question('筛选营业收入高于100美元且毛利率高于60%的公司', ctx, backend=rb)
    assert q_usd['status'] == 'clarify' and q_usd['clarification']['kind'] == 'unit_mismatch'
    for foreign_u in ('亿美元', '万欧元'):
        q_fu = interpret_question(f'筛选营业收入高于100{foreign_u}且毛利率高于60%的公司', ctx, backend=rb)
        assert q_fu['status'] == 'clarify' and q_fu['clarification']['kind'] == 'unit_mismatch'

    # 2. Multi-condition completeness (4 conditions, unknown metric) + clarification continuation
    q4_text = '筛选毛利率大于60%且资产负债率小于30%且净利率高于15%且ROE高于10%的公司'
    q4 = interpret_question(q4_text, ctx, backend=rb)
    assert q4['status'] == 'clarify' and q4['clarification']['kind'] == 'too_many_conditions'
    q4_cont = interpret_question(
        '保留前 3 个条件继续筛选',
        ctx,
        backend=rb,
        pending_clarification={**q4['clarification'], 'original_question': q4_text},
    )
    assert q4_cont['status'].startswith('executable') and len(q4_cont['plan']['conditions']) == 3

    q_unk_text = '筛选毛利率高于60%且负债率低于30%且不存在指标低于30%的公司'
    q_unk = interpret_question(q_unk_text, ctx, backend=rb)
    assert q_unk['status'] == 'clarify' and q_unk['clarification']['kind'] == 'unrecognized_condition_metric'
    q_unk_cont = interpret_question(
        '筛选毛利率高于60%且负债率低于30%且净利率高于15%的公司',
        ctx,
        backend=rb,
        pending_clarification={**q_unk['clarification'], 'original_question': q_unk_text},
    )
    assert q_unk_cont['status'].startswith('executable') and len(q_unk_cont['plan']['conditions']) == 3

    # 3. AND without suffix & OR clarify + continuation
    q_and_nosuf = interpret_question('毛利率不低于60%并且负债率不高于30%的公司', ctx, backend=rb)
    assert q_and_nosuf['status'].startswith('executable') and q_and_nosuf['plan']['task'] == 'screen'
    assert q_and_nosuf['plan']['conditions'] == [
        {'metric': 'gross_margin_pct', 'op': 'ge', 'threshold': 60},
        {'metric': 'debt_to_assets', 'op': 'le', 'threshold': 30},
    ]

    q_or_nosuf_text = '毛利率高于60%或资产负债率低于30%的公司'
    q_or_nosuf = interpret_question(q_or_nosuf_text, ctx, backend=rb)
    assert q_or_nosuf['status'] == 'clarify' and q_or_nosuf['clarification']['kind'] == 'unsupported_or_screen'
    q_or_cont = interpret_question(
        '改为“且”（同时满足全部条件）',
        ctx,
        backend=rb,
        pending_clarification={**q_or_nosuf['clarification'], 'original_question': q_or_nosuf_text},
    )
    assert q_or_cont['status'].startswith('executable') and q_or_cont['plan']['task'] == 'screen'
    q_or_first = interpret_question(
        '只按第一个条件筛选',
        ctx,
        backend=rb,
        pending_clarification={**q_or_nosuf['clarification'], 'original_question': q_or_nosuf_text},
    )
    assert q_or_first['status'].startswith('executable') and q_or_first['plan']['task'] == 'screen'
    assert q_or_first['plan']['year'] == 2024
    assert q_or_first['plan']['conditions'] == [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60}]

    # 4. Multi-year clarify on single-year tasks (screen & peer_compare) + continuation
    q_my_sc_text = '筛选2023年毛利率超过60%且2024年毛利率超过65%的公司'
    q_my_sc = interpret_question(q_my_sc_text, ctx, backend=rb)
    assert q_my_sc['status'] == 'clarify' and q_my_sc['clarification']['kind'] == 'multi_year_single_year_task'
    q_my_sc_2023 = interpret_question(
        '仅筛选 2023 年',
        ctx,
        backend=rb,
        pending_clarification={**q_my_sc['clarification'], 'original_question': q_my_sc_text},
    )
    assert q_my_sc_2023['status'].startswith('executable') and q_my_sc_2023['plan']['year'] == 2023
    assert q_my_sc_2023['plan']['conditions'] == [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60}]
    q_my_sc_cont = interpret_question(
        '仅筛选 2024 年',
        ctx,
        backend=rb,
        pending_clarification={**q_my_sc['clarification'], 'original_question': q_my_sc_text},
    )
    assert q_my_sc_cont['status'].startswith('executable') and q_my_sc_cont['plan']['year'] == 2024
    assert q_my_sc_cont['plan']['conditions'] == [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 65}]

    q_my_pc_text = '汾酒2023年和2024年毛利率在行业里排第几'
    q_my_pc = interpret_question(q_my_pc_text, ctx, backend=rb)
    assert q_my_pc['status'] == 'clarify' and q_my_pc['clarification']['kind'] == 'multi_year_single_year_task'
    q_my_pc_cont = interpret_question(
        '仅分析 2024 年',
        ctx,
        backend=rb,
        pending_clarification={**q_my_pc['clarification'], 'original_question': q_my_pc_text},
    )
    assert q_my_pc_cont['status'].startswith('executable') and q_my_pc_cont['plan']['year'] == 2024

    # 5. peer_compare ascending order (rank=31 for 600809 in 2024) & conflicting order clarify
    parsed_asc = svc.parse_question('s_fix', snapshot_id=sid, dataset_key='c15', context=ctx, question='汾酒毛利率升序排名第几', mode='rule')
    assert parsed_asc['candidate']['plan']['order'] == 'asc'
    assert '升序' in parsed_asc['candidate']['summary_zh']
    conf_asc = svc.confirm_and_execute(
        's_fix',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        candidate_digest=parsed_asc['candidate_digest'],
        operation_id=parsed_asc['operation_id'],
        expected_revision=parsed_asc['expected_revision'],
    )
    assert conf_asc['execution']['result']['groups'][0]['rank'] == 31

    q_conflict = interpret_question('汾酒毛利率升序还是降序排第几', ctx, backend=rb)
    assert q_conflict['status'] == 'clarify' and q_conflict['clarification']['kind'] == 'conflicting_order'

    # 6. peer_compare member percentile tamper (modified float, missing field, wrong type)
    exp_asc = svc.export_study('s_fix', study_id=conf_asc['study_id'])
    for mode_t in ('float_mismatch', 'missing_key', 'bool_type', 'str_type'):
        tdir = tmp_path / f'tamper_mem_pct_{mode_t}'
        with zipfile.ZipFile(io.BytesIO(exp_asc['zip_bytes'])) as zf:
            zf.extractall(tdir)
        robj = json.loads((tdir / 'results.json').read_text(encoding='utf-8'))
        rec0 = robj['results'][0]['result']['records'][0]
        target_code = rec0['code']
        if mode_t == 'float_mismatch':
            rec0['percentile'] = 0.125
        elif mode_t == 'missing_key':
            rec0.pop('percentile', None)
        elif mode_t == 'bool_type':
            rec0['percentile'] = True
        else:
            rec0['percentile'] = '0.125'
        rehash_manifest(tdir, 'results.json', json.dumps(robj, ensure_ascii=False, indent=2).encode('utf-8'))
        v = verify_bundle(tdir)
        assert v['ok'] is False
        assert any(m.get('field') == 'percentile' and target_code in str(m.get('message', '')) for m in v['mismatches'])
