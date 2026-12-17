# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import json
from fractions import Fraction
from pathlib import Path

import duckdb
import pytest

from finance_lab.core import ROOT, run
from finance_lab.samples import load_sample
from finance_lab.schema import normalize_stock_code, parse_decimal_amount
from finance_lab.storage import (
    apply_crosscheck_verification,
    get_field_provenance,
    get_field_verifications,
    get_snapshot_coverage,
    import_snapshot,
    init_db,
    run_from_snapshot,
    sync_indicator_dictionary,
)
from scripts.migrate_samples import migrate_and_verify


def test_init_dict_and_metrics_view_zero_base(tmp_path):
    db = tmp_path / 'lab.duckdb'
    init_db(db)
    synced = sync_indicator_dictionary(db)
    assert synced >= 10
    # Re-sync is idempotent
    assert sync_indicator_dictionary(db) == synced

    blob, _, meta = load_sample('demo')
    zero_blob = blob.replace(b'2022,100,', b'2022,0,', 1)
    snap = import_snapshot(db, zero_blob, meta, sample_key='demo_zero')

    with duckdb.connect(str(db), read_only=True) as con:
        rows = con.execute(
            '''SELECT metric_id, value, status, missing_reason
               FROM metrics
               WHERE snapshot_id = ? AND company_id = 'SIM:001' AND year = 2023
               ORDER BY metric_id''',
            [snap['snapshot_id']],
        ).fetchall()
    by_metric = {r[0]: r[1:] for r in rows}
    assert by_metric['ar_growth_pct'][1] == 'missing'
    assert by_metric['ar_minus_revenue_growth_pp'][1] == 'missing'
    assert by_metric['roa'][1] == 'ok'
    assert by_metric['roa'][0] == pytest.approx(8.0)


@pytest.mark.parametrize(
    'sample_key,industry,op,threshold_pp',
    [
        ('demo', '制造业', 'gt', 0),
        ('demo', '制造业', 'ge', 10),
        ('demo', '制造业', 'ge', 5),
        ('demo', '制造业', 'gt', 5),
        ('annual', '白酒样本', 'gt', 0),
        ('annual', '白酒样本', 'ge', 10),
        ('annual', '白酒样本', 'ge', 170),
    ],
)
def test_snapshot_parity_with_v01(tmp_path, sample_key, industry, op, threshold_pp):
    db = tmp_path / 'parity.duckdb'
    blob, _, meta = load_sample(sample_key)
    imported = import_snapshot(db, blob, meta, sample_key=sample_key)
    expected = run(blob, year=2023, industry=industry, op=op, threshold_pp=threshold_pp)
    actual = run_from_snapshot(
        db, imported['snapshot_id'], year=2023, industry=industry, op=op, threshold_pp=threshold_pp
    )
    assert actual == expected


def test_idempotent_reimport_no_duplicates(tmp_path):
    db = tmp_path / 'idem.duckdb'
    blob, _, meta = load_sample('demo')
    first = import_snapshot(db, blob, meta, sample_key='demo')
    assert first['reused'] is False

    with duckdb.connect(str(db), read_only=True) as con:
        before = {
            t: con.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
            for t in ('snapshots', 'companies', 'industry_history', 'financials', 'field_sources')
        }

    second = import_snapshot(db, blob, meta, sample_key='demo')
    assert second['reused'] is True
    assert second['snapshot_id'] == first['snapshot_id']

    with duckdb.connect(str(db), read_only=True) as con:
        after = {
            t: con.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
            for t in ('snapshots', 'companies', 'industry_history', 'financials', 'field_sources')
        }
    assert after == before


def test_rollback_on_invalid_input_and_staging_failure(tmp_path):
    db = tmp_path / 'rollback.duckdb'
    init_db(db)
    blob, _, meta = load_sample('demo')

    # 1. Duplicate (code, year) rejected
    dup_blob = blob + b'\n' + blob.splitlines()[1]
    with pytest.raises(ValueError, match='重复'):
        import_snapshot(db, dup_blob, meta)

    # 2. Comma/percent/NA rejected
    bad_num_blob = blob.replace(b'100,1000', b'"1,00",1000', 1)
    with pytest.raises(ValueError, match='格式非法'):
        import_snapshot(db, bad_num_blob, meta)

    # 3. Unknown unit rejected
    bad_meta = {**meta, 'unit': '亿元'}
    with pytest.raises(ValueError, match='单位'):
        import_snapshot(db, blob, bad_meta)

    # 4. Simulated failure after staging leaves zero dirty rows
    with pytest.raises(RuntimeError, match='模拟暂存后故障'):
        import_snapshot(db, blob, meta, _fail_after_staging=True)

    with duckdb.connect(str(db), read_only=True) as con:
        for table in ('snapshots', 'companies', 'industry_history', 'financials', 'field_sources'):
            assert con.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


def test_industry_history_overlap_conflict_rejected(tmp_path):
    db = tmp_path / 'industry_conflict.duckdb'
    blob, _, meta = load_sample('demo')
    import_snapshot(db, blob, meta, sample_key='demo')

    # Same company '001', same standard, overlapping 2023 with conflicting industry
    modified_blob = blob.replace('001,甲,制造业,2023'.encode(), '001,甲,运输业,2023'.encode(), 1)
    with pytest.raises(ValueError, match='重叠冲突'):
        import_snapshot(db, modified_blob, meta, sample_key='demo_conflict')


def test_leading_zero_unit_scaling_and_provenance(tmp_path):
    db = tmp_path / 'prov.duckdb'
    demo_blob, _, demo_meta = load_sample('demo')
    demo_snap = import_snapshot(db, demo_blob, demo_meta, sample_key='demo')

    assert normalize_stock_code('000001') == ('SZ', '000001', 'SZ:000001')
    assert normalize_stock_code('SH600519') == ('SH', '600519', 'SH:600519')
    assert parse_decimal_amount('130', 'ar', 2) is not None

    with duckdb.connect(str(db), read_only=True) as con:
        row = con.execute(
            '''SELECT c.code, CAST(f.ar AS VARCHAR)
               FROM financials f
               JOIN companies c ON c.company_id = f.company_id
               WHERE f.snapshot_id = ? AND c.code = '001' AND f.year = 2023''',
            [demo_snap['snapshot_id']],
        ).fetchone()
    # 130 万元 -> 1300000 元；文本外形不参与数值判断，code '001' 保留前导零
    assert row is not None and row[0] == '001' and Fraction(row[1]) == 1300000

    annual_blob, _, annual_meta = load_sample('annual')
    annual_snap = import_snapshot(db, annual_blob, annual_meta, sample_key='annual')
    prov_before = {p['field']: p for p in get_field_provenance(db, annual_snap['snapshot_id'], '600519', year=2023)}
    assert prov_before['ar']['pages'] == '59–60'
    assert prov_before['profit']['pages'] == '63–64'
    assert prov_before['ar']['raw_unit'] == '元'
    assert prov_before['ar']['comparative_col'] is False
    # Never auto-verified solely from report URL metadata
    assert prov_before['ar']['verify_status'] == 'declared'

    prov_2022 = {p['field']: p for p in get_field_provenance(db, annual_snap['snapshot_id'], '600519', year=2022)}
    assert prov_2022['ar']['comparative_col'] is True

    crosscheck_file = ROOT / 'docs' / 'annual_crosscheck.json'
    check_summary = apply_crosscheck_verification(db, annual_snap['snapshot_id'], crosscheck_file)
    assert check_summary['checked'] == 24 and check_summary['matched'] == 24

    prov_after = {p['field']: p for p in get_field_provenance(db, annual_snap['snapshot_id'], '600519', year=2023)}
    assert prov_after['ar']['verify_status'] == 'verified'

    # Tampered value must never show verified even if crosscheck is run against it
    tampered_blob = annual_blob.replace(b'60373410.41', b'1.00')
    tampered_snap = import_snapshot(db, tampered_blob, annual_meta, sample_key='annual_tampered')
    tampered_prov = {p['field']: p for p in get_field_provenance(db, tampered_snap['snapshot_id'], '600519', year=2023)}
    assert tampered_prov['ar']['verify_status'] == 'declared'
    tampered_check = apply_crosscheck_verification(db, tampered_snap['snapshot_id'], crosscheck_file)
    assert tampered_check['mismatched'] == 1
    tampered_prov_after = {p['field']: p for p in get_field_provenance(db, tampered_snap['snapshot_id'], '600519', year=2023)}
    assert tampered_prov_after['ar']['verify_status'] == 'mismatch'


def test_snapshot_frozen_industry_and_display_name_cross_session(tmp_path):
    db = tmp_path / 'frozen_cross.duckdb'
    blob, _, meta = load_sample('demo')
    snap_a = import_snapshot(db, blob, meta, sample_key='demo', owner_session='A')

    # Dual-industry snapshot in session B with modified display name
    dual_blob = blob.replace('001,甲,制造业'.encode(), '001,甲新,运输业'.encode())
    dual_blob = dual_blob.replace('002,乙,制造业'.encode(), '002,乙新,运输业'.encode())
    snap_b = import_snapshot(
        db,
        dual_blob,
        dict(meta, industry_version='双行业分类v2'),
        sample_key='demo_dual',
        owner_session='B',
    )

    cov_a = get_snapshot_coverage(db, snap_a['snapshot_id'], session_id='A')
    cov_b = get_snapshot_coverage(db, snap_b['snapshot_id'], session_id='B')
    assert cov_a['industries_by_year'][2023] == ['制造业']
    assert cov_b['industries_by_year'][2023] == ['制造业', '运输业']

    with pytest.raises(ValueError):
        run_from_snapshot(db, snap_a['snapshot_id'], year=2023, industry='运输业', session_id='A')

    res_a = run_from_snapshot(db, snap_a['snapshot_id'], year=2023, industry='制造业', session_id='A')
    assert [r['name'] for r in res_a['records'][:2]] == ['甲', '乙']

    res_b_trans = run_from_snapshot(db, snap_b['snapshot_id'], year=2023, industry='运输业', session_id='B')
    assert [r['name'] for r in res_b_trans['records']] == ['甲新', '乙新']

    res_b_mfg = run_from_snapshot(db, snap_b['snapshot_id'], year=2023, industry='制造业', session_id='B')
    assert [r['code'] for r in res_b_mfg['records']] == ['003', '004', '005', '006']


def test_crosscheck_strict_report_date_and_no_pollution(tmp_path):
    db = tmp_path / 'period_check.duckdb'
    blob, _, meta = load_sample('annual')
    sid = import_snapshot(db, blob, meta, sample_key='annual')['snapshot_id']
    entries = json.loads((ROOT / 'docs/annual_crosscheck.json').read_text(encoding='utf-8'))['fields']
    valid_item = next(
        x for x in entries if x['code'] == '600519' and x['date'] == '2022-12-31' and x['field'] == 'ACCOUNTS_RECE'
    )

    # Positive: exact 2022-12-31 verifies cleanly
    ok_res = apply_crosscheck_verification(db, sid, {'fields': [valid_item]}, basis='annual_ok')
    assert ok_res['matched'] == 1
    assert ok_res['period_mismatched'] == 0

    # Negative: same-amount half-year, missing date, year-only, and invalid date must not pollute
    bad_items = [
        dict(valid_item, date='2022-06-30'),
        dict(valid_item, date=None),
        dict(valid_item, date='2022'),
        dict(valid_item, date='2022-06-31'),
    ]
    bad_res = apply_crosscheck_verification(db, sid, {'fields': bad_items}, basis='bad_basis')
    assert bad_res['matched'] == 0
    assert bad_res['period_mismatched'] == 1
    assert bad_res['invalid_date'] == 3

    rows = get_field_provenance(db, sid, '600519', year=2022)
    ar_row = next(r for r in rows if r['field'] == 'ar')
    assert ar_row['verify_status'] == 'verified'
    assert ar_row['verification_count'] == 1
    assert ar_row['verification_bases'] == ['annual_ok']
    assert get_field_verifications(db, sid, code='600519', year=2022, field='ar') != []
    assert all(
        d['basis'] != 'bad_basis'
        for d in get_field_verifications(db, sid, code='600519', year=2022, field='ar')
    )

    # Fresh snapshot receiving only invalid/mismatched dates stays declared
    db2 = tmp_path / 'period_fresh.duckdb'
    sid2 = import_snapshot(db2, blob, meta, sample_key='annual')['snapshot_id']
    apply_crosscheck_verification(db2, sid2, {'fields': bad_items}, basis='bad_basis')
    fresh_ar = next(r for r in get_field_provenance(db2, sid2, '600519', year=2022) if r['field'] == 'ar')
    assert fresh_ar['verify_status'] == 'declared'
    assert fresh_ar['verification_count'] == 0
    assert get_field_verifications(db2, sid2, code='600519', year=2022, field='ar') == []


def test_multiple_verification_bases_summary_and_details(tmp_path):
    db = tmp_path / 'multi_basis.duckdb'
    blob, _, meta = load_sample('annual')
    sid = import_snapshot(db, blob, meta, sample_key='annual')['snapshot_id']
    entries = json.loads((ROOT / 'docs/annual_crosscheck.json').read_text(encoding='utf-8'))['fields']
    item = next(
        x for x in entries if x['code'] == '600519' and x['date'] == '2022-12-31' and x['field'] == 'ACCOUNTS_RECE'
    )

    for basis in ('source_one', 'source_two', 'source_one'):
        apply_crosscheck_verification(db, sid, {'fields': [item]}, basis=basis)

    summary_rows = get_field_provenance(db, sid, '600519', year=2022)
    ar_rows = [r for r in summary_rows if r['field'] == 'ar']
    assert len(ar_rows) == 1
    ar = ar_rows[0]
    assert ar['verify_status'] == 'verified'
    assert ar['verification_count'] == 2
    assert len(ar['verification_ids']) == 2
    assert set(ar['verification_bases']) == {'source_one', 'source_two'}

    details = get_field_verifications(db, sid, verification_ids=ar['verification_ids'])
    assert len(details) == 2
    assert {d['basis'] for d in details} == {'source_one', 'source_two'}
    assert all(d['matched'] is True and d['report_date'] == '2022-12-31' for d in details)

    # Querying by field yields exact same 2 details (repeating source_one remained idempotent)
    details_by_field = get_field_verifications(db, sid, code='600519', year=2022, field='ar')
    assert len(details_by_field) == 2


def test_conflicting_verification_order_independence(tmp_path):
    blob, _, meta = load_sample('annual')
    records = json.loads((ROOT / 'docs/annual_crosscheck.json').read_text(encoding='utf-8'))['fields']
    good = next(
        r for r in records if r['code'] == '600519' and r['date'] == '2022-12-31' and r['field'] == 'ACCOUNTS_RECE'
    )
    bad = dict(good, api_value='0', match=False)

    sequences = {
        'a_then_b': [('A', good), ('B', bad)],
        'b_then_a': [('B', bad), ('A', good)],
        'a_b_a': [('A', good), ('B', bad), ('A', good)],
    }

    for label, seq in sequences.items():
        db = tmp_path / f'{label}.duckdb'
        sid = import_snapshot(db, blob, meta, sample_key='annual')['snapshot_id']
        for basis, item in seq:
            apply_crosscheck_verification(db, sid, {'fields': [item]}, basis=basis)

        summary = next(r for r in get_field_provenance(db, sid, '600519', year=2022) if r['field'] == 'ar')
        assert summary['verify_status'] == 'mismatch', (label, summary)
        assert summary['has_conflict'] is True, (label, summary)
        assert len(summary['verification_ids']) == 2, (label, summary)
        assert len(summary['matched_verification_ids']) == 1
        assert len(summary['mismatched_verification_ids']) == 1

        details = get_field_verifications(db, sid, verification_ids=summary['verification_ids'])
        assert sorted(d['matched'] for d in details) == [False, True]


def test_session_isolation(tmp_path):
    db = tmp_path / 'sessions.duckdb'
    blob, _, meta = load_sample('demo')
    snap_a = import_snapshot(db, blob, meta, sample_key='demo', owner_session='session_a')
    snap_b = import_snapshot(db, blob, meta, sample_key='demo', owner_session='session_b')
    assert snap_a['snapshot_id'] != snap_b['snapshot_id']

    cov_a = get_snapshot_coverage(db, snap_a['snapshot_id'], session_id='session_a')
    assert cov_a['company_count'] == 6
    with pytest.raises(PermissionError):
        get_snapshot_coverage(db, snap_a['snapshot_id'], session_id='session_b')
    with pytest.raises(PermissionError):
        run_from_snapshot(db, snap_a['snapshot_id'], session_id='session_b')


def test_migrate_samples_script_and_backup(tmp_path):
    db = tmp_path / 'migrate.duckdb'
    report = tmp_path / 'migration_check.json'

    summary1 = migrate_and_verify(db_path=db, report_path=report)
    assert summary1['all_passed'] is True
    assert summary1['backup_path'] is None
    assert report.exists()

    # Running again when DB already exists creates a .bak. backup file
    summary2 = migrate_and_verify(db_path=db, report_path=report)
    assert summary2['all_passed'] is True
    assert summary2['backup_path'] is not None
    assert Path(summary2['backup_path']).exists()
    assert json.loads(report.read_text(encoding='utf-8'))['all_passed'] is True
