"""Migrate demo and public annual-report samples into DuckDB and verify 0.1 parity."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from finance_lab.core import run
from finance_lab.samples import load_sample
from finance_lab.storage import (
    DEFAULT_DB,
    apply_crosscheck_verification,
    has_current_schema,
    import_snapshot,
    init_db,
    run_from_snapshot,
    sync_indicator_dictionary,
)

_CASES = {
    'demo': [
        (2023, '制造业', 'gt', 0),
        (2023, '制造业', 'ge', 10),
        (2023, '制造业', 'ge', 5),
        (2023, '制造业', 'gt', 5),
    ],
    'annual': [
        (2023, '白酒样本', 'gt', 0),
        (2023, '白酒样本', 'ge', 10),
        (2023, '白酒样本', 'ge', 170),
    ],
}

_COUNT_TABLES = ('snapshots', 'companies', 'industry_history', 'financials', 'field_sources')


def _table_counts(db_path: Path) -> dict[str, int]:
    with duckdb.connect(str(db_path), read_only=True) as con:
        return {
            table: int(con.execute(f'SELECT count(*) FROM {table}').fetchone()[0])
            for table in _COUNT_TABLES
        }


def migrate_and_verify(
    db_path: Path = DEFAULT_DB,
    report_path: Path = ROOT / 'reports' / 'migration_check.json',
) -> dict:
    db_path = Path(db_path)
    report_path = Path(report_path)

    backup_path: Path | None = None
    rebuilt_from_legacy = False
    if db_path.exists():
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_path = db_path.with_name(f'{db_path.stem}.bak.{stamp}{db_path.suffix}')
        shutil.copy2(db_path, backup_path)
        if not has_current_schema(db_path):
            db_path.unlink()
            rebuilt_from_legacy = True

    init_db(db_path)
    dict_count = sync_indicator_dictionary(db_path)

    sample_reports = {}
    all_matched = True
    crosscheck_path = ROOT / 'docs' / 'annual_crosscheck.json'

    for sample_key, queries in _CASES.items():
        blob, default_industry, metadata = load_sample(sample_key)
        imported = import_snapshot(db_path, blob, metadata, sample_key=sample_key)
        snapshot_id = imported['snapshot_id']

        verification_summary = None
        if sample_key == 'annual' and crosscheck_path.exists():
            verification_summary = apply_crosscheck_verification(
                db_path,
                snapshot_id,
                crosscheck_path,
                basis='docs/annual_crosscheck.json',
                unit=metadata['unit'],
            )
            if verification_summary['matched'] != verification_summary['checked'] or verification_summary['checked'] == 0:
                all_matched = False

        comparisons = []
        for year, industry, op, threshold_pp in queries:
            expected = run(blob, year=year, industry=industry, op=op, threshold_pp=threshold_pp)
            actual = run_from_snapshot(
                db_path, snapshot_id, year=year, industry=industry, op=op, threshold_pp=threshold_pp
            )
            matched = (
                expected['id'] == actual['id']
                and expected['dataset'] == actual['dataset']
                and expected['records'] == actual['records']
                and expected['excluded'] == actual['excluded']
                and expected['groups'] == actual['groups']
            )
            if not matched:
                all_matched = False
            comparisons.append(
                {
                    'params': {'year': year, 'industry': industry, 'op': op, 'threshold_pp': threshold_pp},
                    'expected_id': expected['id'],
                    'actual_id': actual['id'],
                    'matched': matched,
                }
            )

        counts_before_reimport = _table_counts(db_path)
        reimported = import_snapshot(db_path, blob, metadata, sample_key=sample_key)
        counts_after_reimport = _table_counts(db_path)
        idempotent = bool(reimported['reused']) and (counts_before_reimport == counts_after_reimport)
        if not idempotent:
            all_matched = False

        sample_reports[sample_key] = {
            'snapshot_id': snapshot_id,
            'reused_on_first_import': imported['reused'],
            'idempotent_reimport': idempotent,
            'verification': verification_summary,
            'counts_after': counts_after_reimport,
            'comparisons': comparisons,
        }

    summary = {
        'db_path': str(db_path),
        'backup_path': str(backup_path) if backup_path else None,
        'rebuilt_from_legacy': rebuilt_from_legacy,
        'dictionary_rows': dict_count,
        'all_passed': all_matched,
        'samples': sample_reports,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description='迁移并核对 demo 与公开年报样本到 DuckDB')
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    parser.add_argument('--report', type=Path, default=ROOT / 'reports' / 'migration_check.json')
    args = parser.parse_args()
    summary = migrate_and_verify(args.db, args.report)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary['all_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
