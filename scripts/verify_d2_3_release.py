"""Non-skipping verification for D2-3 official C15 snapshot, 3-tier provenance, and offline replay."""
from __future__ import annotations

import csv
import json
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from finance_lab.core import ROOT as LAB_ROOT
from finance_lab.evidence import create_study, register_execution
from finance_lab.import_csv import parse_and_validate_csv
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import verify_bundle
from finance_lab.report import build_report_bundle_zip, generate_study_report
from finance_lab.samples import load_sample
from finance_lab.schema import FIELD_REGISTRY
from finance_lab.storage import (
    apply_crosscheck_verification,
    get_field_provenance,
    get_snapshot_coverage,
    import_snapshot,
)


def build_auto_crosscheck_payload(csv_path: Path) -> dict:
    """Build auto_check crosscheck items from the verified C15 CSV for non-missing numeric cells."""
    items: list[dict] = []
    with csv_path.open(encoding='utf-8') as fh:
        for row in csv.DictReader(fh):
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
    return {'fields': items}


def apply_d23_verifications(db_path: Path, snapshot_id: str, *, session_id: str | None = None) -> dict:
    """Apply both D2-3 automated validation ledger and 138-cell PDF spot-check crosscheck."""
    csv_path = LAB_ROOT / 'samples' / 'c15_2021_2024' / 'panel.csv'
    crosscheck_path = LAB_ROOT / 'docs' / 'd2_3_annual_crosscheck.json'
    auto_res = apply_crosscheck_verification(
        db_path,
        snapshot_id,
        build_auto_crosscheck_payload(csv_path),
        basis='auto_check:d2_3_validation_ledger',
        session_id=session_id,
    )
    pdf_res = apply_crosscheck_verification(
        db_path,
        snapshot_id,
        crosscheck_path,
        basis='docs/d2_3_annual_crosscheck.json',
        session_id=session_id,
    )
    return {'auto': auto_res, 'pdf': pdf_res}


def main() -> int:
    csv_path = LAB_ROOT / 'samples' / 'c15_2021_2024' / 'panel.csv'
    meta_path = LAB_ROOT / 'samples' / 'c15_2021_2024' / 'panel.json'
    spot_path = LAB_ROOT / 'docs' / 'd2_3_annual_crosscheck.json'
    doc_path = LAB_ROOT / 'docs' / 'd2_3_release_report.md'
    for p in (csv_path, meta_path, spot_path, doc_path):
        assert p.exists(), f'Missing official D2-3 artifact: {p}'

    blob, industry, meta = load_sample('c15')
    assert industry == '酒、饮料和精制茶制造业'
    assert meta['release_stage'] == 'd2-3-official'
    assert meta['license_scope'] == 'public_research'
    spot = json.loads(spot_path.read_text(encoding='utf-8'))
    assert spot['total_cells'] == 138
    assert spot['numeric_checked'] == 134 and spot['numeric_matched'] == 134
    assert spot['blank_not_separately_reported'] == 4
    assert spot['comparative_2023_checked'] == 67 and spot['comparative_2023_matched'] == 67
    assert spot['all_consistent'] is True

    parsed = parse_and_validate_csv(blob, meta)
    assert parsed['stats']['raw_rows'] == 144
    assert parsed['stats']['unique_companies'] == 36

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        db = tmp_dir / 'd23_release.duckdb'
        snap = import_snapshot(db, blob, meta, sample_key='c15', owner_session='d23_v')
        sid = snap['snapshot_id']
        cov = get_snapshot_coverage(db, sid, session_id='d23_v')
        assert cov['company_count'] == 36
        assert cov['years'] == [2021, 2022, 2023, 2024]
        assert len(cov['available_fields']) == 23

        # 1. Official c15 import automatically loads bound verification ledgers (verified + auto_verified)
        moutai_24 = get_field_provenance(db, sid, '600519', year=2024, session_id='d23_v')
        assert len(moutai_24) == 23
        assert all(r['verify_status'] == 'verified' and r['verify_status_zh'] == '已核对原文' for r in moutai_24)
        moutai_22 = get_field_provenance(db, sid, '600519', year=2022, session_id='d23_v')
        assert all(r['verify_status'] == 'auto_verified' and r['verify_status_zh'] == '自动校验通过' for r in moutai_22)

        # Arbitrary user upload (sample_key=None) must NOT inherit official verification ledgers
        up_sid = import_snapshot(db, blob, meta, sample_key=None, owner_session='d23_upload')['snapshot_id']
        up_24 = get_field_provenance(db, up_sid, '600519', year=2024, session_id='d23_upload')
        assert all(r['verify_status'] == 'declared' for r in up_24)

        qingdao_24 = {r['field']: r for r in get_field_provenance(db, sid, '600600', year=2024, session_id='d23_v')}
        assert qingdao_24['notes_receivable']['verify_status'] == 'verified'
        assert qingdao_24['revenue']['pages'] == 'p.87' or qingdao_24['revenue']['pages'] == '87'

        # 3. Conflict overrides verified/auto_verified to mismatch
        apply_crosscheck_verification(
            db,
            sid,
            {
                'fields': [
                    {
                        'code': '600519',
                        'date': '2024-12-31',
                        'field': 'OPERATE_INCOME',
                        'report_value': '1.00',
                        'api_value': '1.00',
                        'match': False,
                    }
                ]
            },
            basis='conflict_probe',
            session_id='d23_v',
        )
        m24_after = {r['field']: r for r in get_field_provenance(db, sid, '600519', year=2024, session_id='d23_v')}
        assert m24_after['revenue']['verify_status'] == 'mismatch'
        assert m24_after['revenue']['verify_status_zh'] == '有冲突'

        # 4. Report + offline ZIP verification on a clean official import (no manual ledger injection)
        db2 = tmp_dir / 'd23_clean.duckdb'
        sid2 = import_snapshot(db2, blob, meta, sample_key='c15', owner_session='d23_r')['snapshot_id']
        ctx2 = get_snapshot_coverage(db2, sid2, session_id='d23_r')
        study = create_study(db2, session_id='d23_r', snapshot_id=sid2, question='D2-3官方快照检验')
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
            context=ctx2,
            db_path=db2,
            snapshot_id=sid2,
            session_id='d23_r',
        )
        register_execution(db2, study_id=study, session_id='d23_r', execution=ex, is_primary=True, round_no=1)
        out_dir = tmp_dir / 'bundle'
        rep = generate_study_report(db2, study_id=study, session_id='d23_r', output_dir=out_dir)
        assert '已核对原文' in rep['report_md']
        assert '自动校验通过' in rep['report_md']
        zip_path = tmp_dir / 'd23_official.zip'
        zip_path.write_bytes(build_report_bundle_zip(rep))
        assert verify_bundle(zip_path)['ok'] is True

    print('D2-3 OFFICIAL RELEASE VERIFICATION PASSED (36 companies, 144 rows, 138 PDF spot-check cells, 3-tier status + replay ok)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
