# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Closed-loop tests for Q3a (`company_lookup`): contract, Fraction hand-calc, claims, report, replay, tamper, intent, and D2-3 integration."""
from __future__ import annotations

import csv
import io
import json
from fractions import Fraction
from pathlib import Path

import pytest

from finance_lab.company_resolver import extract_mentioned_metrics, resolve_company_mentions
from finance_lab.evidence import create_study, register_execution
from finance_lab.intent import RuleIntentBackend, interpret_question, validate_plan
from finance_lab.metrics_engine import evaluate_metric
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import verify_bundle
from finance_lab.report import build_report_bundle_zip, generate_study_report
from finance_lab.samples import load_sample
from finance_lab.schema import FIELD_REGISTRY
from finance_lab.storage import apply_crosscheck_verification, get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StudyService
from finance_lab.tasks import allowed_task_ids, get_task, get_task_contracts
from tests.bundle_tools import rehash_manifest


def _apply_d23_checks_for_test(db_path: Path, snapshot_id: str, csv_blob: bytes, *, session_id: str) -> None:
    items: list[dict] = []
    for row in csv.DictReader(io.StringIO(csv_blob.decode('utf-8-sig'))):
        code = row['code'].strip()
        yr = int(row['year'])
        for fid, spec in FIELD_REGISTRY.items():
            val = row[fid].strip()
            if not val:
                continue
            items.append(
                {
                    'code': code,
                    'date': f'{yr}-12-31',
                    'endpoint': spec['api_endpoint'],
                    'field': spec['api_col'],
                    'report_value': val,
                    'api_value': val,
                    'notice_date': '2025-04-30',
                    'match': True,
                }
            )
    apply_crosscheck_verification(
        db_path,
        snapshot_id,
        {'fields': items},
        basis='auto_check:d2_3_validation_ledger',
        session_id=session_id,
    )
    crosscheck_path = Path(__file__).resolve().parents[1] / 'docs' / 'd2_3_annual_crosscheck.json'
    apply_crosscheck_verification(
        db_path,
        snapshot_id,
        crosscheck_path,
        basis='docs/d2_3_annual_crosscheck.json',
        session_id=session_id,
    )


def test_q3a_contract_and_company_resolver():
    assert 'company_lookup' in allowed_task_ids()
    contract = get_task_contracts()['company_lookup']
    assert contract['task'] == 'company_lookup'
    assert contract['task_version'] == '0.1.0'
    assert set(contract['allowed_plan_keys']) == {
        'task', 'sample', 'year', 'industry', 'company_code', 'company_codes', 'metrics', 'years', 'outcome'
    }

    c15_companies = [
        {'code': '600519', 'name': '贵州茅台', 'industry': '酒、饮料和精制茶制造业'},
        {'code': '600809', 'name': '山西汾酒', 'industry': '酒、饮料和精制茶制造业'},
        {'code': '600600', 'name': '青岛啤酒', 'industry': '酒、饮料和精制茶制造业'},
        {'code': '000858', 'name': '五粮液', 'industry': '酒、饮料和精制茶制造业'},
    ]
    assert resolve_company_mentions('茅台 2023 年 ROA 是多少', c15_companies)['company']['code'] == '600519'
    assert resolve_company_mentions('600809 近三年毛利率', c15_companies)['company']['code'] == '600809'
    assert resolve_company_mentions('青啤 2024 年净现比', c15_companies)['company']['code'] == '600600'
    # Industry word must NOT false-trigger company match
    assert resolve_company_mentions('在酒、饮料和精制茶制造业对比两组的净利率', c15_companies)['status'] == 'none'

    demo_companies = [
        {'code': '001', 'name': '甲制造', 'industry': '制造业'},
        {'code': '002', 'name': '乙制造', 'industry': '制造业'},
    ]
    assert resolve_company_mentions('在制造业中，应收比营收涨得快', demo_companies)['status'] == 'none'
    assert resolve_company_mentions('制造公司 2023 年 ROA 是多少', demo_companies)['status'] == 'ambiguous'
    assert resolve_company_mentions('茅台 2023 年 ROA', demo_companies)['status'] == 'not_in_snapshot'

    assert extract_mentioned_metrics('2023 年应收比营收多涨了多少') == ['ar_minus_revenue_growth_pp']
    assert extract_mentioned_metrics('近三年毛利率和资产负债率走势') == ['gross_margin_pct', 'debt_to_assets']


def test_q3a_demo_hand_calculated_fractions_and_multiyear_trend(tmp_path):
    blob, _, meta = load_sample('demo')
    db = tmp_path / 'demo_q3a.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='s_demo')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_demo')

    # Hand-calc verify demo:001 (甲制造)
    # 2022: ar=100, rev=1000, assets=1000, profit=50
    # 2023: ar=120, rev=1000, assets=1000, profit=80 -> gap = +20pp (20/1), roa_2023 = 8% (8/1)
    # 2024: ar=120, rev=1000, assets=1000, profit=60 -> roa_2024 = 6% (6/1), down=True
    plan = {
        'task': 'company_lookup',
        'sample': 'demo',
        'year': 2023,
        'industry': '制造业',
        'company_code': '001',
        'metrics': ['ar_minus_revenue_growth_pp', 'roa'],
        'years': [2023, 2024],
        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
    }
    val = validate_plan(plan, ctx)
    assert val['ok'] is True

    ex = execute_confirmed_plan(
        {'status': 'executable', 'validation': val, 'plan': plan},
        confirmed=True,
        context=ctx,
        db_path=db,
        snapshot_id=sid,
        session_id='s_demo',
    )
    res = ex['result']
    assert res['excluded'] == {}
    assert len(res['records']) == 1
    rec = res['records'][0]
    assert rec['code'] == '001'
    gap_series = rec['metrics']['ar_minus_revenue_growth_pp']['series']
    assert gap_series[0]['year'] == 2023 and Fraction(gap_series[0]['value_fraction']) == Fraction(20, 1)
    assert gap_series[1]['year'] == 2024 and Fraction(gap_series[1]['value_fraction']) == Fraction(350, 143)
    assert gap_series[1]['delta_from_prev_fraction'] == '-2510/143'
    assert gap_series[1]['direction'] == 'decrease'

    roa_series = rec['metrics']['roa']['series']
    assert Fraction(roa_series[0]['value_fraction']) == Fraction(8, 1)
    assert Fraction(roa_series[1]['value_fraction']) == Fraction(6, 1)
    assert roa_series[1]['direction'] == 'decrease'

    oc = rec['outcome_check']
    assert oc['available'] is True
    assert Fraction(oc['base_fraction']) == Fraction(8, 1)
    assert Fraction(oc['next_fraction']) == Fraction(6, 1)
    assert Fraction(oc['delta_fraction']) == Fraction(-2, 1)
    assert oc['down'] is True and oc['event_hit'] is True

    # Missing field on demo (gross_margin_pct needs cost_of_revenue)
    bad_field = validate_plan(
        {**plan, 'metrics': ['gross_margin_pct'], 'years': [2023], 'outcome': None},
        ctx,
    )
    assert bad_field['ok'] is False and bad_field['status'] == 'missing_data'


def test_q3a_annual_closed_loop_and_tamper_localization(tmp_path):
    blob, _, meta = load_sample('annual')
    db = tmp_path / 'ann_q3a.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='annual', owner_session='s_ann')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_ann')

    intent_res = interpret_question(
        '茅台 2023 年应收比营收多涨了多少？第二年 ROA 降了吗？',
        ctx,
        backend=RuleIntentBackend(),
    )
    assert intent_res['status'] in ('executable', 'executable_with_defaults')
    assert intent_res['plan']['task'] == 'company_lookup'
    assert intent_res['plan']['company_code'] == '600519'
    assert intent_res['plan']['years'] == [2023]
    assert intent_res['plan']['metrics'] == ['ar_minus_revenue_growth_pp']
    assert intent_res['plan']['outcome'] == {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}

    ex = execute_confirmed_plan(intent_res, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='s_ann')
    rec = ex['result']['records'][0]
    assert rec['code'] == '600519'
    # Verify exact hand-calculated Fraction against CSV numbers
    # AR 2022=20937144, 2023=60373410.41 -> AR growth = 3943626641/20937144 %
    # REV 2022=124099843771.99, 2023=147693604994.14
    ar22, ar23 = Fraction('20937144.00'), Fraction('60373410.41')
    rev22, rev23 = Fraction('124099843771.99'), Fraction('147693604994.14')
    expected_gap = (ar23 - ar22) * 100 / ar22 - (rev23 - rev22) * 100 / rev22
    actual_gap = Fraction(rec['metrics']['ar_minus_revenue_growth_pp']['series'][0]['value_fraction'])
    assert actual_gap == expected_gap
    assert rec['outcome_check']['available'] is True

    study = create_study(db, session_id='s_ann', snapshot_id=sid, question='茅台单公司检验')
    register_execution(db, study_id=study, session_id='s_ann', execution=ex, is_primary=True, round_no=1)
    out_dir = tmp_path / 'ann_bundle'
    rep = generate_study_report(db, study_id=study, session_id='s_ann', output_dir=out_dir)
    assert '贵州茅台' in rep['report_md'] and '600519' in rep['report_md']
    assert len(rep['claims']['verified_claims']) == 2
    assert all(c['kind'] == 'task_claim' for c in rep['claims']['verified_claims'])

    zip_path = tmp_path / 'q3a_ann.zip'
    zip_path.write_bytes(build_report_bundle_zip(rep))
    assert verify_bundle(zip_path)['ok'] is True

    # Tamper tests (updating manifest sha256 each time so semantic verification must catch them)
    def _reset_dir(name: str) -> Path:
        td = tmp_path / f'tamper_{name}'
        td.mkdir(parents=True, exist_ok=True)
        for rel, bbytes in rep['files'].items():
            p = td / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(bbytes)
        return td

    # 1. Tamper value in results.json
    t1 = _reset_dir('val')
    r1 = json.loads((t1 / 'results.json').read_text(encoding='utf-8'))
    r1['results'][0]['result']['records'][0]['metrics']['ar_minus_revenue_growth_pp']['series'][0]['value'] += 1.0
    rehash_manifest(t1, 'results.json', json.dumps(r1, ensure_ascii=False, indent=2).encode('utf-8'))
    v1 = verify_bundle(t1)
    assert v1['ok'] is False and v1['first_mismatch']['file'] == 'results.json' and v1['first_mismatch']['field'] == 'metric_value'

    # 2. Tamper raw_fractions in results.json
    t2 = _reset_dir('raw')
    r2 = json.loads((t2 / 'results.json').read_text(encoding='utf-8'))
    r2['results'][0]['result']['records'][0]['metrics']['ar_minus_revenue_growth_pp']['series'][0]['raw_fractions']['ar@2023'] = '999/1'
    rehash_manifest(t2, 'results.json', json.dumps(r2, ensure_ascii=False, indent=2).encode('utf-8'))
    v2 = verify_bundle(t2)
    assert v2['ok'] is False and v2['first_mismatch']['file'] == 'results.json' and v2['first_mismatch']['field'] == 'raw_values'

    # 3. Tamper outcome_check.down in results.json
    t3 = _reset_dir('outcome')
    r3 = json.loads((t3 / 'results.json').read_text(encoding='utf-8'))
    oc3 = r3['results'][0]['result']['records'][0]['outcome_check']
    oc3['down'] = not oc3['down']
    rehash_manifest(t3, 'results.json', json.dumps(r3, ensure_ascii=False, indent=2).encode('utf-8'))
    v3 = verify_bundle(t3)
    assert v3['ok'] is False and v3['first_mismatch']['file'] == 'results.json' and v3['first_mismatch']['field'] == 'outcome'

    # 4. Tamper claims.json value_fraction
    t4 = _reset_dir('claims')
    c4 = json.loads((t4 / 'claims.json').read_text(encoding='utf-8'))
    c4['verified_claims'][0]['claim']['value_fraction'] = '1234/1'
    rehash_manifest(t4, 'claims.json', json.dumps(c4, ensure_ascii=False, indent=2).encode('utf-8'))
    v4 = verify_bundle(t4)
    assert v4['ok'] is False and v4['first_mismatch']['file'] == 'claims.json' and v4['first_mismatch']['field'] == 'value_fraction'

    # 5. Tamper task_version
    t5 = _reset_dir('tver')
    r5 = json.loads((t5 / 'results.json').read_text(encoding='utf-8'))
    r5['results'][0]['task_version'] = '9.9.9'
    rehash_manifest(t5, 'results.json', json.dumps(r5, ensure_ascii=False, indent=2).encode('utf-8'))
    v5 = verify_bundle(t5)
    assert v5['ok'] is False and v5['first_mismatch']['field'] == 'task_version'

    # 6. Tamper zh_name in results.json
    t6 = _reset_dir('zh')
    r6 = json.loads((t6 / 'results.json').read_text(encoding='utf-8'))
    r6['results'][0]['result']['records'][0]['metrics']['ar_minus_revenue_growth_pp']['zh_name'] = '资产负债率'
    rehash_manifest(t6, 'results.json', json.dumps(r6, ensure_ascii=False, indent=2).encode('utf-8'))
    v6 = verify_bundle(t6)
    assert v6['ok'] is False and v6['first_mismatch']['file'] == 'results.json' and v6['first_mismatch']['field'] == 'zh_name'


def test_q3a_rule_backend_prompts_clarify_followups_and_non_regression(tmp_path):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'c15_rules.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_rule')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_rule')
    rb = RuleIntentBackend()

    # 1. Single-year + outcome
    q1 = interpret_question('茅台 2023 年应收比营收多涨了多少？第二年 ROA 降了吗？', ctx, backend=rb)
    assert q1['status'] in ('executable', 'executable_with_defaults')
    assert q1['plan']['company_code'] == '600519' and q1['plan']['years'] == [2023]
    assert q1['plan']['outcome']['metric'] == 'roa'

    # 2. "近三年" trend
    q2 = interpret_question('汾酒近三年毛利率怎么变的', ctx, backend=rb)
    assert q2['status'] in ('executable', 'executable_with_defaults')
    assert q2['plan']['task'] == 'company_lookup' and q2['plan']['company_code'] == '600809'
    assert q2['plan']['years'] == [2022, 2023, 2024]
    assert q2['plan']['metrics'] == ['gross_margin_pct']

    # 3. Multi-metric explicit range
    q3 = interpret_question('青岛啤酒 2021-2024 年销售净利率和资产负债率走势', ctx, backend=rb)
    assert q3['plan']['task'] == 'company_lookup' and q3['plan']['company_code'] == '600600'
    assert q3['plan']['years'] == [2021, 2022, 2023, 2024]
    assert q3['plan']['metrics'] == ['net_margin', 'debt_to_assets']

    # 4. Stock code lookup
    q4 = interpret_question('600519 2024年ROE是多少', ctx, backend=rb)
    assert q4['plan']['task'] == 'company_lookup' and q4['plan']['company_code'] == '600519'
    assert q4['plan']['metrics'] == ['roe'] and q4['plan']['years'] == [2024]

    # 5. Multiple v2 operational/cashflow metrics
    q5 = interpret_question('泸州老窖 2023 年应收账款周转天数和自由现金流', ctx, backend=rb)
    assert q5['plan']['company_code'] == '000568'
    assert q5['plan']['metrics'] == ['ar_turnover_days', 'free_cash_flow'] and q5['plan']['years'] == [2023]

    # 6. Follow-up on company_lookup
    fu = interpret_question(
        '换成五粮液，看 2022 到 2024 年净现比',
        ctx,
        parent_plan=q2['plan'],
        parent_plan_id='PL_PARENT',
        backend=rb,
    )
    assert fu['status'] in ('executable', 'executable_with_defaults')
    assert fu['plan']['company_code'] == '000858'
    assert fu['plan']['years'] == [2022, 2023, 2024]
    assert fu['plan']['metrics'] == ['ocf_to_profit']
    assert fu['same_universe'] is False

    # 7. Ambiguous company clarification + pending_clarification resolution (on C15 snapshot)
    amb = interpret_question('啤酒公司 2023 年毛利率是多少', ctx, backend=rb)
    assert amb['status'] == 'clarify' and amb['clarification']['kind'] == 'ambiguous_company'
    resolved = interpret_question(
        '青岛啤酒（600600）',
        ctx,
        backend=rb,
        pending_clarification={
            'kind': 'ambiguous_company',
            'original_question': '啤酒公司 2023 年毛利率是多少',
            'question': amb['clarification']['question'],
            'options': amb['clarification']['options'],
        },
    )
    assert resolved['status'] in ('executable', 'executable_with_defaults')
    assert resolved['plan']['company_code'] == '600600'

    # 8. Time-window parsing fidelity
    assert interpret_question('汾酒2021年至2024年毛利率怎么变的', ctx, backend=rb)['plan']['years'] == [2021, 2022, 2023, 2024]
    assert interpret_question('汾酒2021年和2024年毛利率怎么变的', ctx, backend=rb)['plan']['years'] == [2021, 2024]
    assert interpret_question('汾酒近三年毛利率怎么变的', ctx, backend=rb)['plan']['years'] == [2022, 2023, 2024]
    q5y = interpret_question('汾酒近五年毛利率怎么变的', ctx, backend=rb)
    assert q5y['status'] == 'missing_data' and 2020 in (q5y['missing'] or {}).get('missing_years', [])

    # 9. Out-of-bounds rejection stays rejected, compare & screen stay intact
    rej = interpret_question('联网查一下茅台最新股价', ctx, backend=rb)
    assert rej['status'] == 'rejected'
    cmp_q = interpret_question('在酒、饮料和精制茶制造业中，2023年应收账款增速高于营收增速的公司，次年ROA更容易下降吗？', ctx, backend=rb)
    assert cmp_q['plan']['task'] == 'compare'
    scr_q = interpret_question('筛选毛利率高于60%的公司', ctx, backend=rb)
    assert scr_q['plan']['task'] == 'screen'


def test_q3a_real_d23_c15_snapshot_integration_and_offline_replay(tmp_path):
    from finance_lab.storage import get_field_provenance
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'real_d23_q3a.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_real')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_real')

    # Arbitrary user upload (sample_key=None) must stay declared
    up_sid = import_snapshot(db, blob, meta, sample_key=None, owner_session='s_upload')['snapshot_id']
    up_prov = get_field_provenance(db, up_sid, '600809', year=2023, session_id='s_upload')
    assert all(r['verify_status'] == 'declared' for r in up_prov)

    svc = StudyService(DuckDBStudyStore(db))
    p1 = svc.parse_question(
        's_real',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        question='汾酒近三年毛利率怎么变的',
        mode='rule',
    )
    assert p1['candidate']['plan']['task'] == 'company_lookup'
    c1 = svc.confirm_and_execute(
        's_real',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        candidate_digest=p1['candidate_digest'],
        operation_id=p1['operation_id'],
        expected_revision=p1['expected_revision'],
    )
    assert c1['execution']['e1']['result_id'].startswith('RS_')
    exp = svc.export_study('s_real', study_id=c1['study_id'])

    # Spot-checked years 2023-2024 are 'verified' (已核对原文); 2021-2022 are 'auto_verified' (自动校验通过)
    assert '山西汾酒' in exp['report_md'] and '600809' in exp['report_md']
    assert 'gross_margin_pct' in exp['report_md']
    assert '个百分点' in exp['report_md']
    assert '已核对原文' in exp['report_md']
    assert '自动校验通过' in exp['report_md']

    zip_path = tmp_path / 'c15_q3a_fenjiu.zip'
    zip_path.write_bytes(exp['zip_bytes'])
    assert verify_bundle(zip_path)['ok'] is True

    # Tampering delta_from_prev in multi-year trend must be caught
    td_dir = tmp_path / 'tamper_delta_num'
    import zipfile as _zf
    with _zf.ZipFile(io.BytesIO(exp['zip_bytes'])) as zf:
        zf.extractall(td_dir)
    r_td = json.loads((td_dir / 'results.json').read_text(encoding='utf-8'))
    r_td['results'][0]['result']['records'][0]['metrics']['gross_margin_pct']['series'][-1]['delta_from_prev'] = 999.0
    rehash_manifest(td_dir, 'results.json', json.dumps(r_td, ensure_ascii=False, indent=2).encode('utf-8'))
    v_td = verify_bundle(td_dir)
    assert v_td['ok'] is False and v_td['first_mismatch']['field'] == 'delta_from_prev'

    # Non-percentage metric (free_cash_flow) keeps '元' in delta
    p_fcf = interpret_question('茅台近三年自由现金流怎么变的', ctx, backend=RuleIntentBackend())
    ex_fcf = execute_confirmed_plan(p_fcf, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='s_real')
    st_fcf = create_study(db, session_id='s_real', snapshot_id=sid, question='茅台自由现金流')
    register_execution(db, study_id=st_fcf, session_id='s_real', execution=ex_fcf, is_primary=True, round_no=1)
    rep_fcf = generate_study_report(db, study_id=st_fcf, session_id='s_real')
    assert '元' in rep_fcf['report_md'] and '个百分点' not in rep_fcf['report_md'].split('指标口径（`free_cash_flow`')[1].split('## 3.')[0]
    assert verify_bundle(zip_path)['ok'] is True

    # Verify Qingdao Beer missing notes_receivable for ar_and_notes does NOT silently fill zero
    p_qd = interpret_question('青岛啤酒 2023 年应收票据及应收账款合计是多少', ctx, backend=RuleIntentBackend())
    ex_qd = execute_confirmed_plan(p_qd, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id='s_real')
    pt_23 = ex_qd['result']['records'][0]['metrics']['ar_and_notes']['series'][0]
    assert pt_23['available'] is False and pt_23['value'] is None
