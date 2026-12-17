# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Dedicated non-skipping verification for local D2-2 real C15 panel and pre-B1 frozen DuckDB."""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from finance_lab.core import ROOT as LAB_ROOT
from finance_lab.evidence import create_study, register_execution
from finance_lab.import_csv import parse_and_validate_csv
from finance_lab.metrics_engine import evaluate_dupont_roe
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import verify_bundle
from finance_lab.report import generate_study_report
from finance_lab.storage import (
    get_snapshot_coverage,
    has_current_schema,
    import_snapshot,
    init_db,
    run_from_snapshot,
)


def main() -> int:
    csv_path = LAB_ROOT / 'data' / 'processed' / 'c15_panel_2021_2024.csv'
    meta_path = LAB_ROOT / 'data' / 'processed' / 'c15_panel_2021_2024.json'
    ledger_path = LAB_ROOT / 'reports' / 'd2_validation_ledger.json'
    frozen_db = LAB_ROOT / 'data' / 'b0_frozen' / 'b0_baseline.duckdb'

    missing = [str(p.relative_to(LAB_ROOT)) for p in (csv_path, meta_path, ledger_path, frozen_db) if not p.exists()]
    if missing:
        print(f'UNVERIFIED: missing local real-data artifacts: {missing}')
        return 1

    ledger = json.loads(ledger_path.read_text(encoding='utf-8'))
    assert ledger['candidate_count'] == 36
    assert ledger['fetched_companies'] == 36
    assert ledger['rows_total'] == 144
    assert ledger['rows_ge20_usable'] == 144
    assert ledger['identity_pass_count'] == 144
    assert ledger['negative_minority_equity_count'] == 13
    assert ledger['cross_source_diff_count'] == 0
    assert ledger['regression_24_matched'] == 24
    assert ledger['info_available_as_of'] == '2025-04-30'
    assert ledger['comparative_reconciliation']['status'] == 'pending_annual_report_check'
    assert set(ledger['batch_crosscheck_summary']) == {'assets', 'ar', 'parent_profit', 'operating_cash_flow'}
    for yr_stats in ledger['batch_crosscheck_summary']['operating_cash_flow'].values():
        assert yr_stats['request_ok'] is True and yr_stats['comparable_count'] == 36 and yr_stats['diff_count'] == 0

    blob = csv_path.read_bytes()
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    parsed = parse_and_validate_csv(blob, meta)
    assert parsed['stats']['raw_rows'] == 144
    assert parsed['stats']['unique_companies'] == 36

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        # 1. Verify frozen b0_baseline.duckdb migration preserves golden IDs
        mig_db = tmp_dir / 'b0_mig.duckdb'
        shutil.copy2(frozen_db, mig_db)
        assert has_current_schema(mig_db) is False
        init_db(mig_db)
        assert has_current_schema(mig_db) is True
        import duckdb
        with duckdb.connect(str(mig_db), read_only=True) as con:
            by_sample = {
                sk: sid
                for sid, sk in con.execute("SELECT snapshot_id, sample_key FROM snapshots WHERE status = 'ready'").fetchall()
            }
        assert run_from_snapshot(mig_db, by_sample['demo'], 2023, '制造业', 'gt', 0)['id'] == 'ea6adbd58d620bf1'
        assert run_from_snapshot(mig_db, by_sample['demo'], 2023, '制造业', 'ge', 10)['id'] == 'bd5fbc9266b3ae57'
        assert run_from_snapshot(mig_db, by_sample['annual'], 2023, '白酒样本', 'gt', 0)['id'] == 'bbaea5a9811bed40'

        # 2. Verify real C15 snapshot import, metrics persistence, and v2 offline bundle replay
        real_db = tmp_dir / 'real_c15.duckdb'
        sid = import_snapshot(real_db, blob, meta, sample_key='c15', owner_session='verify')['snapshot_id']
        ctx = get_snapshot_coverage(real_db, sid, session_id='verify')
        assert len(ctx['available_fields']) == 23
        plan = {
            'task': 'compare',
            'sample': 'c15',
            'year': 2023,
            'industry': '酒、饮料和精制茶制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
            'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
            'summary': 'event_rate',
        }
        ex = execute_confirmed_plan(
            {'status': 'executable', 'validation': {'ok': True}, 'plan': plan},
            confirmed=True,
            context=ctx,
            db_path=real_db,
            snapshot_id=sid,
            session_id='verify',
        )
        study_id = create_study(real_db, session_id='verify', snapshot_id=sid, question='Real C15 standard replay')
        register_execution(real_db, study_id=study_id, session_id='verify', execution=ex, is_primary=True, round_no=1)
        export_dir = tmp_dir / 'export'
        generate_study_report(
            real_db, study_id=study_id, session_id='verify', raw_csv_blob=blob, raw_metadata=meta, output_dir=export_dir
        )
        verdict = verify_bundle(export_dir, csv_path=csv_path)
        assert verdict['ok'], verdict.get('first_mismatch')

    print('REAL C15 + FROZEN DUCKDB VERIFICATION PASSED (36 companies, 144 rows, v2 replay ok)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
