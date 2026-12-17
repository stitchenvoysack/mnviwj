# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Verify pre-B1 frozen compatibility fixtures remain byte-exact replayable forever."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from finance_lab.replay import verify_bundle, verify_single_result

ROOT = Path(__file__).resolve().parents[1]
FROZEN_DIR = ROOT / 'tests' / 'fixtures' / 'b0_frozen'


def test_b0_frozen_single_files_and_zip_bundles_replay():
    golden = json.loads((FROZEN_DIR / 'golden_summary.json').read_text(encoding='utf-8'))

    demo_blob = (FROZEN_DIR / 'demo_v1.csv').read_bytes()
    ann_blob = (FROZEN_DIR / 'annual_v1.csv').read_bytes()

    demo_gt0 = json.loads((FROZEN_DIR / 'demo_gt0.json').read_text(encoding='utf-8'))
    demo_ge10 = json.loads((FROZEN_DIR / 'demo_ge10.json').read_text(encoding='utf-8'))
    ann_gt0 = json.loads((FROZEN_DIR / 'annual_gt0.json').read_text(encoding='utf-8'))

    assert demo_gt0['id'] == golden['demo']['gt0_id'] == 'ea6adbd58d620bf1'
    assert demo_ge10['id'] == golden['demo']['ge10_id'] == 'bd5fbc9266b3ae57'
    assert ann_gt0['id'] == golden['annual']['gt0_id'] == 'bbaea5a9811bed40'

    assert verify_single_result(demo_gt0, blob=demo_blob)['ok'] is True
    assert verify_single_result(demo_ge10, blob=demo_blob)['ok'] is True
    assert verify_single_result(ann_gt0, blob=ann_blob)['ok'] is True

    assert verify_bundle(FROZEN_DIR / 'demo_bundle.zip')['ok'] is True
    assert verify_bundle(FROZEN_DIR / 'annual_bundle.zip')['ok'] is True

    # Private bundle excludes dataset.csv and requires explicit csv_path
    with zipfile.ZipFile(FROZEN_DIR / 'private_bundle.zip') as zf:
        assert 'dataset.csv' not in zf.namelist()
    assert golden['private']['shareable'] is False
    assert verify_bundle(FROZEN_DIR / 'private_bundle.zip', csv_path=FROZEN_DIR / 'private.csv')['ok'] is True
