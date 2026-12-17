# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""以 question_log 为索引，旧研究与快答原表继续持有完整结果。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from datetime import datetime

from . import question_log as log
from .storage import _connect


def records(path, session, *, sample=None, status=None, limit=200, key=None):
    """只解析当前会话的标识。记录编号可以是问题、研究、运行或某一次结果。

    G4-1 / G4.1：记录附 input_state。快答对照 snapshots 表的年度与口径哈希；
    研究沿用 dataset_reader.dataset_version 对照年度、口径、季度与实体版本。
    状态区分 current / sample_changed / metadata_changed / quarter_changed /
    entities_changed / snapshot_kept / sample_deleted / unreadable / unknown。
    旧记录缺少版本材料时标 unknown；保留旧快照与数据集版本标识，不用今天的元数据补写历史。
    """
    items = log.list_questions(path, session, sample=sample, status=status, limit=limit, key=key)
    for item in items:
        item['record_id'] = item['question_id']
        item['kind'] = 'research' if item['run_id'] else 'quick' if item['result_id'] else 'question'
    _annotate_input_state(path, items)
    return items


_DATASET_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}


def _current_datasets() -> tuple[dict[str, dict], set[str], set[str]]:
    """每样本当前版本材料：dataset_version 与导入同源的口径哈希。

    返回 (版本表, 暂时读不到的样本, 已登记样本 key)。版本表每项含 DV 与
    import_meta_sha256（_canonical_json(validate_metadata(meta))，与 snapshots 表同算法）。
    """
    from .samples import SAMPLES, load_sample
    from .dataset_reader import dataset_version
    from .import_csv import validate_metadata
    from .storage import _canonical_json
    out: dict[str, dict] = {}
    unreadable: set[str] = set()
    for k, spec in SAMPLES.items():
        try:
            path = spec[1]
            mtime = path.stat().st_mtime_ns
            meta_mtime = path.with_suffix('.json').stat().st_mtime_ns
            cached = _DATASET_CACHE.get(k)
            if cached and cached[0] == (mtime, meta_mtime):
                out[k] = cached[1]
                continue
            blob, _, meta = load_sample(k)
            dv = dataset_version(blob, meta)
            try:
                import_sha = hashlib.sha256(_canonical_json(validate_metadata(meta)).encode('utf-8')).hexdigest()
            except Exception:  # noqa: BLE001 - 旧元数据校验失败时只对照年度
                import_sha = None
            entry = {**dv, 'import_meta_sha256': import_sha}
            _DATASET_CACHE[k] = ((mtime, meta_mtime), entry)
            out[k] = entry
        except (OSError, ValueError):
            unreadable.add(k)
        except Exception:  # noqa: BLE001 - 单个样本不可读按暂时读不到处理
            unreadable.add(k)
    return out, unreadable, set(SAMPLES)


def _compare_dataset(dv_now: dict | None, *, annual: str | None, metadata: str | None,
                     quarter: str | None = None, entities: str | None = None) -> str:
    """按年度 → 口径 → 季度 → 实体的顺序报告第一处变化。"""
    if dv_now is None:
        return 'unknown'
    if annual and dv_now.get('annual_csv_sha256') != annual:
        return 'sample_changed'
    if metadata and dv_now.get('metadata_sha256') != metadata:
        return 'metadata_changed'
    if quarter and dv_now.get('quarter_sha256') != quarter:
        return 'quarter_changed'
    if entities and dv_now.get('entities_sha256') != entities:
        return 'entities_changed'
    return 'current'


def _annotate_input_state(path, items: list[dict]) -> None:
    quick_studies = {i['study_id'] for i in items if i['kind'] == 'quick' and i.get('study_id')}
    research_runs = {i['run_id'] for i in items if i['kind'] == 'research' and i.get('run_id')}
    if not quick_studies and not research_runs:
        return
    quick_info: dict[str, tuple] = {}
    research_info: dict[str, dict] = {}
    try:
        with _connect(path, read_only=True) as con:
            tables = {r[0] for r in con.execute('SHOW TABLES').fetchall()}
            if quick_studies and 'studies' in tables and 'snapshots' in tables:
                rows = con.execute(
                    '''SELECT s.study_id, sn.sample_key, sn.dataset_sha256, sn.metadata_sha256 FROM studies s
                       JOIN snapshots sn ON sn.snapshot_id = s.snapshot_id
                       WHERE s.study_id IN (SELECT * FROM UNNEST(?))''', [sorted(quick_studies)]).fetchall()
                quick_info = {r[0]: r[1:] for r in rows}
            if research_runs and 'research_runs' in tables:
                rows = con.execute('SELECT run_id, record_json FROM research_runs WHERE run_id IN (SELECT * FROM UNNEST(?))',
                                   [sorted(research_runs)]).fetchall()
                for rid, rec_json in rows:
                    try:
                        rec = json.loads(rec_json)
                        research_info[rid] = rec.get('snapshot') or {}
                    except (ValueError, TypeError):
                        research_info[rid] = {}
    except Exception:  # noqa: BLE001 - 旧库缺表时全部 unknown
        pass
    current, unreadable, known = _current_datasets()
    from .research_store import SNAPSHOT_ROOT

    for item in items:
        if item['kind'] == 'quick':
            got = quick_info.get(item.get('study_id'))
            if not got:
                item['input_state'] = 'unknown'
                continue
            key, annual, metadata = got
            item['dataset_version'] = None
            if key not in known:
                item['input_state'] = 'sample_deleted'
            elif key in unreadable:
                item['input_state'] = 'unreadable'
            else:
                dv_now = current.get(key)
                if dv_now is None:
                    item['input_state'] = 'unknown'
                elif annual and dv_now.get('annual_csv_sha256') != annual:
                    item['input_state'] = 'sample_changed'
                elif metadata and dv_now.get('import_meta_sha256') and dv_now.get('import_meta_sha256') != metadata:
                    item['input_state'] = 'metadata_changed'
                else:
                    item['input_state'] = 'current'
        elif item['kind'] == 'research':
            snap = research_info.get(item['run_id']) or {}
            dv = snap.get('dataset_version') or {}
            item['dataset_version'] = dv.get('id')  # 保留旧数据集版本标识
            if snap.get('id') and (SNAPSHOT_ROOT / snap['id']).is_dir() and any((SNAPSHOT_ROOT / snap['id']).glob('*.csv')):
                item['input_state'] = 'snapshot_kept'  # 原快照仍在，原输入完整
                continue
            if not dv:
                item['input_state'] = 'unknown'  # 旧记录缺版本材料
                continue
            key = item.get('sample')
            if key not in known:
                item['input_state'] = 'sample_deleted'
            elif key in unreadable:
                item['input_state'] = 'unreadable'
            else:
                item['input_state'] = _compare_dataset(
                    current.get(key), annual=dv.get('annual_csv_sha256'), metadata=dv.get('metadata_sha256'),
                    quarter=dv.get('quarter_sha256'), entities=dv.get('entities_sha256'))


def _digest(con):
    out = {}
    tables = {row[0] for row in con.execute('SHOW TABLES').fetchall()}
    for table, cols in [('study_operations', 'operation_id, result_id, execution_json'),
                        ('research_runs', 'run_id, record_json'), ('quick_ops', 'result_id, payload')]:
        if table not in tables:
            continue
        h = hashlib.sha256()
        cur = con.execute(f'SELECT {cols} FROM {table} ORDER BY 1')
        n = 0
        while rows := cur.fetchmany(50):
            for row in rows:
                h.update(json.dumps(row).encode())
                n += 1
        out[table] = {'count': n, 'sha256': h.hexdigest()}
    return out


def migrate(path):
    """停服后运行。先保存独立副本，再在同一事务中补齐关联、核对摘要。"""
    path = Path(path).resolve(strict=True)
    backup = path.with_name(f'{path.stem}.before_g36_{datetime.now():%Y%m%d_%H%M%S_%f}.duckdb')
    with _connect(path) as con:
        con.execute('CHECKPOINT')
        before = _digest(con)
        with path.open('rb') as src, backup.open('xb') as dst:
            os.fchmod(dst.fileno(), 0o600)
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        with _connect(backup, read_only=True) as check:
            if _digest(check) != before:
                raise ValueError('备份核对失败')
        con.execute('BEGIN')
        try:
            con.execute(log._DDL)
            con.execute(log.HIDDEN)
            def count():
                return con.execute('SELECT count(*) FROM question_log').fetchone()[0]

            initial = count()
            if 'study_operations' in before:
                con.execute("""UPDATE question_log AS q SET study_id=o.study_id, result_id=o.result_id,
                    status='done', detail=NULL FROM study_operations o
                    WHERE q.session_id=o.session_id AND q.operation_id=o.operation_id
                    AND q.result_id IS NULL AND q.mode='quick'""")
                con.execute("""INSERT INTO question_log
                    SELECT 'Q_' || sha256(o.operation_id), o.session_id, o.created_at, o.created_at,
                    'quick', NULL, sn.sample_key, CASE WHEN o.revision_before=0 THEN s.question
                    ELSE coalesce(json_extract_string(o.execution_json, '$.summary_zh'), '历史追问 · ' || s.question) END,
                    'done', NULL, s.study_id, o.result_id, NULL, o.operation_id
                    FROM study_operations o JOIN studies s ON s.study_id=o.study_id AND s.session_id=o.session_id
                    JOIN snapshots sn ON s.snapshot_id=sn.snapshot_id
                    WHERE NOT EXISTS (SELECT 1 FROM question_log q WHERE q.session_id=o.session_id AND
                    (q.operation_id=o.operation_id OR (q.result_id=o.result_id AND q.run_id IS NULL)))
                    AND NOT EXISTS (SELECT 1 FROM hidden_questions h WHERE h.session_id=o.session_id AND h.target=o.result_id)""")
            if 'research_runs' in before:
                rows = con.execute("""SELECT session_id,run_id,sample,question,status,created_at,updated_at
                    FROM research_runs r WHERE NOT EXISTS (SELECT 1 FROM question_log q
                    WHERE r.session_id=q.session_id AND r.run_id=q.run_id)
                    AND NOT EXISTS (SELECT 1 FROM hidden_questions h WHERE h.session_id=r.session_id AND h.target=r.run_id)""").fetchall()
                for session, rid, sample, question, status, created, updated in rows:
                    con.execute("""INSERT INTO question_log VALUES ('Q_' || sha256(?), ?, ?, ?, 'research', NULL,
                        ?, ?, ?, NULL, NULL, NULL, ?, NULL)""",
                        [rid, session, created, updated, sample, question, log.research_status({'status': status})[0], rid])
            after = _digest(con)
            if after != before:
                raise ValueError('原始研究摘要变化，已撤销迁移')
            final = count()
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
    return {'backup': str(backup), 'before': initial, 'after': final, 'unchanged': after}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='停服后备份并迁移研究索引')
    parser.add_argument('database')
    print(json.dumps(migrate(parser.parse_args().database), ensure_ascii=False, indent=2))
