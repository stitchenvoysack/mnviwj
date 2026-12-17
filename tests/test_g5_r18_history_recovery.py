# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import hashlib

from finance_lab import period_store
from finance_lab.samples import load_sample
from scripts.g5_r16_history_audit import registered_sample_matches


def _sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _meta_sha(meta: dict) -> str:
    import json
    return hashlib.sha256(json.dumps(meta, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def test_registered_sample_recovery_requires_both_hashes():
    blob, _, meta = load_sample('c15')
    matches = registered_sample_matches(_sha(blob), _meta_sha(meta))
    assert matches and matches[0]['sample'] == 'c15'
    assert registered_sample_matches(_sha(blob), '0' * 64) == []
    assert registered_sample_matches('0' * 64, _meta_sha(meta)) == []


def test_registered_sample_index_includes_attached_period_metadata():
    blob, _, meta = load_sample('cn_1858ffc4')
    attached = period_store.attach('cn_1858ffc4', blob, meta)
    assert attached != meta
    matches = registered_sample_matches(_sha(blob), _meta_sha(attached))
    assert any(x['sample'] == 'cn_1858ffc4' and x['meta'] == attached for x in matches)
