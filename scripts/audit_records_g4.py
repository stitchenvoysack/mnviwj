# free signals: https://194-242-56-10.sslip.io/m/gh
"""G4-1 任务 1.1：历史研究只读清点。

停写后在数据库副本上运行（只读打开，不写库、不动样本）：
    PYTHONPATH=. .isolated/bin/python scripts/audit_records_g4.py [数据库路径]
    PYTHONPATH=. .isolated/bin/python scripts/audit_records_g4.py data/processed/finance_lab.duckdb --out reports/g4/records_audit.json

对每条记录分别判定三种能力并给出原因：
- 查看 viewable：结果记录是否完整可读（quick_ops.payload / research_runs.record_json）。
- 复算 replayable：按原输入离线重算所需的条件——执行记录齐全、样本快照存在且可读。
- 续研 continuable：状态允许追问/继续，且快照与样本元数据仍在。

输出每条记录的判定与汇总；缺失项写明缺什么，不做任何修复或写入。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from finance_lab.storage import _connect

CONTINUABLE = {'done', 'budget_exhausted', 'needs_clarification', 'cancelled', 'rejected'}


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute('SHOW TABLES').fetchall()}


def _rows(con, sql: str) -> list[dict[str, Any]]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _snapshot_state(con, snapshot_ids: set[str], snapshot_root: Path) -> dict[str, dict[str, Any]]:
    """快照的数据库行与磁盘文件是否都在；缺失时对照当前样本哈希判断能否重建。"""
    from finance_lab.samples import SAMPLES, load_sample
    import hashlib
    current: dict[str, str] = {}
    for k in SAMPLES:
        try:
            current[k] = hashlib.sha256(load_sample(k)[0]).hexdigest()
        except Exception:  # noqa: BLE001 - 单个样本不可读时按缺失处理
            pass
    out: dict[str, dict[str, Any]] = {}
    for sid in snapshot_ids:
        if not sid:
            continue
        row = con.execute('SELECT snapshot_id, sample_key, dataset_sha256, row_count, status FROM snapshots WHERE snapshot_id=?',
                          [sid]).fetchone()
        disk = snapshot_root / sid
        on_disk = disk.is_dir() and any(disk.glob('*.csv'))
        key = row[1] if row else None
        sha = row[2] if row else None
        if on_disk:
            rebuild = 'present'
        elif key not in current:
            rebuild = 'sample_deleted'
        elif current.get(key) == sha:
            rebuild = 'rebuildable'  # 当前样本与原快照哈希一致，可按原输入重建
        else:
            rebuild = 'sample_changed'
        out[sid] = {'in_db': row is not None, 'sample_key': key, 'on_disk': on_disk, 'rebuild': rebuild,
                    'sample_matches': key is not None and current.get(key) == sha}
    return out


def audit(db_path: Path, *, snapshot_root: Path | None = None) -> dict[str, Any]:
    from finance_lab.research_store import SNAPSHOT_ROOT
    snapshot_root = snapshot_root or SNAPSHOT_ROOT
    records: list[dict[str, Any]] = []
    with _connect(db_path, read_only=True) as con:
        tables = _tables(con)
        questions = _rows(con, 'SELECT * FROM question_log') if 'question_log' in tables else []
        quick_ops = {r['result_id']: r for r in _rows(con, 'SELECT * FROM quick_ops')} if 'quick_ops' in tables else {}
        operations = _rows(con, 'SELECT * FROM study_operations') if 'study_operations' in tables else []
        runs = {r['run_id']: r for r in _rows(con, 'SELECT * FROM research_runs')} if 'research_runs' in tables else {}
        studies = _rows(con, 'SELECT * FROM studies') if 'studies' in tables else []
        snapshots = _rows(con, 'SELECT * FROM snapshots') if 'snapshots' in tables else []

        snap_by_study = {s['study_id']: s.get('snapshot_id') for s in studies}
        snap_ids = {s.get('snapshot_id') for s in studies if s.get('snapshot_id')}
        # 研究记录的快照在 record_json 里
        run_records: dict[str, dict] = {}
        for rid, row in runs.items():
            try:
                rec = json.loads(row['record_json'])
                run_records[rid] = rec
                sid = (rec.get('snapshot') or {}).get('id')
                if sid:
                    snap_ids.add(sid)
            except (ValueError, TypeError):
                run_records[rid] = {}
        snap_state = _snapshot_state(con, {s for s in snap_ids if s}, snapshot_root)

        def snap_ok(sid: str | None) -> tuple[str, str]:
            """返回 (快照状态, 原因)。状态：present / rebuildable / missing。"""
            if not sid:
                return 'missing', '缺快照编号'
            st = snap_state.get(sid) or {}
            rb = st.get('rebuild')
            if rb == 'present':
                return 'present', ''
            if rb == 'rebuildable':
                return 'rebuildable', '快照文件不在本机，但当前样本哈希与原快照一致，可重建复算'
            if rb == 'sample_changed':
                return 'missing', f"样本 {st.get('sample_key')} 已更新，原快照文件缺失，需当时版本的原始输入才能复算"
            if rb == 'sample_deleted':
                return 'missing', f"样本 {st.get('sample_key')} 已不存在且快照文件缺失"
            return 'missing', '快照在数据库与磁盘均缺失'

        # 快答：execution_json 持有完整计划与结果；复算输入是原始样本 CSV（samples/<key>），
        # 对照 snapshots 表登记的 dataset_sha256。研究快照目录（ensure_snapshot）与快答无关。
        quick_ops_unused = quick_ops  # quick_ops 为 G3-3 之后的结果副本，仅作交叉核对
        del quick_ops_unused
        seen_results: set[str] = set()
        for op in operations:
            rid = op['result_id']
            seen_results.add(rid)
            try:
                exec_json = json.loads(op['execution_json'])
            except (ValueError, TypeError):
                exec_json = None
            viewable = isinstance(exec_json, dict) and bool(exec_json.get('result') or exec_json.get('e1'))
            has_plan = bool(exec_json and ((exec_json.get('e1') or {}).get('plan') or exec_json.get('plan')))
            sid = snap_by_study.get(op['study_id'])
            st = snap_state.get(sid) or {}
            key = st.get('sample_key')
            if not sid or key is None:
                state, why = 'unknown', '缺快照编号或 snapshots 表无登记'
            elif st.get('sample_matches'):
                state, why = 'current_sample_match', ''
            elif st.get('rebuild') == 'sample_deleted':
                state, why = 'sample_deleted', f'样本 {key} 已不存在，无原始输入可复算'
            else:
                state, why = 'sample_changed', f'样本 {key} 已更新（B7 年限延长等），需当时版本原始 CSV 才能按原输入复算'
            ok_input = state == 'current_sample_match'
            records.append({
                'record_id': op['operation_id'], 'kind': 'quick', 'study_id': op['study_id'],
                'result_id': rid, 'session_id': op['session_id'], 'created_at': str(op['created_at']),
                'sample': key, 'snapshot_state': state,
                'viewable': viewable, 'viewable_reason': '' if viewable else 'execution_json 缺失或不可解析',
                'replayable': bool(viewable and has_plan and ok_input),
                'replayable_reason': '' if (viewable and has_plan and ok_input) else
                                     ('；'.join(x for x in [why, '' if has_plan else '执行记录缺计划', '' if viewable else '结果缺失'] if x)),
                'continuable': bool(viewable and ok_input),
                'continuable_reason': '' if (viewable and ok_input) else why or '结果缺失',
            })

        # 深入研究
        for rid, row in runs.items():
            rec = run_records.get(rid) or {}
            status = rec.get('status') or row['status']
            viewable = bool(rec)
            snap, why = snap_ok((rec.get('snapshot') or {}).get('id'))
            has_results = bool(rec.get('results'))
            records.append({
                'record_id': rid, 'kind': 'research', 'run_id': rid, 'session_id': row['session_id'],
                'sample': row['sample'], 'status': status, 'created_at': row['created_at'],
                'snapshot_state': snap,
                'viewable': viewable, 'viewable_reason': '' if viewable else 'record_json 不可解析',
                'replayable': bool(viewable and has_results and snap in ('present', 'rebuildable')),
                'replayable_reason': '' if (viewable and has_results and snap in ('present', 'rebuildable')) else
                                     '；'.join(x for x in [why, '' if has_results else '无已计算结果', '' if viewable else '记录不可解析'] if x),
                'continuable': bool(viewable and snap in ('present', 'rebuildable') and status in CONTINUABLE),
                'continuable_reason': '' if (viewable and snap in ('present', 'rebuildable') and status in CONTINUABLE) else
                                      why or (f'状态 {status} 不可继续' if status not in CONTINUABLE else '记录不可解析'),
            })

        # 只在问题索引里出现、没有执行结果的提问（未确认/失败/澄清）
        linked_ops = {op['operation_id'] for op in operations}
        for q in questions:
            if q.get('operation_id') in linked_ops and q.get('operation_id'):
                continue
            if q.get('run_id') in runs and q.get('run_id'):
                continue
            records.append({
                'record_id': q['question_id'], 'kind': 'question_only', 'session_id': q['session_id'],
                'sample': q.get('sample'), 'status': q['status'], 'created_at': str(q['created_at']),
                'viewable': False, 'viewable_reason': '只有提问记录，没有已确认的执行结果',
                'replayable': False, 'replayable_reason': '没有已确认的执行结果',
                'continuable': q['status'] in ('needs_clarification', 'failed', 'submitted'),
                'continuable_reason': '' if q['status'] in ('needs_clarification', 'failed', 'submitted') else '可重新提问，原记录仅供查看',
            })

    def count(key: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in records:
            if r['kind'] == 'question_only':
                continue
            k = f'{r["kind"]}_{key}'
            out[k] = out.get(k, 0) + (1 if r[key] else 0)
        return out

    summary = {
        'database': str(db_path), 'snapshot_root': str(snapshot_root),
        'total_records': len(records),
        'quick': sum(1 for r in records if r['kind'] == 'quick'),
        'research': sum(1 for r in records if r['kind'] == 'research'),
        'question_only': sum(1 for r in records if r['kind'] == 'question_only'),
        **count('viewable'), **count('replayable'), **count('continuable'),
        'research_status': {},
        'snapshots_missing': sorted(s for s, st in snap_state.items() if not st['on_disk']),
        'snapshots_rebuildable': sorted(s for s, st in snap_state.items() if st['rebuild'] == 'rebuildable'),
        'snapshots_sample_changed': sorted(s for s, st in snap_state.items() if st['rebuild'] == 'sample_changed'),
        'snapshots_sample_deleted': sorted(s for s, st in snap_state.items() if st['rebuild'] == 'sample_deleted'),
        'replayable_by_snapshot': {},
    }
    for r in records:
        if r['kind'] == 'question_only':
            continue
        st = r.get('snapshot_state') or 'unknown'
        k = f'{r["kind"]}_{st}'
        summary['replayable_by_snapshot'][k] = summary['replayable_by_snapshot'].get(k, 0) + 1
    for r in records:
        if r['kind'] == 'research':
            st = r.get('status') or 'unknown'
            summary['research_status'][st] = summary['research_status'].get(st, 0) + 1
    return {'summary': summary, 'records': sorted(records, key=lambda r: str(r.get('created_at')))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('database', nargs='?', default='data/processed/finance_lab.duckdb')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    result = audit(Path(args.database))
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding='utf-8')
    print(json.dumps(result['summary'], ensure_ascii=False, indent=2, default=str))
    bad = [r for r in result['records'] if r['kind'] != 'question_only' and not (r['viewable'] and r['replayable'])]
    print(f'\n不可查看或不可复算的记录 {len(bad)} 条：')
    for r in bad[:40]:
        print(f"- {r['kind']} {r['record_id']}: 查看={r['viewable']}({r['viewable_reason']}) "
              f"复算={r['replayable']}({r['replayable_reason']}) 续研={r['continuable']}({r['continuable_reason']})")


if __name__ == '__main__':
    main()
