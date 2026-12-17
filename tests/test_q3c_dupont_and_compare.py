# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Closed-loop Q3c tests: DupontTask + CompareTask Fisher & permutation tests, replay, and tamper detection."""
from __future__ import annotations

import csv
import io
import json
import random
import zipfile

import pytest

from finance_lab.intent import RuleIntentBackend, interpret_question, validate_plan
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import verify_bundle
from finance_lab.samples import load_sample
from finance_lab.stats_engine import NON_RANDOM_SAMPLE_DISCLAIMER
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StudyService
from tests.bundle_tools import rehash_manifest


def _make_compare_csv(rows: list[dict[str, object]], *, shuffle_seed: int | None = None) -> tuple[bytes, dict]:
    fieldnames = ['code', 'name', 'industry', 'year', 'ar', 'revenue', 'assets', 'profit']
    ordered = list(rows)
    if shuffle_seed is not None:
        random.Random(shuffle_seed).shuffle(ordered)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(ordered)
    meta = {
        'dataset_name': 'syn_q3c_compare',
        'schema_version': '2.0',
        'source': 'synthetic',
        'unit': '元',
        'scope': '合并',
        'industry_version': 'syn_v1',
        'as_of': '2024-12-31',
        'fields': ['ar', 'revenue', 'assets', 'profit'],
    }
    return buf.getvalue().encode('utf-8'), meta


def _six_company_panel() -> list[dict[str, object]]:
    # Year 2022 -> 2023 -> 2024:
    # Observed (ar_growth - rev_growth > 0 in 2023): C01, C02, C03 (all ROA decrease in 2024 -> 3/3)
    # Control  (ar_growth - rev_growth <= 0 in 2023): C04, C05, C06 (all ROA increase in 2024 -> 0/3)
    specs = [
        ('C01', '观察甲', [200, 180, 120], [100, 120, 120]),  # ROA 10% -> 10% -> 8%? Wait: assets avg=100, profit 10->12->8
        ('C02', '观察乙', [200, 180, 120], [100, 120, 120]),
        ('C03', '观察丙', [200, 180, 120], [100, 120, 120]),
        ('C04', '对照甲', [100, 120, 150], [100, 100, 100]),
        ('C05', '对照乙', [100, 120, 150], [100, 100, 100]),
        ('C06', '对照丙', [100, 120, 150], [100, 100, 100]),
    ]
    rows: list[dict[str, object]] = []
    # Exact cleaner construction:
    # Assets = 1000 every year so avg_assets = 1000.
    # C01..C03 (obs): 2022 ar=100, rev=100, profit=100 (ROA=10%);
    #                 2023 ar=150 (+50%), rev=110 (+10%), profit=120 (ROA=12%);
    #                 2024 ar=160, rev=120, profit=60+10*idx (ROA=6%/7%/8% < 12% => decrease, diff=-6,-5,-4 pp)
    # C04..C06 (ctrl): 2022 ar=100, rev=100, profit=100 (ROA=10%);
    #                  2023 ar=100 (0%), rev=120 (+20%), profit=100 (ROA=10%);
    #                  2024 ar=110, rev=130, profit=110+10*idx (ROA=11%/12%/13% > 10% => increase, diff=+1,+2,+3 pp)
    for idx, code in enumerate(('C01', 'C02', 'C03')):
        rows.extend([
            {'code': code, 'name': f'观察{idx}', 'year': 2022, 'industry': '测试业', 'ar': 100, 'revenue': 100, 'assets': 1000, 'profit': 100},
            {'code': code, 'name': f'观察{idx}', 'year': 2023, 'industry': '测试业', 'ar': 150, 'revenue': 110, 'assets': 1000, 'profit': 120},
            {'code': code, 'name': f'观察{idx}', 'year': 2024, 'industry': '测试业', 'ar': 160, 'revenue': 120, 'assets': 1000, 'profit': 60 + 10 * idx},
        ])
    for idx, code in enumerate(('C04', 'C05', 'C06')):
        rows.extend([
            {'code': code, 'name': f'对照{idx}', 'year': 2022, 'industry': '测试业', 'ar': 100, 'revenue': 100, 'assets': 1000, 'profit': 100},
            {'code': code, 'name': f'对照{idx}', 'year': 2023, 'industry': '测试业', 'ar': 100, 'revenue': 120, 'assets': 1000, 'profit': 100},
            {'code': code, 'name': f'对照{idx}', 'year': 2024, 'industry': '测试业', 'ar': 110, 'revenue': 130, 'assets': 1000, 'profit': 110 + 10 * idx},
        ])
    return rows


def test_dupont_c15_closed_loop_followup_and_tamper(tmp_path):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'c15_dupont.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_dp')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_dp')
    svc = StudyService(DuckDBStudyStore(db))

    parsed = svc.parse_question(
        's_dp',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        question='对茅台做2023到2024年杜邦分解',
        mode='rule',
    )
    cand = parsed['candidate']
    assert cand['status'] == 'executable'
    assert cand['plan']['task'] == 'dupont'
    assert cand['plan']['company_code'] == '600519'
    assert cand['plan']['base_year'] == 2023 and cand['plan']['year'] == 2024

    conf = svc.confirm_and_execute(
        's_dp',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        candidate_digest=parsed['candidate_digest'],
        operation_id=parsed['operation_id'],
        expected_revision=parsed['expected_revision'],
    )
    res = conf['execution']['result']
    g0 = res['groups'][0]
    assert g0['available'] is True and g0['identity_exact'] is True
    assert g0['dominant_factors'] == ['asset_turnover']
    assert g0['order_sensitive'] is False
    assert g0['delta_roe_pp'] == pytest.approx(2.250453, abs=1e-5)

    exp = svc.export_study('s_dp', study_id=conf['study_id'])
    assert '归母销售净利率' in exp['report_md']
    assert '总资产周转率' in exp['report_md']
    assert '归母权益乘数' in exp['report_md']
    assert '顺序稳健' in exp['report_md']
    zpath = tmp_path / 'dupont_c15.zip'
    zpath.write_bytes(exp['zip_bytes'])
    assert verify_bundle(zpath)['ok'] is True

    # Follow-up: switch to 逆序 & 五粮液
    fu = interpret_question(
        '换成五粮液并按逆序分解',
        ctx,
        parent_plan=cand['plan'],
        parent_plan_id='PL_DP1',
        backend=RuleIntentBackend(),
    )
    assert fu['status'] == 'executable'
    assert fu['plan']['company_code'] == '000858'
    assert fu['plan']['chain_order'][0] == 'equity_multiplier'

    # Semantic tamper checks on Dupont ZIP
    for t_mode in (
        'contributions_fraction',
        'contributions_pp',
        'reverse_contributions_pp',
        'dominant_factors',
        'order_sensitive',
        'delta_roe_pp',
        'claim',
    ):
        tdir = tmp_path / f'tamper_dp_{t_mode}'
        with zipfile.ZipFile(io.BytesIO(exp['zip_bytes'])) as zf:
            zf.extractall(tdir)
        if t_mode == 'claim':
            cobj = json.loads((tdir / 'claims.json').read_text(encoding='utf-8'))
            cobj['verified_claims'][0]['claim']['dominant_factors'] = ['equity_multiplier']
            rehash_manifest(tdir, 'claims.json', json.dumps(cobj, ensure_ascii=False, indent=2).encode('utf-8'))
        else:
            robj = json.loads((tdir / 'results.json').read_text(encoding='utf-8'))
            r_in = robj['results'][0]['result']
            if t_mode == 'contributions_fraction':
                r_in['records'][0]['contributions_fraction']['asset_turnover'] = '1/1'
            elif t_mode == 'contributions_pp':
                r_in['groups'][0]['contributions_pp']['asset_turnover'] = 999
            elif t_mode == 'reverse_contributions_pp':
                r_in['groups'][0]['reverse_contributions_pp']['asset_turnover'] = 999
            elif t_mode == 'dominant_factors':
                r_in['records'][0]['dominant_factors'] = ['equity_multiplier']
            elif t_mode == 'order_sensitive':
                r_in['records'][0]['order_sensitive'] = True
            else:
                r_in['records'][0]['delta_roe_pp'] = 9.99
            rehash_manifest(tdir, 'results.json', json.dumps(robj, ensure_ascii=False, indent=2).encode('utf-8'))
        assert verify_bundle(tdir)['ok'] is False


def test_compare_fisher_and_permutation_replay_order_invariance_and_tamper(tmp_path):
    rows = _six_company_panel()
    blob_a, meta_a = _make_compare_csv(rows)
    blob_b, meta_b = _make_compare_csv(rows, shuffle_seed=999)
    csv_a_path = tmp_path / 'syn_a.csv'
    csv_a_path.write_bytes(blob_a)

    db_a = tmp_path / 'cmp_a.duckdb'
    db_b = tmp_path / 'cmp_b.duckdb'
    sid_a = import_snapshot(db_a, blob_a, meta_a, owner_session='s_ca')['snapshot_id']
    sid_b = import_snapshot(db_b, blob_b, meta_b, owner_session='s_cb')['snapshot_id']
    ctx_a = get_snapshot_coverage(db_a, sid_a, session_id='s_ca')
    ctx_b = get_snapshot_coverage(db_b, sid_b, session_id='s_cb')

    # 1. Fisher exact test on event_rate (N=6: 3/3 vs 0/3 -> p = 1/10, non-v01 net_margin so CompareTask.execute runs)
    svc_a = StudyService(DuckDBStudyStore(db_a))
    p_er = svc_a.parse_question('s_ca', snapshot_id=sid_a, dataset_key='syn_a', context=ctx_a, question='应收比营收增速快，次年销售净利率更容易下降吗', mode='rule')
    c_er = svc_a.confirm_and_execute(
        's_ca',
        snapshot_id=sid_a,
        dataset_key='syn_a',
        context=ctx_a,
        candidate_digest=p_er['candidate_digest'],
        operation_id=p_er['operation_id'],
        expected_revision=p_er['expected_revision'],
    )
    st_er = c_er['execution']['result']['stat_test']
    assert st_er['method'] == 'fisher_exact' and st_er['suppressed'] is False
    assert st_er['p_value_fraction'] == '1/10'
    exp_er = svc_a.export_study('s_ca', study_id=c_er['study_id'])
    assert 'Fisher 双侧精确检验' in exp_er['report_md']
    assert NON_RANDOM_SAMPLE_DISCLAIMER in exp_er['report_md']
    zp_er = tmp_path / 'cmp_fisher.zip'
    zp_er.write_bytes(exp_er['zip_bytes'])
    assert verify_bundle(zp_er, csv_path=csv_a_path)['ok'] is True

    # Tamper Fisher p_value, table.a, p_obs_fraction & claim
    for t_mode in ('p_value', 'p_value_fraction', 'table.a', 'p_obs_fraction', 'claim'):
        tdir = tmp_path / f'tamper_er_{t_mode}'
        with zipfile.ZipFile(io.BytesIO(exp_er['zip_bytes'])) as zf:
            zf.extractall(tdir)
        if t_mode == 'claim':
            cobj = json.loads((tdir / 'claims.json').read_text(encoding='utf-8'))
            fc = next(c for c in cobj['verified_claims'] if c['claim'].get('subtype') == 'fisher_exact')
            fc['claim']['p_value_fraction'] = '1/20'
            rehash_manifest(tdir, 'claims.json', json.dumps(cobj, ensure_ascii=False, indent=2).encode('utf-8'))
        else:
            robj = json.loads((tdir / 'results.json').read_text(encoding='utf-8'))
            st_obj = robj['results'][0]['result']['stat_test']
            if t_mode == 'table.a':
                st_obj['table']['a'] = 999
            elif t_mode == 'p_obs_fraction':
                st_obj['p_obs_fraction'] = '1/2'
            else:
                st_obj[t_mode] = 0.05 if t_mode == 'p_value' else '1/20'
            rehash_manifest(tdir, 'results.json', json.dumps(robj, ensure_ascii=False, indent=2).encode('utf-8'))
        assert verify_bundle(tdir, csv_path=csv_a_path)['ok'] is False

    # 2. Permutation test on mean_diff + row-order invariance across shuffled CSVs
    svc_b = StudyService(DuckDBStudyStore(db_b))
    q_md = '应收比营收增速快，次年ROA降得更多吗'
    p_md_a = svc_a.parse_question('s_ca', snapshot_id=sid_a, dataset_key='syn_a2', context=ctx_a, question=q_md, mode='rule')
    c_md_a = svc_a.confirm_and_execute(
        's_ca',
        snapshot_id=sid_a,
        dataset_key='syn_a2',
        context=ctx_a,
        candidate_digest=p_md_a['candidate_digest'],
        operation_id=p_md_a['operation_id'],
        expected_revision=p_md_a['expected_revision'],
    )
    p_md_b = svc_b.parse_question('s_cb', snapshot_id=sid_b, dataset_key='syn_b2', context=ctx_b, question=q_md, mode='rule')
    c_md_b = svc_b.confirm_and_execute(
        's_cb',
        snapshot_id=sid_b,
        dataset_key='syn_b2',
        context=ctx_b,
        candidate_digest=p_md_b['candidate_digest'],
        operation_id=p_md_b['operation_id'],
        expected_revision=p_md_b['expected_revision'],
    )
    st_a = c_md_a['execution']['result']['stat_test']
    st_b = c_md_b['execution']['result']['stat_test']
    assert st_a['method'] == 'permutation_mean_diff'
    assert st_a['perm_algorithm'] == 'perm_mean_diff_v1'
    assert st_a['extreme_count'] == st_b['extreme_count']
    assert st_a['p_value_fraction'] == st_b['p_value_fraction']

    exp_md = svc_a.export_study('s_ca', study_id=c_md_a['study_id'])
    assert '均值差置换检验' in exp_md['report_md']
    assert NON_RANDOM_SAMPLE_DISCLAIMER in exp_md['report_md']
    zp_md = tmp_path / 'cmp_perm.zip'
    zp_md.write_bytes(exp_md['zip_bytes'])
    assert verify_bundle(zp_md, csv_path=csv_a_path)['ok'] is True

    # Tamper permutation metadata/results & claim
    for t_mode in ('permutation_seed', 'n_permutations', 'perm_algorithm', 'extreme_count', 'p_value_fraction', 'p_value', 'obs_diff', 'n1', 'claim'):
        tdir = tmp_path / f'tamper_perm_{t_mode}'
        with zipfile.ZipFile(io.BytesIO(exp_md['zip_bytes'])) as zf:
            zf.extractall(tdir)
        if t_mode == 'claim':
            cobj = json.loads((tdir / 'claims.json').read_text(encoding='utf-8'))
            cobj['verified_claims'][0]['claim']['extreme_count'] = 999
            rehash_manifest(tdir, 'claims.json', json.dumps(cobj, ensure_ascii=False, indent=2).encode('utf-8'))
        else:
            robj = json.loads((tdir / 'results.json').read_text(encoding='utf-8'))
            st_obj = robj['results'][0]['result']['stat_test']
            if t_mode == 'permutation_seed':
                st_obj['permutation_seed'] = 99
            elif t_mode == 'n_permutations':
                st_obj['n_permutations'] = 500
            elif t_mode == 'perm_algorithm':
                st_obj['perm_algorithm'] = 'perm_mean_diff_v2'
            elif t_mode == 'extreme_count':
                st_obj['extreme_count'] = 999
            elif t_mode == 'p_value_fraction':
                st_obj['p_value_fraction'] = '1/2001'
            elif t_mode == 'obs_diff':
                st_obj['obs_diff'] = 999
            elif t_mode == 'n1':
                st_obj['n1'] = 999
            else:
                st_obj['p_value'] = 0.0001
            rehash_manifest(tdir, 'results.json', json.dumps(robj, ensure_ascii=False, indent=2).encode('utf-8'))
        assert verify_bundle(tdir, csv_path=csv_a_path)['ok'] is False

    # Extreme n_permutations rejected by validate_plan
    bad_plan = dict(p_md_a['candidate']['plan'], n_permutations=100)
    assert validate_plan(bad_plan, ctx_a)['ok'] is False


def test_q3c_v01_fisher_significance_followup_and_custom_perm_params(tmp_path):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'c15_v01_perm.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_v01p')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_v01p')
    svc = StudyService(DuckDBStudyStore(db))
    rb = RuleIntentBackend()

    # Standard v0.1 ROA compare still outputs Fisher exact test + disclaimer in report
    p_std = svc.parse_question('s_v01p', snapshot_id=sid, dataset_key='c15', context=ctx, question='2023年应收比营收增速快，次年ROA更容易下降吗？这个差异显著吗？', mode='rule')
    c_std = svc.confirm_and_execute(
        's_v01p',
        snapshot_id=sid,
        dataset_key='c15',
        context=ctx,
        candidate_digest=p_std['candidate_digest'],
        operation_id=p_std['operation_id'],
        expected_revision=p_std['expected_revision'],
    )
    exp_std = svc.export_study('s_v01p', study_id=c_std['study_id'])
    assert 'Fisher' in exp_std['report_md'] and NON_RANDOM_SAMPLE_DISCLAIMER in exp_std['report_md']

    # Followup "这个差异显著吗" & "显著吗" via StudyService on event_rate
    for sig_q in ('这个差异显著吗', '显著吗'):
        fu_svc = svc.parse_question('s_v01p', snapshot_id=sid, dataset_key='c15', context=ctx, question=sig_q, mode='rule')
        assert fu_svc['candidate']['status'] == 'executable'
        assert fu_svc['candidate']['plan'] == p_std['candidate']['plan']
        c_fu = svc.confirm_and_execute(
            's_v01p',
            snapshot_id=sid,
            dataset_key='c15',
            context=ctx,
            candidate_digest=fu_svc['candidate_digest'],
            operation_id=fu_svc['operation_id'],
            expected_revision=fu_svc['expected_revision'],
        )
        exp_fu = svc.export_study('s_v01p', study_id=c_fu['study_id'])
        assert 'Fisher' in exp_fu['report_md'] and NON_RANDOM_SAMPLE_DISCLAIMER in exp_fu['report_md']

    # Followup "这个差异显著吗" via StudyService on default mean_diff (42, 2000) & custom mean_diff (7, 500)
    for idx_m, (q_m, exp_seed, exp_n) in enumerate([
        ('2023年应收比营收增速快，次年ROA降得更多吗', 42, 2000),
        ('2023年应收比营收增速快，次年ROA降得更多吗，用500次置换，随机种子7', 7, 500),
    ]):
        sess_m = f's_sig_m{idx_m}'
        sid_m = import_snapshot(db, blob, meta, sample_key='c15', owner_session=sess_m)['snapshot_id']
        ctx_m = get_snapshot_coverage(db, sid_m, session_id=sess_m)
        p_m = svc.parse_question(sess_m, snapshot_id=sid_m, dataset_key='c15', context=ctx_m, question=q_m, mode='rule')
        c_m = svc.confirm_and_execute(
            sess_m,
            snapshot_id=sid_m,
            dataset_key='c15',
            context=ctx_m,
            candidate_digest=p_m['candidate_digest'],
            operation_id=p_m['operation_id'],
            expected_revision=p_m['expected_revision'],
        )
        fu_m = svc.parse_question(sess_m, snapshot_id=sid_m, dataset_key='c15', context=ctx_m, question='这个差异显著吗', mode='rule')
        assert fu_m['candidate']['status'] == 'executable'
        assert fu_m['candidate']['plan'] == p_m['candidate']['plan']
        assert fu_m['candidate']['plan']['permutation_seed'] == exp_seed
        assert fu_m['candidate']['plan']['n_permutations'] == exp_n
        assert fu_m['candidate']['plan']['perm_algorithm'] == 'perm_mean_diff_v1'
        c_fu_m = svc.confirm_and_execute(
            sess_m,
            snapshot_id=sid_m,
            dataset_key='c15',
            context=ctx_m,
            candidate_digest=fu_m['candidate_digest'],
            operation_id=fu_m['operation_id'],
            expected_revision=fu_m['expected_revision'],
        )
        assert c_fu_m['execution']['result']['stat_test']['permutation_seed'] == exp_seed
        assert c_fu_m['execution']['result']['stat_test']['n_permutations'] == exp_n

    # No parent study -> significance query must clarify (missing_parent_for_significance)
    sid_np = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s_no_parent')['snapshot_id']
    ctx_np = get_snapshot_coverage(db, sid_np, session_id='s_no_parent')
    no_parent = svc.parse_question('s_no_parent', snapshot_id=sid_np, dataset_key='c15_new', context=ctx_np, question='这个差异显著吗', mode='rule')
    assert no_parent['candidate']['status'] == 'clarify'
    assert no_parent['candidate']['clarification']['kind'] == 'missing_parent_for_significance'

    # Plain ROE attribution routes to dupont & default chain_order is recorded
    p_plain_dp = interpret_question('茅台 ROE 从 2023 到 2024 年的变化，主要是哪个因素造成的', ctx, backend=rb)
    assert p_plain_dp['plan']['task'] == 'dupont'
    assert p_plain_dp['plan']['chain_order'] == ['net_profit_margin_parent', 'asset_turnover', 'equity_multiplier']

    # Explicit permutation params written into plan
    p_custom = interpret_question('2023年应收比营收增速快，次年ROA降得更多吗，用500次置换，随机种子7', ctx, backend=rb)
    assert p_custom['plan']['n_permutations'] == 500
    assert p_custom['plan']['permutation_seed'] == 7
    assert p_custom['plan']['perm_algorithm'] == 'perm_mean_diff_v1'
