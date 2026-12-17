# free signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R16/R18：只读清点 v6 历史记录；快照缺失时按内容哈希恢复同版本样本。"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from finance_lab.ops import replay_program
from finance_lab.ops.engine import V6_LATE, _v6_replay_contract
from finance_lab.research_store import load_snapshot
from finance_lab.storage import DEFAULT_DB, _connect

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'reports' / 'g5' / 'history_audit_r16.json'
_SAMPLE_CACHE: list[dict] | None = None


def _meta_sha(meta: dict) -> str:
    return hashlib.sha256(json.dumps(meta, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def registered_sample_matches(dataset_sha: str, metadata_sha: str) -> list[dict]:
    """CSV 与完整元数据必须同时匹配；季度样本同时索引挂载期间记录后的元数据。"""
    global _SAMPLE_CACHE
    if _SAMPLE_CACHE is None:
        from finance_lab import period_store
        from finance_lab.samples import SAMPLES, load_sample
        _SAMPLE_CACHE = []
        for key in sorted(set(SAMPLES)):
            try:
                blob, _, meta = load_sample(key)
            except (OSError, KeyError, ValueError):
                continue
            variants = [meta]
            try:
                attached = period_store.attach(key, blob, meta)
                if attached != meta:
                    variants.append(attached)
            except (OSError, KeyError, ValueError):
                pass
            for candidate in variants:
                _SAMPLE_CACHE.append({'sample': key, 'blob': blob, 'meta': candidate,
                                      'dataset_sha': hashlib.sha256(blob).hexdigest(), 'metadata_sha': _meta_sha(candidate)})
    return [x for x in _SAMPLE_CACHE if x['dataset_sha'] == dataset_sha and x['metadata_sha'] == metadata_sha]


def replay_one(source: str, rid: str, record: dict, snapshot_id: str | None,
               metadata_sha: str | None = None) -> dict:
    if not record.get('program') and (record.get('program_run') or {}).get('program'):
        record = {**record, **record['program_run']}
    contract = _v6_replay_contract(record)
    item = {'source': source, 'id': rid, 'contract': 'late' if contract == V6_LATE else 'early',
            'program_digest': record.get('program_digest')}
    if not record.get('program'):
        item.update(status='missing_inputs', reason='缺操作程序')
        return item

    def attempt(blob: bytes, meta: dict, input_source: str) -> dict:
        verdict = replay_program(record, blob, meta)
        status = 'ok' if verdict['ok'] else 'failed'
        if verdict['ok'] and input_source == 'registered_sample':
            status = 'recovered_ok'
        item.update(status=status, input_source=input_source, results_checked=verdict.get('results_checked'),
                    mismatches=[m.get('field') or m.get('message') for m in verdict.get('mismatches') or []])
        return item

    if snapshot_id:
        try:
            blob, meta = load_snapshot(snapshot_id)
            return attempt(blob, meta, 'snapshot')
        except KeyError:
            pass
        except Exception as exc:
            item.update(status='failed', input_source='snapshot', reason=f'{type(exc).__name__}: {exc}')
            return item
    matches = registered_sample_matches(record.get('dataset') or '', metadata_sha or '')
    if matches:
        item['matched_samples'] = sorted({x['sample'] for x in matches})
        return attempt(matches[0]['blob'], matches[0]['meta'], 'registered_sample')
    item.update(status='missing_inputs', reason='原快照与哈希完全匹配的已登记样本均不可用')
    return item


def main() -> None:
    items = []
    with _connect(DEFAULT_DB, read_only=True) as con:
        research = con.execute("SELECT run_id, record_json FROM research_runs WHERE json_extract_string(record_json, '$.ops_version') = 'g3-ops-v6'").fetchall()
        quick = con.execute('SELECT study_id, result_id, payload FROM quick_ops').fetchall()
    for rid, raw in research:
        record = json.loads(raw)
        snapshot = record.get('snapshot') or {}
        items.append(replay_one('research', rid, record, snapshot.get('id'), snapshot.get('metadata_sha256')))
    for study_id, result_id, raw in quick:
        payload = json.loads(raw)
        record = (payload.get('entry') or {}).get('record')
        if not isinstance(record, dict) or record.get('ops_version') != 'g3-ops-v6':
            continue
        snapshot_id = f"{payload['dataset']}-{payload['meta'][:16]}" if payload.get('dataset') and payload.get('meta') else None
        items.append(replay_one('quick', f'{study_id}/{result_id}', record, snapshot_id, payload.get('meta')))
    summary = {'total_v6': len(items), 'early_v6': sum(i['contract'] == 'early' for i in items),
               'late_v6': sum(i['contract'] == 'late' for i in items)}
    summary.update(dict(Counter(i['status'] for i in items)))
    summary['unique_programs'] = len({i['program_digest'] for i in items})
    out = {'database': str(DEFAULT_DB), 'summary': summary, 'items': items}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f'written {OUT}')
    for item in items:
        if item['status'] in ('failed', 'missing_inputs'):
            print(item)


if __name__ == '__main__':
    main()
