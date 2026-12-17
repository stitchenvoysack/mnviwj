# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Freeze B0 compatibility baseline artifacts (ZIP bundles, 0.1 JSONs, templates, and DuckDB copy)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from finance_lab.core import DEMO, run as core_run
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot, init_db
from finance_lab.study_service import DuckDBStudyStore, StudyService


def _git_head() -> str:
    try:
        return subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], cwd=str(ROOT), text=True).strip()
    except Exception:
        return 'unknown'


def main() -> None:
    out_dir = ROOT / 'tests' / 'fixtures' / 'b0_frozen'
    db_dir = ROOT / 'data' / 'b0_frozen'
    out_dir.mkdir(parents=True, exist_ok=True)
    db_dir.mkdir(parents=True, exist_ok=True)

    db_path = db_dir / 'b0_baseline.duckdb'
    for suffix in ('', '.wal', '.tmp'):
        candidate = Path(str(db_path) + suffix)
        if candidate.exists():
            candidate.unlink()
    init_db(db_path)

    svc = StudyService(DuckDBStudyStore(db_path))

    # 1. Six-company demo sample (two rounds + excluded-eligible check + ZIP)
    demo_blob, demo_ind, demo_meta = load_sample('demo')
    (out_dir / 'demo_v1.csv').write_bytes(demo_blob)
    (out_dir / 'demo_v1.json').write_text(json.dumps(demo_meta, ensure_ascii=False, indent=2), encoding='utf-8')

    demo_gt0 = core_run(demo_blob, 2023, demo_ind, 'gt', 0)
    demo_ge10 = core_run(demo_blob, 2023, demo_ind, 'ge', 10)
    (out_dir / 'demo_gt0.json').write_text(json.dumps(demo_gt0, ensure_ascii=False, indent=2), encoding='utf-8')
    (out_dir / 'demo_ge10.json').write_text(json.dumps(demo_ge10, ensure_ascii=False, indent=2), encoding='utf-8')

    sid_demo = import_snapshot(db_path, demo_blob, demo_meta, sample_key='demo')['snapshot_id']
    ctx_demo = {**get_snapshot_coverage(db_path, sid_demo, session_id='b0_freeze_demo'), 'sample': 'demo', 'session_id': 'b0_freeze_demo'}
    p1 = svc.parse_question('b0_freeze_demo', snapshot_id=sid_demo, dataset_key='demo|2023|制造业', context=ctx_demo, question='制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？')
    c1 = svc.confirm_and_execute(
        'b0_freeze_demo',
        snapshot_id=sid_demo,
        dataset_key='demo|2023|制造业',
        context=ctx_demo,
        candidate_digest=p1['candidate_digest'],
        operation_id=p1['operation_id'],
        expected_revision=p1['expected_revision'],
    )
    p2 = svc.parse_question('b0_freeze_demo', snapshot_id=sid_demo, dataset_key='demo|2023|制造业', context=ctx_demo, question='把门槛改成至少10个百分点')
    c2 = svc.confirm_and_execute(
        'b0_freeze_demo',
        snapshot_id=sid_demo,
        dataset_key='demo|2023|制造业',
        context=ctx_demo,
        candidate_digest=p2['candidate_digest'],
        operation_id=p2['operation_id'],
        expected_revision=p2['expected_revision'],
    )
    demo_bundle = svc.export_study('b0_freeze_demo', study_id=c2['study_id'], raw_csv_blob=demo_blob, raw_metadata=demo_meta)
    (out_dir / 'demo_bundle.zip').write_bytes(demo_bundle['zip_bytes'])

    # 2. Two-company public annual sample
    ann_blob, ann_ind, ann_meta = load_sample('annual')
    (out_dir / 'annual_v1.csv').write_bytes(ann_blob)
    (out_dir / 'annual_v1.json').write_text(json.dumps(ann_meta, ensure_ascii=False, indent=2), encoding='utf-8')

    ann_gt0 = core_run(ann_blob, 2023, ann_ind, 'gt', 0)
    (out_dir / 'annual_gt0.json').write_text(json.dumps(ann_gt0, ensure_ascii=False, indent=2), encoding='utf-8')

    sid_ann = import_snapshot(db_path, ann_blob, ann_meta, sample_key='annual')['snapshot_id']
    ctx_ann = {**get_snapshot_coverage(db_path, sid_ann, session_id='b0_freeze_ann'), 'sample': 'annual', 'session_id': 'b0_freeze_ann'}
    pa = svc.parse_question('b0_freeze_ann', snapshot_id=sid_ann, dataset_key='annual|2023|白酒样本', context=ctx_ann, question='应收比营收涨得快的公司，次年ROA更容易下降吗？')
    ca = svc.confirm_and_execute(
        'b0_freeze_ann',
        snapshot_id=sid_ann,
        dataset_key='annual|2023|白酒样本',
        context=ctx_ann,
        candidate_digest=pa['candidate_digest'],
        operation_id=pa['operation_id'],
        expected_revision=pa['expected_revision'],
    )
    ann_bundle = svc.export_study('b0_freeze_ann', study_id=ca['study_id'], raw_csv_blob=ann_blob, raw_metadata=ann_meta)
    (out_dir / 'annual_bundle.zip').write_bytes(ann_bundle['zip_bytes'])

    # 3. Private uploaded sample with one cross-year typo company excluded -> shareable=False
    priv_rows = []
    for line in demo_blob.decode('utf-8').splitlines():
        if line.startswith('00'):
            line = '9' + line[1:]
        if '902,乙,制造业,2023,' in line:
            line = line.replace('902,乙,制造业,2023,', '902,乙,制造,2023,')
        priv_rows.append(line)
    priv_blob = ('\n'.join(priv_rows) + '\n').encode('utf-8')
    priv_meta = {
        **json.loads(DEMO.with_suffix('.json').read_text(encoding='utf-8')),
        'source': 'B0 冻结私有上传基线样本',
        'license_scope': 'private',
    }
    (out_dir / 'private.csv').write_bytes(priv_blob)
    (out_dir / 'private.json').write_text(json.dumps(priv_meta, ensure_ascii=False, indent=2), encoding='utf-8')

    sid_priv = import_snapshot(db_path, priv_blob, priv_meta, sample_key=None, owner_session='b0_freeze_priv')['snapshot_id']
    ctx_priv = {**get_snapshot_coverage(db_path, sid_priv, session_id='b0_freeze_priv'), 'sample': sid_priv, 'session_id': 'b0_freeze_priv'}
    pp = svc.parse_question('b0_freeze_priv', snapshot_id=sid_priv, dataset_key=f'{sid_priv}|2023|制造业', context=ctx_priv, question='制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？')
    cp = svc.confirm_and_execute(
        'b0_freeze_priv',
        snapshot_id=sid_priv,
        dataset_key=f'{sid_priv}|2023|制造业',
        context=ctx_priv,
        candidate_digest=pp['candidate_digest'],
        operation_id=pp['operation_id'],
        expected_revision=pp['expected_revision'],
    )
    priv_bundle = svc.export_study('b0_freeze_priv', study_id=cp['study_id'])
    (out_dir / 'private_bundle.zip').write_bytes(priv_bundle['zip_bytes'])

    golden_summary = {
        'git_commit': _git_head(),
        'demo': {
            'snapshot_id': sid_demo,
            'dataset_sha256': demo_gt0['dataset'],
            'gt0_id': demo_gt0['id'],
            'ge10_id': demo_ge10['id'],
            'gt0_rates': [str(Fraction(g['down'], g['n'])) for g in demo_gt0['groups']],
            'ge10_rates': [str(Fraction(g['down'], g['n'])) for g in demo_ge10['groups']],
            'gt0_members': [(r['code'], r['observed'], r['down']) for r in demo_gt0['records']],
            'ge10_members': [(r['code'], r['observed'], r['down']) for r in demo_ge10['records']],
            'study_id': c2['study_id'],
            'result_ids': list(demo_bundle['result_ids']),
        },
        'annual': {
            'snapshot_id': sid_ann,
            'dataset_sha256': ann_gt0['dataset'],
            'gt0_id': ann_gt0['id'],
            'gt0_rates': [str(Fraction(g['down'], g['n'])) for g in ann_gt0['groups']],
            'gt0_members': [(r['code'], r['observed'], r['down']) for r in ann_gt0['records']],
            'study_id': ca['study_id'],
            'result_ids': list(ann_bundle['result_ids']),
        },
        'private': {
            'snapshot_id': sid_priv,
            'dataset_sha256': cp['execution']['result']['dataset'],
            'result_id_v01': cp['execution']['result']['id'],
            'excluded': cp['execution']['result']['excluded'],
            'members': [(r['code'], r['observed'], r['down']) for r in cp['execution']['result']['records']],
            'shareable': priv_bundle['manifest']['data_packaging']['shareable'],
            'study_id': cp['study_id'],
            'result_ids': list(priv_bundle['result_ids']),
        },
    }
    (out_dir / 'golden_summary.json').write_text(json.dumps(golden_summary, ensure_ascii=False, indent=2), encoding='utf-8')
    # Also keep an untouched copy in data/b0_frozen/
    shutil.copy2(out_dir / 'golden_summary.json', db_dir / 'golden_summary.json')
    print(f'Froze B0 baseline at commit {golden_summary["git_commit"]}: demo={sid_demo}, annual={sid_ann}, private={sid_priv}')


if __name__ == '__main__':
    main()
