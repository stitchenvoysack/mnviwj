# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B1-1 & B1-2 verification: 23 registered fields, v2 CSV/DuckDB storage, legacy DB migration, 26 metrics."""
from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import contextmanager
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import duckdb
import pytest

import finance_lab.storage as st
from finance_lab.core import ROOT, run as run_v01
from finance_lab.dictionary import INDICATOR_DICTIONARY
from finance_lab.evidence import create_study, register_execution
from finance_lab.import_csv import parse_and_validate_csv, validate_metadata
from finance_lab.metrics_engine import evaluate_dupont_roe, evaluate_metric
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import verify_bundle, verify_single_result
from finance_lab.report import build_report_bundle_zip, generate_study_report
from finance_lab.samples import load_sample
from finance_lab.schema import ALL_REGISTERED_FIELDS, CORE_FIELDS, FIELD_REGISTRY, OPTIONAL_FIELDS
from finance_lab.storage import (
    RULE_VERSION,
    get_snapshot_coverage,
    has_current_schema,
    import_snapshot,
    init_db,
    run_from_snapshot,
    sync_indicator_dictionary,
)
from finance_lab.tools import ToolRunner


def _full_year_row(scale: int = 1) -> dict[str, Fraction | None]:
    return {
        'cash': Fraction(500 * scale),
        'notes_receivable': Fraction(20 * scale),
        'ar': Fraction(100 * scale),
        'inventory': Fraction(200 * scale),
        'current_assets': Fraction(1000 * scale),
        'fixed_assets': Fraction(600 * scale),
        'assets': Fraction(2000 * scale),
        'ap': Fraction(150 * scale),
        'current_liabilities': Fraction(500 * scale),
        'total_liabilities': Fraction(800 * scale),
        'total_equity': Fraction(1200 * scale),
        'parent_equity': Fraction(1000 * scale),
        'revenue': Fraction(1000 * scale),
        'cost_of_revenue': Fraction(400 * scale),
        'sales_expense': Fraction(100 * scale),
        'admin_expense': Fraction(50 * scale),
        'rd_expense': Fraction(30 * scale),
        'finance_expense': Fraction(-10 * scale),
        'operating_profit': Fraction(350 * scale),
        'profit': Fraction(300 * scale),
        'parent_profit': Fraction(280 * scale),
        'operating_cash_flow': Fraction(360 * scale),
        'cash_for_long_term_assets': Fraction(60 * scale),
        'sga_expense': Fraction(150 * scale),
        # G1 扩充字段
        'pretax_income': Fraction(400 * scale),
        'income_tax': Fraction(100 * scale),
        'depreciation_amortization': Fraction(50 * scale),
        'goodwill': Fraction(80 * scale),
        'intangible_assets': Fraction(40 * scale),
        'short_term_debt': Fraction(100 * scale),
        'long_term_debt': Fraction(300 * scale),
        'dividends_paid': Fraction(120 * scale),
        'share_repurchase': Fraction(30 * scale),
        'retained_earnings': Fraction(700 * scale),
        'deposits': Fraction(900 * scale),
        'loans': Fraction(600 * scale),
        'net_interest_income': Fraction(70 * scale),
        'credit_loss_provision': Fraction(6 * scale),
        'noninterest_expense': Fraction(200 * scale),
        'noninterest_income': Fraction(90 * scale),
    }


def _make_v2_csv_and_meta() -> tuple[bytes, dict]:
    header = ['code', 'name', 'industry', 'year', 'sub_industry', *ALL_REGISTERED_FIELDS]
    lines = [','.join(header)]
    for yr, scale in ((2021, 1000), (2022, 1200), (2023, 1500), (2024, 2000)):
        row_vals = _full_year_row(scale)
        if yr == 2022:
            # Blank notes_receivable must stay None (missing), while 2023 keeps explicit 0
            row_vals['notes_receivable'] = None
        if yr == 2023:
            row_vals['notes_receivable'] = Fraction(0)
        vals_str = [str(row_vals[f]) if row_vals[f] is not None else '' for f in ALL_REGISTERED_FIELDS]
        lines.append(','.join(['600519', '测试酒企', '酒、饮料和精制茶制造业', str(yr), '白酒', *vals_str]))

    # Add second company in 啤酒 sub-industry with missing optional field rd_expense in 2023
    for yr, scale in ((2021, 500), (2022, 600), (2023, 700), (2024, 800)):
        row_vals = _full_year_row(scale)
        if yr == 2023:
            row_vals['rd_expense'] = None
        vals_str = [str(row_vals[f]) if row_vals[f] is not None else '' for f in ALL_REGISTERED_FIELDS]
        lines.append(','.join(['600600', '测试啤酒', '酒、饮料和精制茶制造业', str(yr), '啤酒', *vals_str]))

    meta = {
        'schema_version': '2.0',
        'source': 'synthetic-b1-test',
        'unit': '元',
        'scope': '合并',
        'industry_standard': '证监会行业分类',
        'industry_version': '2012',
        'as_of': '2024-12-31',
        'kind': 'eastmoney',
        'fields': list(ALL_REGISTERED_FIELDS),
    }
    return ('\n'.join(lines) + '\n').encode('utf-8'), meta


def test_registry_23_fields_and_v2_csv_parsing():
    assert len(ALL_REGISTERED_FIELDS) == 40  # G1-B 新增 sga_expense；G1 数据扩充新增 16 个字段
    assert len(CORE_FIELDS) == 15
    assert len(OPTIONAL_FIELDS) == 25
    assert len(FIELD_REGISTRY) == 40
    assert set(CORE_FIELDS) | set(OPTIONAL_FIELDS) == set(ALL_REGISTERED_FIELDS)
    assert set(CORE_FIELDS).isdisjoint(set(OPTIONAL_FIELDS))
    assert RULE_VERSION == '0.1'

    blob, meta = _make_v2_csv_and_meta()
    parsed_meta = validate_metadata(meta)
    assert parsed_meta['kind'] == 'eastmoney'
    assert set(parsed_meta['columns']) == set(ALL_REGISTERED_FIELDS)

    parsed = parse_and_validate_csv(blob, meta)
    assert parsed['stats']['schema_version'] == '2.0'
    assert parsed['stats']['present_fields'] == list(ALL_REGISTERED_FIELDS)
    assert parsed['stats']['missing_by_field']['notes_receivable'] == 1
    assert parsed['stats']['zero_by_field']['notes_receivable'] == 1
    assert parsed['stats']['missing_by_field']['rd_expense'] == 1

    # Row 2022 blank stays None, row 2023 explicit '0' becomes Decimal('0')
    by_cy = {(r['code'], r['year']): r for r in parsed['rows']}
    assert by_cy[('600519', 2022)]['yuan_amounts']['notes_receivable'] is None
    assert by_cy[('600519', 2023)]['yuan_amounts']['notes_receivable'] == Decimal('0')
    assert by_cy[('600519', 2023)]['sub_industry'] == '白酒'

    # Reject unknown, duplicate, or metadata-mismatched v2 columns; allow reordered declared set
    bad_unknown = b'code,name,industry,year,unknown_col\n600519,A,I,2023,1\n'
    with pytest.raises(ValueError, match='列名或顺序不符合模板'):
        parse_and_validate_csv(bad_unknown, meta)
    bad_dup = b'code,name,industry,year,ar,ar\n600519,A,I,2023,1,2\n'
    with pytest.raises(ValueError, match='列名或顺序不符合模板'):
        parse_and_validate_csv(bad_dup, meta)
    bad_narrow_meta = {**meta, 'fields': ['ar']}
    with pytest.raises(ValueError, match='字段集合不一致'):
        parse_and_validate_csv(blob, bad_narrow_meta)
    bad_wide_meta = {**meta, 'fields': [*ALL_REGISTERED_FIELDS[:2], 'ar']}  # missing many declared vs 23
    with pytest.raises(ValueError, match='字段集合不一致'):
        parse_and_validate_csv(b'code,name,industry,year,ar\n600519,A,I,2023,1\n', bad_wide_meta)

    reordered_fields = list(reversed(ALL_REGISTERED_FIELDS))
    reordered_csv = ('code,name,industry,year,' + ','.join(reordered_fields) + '\n' +
                     '600519,A,I,2023,' + ','.join(['100'] * len(reordered_fields)) + '\n').encode('utf-8')
    parsed_reordered = parse_and_validate_csv(reordered_csv, meta)
    assert set(parsed_reordered['stats']['present_fields']) == set(ALL_REGISTERED_FIELDS)


def _build_legacy_b0_db(db_path: Path) -> dict[str, str]:
    """Construct a pre-B1 DuckDB with legacy BASE TABLE financials and VIEW metrics from tracked samples."""
    demo_blob, _, demo_meta = load_sample('demo')
    ann_blob, _, ann_meta = load_sample('annual')
    demo_snap = import_snapshot(db_path, demo_blob, demo_meta, sample_key='demo')
    ann_snap = import_snapshot(db_path, ann_blob, ann_meta, sample_key='annual')
    with duckdb.connect(str(db_path)) as con:
        con.execute(
            '''CREATE TABLE legacy_financials AS
               SELECT snapshot_id, company_id, year, report_date,
                      display_name, industry_name, industry_standard, industry_version,
                      scope, currency, ar, revenue, assets, profit
               FROM financials'''
        )
        con.execute('DROP VIEW financials')
        con.execute('DROP TABLE financial_periods')
        con.execute('DROP TABLE financial_values')
        con.execute('DROP TABLE metrics')
        con.execute('ALTER TABLE legacy_financials RENAME TO financials')
        con.execute(
            '''CREATE VIEW metrics AS
               SELECT snapshot_id, company_id, year, 'roa' AS metric_id,
                      '0.2.0' AS version, 0.0::DOUBLE AS value, 'ok' AS status,
                      NULL::VARCHAR AS missing_reason
               FROM financials WHERE 1=0'''
        )
    return {'demo': demo_snap['snapshot_id'], 'annual': ann_snap['snapshot_id']}


def test_b0_legacy_duckdb_migration_and_fault_recovery(tmp_path, monkeypatch):
    base_db = tmp_path / 'base_legacy.duckdb'
    by_sample = _build_legacy_b0_db(base_db)
    assert has_current_schema(base_db) is False

    # Inject faults at each of the 4 critical migration points and confirm clean rollback + recovery
    for trigger_sql in (
        'INSERT INTO financial_periods',
        'INSERT INTO financial_values',
        'DROP TABLE financials',
        'INSERT INTO metrics',
    ):
        db = tmp_path / f"fault_{trigger_sql.replace(' ', '_')}.duckdb"
        shutil.copy2(base_db, db)
        orig_connect = st._connect

        @contextmanager
        def failing_connect(*args, _trigger=trigger_sql, _orig=orig_connect, **kwargs):
            with _orig(*args, **kwargs) as con:
                class Proxy:
                    def execute(self, sql, *a, **kw):
                        if _trigger in sql:
                            raise RuntimeError(f'simulated fault at {_trigger}')
                        return con.execute(sql, *a, **kw)
                yield Proxy()

        with monkeypatch.context() as mp:
            mp.setattr(st, '_connect', failing_connect)
            with pytest.raises(RuntimeError, match='simulated fault'):
                init_db(db)

        assert has_current_schema(db) is False
        # Normal recovery after clearing failure + second init_db idempotency
        init_db(db)
        init_db(db)
        assert has_current_schema(db) is True
        assert db.with_name(db.name + '.pre_b1.bak').is_file()

    # Also simulate partial leftover rows in financial_periods alongside legacy BASE TABLE financials
    broken_db = tmp_path / 'leftover.duckdb'
    shutil.copy2(base_db, broken_db)
    with duckdb.connect(str(broken_db)) as con:
        con.execute(st._FINANCIAL_PERIODS_DDL)
        con.execute(st._FINANCIAL_VALUES_DDL)
        con.execute(
            '''INSERT INTO financial_periods(
                snapshot_id, company_id, year, report_date, display_name, industry_name,
                sub_industry, industry_standard, industry_version, scope, currency
               )
               SELECT snapshot_id, company_id, year, report_date, display_name, industry_name,
                      NULL, industry_standard, industry_version, scope, currency
               FROM financials LIMIT 1'''
        )
    init_db(broken_db)
    assert has_current_schema(broken_db) is True

    demo_res = run_from_snapshot(broken_db, by_sample['demo'], year=2023, industry='制造业', op='gt', threshold_pp=0)
    assert demo_res['id'] == 'ea6adbd58d620bf1'
    demo_ge10 = run_from_snapshot(broken_db, by_sample['demo'], year=2023, industry='制造业', op='ge', threshold_pp=10)
    assert demo_ge10['id'] == 'bd5fbc9266b3ae57'
    ann_res = run_from_snapshot(broken_db, by_sample['annual'], year=2023, industry='白酒样本', op='gt', threshold_pp=0)
    assert ann_res['id'] == 'bbaea5a9811bed40'


def test_all_26_derived_metrics_exact_and_abnormal_cases():
    derived_ids = [
        mid for mid, spec in INDICATOR_DICTIONARY.items() if spec.get('kind') != 'raw' and spec.get('expr_spec')
    ]
    assert len(derived_ids) == 77  # G1-B/G1 扩充；G5-2A 3 个；G5-2R1 新增 30 个（metrics_g5.py）

    # Exact multi-year panel: scale 100 in 2020, 120 in 2021, 150 in 2022, 200 in 2023, 250 in 2024
    ymap = {
        2020: _full_year_row(100),
        2021: _full_year_row(120),
        2022: _full_year_row(150),
        2023: _full_year_row(200),
        2024: _full_year_row(250),
    }
    # Customize 2022/2023 so growth diffs and averages are non-trivial exact Fractions
    ymap[2022]['ar'] = Fraction(15000)
    ymap[2023]['ar'] = Fraction(22500)  # +50%
    ymap[2022]['revenue'] = Fraction(150000)
    ymap[2023]['revenue'] = Fraction(180000)  # +20% (ar - rev = +30pp)

    # A. Profitability (7)
    assert evaluate_metric('gross_margin_pct', ymap, 2023)[0] == Fraction(100 * (180000 - 80000), 180000)
    assert evaluate_metric('operating_margin_pct', ymap, 2023)[0] == Fraction(100 * 70000, 180000)
    assert evaluate_metric('net_margin', ymap, 2023)[0] == Fraction(100 * 60000, 180000)
    assert evaluate_metric('period_expense_ratio_pct', ymap, 2023)[0] == Fraction(
        100 * (20000 + 10000 + 6000 - 2000), 180000
    )
    assert evaluate_metric('rd_expense_ratio_pct', ymap, 2023)[0] == Fraction(100 * 6000, 180000)
    assert evaluate_metric('sga_ratio_pct', ymap, 2023)[0] == Fraction(100 * 30000, 180000)
    # G1 扩充指标（2023 年 scale=200，营业收入被改为 180000，总资产 400000）
    assert evaluate_metric('pretax_margin_pct', ymap, 2023)[0] == Fraction(100 * 80000, 180000)
    assert evaluate_metric('effective_tax_rate_pct', ymap, 2023)[0] == Fraction(25)
    assert evaluate_metric('interest_coverage', ymap, 2023)[0] is None  # 财务费用为负（净利息收入）时排除
    assert evaluate_metric('ebitda_margin_pct', ymap, 2023)[0] == Fraction(100 * (80000 - 2000 + 10000), 180000)
    assert evaluate_metric('interest_bearing_debt_ratio_pct', ymap, 2023)[0] == Fraction(100 * 80000, 400000)
    assert evaluate_metric('debt_to_equity', ymap, 2023)[0] == Fraction(80000, 240000)
    assert evaluate_metric('goodwill_to_equity_pct', ymap, 2023)[0] == Fraction(100 * 16000, 200000)
    assert evaluate_metric('dividend_payout_pct', ymap, 2023)[0] == Fraction(100 * 24000, 56000)
    assert evaluate_metric('shareholder_return_pct', ymap, 2023)[0] == Fraction(100 * 30000, 56000)
    assert evaluate_metric('capex_intensity_pct', ymap, 2023)[0] == Fraction(100 * 12000, 180000)
    assert evaluate_metric('net_interest_margin_pct', ymap, 2023)[0] == Fraction(200 * 14000, 300000 + 400000)
    assert evaluate_metric('loan_to_deposit_pct', ymap, 2023)[0] == Fraction(100 * 120000, 180000)
    assert evaluate_metric('cost_income_ratio_pct', ymap, 2023)[0] == Fraction(100 * 40000, 180000)
    assert evaluate_metric('credit_cost_pct', ymap, 2023)[0] == Fraction(100 * 1200, 120000)
    assert evaluate_metric('deposits_growth_pct', ymap, 2023)[0] == Fraction(100 * (180000 - 135000), 135000)
    assert evaluate_metric('noninterest_income_share_pct', ymap, 2023)[0] == Fraction(100 * 18000, 180000)
    assert evaluate_metric('loans_growth_pct', ymap, 2023)[0] == Fraction(100 * (120000 - 90000), 90000)
    assert evaluate_metric('roa', ymap, 2023)[0] == Fraction(200 * 60000, 300000 + 400000)
    assert evaluate_metric('roe', ymap, 2023)[0] == Fraction(200 * 56000, 150000 + 200000)

    # B. Growth (7)
    assert evaluate_metric('revenue_growth_pct', ymap, 2023)[0] == Fraction(20, 1)
    assert evaluate_metric('profit_growth_pct', ymap, 2023)[0] == Fraction(100 * (60000 - 45000), 45000)
    assert evaluate_metric('parent_profit_growth_pct', ymap, 2023)[0] == Fraction(100 * (56000 - 42000), 42000)
    assert evaluate_metric('assets_growth_pct', ymap, 2023)[0] == Fraction(100 * (400000 - 300000), 300000)
    assert evaluate_metric('ar_growth_pct', ymap, 2023)[0] == Fraction(50, 1)
    assert evaluate_metric('ar_minus_revenue_growth_pp', ymap, 2023)[0] == Fraction(30, 1)
    assert evaluate_metric('revenue_3y_consecutive_growth', ymap, 2023)[0] == Fraction(1)

    # C. Solvency (4)
    assert evaluate_metric('debt_to_assets', ymap, 2023)[0] == Fraction(100 * 160000, 400000)
    assert evaluate_metric('current_ratio', ymap, 2023)[0] == Fraction(200000, 100000)
    assert evaluate_metric('quick_ratio', ymap, 2023)[0] == Fraction(200000 - 40000, 100000)
    assert evaluate_metric('cash_ratio', ymap, 2023)[0] == Fraction(100000, 100000)

    # D. Operating (4)
    avg_ar_23 = Fraction(15000 + 22500, 2)
    assert evaluate_metric('ar_turnover_days', ymap, 2023)[0] == Fraction(365) * avg_ar_23 / Fraction(180000)
    avg_inv_23 = Fraction(30000 + 40000, 2)
    assert evaluate_metric('inventory_turnover_days', ymap, 2023)[0] == Fraction(365) * avg_inv_23 / Fraction(80000)
    avg_assets_23 = Fraction(300000 + 400000, 2)
    assert evaluate_metric('asset_turnover', ymap, 2023)[0] == Fraction(180000) / avg_assets_23
    assert evaluate_metric('ar_and_notes', ymap, 2023)[0] == Fraction(22500 + 4000)

    # E. Cashflow quality (3)
    assert evaluate_metric('ocf_to_profit', ymap, 2023)[0] == Fraction(72000, 60000)
    assert evaluate_metric('free_cash_flow', ymap, 2023)[0] == Fraction(72000 - 12000)
    assert evaluate_metric('ocf_to_revenue_pct', ymap, 2023)[0] == Fraction(100 * 72000, 180000)

    # F. DuPont (1) + exact Fraction identity
    assert evaluate_metric('dupont_roe', ymap, 2023)[0] == evaluate_metric('roe', ymap, 2023)[0]
    dp = evaluate_dupont_roe(ymap, 2023)
    assert dp['ok'] is True
    assert dp['identity_exact'] is True
    assert (
        dp['net_profit_margin_parent'] * dp['asset_turnover'] * dp['equity_multiplier']
        == dp['roe_ratio']
    )

    # Abnormal cases: zero/negative/missing guards and strict 3-state notes_receivable
    bad = {2022: _full_year_row(100), 2023: _full_year_row(120)}
    # Strict 3-state: notes_receivable explicit 0 works; None fails without zero-fill
    bad_zero_nr = {2023: {**_full_year_row(120), 'notes_receivable': Fraction(0)}}
    assert evaluate_metric('ar_and_notes', bad_zero_nr, 2023)[0] == Fraction(12000)
    bad_null_nr = {2023: {**_full_year_row(120), 'notes_receivable': None}}
    val_nr, err_nr = evaluate_metric('ar_and_notes', bad_null_nr, 2023)
    assert val_nr is None and '不静默填零' in (err_nr or '')

    # profit <= 0 excludes ocf_to_profit & turnaround profit_growth_pct
    bad_loss_prev = {
        2022: {**_full_year_row(100), 'profit': Fraction(-100), 'parent_profit': Fraction(-80)},
        2023: _full_year_row(120),
    }
    assert evaluate_metric('profit_growth_pct', bad_loss_prev, 2023)[0] is None
    assert evaluate_metric('parent_profit_growth_pct', bad_loss_prev, 2023)[0] is None
    bad_loss_curr = {2023: {**_full_year_row(120), 'profit': Fraction(-50)}}
    assert evaluate_metric('ocf_to_profit', bad_loss_curr, 2023)[0] is None

    # Symmetric DuPont boundary checks: both evaluate_metric('dupont_roe') and evaluate_dupont_roe agree
    for bad_val in (0, -1, None):
        fbad = Fraction(bad_val) if bad_val is not None else None
        cases = [
            ({2022: {**_full_year_row(100), 'assets': fbad}, 2023: _full_year_row(120)}),
            ({2022: _full_year_row(100), 2023: {**_full_year_row(120), 'assets': fbad}}),
            ({2022: {**_full_year_row(100), 'parent_equity': fbad}, 2023: _full_year_row(120)}),
            ({2022: _full_year_row(100), 2023: {**_full_year_row(120), 'parent_equity': fbad}}),
            ({2022: _full_year_row(100), 2023: {**_full_year_row(120), 'revenue': fbad}}),
        ]
        for case_map in cases:
            assert evaluate_metric('dupont_roe', case_map, 2023)[0] is None
            assert evaluate_dupont_roe(case_map, 2023)['ok'] is False

    # Valid non-integer decimal DuPont inputs retain exact Fraction identity
    dec_map = {
        2022: {**_full_year_row(100), 'assets': Fraction('1000.25'), 'parent_equity': Fraction('500.50')},
        2023: {
            **_full_year_row(120),
            'assets': Fraction('1250.75'),
            'parent_equity': Fraction('600.25'),
            'revenue': Fraction('999.95'),
            'parent_profit': Fraction('123.45'),
        },
    }
    dp_dec = evaluate_dupont_roe(dec_map, 2023)
    assert dp_dec['ok'] is True
    assert dp_dec['roe_pct'] == evaluate_metric('dupont_roe', dec_map, 2023)[0]
    assert dp_dec['identity_exact'] is True

    # missing inventory excludes quick_ratio (never zero-fill)
    bad_no_inv = {2023: {**_full_year_row(120), 'inventory': None}}
    assert evaluate_metric('quick_ratio', bad_no_inv, 2023)[0] is None

    # non-positive revenue excludes gross_margin_pct, ar_turnover_days, dupont_roe
    bad_zero_rev = {2022: _full_year_row(100), 2023: {**_full_year_row(120), 'revenue': Fraction(0)}}
    assert evaluate_metric('gross_margin_pct', bad_zero_rev, 2023)[0] is None
    assert evaluate_metric('ar_turnover_days', bad_zero_rev, 2023)[0] is None
    assert evaluate_dupont_roe(bad_zero_rev, 2023)['ok'] is False


def test_v2_snapshot_storage_tools_and_query_integration(tmp_path):
    db = tmp_path / 'v2_lab.duckdb'
    init_db(db)
    synced = sync_indicator_dictionary(db)
    assert synced == len(INDICATOR_DICTIONARY)

    blob, meta = _make_v2_csv_and_meta()
    snap = import_snapshot(db, blob, meta, sample_key='v2_synth')
    assert snap['row_count'] == 8
    cov = get_snapshot_coverage(db, snap['snapshot_id'])
    assert cov['available_fields'] == list(ALL_REGISTERED_FIELDS)
    assert cov['sub_industries_by_year'][2024] == ['啤酒', '白酒']

    with duckdb.connect(str(db), read_only=True) as con:
        states = con.execute(
            '''SELECT fv.year, fv.amount, fv.value_state
               FROM financial_values fv
               JOIN companies c ON c.company_id = fv.company_id
               WHERE fv.snapshot_id = ? AND c.code = '600519' AND fv.field = 'notes_receivable'
               ORDER BY fv.year''',
            [snap['snapshot_id']],
        ).fetchall()
    assert [(y, Fraction(a) if a is not None else None, st_val) for y, a, st_val in states] == [
        (2021, Fraction(20000), 'reported'),
        (2022, None, 'api_missing'),
        (2023, Fraction(0), 'reported_zero'),
        (2024, Fraction(40000), 'reported'),
    ]

    # Explicit metadata value_states (not_separately_reported / confirmed_zero) pass through into DuckDB
    meta_with_states = {
        **meta,
        'source': 'synthetic-b1-explicit-states',
        'value_states': {
            '600519|2022|notes_receivable': 'not_separately_reported',
            '600519|2023|notes_receivable': 'confirmed_zero',
        },
    }
    snap_states = import_snapshot(db, blob, meta_with_states, sample_key='v2_states')
    with duckdb.connect(str(db), read_only=True) as con:
        states2 = con.execute(
            '''SELECT fv.year, fv.value_state
               FROM financial_values fv
               JOIN companies c ON c.company_id = fv.company_id
               WHERE fv.snapshot_id = ? AND c.code = '600519' AND fv.field = 'notes_receivable'
               ORDER BY fv.year''',
            [snap_states['snapshot_id']],
        ).fetchall()
    assert states2 == [
        (2021, 'reported'),
        (2022, 'not_separately_reported'),
        (2023, 'confirmed_zero'),
        (2024, 'reported'),
    ]

    # ToolRunner inspect_dataset, query_data, describe, construct_variable on 23 fields
    sess_id = 'sess_b1'
    snap_owned = import_snapshot(db, blob, meta, sample_key='v2_synth', owner_session=sess_id)
    study_id = create_study(db, session_id=sess_id, question='B1 23字段能力测试', snapshot_id=snap_owned['snapshot_id'])
    suite = ToolRunner(db, study_id=study_id, session_id=sess_id, snapshot_id=snap_owned['snapshot_id'])
    ins = suite.call('inspect_dataset', {})
    assert set(ins['field_missing_rates']) == set(ALL_REGISTERED_FIELDS)
    assert len(ins['available_metrics']) == 77  # G5-2R1 新增 30 个

    qres = suite.call(
        'query_data',
        {'year': 2023, 'fields': ['revenue', 'rd_expense', 'operating_cash_flow', 'parent_profit']},
    )
    assert qres['returned_rows'] == 2
    by_code = {r['code']: r for r in qres['rows']}
    assert by_code['600519']['operating_cash_flow'] == pytest.approx(540000.0)
    assert by_code['600600']['rd_expense'] is None

    desc = suite.call('describe', {'year': 2023, 'industry': '酒、饮料和精制茶制造业', 'metric': 'roe'})
    assert len(desc['values']) == 2
    roe_600519 = Fraction(200 * 280 * 1500, (1200 + 1500) * 1000)
    roe_600600 = Fraction(200 * 280 * 700, (600 + 700) * 1000)
    assert desc['stats']['median'] == pytest.approx(float((roe_600519 + roe_600600) / 2))

    cvar = suite.call(
        'construct_variable',
        {
            'name': 'cash_to_curr_liab',
            'role': 'group',
            'year': 2023,
            'industry': '酒、饮料和精制茶制造业',
            'expr': {
                'op': 'div',
                'left': {'op': 'field', 'field': 'cash'},
                'right': {'op': 'field', 'field': 'current_liabilities'},
            },
        },
    )
    assert cvar['ok'] is True
    vals_by_code = {v['code']: v['value'] for v in cvar['values']}
    assert vals_by_code['600519'] == pytest.approx(1.0)

    # DSL execute_confirmed_plan using multi-year revenue_3y_consecutive_growth on v2 CSV & DuckDB
    plan_screen = {
        'task': 'screen',
        'sample': 'v2_synth',
        'year': 2024,
        'industry': '酒、饮料和精制茶制造业',
        'group_by': {'metric': 'revenue_3y_consecutive_growth', 'op': 'gt', 'threshold_pp': 0},
    }
    intent_screen = {'status': 'executable', 'validation': {'ok': True}, 'plan': plan_screen}
    res_db = execute_confirmed_plan(
        intent_screen,
        confirmed=True,
        context=cov,
        db_path=db,
        snapshot_id=snap_owned['snapshot_id'],
        session_id=sess_id,
    )
    res_csv = execute_confirmed_plan(intent_screen, confirmed=True, context=cov, blob=blob)
    assert res_db['result']['id'] == res_csv['result']['id']
    assert len(res_db['result']['records']) == 2
    assert all(r['observed'] is True for r in res_db['result']['records'])

    # DSL compare using newly added 23-field metrics (ar_turnover_days & roe)
    plan_compare = {
        'task': 'compare',
        'sample': 'v2_synth',
        'year': 2023,
        'industry': '酒、饮料和精制茶制造业',
        'group_by': {'metric': 'ar_turnover_days', 'op': 'gt', 'threshold_pp': 30},
        'outcome': {'metric': 'roe', 'horizon': 1, 'event': 'decrease'},
        'summary': 'event_rate',
    }
    intent_compare = {'status': 'executable', 'validation': {'ok': True}, 'plan': plan_compare}
    cmp_db = execute_confirmed_plan(
        intent_compare,
        confirmed=True,
        context=cov,
        db_path=db,
        snapshot_id=snap_owned['snapshot_id'],
        session_id=sess_id,
    )
    cmp_csv = execute_confirmed_plan(intent_compare, confirmed=True, context=cov, blob=blob)
    assert cmp_db['result']['id'] == cmp_csv['result']['id']
    assert len(cmp_db['result']['records']) == 2


def test_v2_standard_replay_csv_db_dir_zip_and_tamper(tmp_path):
    """P0-1: standard v0.1 study on v2 CSV replays cleanly from CSV, DuckDB, dir, and ZIP across years."""
    db = tmp_path / 'v2_replay.duckdb'
    init_db(db)
    blob, meta = _make_v2_csv_and_meta()
    csv_file = tmp_path / 'panel_v2.csv'
    csv_file.write_bytes(blob)

    sess_id = 'sess_v2_replay'
    snap = import_snapshot(db, blob, meta, sample_key='v2_synth', owner_session=sess_id)
    sid = snap['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id=sess_id)
    study_id = create_study(db, session_id=sess_id, snapshot_id=sid, question='v2标准复算')

    # Check 2 base years + default(>0) & follow-up(>=10) thresholds against direct core.run(blob)
    for round_no, (yr, op, thr, is_pri) in enumerate(
        [(2022, 'gt', 0, True), (2023, 'ge', 10, False)], start=1
    ):
        plan = {
            'task': 'compare',
            'sample': 'v2_synth',
            'year': yr,
            'industry': '酒、饮料和精制茶制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': op, 'threshold_pp': thr},
            'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
            'summary': 'event_rate',
        }
        intent = {'status': 'executable', 'validation': {'ok': True}, 'plan': plan}
        ex_db = execute_confirmed_plan(intent, confirmed=True, context=ctx, db_path=db, snapshot_id=sid, session_id=sess_id)
        ex_csv = execute_confirmed_plan(intent, confirmed=True, context=ctx, blob=blob)
        direct_csv = run_v01(blob, year=yr, industry='酒、饮料和精制茶制造业', op=op, threshold_pp=thr)
        assert ex_db['result'] == ex_csv['result'] == direct_csv
        assert verify_single_result(ex_db['result'], blob=blob)['ok'] is True
        register_execution(db, study_id=study_id, session_id=sess_id, execution=ex_db, is_primary=is_pri, round_no=round_no)

    export_dir = tmp_path / 'export_dir'
    bundle = generate_study_report(
        db, study_id=study_id, session_id=sess_id, raw_csv_blob=blob, raw_metadata=meta, output_dir=export_dir
    )
    zip_path = tmp_path / 'export_bundle.zip'
    zip_path.write_bytes(build_report_bundle_zip(bundle))

    # G3-5：私有样本的包不随附口径元数据；只给 CSV 时操作程序记录未复算，不能算作通过
    only_csv = verify_bundle(export_dir, csv_path=csv_file)
    assert only_csv['ok'] is False and {m['field'] for m in only_csv['mismatches']} == {'missing_inputs'}
    meta_file = tmp_path / 'v2_synth.meta.json'
    meta_file.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
    assert verify_bundle(export_dir, csv_path=csv_file, meta_path=meta_file)['ok'] is True
    assert verify_bundle(zip_path, csv_path=csv_file, meta_path=meta_file)['ok'] is True

    # Tamper a group value in results.json AND recompute file sha256 -> replay must still catch mismatch
    tamper_dir = tmp_path / 'tamper_dir'
    shutil.copytree(export_dir, tamper_dir)
    res_path = tamper_dir / 'results.json'
    res_data = json.loads(res_path.read_text(encoding='utf-8'))
    res_data['results'][0]['result']['groups'][0]['down'] = 999
    res_bytes = json.dumps(res_data, ensure_ascii=False, indent=2).encode('utf-8')
    res_path.write_bytes(res_bytes)
    mf_path = tamper_dir / 'manifest.json'
    mf_data = json.loads(mf_path.read_text(encoding='utf-8'))
    mf_data['files_sha256']['results.json'] = hashlib.sha256(res_bytes).hexdigest()
    mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding='utf-8')

    tamper_verdict = verify_bundle(tamper_dir, csv_path=csv_file)
    assert tamper_verdict['ok'] is False
