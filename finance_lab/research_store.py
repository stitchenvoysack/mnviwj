# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""研究记录的持久化、导出包与离线核验（G1-D）。

研究记录按会话隔离保存在 DuckDB 的 research_runs 表；导出包包含研究记录、
所用样本（panel.csv/panel.json）与清单（逐文件 SHA-256）。核验时用样本重新执行
操作程序，逐个比对结果摘要、输出和信号，并重新生成局限说明比对。
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

from .core import ROOT
from .ops import replay_program
from .research import RESEARCH_VERSION, build_limitations, record_digest
from .storage import _connect

_DDL = """
CREATE TABLE IF NOT EXISTS research_runs (
    run_id VARCHAR PRIMARY KEY,
    session_id VARCHAR NOT NULL,
    sample VARCHAR NOT NULL,
    question VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    revision INT NOT NULL,
    record_json VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL
)
"""
_UPDATE_DDL = """
CREATE TABLE IF NOT EXISTS research_update_links (
    update_key VARCHAR PRIMARY KEY,
    run_id VARCHAR NOT NULL
)
"""
_REQUEST_DDL = """
CREATE TABLE IF NOT EXISTS research_request_links (
    session_id VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    request_fingerprint VARCHAR NOT NULL,
    run_id VARCHAR NOT NULL,
    PRIMARY KEY (session_id, request_id)
)
"""
_META_DDL = """
CREATE TABLE IF NOT EXISTS research_store_migrations (
    name VARCHAR PRIMARY KEY,
    applied_at VARCHAR NOT NULL DEFAULT current_timestamp
)
"""
_REQUEST_MIGRATION = 'request_links_v1'


def _update_key(session_id: str, update: dict[str, Any]) -> str:
    raw = {k: update.get(k) for k in ('run_id', 'revision', 'snapshot_id', 'plan_digest')}
    return hashlib.sha256(json.dumps({'session_id': session_id, 'update': raw}, sort_keys=True).encode()).hexdigest()


class ResearchConflict(ValueError):
    pass


# ---------------------------------------------------------------- 不可变样本快照（G2-03）

SNAPSHOT_ROOT = ROOT / 'data/snapshots'


def ensure_snapshot(blob: bytes, metadata: dict | None, *, root: Path | None = None) -> dict[str, Any]:
    """按“CSV 内容 + 口径元数据”的哈希保存快照：数值或口径任一变化都会形成新快照。"""
    sha = hashlib.sha256(blob).hexdigest()
    meta_bytes = json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True).encode('utf-8')
    meta_sha = hashlib.sha256(meta_bytes).hexdigest()
    sid = f'{sha}-{meta_sha[:16]}'
    d = (root or SNAPSHOT_ROOT) / sid
    if not (d / 'panel.csv').is_file():
        d.mkdir(parents=True, exist_ok=True)
        (d / 'panel.csv').write_bytes(blob)
        (d / 'panel.json').write_bytes(meta_bytes)
    return {'id': sid, 'sha256': sha, 'metadata_sha256': meta_sha, 'bytes': len(blob)}


def load_snapshot(snapshot_id: str, *, root: Path | None = None) -> tuple[bytes, dict]:
    d = (root or SNAPSHOT_ROOT) / snapshot_id
    if not (d / 'panel.csv').is_file():
        raise KeyError(f'样本快照不存在：{snapshot_id[:12]}')
    blob = (d / 'panel.csv').read_bytes()
    meta_bytes = (d / 'panel.json').read_bytes()
    sha = snapshot_id.split('-')[0]
    if hashlib.sha256(blob).hexdigest() != sha or ('-' in snapshot_id
                                                   and not hashlib.sha256(meta_bytes).hexdigest().startswith(snapshot_id.split('-')[1])):
        raise ValueError('样本快照内容与哈希不一致，可能已被修改')
    return blob, json.loads(meta_bytes)


class ResearchStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        with _connect(self.db_path) as con:
            con.execute(_DDL)
            con.execute(_UPDATE_DDL)
            con.execute(_REQUEST_DDL)
            con.execute(_META_DDL)
            migrated = con.execute('SELECT 1 FROM research_store_migrations WHERE name = ?', [_REQUEST_MIGRATION]).fetchone()
            if not migrated:
                rows = con.execute("SELECT session_id, json_extract_string(record_json, '$.request_id'), "
                                   "coalesce(json_extract_string(record_json, '$.request_fingerprint'), ''), run_id "
                                   "FROM research_runs WHERE json_extract_string(record_json, '$.request_id') IS NOT NULL "
                                   "ORDER BY created_at, run_id").fetchall()
                if rows:
                    con.executemany('INSERT INTO research_request_links VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING', rows)
                con.execute('INSERT INTO research_store_migrations (name) VALUES (?)', [_REQUEST_MIGRATION])

    def save(self, session_id: str, record: dict, *, expected_revision: int | None = None) -> dict:
        with _connect(self.db_path) as con:
            con.execute('BEGIN TRANSACTION')
            try:
                update = record.get('update_of')
                key = _update_key(session_id, update) if update else None
                if key:
                    existing = con.execute('SELECT r.record_json FROM research_update_links l JOIN research_runs r ON r.run_id = l.run_id WHERE l.update_key = ?',
                                           [key]).fetchone()
                    if existing and json.loads(existing[0]).get('run_id') != record['run_id']:
                        con.execute('ROLLBACK')
                        return json.loads(existing[0])
                request_id = record.get('request_id')
                request_fingerprint = record.get('request_fingerprint') or ''
                request_link = None
                if request_id:
                    request_link = con.execute('SELECT request_fingerprint, run_id FROM research_request_links '
                                               'WHERE session_id = ? AND request_id = ?', [session_id, request_id]).fetchone()
                    if request_link:
                        if request_link[0] != request_fingerprint:
                            raise ResearchConflict('请求编号已用于不同参数，请使用新的请求编号')
                        if request_link[1] != record['run_id']:
                            existing = con.execute('SELECT record_json FROM research_runs WHERE run_id = ?', [request_link[1]]).fetchone()
                            con.execute('ROLLBACK')
                            return json.loads(existing[0])
                row = con.execute('SELECT session_id, revision FROM research_runs WHERE run_id = ?', [record['run_id']]).fetchone()
                if row is not None:
                    if row[0] != session_id:
                        raise PermissionError('无权修改该研究记录')
                    if expected_revision is not None and int(row[1]) != expected_revision:
                        raise ResearchConflict('研究记录已被更新，请刷新后再操作')
                record['revision'] = (int(row[1]) + 1) if row is not None else 0
                payload = json.dumps(record, ensure_ascii=False)
                if row is None:
                    con.execute('INSERT INTO research_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                                [record['run_id'], session_id, record['sample'], record['question'], record['status'],
                                 record['revision'], payload, record['created_at'], record['updated_at']])
                else:
                    con.execute('UPDATE research_runs SET status = ?, revision = ?, record_json = ?, updated_at = ? WHERE run_id = ?',
                                [record['status'], record['revision'], payload, record['updated_at'], record['run_id']])
                if key and not existing:
                    con.execute('INSERT INTO research_update_links VALUES (?, ?)', [key, record['run_id']])
                if request_id and not request_link:
                    con.execute('INSERT INTO research_request_links VALUES (?, ?, ?, ?)',
                                [session_id, request_id, request_fingerprint, record['run_id']])
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise
        return record

    def load(self, session_id: str, run_id: str) -> dict:
        with _connect(self.db_path, read_only=True) as con:
            row = con.execute('SELECT session_id, record_json FROM research_runs WHERE run_id = ?', [run_id]).fetchone()
        if row is None:
            raise KeyError(f'研究记录不存在：{run_id}')
        if row[0] != session_id:
            raise PermissionError('无权访问该研究记录')
        return json.loads(row[1])

    def unplanned(self) -> list[tuple[str, dict]]:
        """还停在“刚创建”的研究（会话、记录）：方案没有生成完进程就结束了。"""
        with _connect(self.db_path, read_only=True) as con:
            rows = con.execute("SELECT session_id, record_json FROM research_runs WHERE status = 'new' ORDER BY created_at").fetchall()
        return [(sid, json.loads(raw)) for sid, raw in rows]

    def find_request(self, session_id: str, request_id: str) -> dict | None:
        with _connect(self.db_path, read_only=True) as con:
            row = con.execute('SELECT r.record_json FROM research_request_links l JOIN research_runs r ON r.run_id = l.run_id '
                              'WHERE l.session_id = ? AND l.request_id = ?', [session_id, request_id]).fetchone()
        return json.loads(row[0]) if row else None

    def find_update(self, session_id: str, link: dict[str, Any]) -> dict | None:
        """同一原研究版本、目标快照与结构化方案的更新只返回既有记录。"""
        with _connect(self.db_path, read_only=True) as con:
            rows = con.execute("SELECT record_json FROM research_runs WHERE session_id = ? AND json_extract_string(record_json, '$.update_of.run_id') = ?",
                               [session_id, link['run_id']]).fetchall()
        for (raw,) in rows:
            record = json.loads(raw)
            update = record.get('update_of') or {}
            if all(update.get(k) == link[k] for k in ('run_id', 'revision', 'snapshot_id', 'plan_digest')):
                return record
        return None

    def references(self) -> dict[str, Any]:
        """所有研究记录引用的样本：{'by_sample': {key: 条数}, 'snapshots': {sha, ...}}（不分会话，用于删除提示与回收）。"""
        with _connect(self.db_path, read_only=True) as con:
            rows = con.execute(
                "SELECT sample, coalesce(json_extract_string(record_json, '$.snapshot.id'), json_extract_string(record_json, '$.dataset')) FROM research_runs"
            ).fetchall()
        by_sample: dict[str, int] = {}
        for sample, _ in rows:
            by_sample[sample] = by_sample.get(sample, 0) + 1
        return {'by_sample': by_sample, 'snapshots': {r[1] for r in rows if r[1]}}

    def list(self, session_id: str, sample: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        sql = 'SELECT run_id, sample, question, status, updated_at FROM research_runs WHERE session_id = ?'
        args: list[Any] = [session_id]
        if sample:
            sql += ' AND sample = ?'
            args.append(sample)
        sql += ' ORDER BY updated_at DESC LIMIT ?'
        args.append(limit)
        with _connect(self.db_path, read_only=True) as con:
            rows = con.execute(sql, args).fetchall()
        return [{'run_id': r[0], 'sample': r[1], 'question': r[2], 'status': r[3], 'updated_at': r[4]} for r in rows]


# ---------------------------------------------------------------- 导出与核验

def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


_SHARE_TOP = ('run_id', 'version', 'ops_version', 'question', 'sample', 'dataset', 'template', 'currency', 'mode', 'engine',
              'budget', 'usage', 'status', 'round', 'sub_questions', 'program_run', 'guards', 'limitations', 'unfinished',
              'snapshot', 'parent_run_id', 'followup', 'reused', 'hypotheses', 'filing_evidence', 'created_at', 'updated_at',
              'continuation', 'prompt_strategy', 'update_of', 'update_comparison')
_SHARE_UNDERSTANDING = ('source', 'rule_status', 'rule_confidence', 'intent', 'defaults_used', 'reason', 'clarification', 'topic')
_SHARE_STEP = ('op', 'args', 'reason', 'actor', 'round', 'sub_question')
_SHARE_RESULT = ('result_id', 'op', 'args', 'output', 'signals', 'digest', 'summary', 'reason')
_SHARE_ACTION = ('actor', 'action', 'round', 'at', 'reason', 'steps', 'notes')
_SHARE_CALL = ('role', 'prompt_version', 'model', 'ok', 'off_budget', 'latency_ms', 'usage', 'at')
_SHARE_CONCLUSION = ('version', 'source', 'facts', 'interpretations', 'answers', 'plain', 'takeaway', 'budget_note',
                     'findings', 'blocks', 'writer')  # findings、blocks：G2-13 起，结论引用的发现与内容块须随包复算；
                                                     # writer：撰写的提示词与指南版本、请求数和用量（不含模型原文）


def _pick(d: Any, keys: tuple[str, ...]) -> dict:
    return {k: json.loads(json.dumps(d[k], ensure_ascii=False)) for k in keys if isinstance(d, dict) and k in d}


def share_record(record: dict) -> dict:
    """分享包只保留复算所需的字段（白名单）；模型原文、诊断信息与未通过核对的草稿原文不导出。"""
    out = _pick(record, _SHARE_TOP)
    out['understanding'] = _pick(record.get('understanding') or {}, _SHARE_UNDERSTANDING)
    out['steps'] = [_pick(s, _SHARE_STEP) for s in record.get('steps') or []]
    out['results'] = [_pick(r, _SHARE_RESULT) for r in record.get('results') or []]
    out['actions'] = [_pick(a, _SHARE_ACTION) for a in record.get('actions') or []]
    out['model_calls'] = [{**_pick(c, _SHARE_CALL), **({'error_code': str(c['error']).split(':')[0]} if c.get('error') else {})}
                          for c in record.get('model_calls') or []]
    if record.get('pending'):
        out['pending'] = {'kind': record['pending'].get('kind'), 'steps': [_pick(s, _SHARE_STEP) for s in record['pending'].get('steps') or []]}
    concl = record.get('conclusion')
    if concl:
        c = _pick(concl, _SHARE_CONCLUSION)
        c['dropped_count'] = len(concl.get('dropped') or [])
        c['dropped_reasons'] = [{'id': d.get('id'), 'layer': d.get('layer'), 'errors': d.get('errors')} for d in concl.get('dropped') or []]
        c['attempts'] = [{'attempt': a.get('attempt'), 'facts': a.get('facts'), 'interpretations': a.get('interpretations')}
                         for a in concl.get('attempts') or []]
        out['conclusion'] = c
    return out


def _public_record(record: dict) -> dict:  # 兼容旧调用：等同审计版（完整记录）
    return json.loads(json.dumps(record, ensure_ascii=False))


def period_permissions(metadata):
    """来源转发授权未确认的来源（G3-2 起由 export_policy 统一判定，这里保留旧名供调用方使用）。"""
    from .export_policy import denied_sources
    return denied_sources(metadata)


def missing_inputs_payload(metadata, denied: list[str], *, kind: str = '研究') -> dict:
    """来源转发授权未确认时导出包的唯一内容：来源、公开定位、哈希与补齐说明（深入研究与快速回答共用）。"""
    import re
    q = (metadata or {}).get('quarter_v2') or {}  # B7：韩国、日本、跨市场的年度样本也可能因来源授权受限
    locators = sorted({r['accession'] for ys in (q.get('companies') or {}).values() for rows in ys.values() for r in rows
                       if re.fullmatch(r'https://static[.]cninfo[.]com[.]cn/finalpage/[0-9-]+/[0-9]+[.]PDF#page=[0-9]+',
                                       r.get('accession', ''))})
    return dict(sources=denied, locators=locators, metadata_sha256=_sha(json.dumps(
        metadata, ensure_ascii=False, sort_keys=True).encode()), status='missing_inputs',
        instructions=f'未完成复算。请在持有原始授权快照的本机，按{kind}编号找回{kind}并核对快照哈希后复算。')


def _period_export(metadata):
    from .sources.registry import public_view
    from .periods import decode, encode
    denied = period_permissions(metadata)
    if denied:
        return None, denied
    q = (metadata or {}).get('quarter_v2')
    if not q:
        return metadata, []
    manifest = q['manifest']
    # The frozen payload is already normalized. Never pass through raw adapter extensions.
    clean = _pick(q, ('manifest', 'entities', 'companies', 'blocked'))
    clean['manifest'] = _pick(manifest, ('schema', 'version', 'market', 'currency', 'field_map_version',
                                         'version_policy', 'coverage', 'note', 'evidence_sha256'))
    clean['manifest']['sources'] = [public_view(s['id']) for s in manifest['sources']]
    from .sources.base import CompanyPeriod, Disclosure
    for years in clean['companies'].values():
        for group in years.values():
            for i, raw in enumerate(group):
                row = _pick(raw, tuple(Disclosure.__annotations__))
                row['period'] = _pick(row['period'], tuple(CompanyPeriod.__annotations__))
                group[i] = json.loads(encode(decode(json.dumps(row))))
    for code, entity in clean['entities'].items():
        clean['entities'][code] = _pick(entity, ('company_id', 'symbol', 'exchange', 'name'))
    annual = {k:v for k,v in metadata.items() if k != 'quarter_v2'}
    if manifest.get('market') == 'cn':
        annual = _pick(annual, ('schema_version', 'title', 'source', 'kind', 'unit', 'currency', 'scope',
            'industry_standard', 'industry_version', 'statement_template', 'as_of', 'selection_as_of',
            'report_periods', 'info_available_as_of', 'point_in_time_note', 'fields', 'columns', 'value_states',
            'license_scope', 'selection_rules', 'exclusions_summary', 'members', 'periods', 'market',
            'provenance_file', 'source_fetch_count', 'dataset_sha256', 'candidate_count', 'release_stage',
            'reports', 'spot_check_summary', 'verification_ledgers', 'input_normalization'))
        if 'members' in annual:
            annual['members'] = [_pick(m, ('code','name','aliases','org_type')) for m in annual['members']]
    return {**annual, 'quarter_v2':clean}, []


def build_research_bundle(record: dict, blob: bytes, metadata: dict | None, *, variant: str = 'share',
                          previous: tuple[dict, bytes, dict] | None = None) -> bytes:
    """导出研究包。``share``（默认）按白名单导出；``audit`` 为开发审计版，含模型原始输出与失败草稿。"""
    if record.get('dataset') != _sha(blob):
        raise ValueError('样本文件与研究记录的数据集摘要不一致，无法导出')
    if variant not in ('share', 'audit'):
        raise ValueError('variant 只能是 share 或 audit')
    export_meta, denied = _period_export(metadata)
    body = share_record(record) if variant == 'share' else _public_record(record)
    from .content_report import REPORT_VERSION, render_report

    files: dict[str, bytes] = {
        'research.json': json.dumps(body, ensure_ascii=False, indent=1, sort_keys=True).encode('utf-8'),
        # G2-13 A5：可读报告与页面同源（结论内容块、已核对事实、结果摘要），导出时不调用模型
        'report.md': render_report(body).encode('utf-8'),
        'data/panel.csv': blob,
        'data/panel.json': json.dumps(export_meta or {}, ensure_ascii=False, indent=1, sort_keys=True).encode('utf-8'),
    }
    comparison_ready = False
    if record.get('update_comparison') and previous is not None:
        previous_record, previous_blob, previous_metadata = previous
        if previous_record.get('run_id') != (record.get('update_of') or {}).get('run_id') \
                or previous_record.get('revision') != (record.get('update_of') or {}).get('revision') \
                or previous_record.get('dataset') != _sha(previous_blob):
            raise ValueError('上一份研究、版本或其样本与更新引用不一致')
        previous_meta, previous_denied = _period_export(previous_metadata)
        denied = sorted(set(denied) | set(previous_denied))
        previous_body = share_record(previous_record) if variant == 'share' else _public_record(previous_record)
        previous_body['revision'] = previous_record.get('revision')
        files.update({
            'previous_research.json': json.dumps(previous_body, ensure_ascii=False, indent=1, sort_keys=True).encode('utf-8'),
            'data/previous_panel.csv': previous_blob,
            'data/previous_panel.json': json.dumps(previous_meta or {}, ensure_ascii=False, indent=1, sort_keys=True).encode('utf-8'),
        })
        comparison_ready = True
    from .fact_ledger import build_ledger

    ledger = build_ledger(body)
    if ledger is not None:  # G3-5：统一事实记录（页面、报告、图表与下载包同一套事实编号）
        files['facts.json'] = json.dumps(ledger, ensure_ascii=False, indent=1, sort_keys=True).encode('utf-8')
    if denied:
        # A restricted value can occur in the result, narrative, model payload and raw panel.
        # Keep only public document locations and digests in either variant.
        files = {'missing_inputs.json': json.dumps(missing_inputs_payload(metadata, denied), ensure_ascii=False, indent=1).encode()}
    manifest = {
        'mode': 'g1_research',
        'research_version': record.get('version') or RESEARCH_VERSION,
        'ops_version': record.get('ops_version'),
        'run_id': record['run_id'],
        'sample': record['sample'],
        'dataset_sha256': record['dataset'],
        'record_digest': record_digest(record),
        'variant': variant,
        'report_version': REPORT_VERSION,
        **({'comparison_replay_status': 'ready' if comparison_ready and not denied else 'missing_previous_inputs'}
           if record.get('update_comparison') else {}),
        'content_versions': content_versions(record),
        'contains': {'sample_data': True, 'question': True, 'model_raw_outputs': variant == 'audit',
                     'failed_drafts': variant == 'audit'},
        'files_sha256': {k: _sha(v) for k, v in sorted(files.items())},
    }
    if denied:
        manifest['contains'] = dict.fromkeys(manifest['contains'], False)
        manifest['replay_status'] = 'missing_inputs'
    files['manifest.json'] = json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True).encode('utf-8')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            zi = zipfile.ZipInfo(filename=name, date_time=(2026, 12, 15, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, files[name])
    return buf.getvalue()


def content_versions(record: dict) -> dict[str, Any]:
    """导出包记录的内容版本：结论、发现、内容块、撰写提示词与写作指南。"""
    c = record.get('conclusion') or {}
    w = c.get('writer') or {}
    from .fact_ledger import LEDGER_VERSION

    out = {'conclusion': c.get('version'), 'findings': (c.get('findings') or {}).get('version'),
           'facts': LEDGER_VERSION if (c.get('facts') or c.get('interpretations')) else None,
           'blocks': (c.get('blocks') or {}).get('version'), 'writer_prompt': w.get('prompt_version'),
           'writing_guide': w.get('guide_version'), 'ops': record.get('ops_version'), 'dataset_sha256': record.get('dataset')}
    return {k: v for k, v in out.items() if v}


def _snapshot_mismatches(record: dict, blob: bytes, meta: Any) -> list[dict[str, Any]]:
    """G3-5：快照编号、样本摘要与数据集版本都能由包内的样本和口径元数据重新计算，逐项比对。

    文件哈希被一并重算时，改动来源清单、数据集版本或快照编号仍会在这里被发现。"""
    snap = record.get('snapshot')
    if not isinstance(snap, dict) or not snap:
        return []
    out = []
    sha = _sha(blob)
    meta_sha = hashlib.sha256(json.dumps(meta or {}, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()

    def bad(what: str) -> None:
        out.append({'file': 'research.json', 'field': 'snapshot', 'message': f'快照的{what}与包内样本和口径元数据重新计算的不一致'})

    if 'sha256' in snap and snap['sha256'] != sha:
        bad('样本摘要')
    if 'bytes' in snap and snap['bytes'] != len(blob):
        bad('样本大小')
    if 'id' in snap and snap['id'] != f'{sha}-{meta_sha[:16]}':
        bad('编号')
    if isinstance(snap.get('dataset_version'), dict):
        from .dataset_reader import dataset_version

        if snap['dataset_version'] != dataset_version(blob, meta if isinstance(meta, dict) else None):
            bad('数据集版本（含来源清单与季度版本）')
    return out


def _declared_inputs_missing(manifest: dict, record: dict, files: dict[str, bytes]) -> list[dict[str, Any]]:
    """G3-5：清单声明了的内容缺失时不得算作通过（报告、结论、事实记录）。"""
    out = []
    cv = manifest.get('content_versions') or {}

    def miss(what: str, where: str) -> None:
        out.append({'file': where, 'field': 'missing_inputs', 'message': f'清单声明了{what}，但包内没有'})

    if manifest.get('report_version') and 'report.md' not in files:
        miss('可读报告', 'report.md')
    if cv.get('conclusion') and not record.get('conclusion'):
        miss('结论', 'research.json')
    if cv.get('facts') and 'facts.json' not in files:
        miss('统一事实记录', 'facts.json')
    return out


def verify_research_bundle(path_or_bytes: Path | str | bytes) -> dict[str, Any]:
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    mismatches: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        need = {'manifest.json', 'research.json', 'data/panel.csv', 'data/panel.json'}
        if 'missing_inputs.json' in names:
            return {'ok':False, 'mode':'g1_research', 'replay_status':'missing_inputs', 'results_checked':0,
                    'mismatches':[{'field':'missing_inputs', 'message':'缺少授权输入，未完成复算。'}]}
        if not need <= names:
            return {'ok': False, 'mode': 'g1_research', 'mismatches': [{'field': 'files', 'message': f'缺少文件：{sorted(need - names)}'}]}
        files = {n: zf.read(n) for n in names}
    manifest = json.loads(files['manifest.json'])
    for name, sha in (manifest.get('files_sha256') or {}).items():
        if name not in files or _sha(files[name]) != sha:
            mismatches.append({'file': name, 'field': 'sha256', 'message': f'{name} 内容与清单记录的哈希不一致'})
    record = json.loads(files['research.json'])
    expected_meta = (record.get('snapshot') or {}).get('metadata_sha256')
    try:
        exported_digest = _sha(json.dumps(json.loads(files['data/panel.json']), ensure_ascii=False, sort_keys=True).encode())
    except ValueError:
        exported_digest = None
    if expected_meta and exported_digest != expected_meta:
        mismatches.append({'file':'data/panel.json', 'field':'metadata_sha256', 'message':'冻结快照的来源、版本或输入与记录不一致'})
    if record_digest(record) != manifest.get('record_digest'):
        mismatches.append({'file': 'research.json', 'field': 'record_digest', 'message': '研究记录摘要与清单不一致'})
    if 'report.md' in files:  # G2-13 A5 起：报告须能由研究记录逐字重新生成（旧包没有报告，按原版本核验）
        from .content_report import render_report

        if files['report.md'].decode('utf-8') != render_report(record):
            mismatches.append({'file': 'report.md', 'field': 'report', 'message': '报告与按研究记录重新生成的不一致，可能已被删改'})
    blob = files['data/panel.csv']
    if _sha(blob) != record.get('dataset'):
        mismatches.append({'file': 'data/panel.csv', 'field': 'dataset', 'message': '样本与研究记录的数据集摘要不一致'})
    try:
        panel_meta = json.loads(files['data/panel.json'])
    except ValueError:
        panel_meta = None
    mismatches += _snapshot_mismatches(record, blob, panel_meta)
    mismatches += _declared_inputs_missing(manifest, record, files)
    results_checked = 0
    file_mismatches = len(mismatches)
    status = record.get('status')
    expects_results = status in ('done', 'budget_exhausted')
    if expects_results and not record.get('results'):
        mismatches.append({'file': 'research.json', 'field': 'results',
                           'message': f'研究状态为 {status}，却没有任何计算结果，可能已被删改'})
    if record.get('results'):
        recorded = {**record.get('program_run', {}), 'results': record['results']}
        try:
            bundle_meta = json.loads(files['data/panel.json'])
        except (KeyError, ValueError):
            bundle_meta = None
        rep = replay_program(recorded, blob, bundle_meta)
        results_checked = rep.get('results_checked', 0)
        for m in rep['mismatches']:
            mismatches.append({'file': 'research.json', **m})
        # 程序结果中的摘要文字也须与重算一致
        if rep['ok']:
            from .research import summarize_result

            for r in record['results']:
                if r.get('summary') != summarize_result(r, record.get('currency') or 'CNY'):
                    mismatches.append({'file': 'research.json', 'result_id': r['result_id'], 'field': 'summary',
                                       'message': '结果摘要文字与重算不一致'})
        if record.get('status') in ('done', 'budget_exhausted') and build_limitations(record) != record.get('limitations'):
            mismatches.append({'file': 'research.json', 'field': 'limitations', 'message': '局限说明与按信号重新生成的不一致'})
        if (record.get('continuation') or {}).get('sources'):  # G2-13 A6：总结的跨轮引用须与复算结果一致
            from .continuation import verify_sources
            for msg in verify_sources(record):
                mismatches.append({'file': 'research.json', 'field': 'continuation', 'message': msg})
        if rep['ok'] and (record.get('version') == RESEARCH_VERSION or 'filing_evidence' in record
                          or manifest.get('research_version') == RESEARCH_VERSION):
            from .filing_evidence import VERSION, collect
            from .ops import Panel as FilingPanel

            filing_panel = FilingPanel.from_blob(blob, bundle_meta)
            expected = {'version': VERSION, 'reports': collect(record['results'], filing_panel)}
            if record.get('filing_evidence') != expected:
                mismatches.append({'file': 'research.json', 'field': 'filing_evidence',
                                   'message': '年报摘录、报告版本或关联数值与本地核对清单不符'})
            if expects_results and (record.get('understanding') or {}).get('source') == 'rule_topic':
                # 规则专题可从原问题重建，避免“下降”被换成“上升”而检验方向未变。
                from .topics import detect_topic

                topic = detect_topic(record['question'], filing_panel, record['template'])
                original = ((topic or {}).get('plan') or {}).get('hypotheses', [])
                actual = record.get('hypotheses') or []
                if len(actual) < len(original) or any(
                    any(h.get(k) != v for k, v in expected_h.items())
                    for h, expected_h in zip(actual, original)
                ):
                    mismatches.append({'file': 'research.json', 'field': 'hypotheses',
                                       'message': '规则假设原文或检验条件与原始问题不一致'})
        if rep['ok'] and record.get('update_comparison'):
            from .research_update import verify_update_comparison
            from .ops import Panel as UpdatePanel

            update_panel = UpdatePanel.from_blob(blob, bundle_meta)
            required_previous = {'previous_research.json', 'data/previous_panel.csv', 'data/previous_panel.json'}
            if not required_previous <= set(files):
                mismatches.append({'file': 'research.json', 'field': 'update_comparison',
                                   'message': '缺少上一份研究或其冻结样本，对照不可独立复算'})
            else:
                previous_record = json.loads(files['previous_research.json'])
                previous_blob = files['data/previous_panel.csv']
                previous_meta = json.loads(files['data/previous_panel.json'])
                update_of = record.get('update_of') or {}
                if previous_record.get('run_id') != update_of.get('run_id') \
                        or previous_record.get('revision') != update_of.get('revision'):
                    mismatches.append({'file': 'previous_research.json', 'field': 'update_comparison',
                                       'message': '随附基期研究与更新引用不一致'})
                if _sha(previous_blob) != previous_record.get('dataset'):
                    mismatches.append({'file': 'data/previous_panel.csv', 'field': 'dataset',
                                       'message': '基期样本与上一份研究摘要不一致'})
                for mismatch in _snapshot_mismatches(previous_record, previous_blob, previous_meta):
                    mismatches.append({'file': 'previous_research.json', **mismatch})
                previous_results = previous_record.get('results') or []
                previous_recorded = {**previous_record.get('program_run', {}), 'results': previous_results}
                previous_replay = replay_program(previous_recorded, previous_blob, previous_meta)
                if not previous_replay['ok']:
                    mismatches.append({'file': 'previous_research.json', 'field': 'update_comparison',
                                       'message': '上一份研究未能通过独立复算，不能验证对照基期'})
                else:
                    for message in verify_update_comparison(record, update_panel, previous_record,
                                                            UpdatePanel.from_blob(previous_blob, previous_meta)):
                        mismatches.append({'file': 'research.json', 'field': 'update_comparison', 'message': message})
        if rep['ok'] and record.get('hypotheses'):
            # G2-4：假设状态与证据须能按重算结果重新判定
            from .hypotheses import evaluate
            from .ops import Panel as _P

            again = evaluate(record['hypotheses'], record['results'], _P.from_blob(blob, bundle_meta), record.get('currency') or 'CNY')
            for old, new in zip(record['hypotheses'], again):
                keys = ('status', 'supporting', 'contradicting', 'missing', 'note')
                if any(old.get(k) != new.get(k) for k in keys):
                    mismatches.append({'file': 'research.json', 'field': 'hypotheses', 'claim_id': old.get('id'),
                                       'message': f'假设 {old.get("id")} 的状态或证据与重新判定不一致'})
        if record.get('conclusion'):
            from .conclusion import reverify_conclusion
            from .ops import Panel
            from .research import company_names

            for e in reverify_conclusion(record['conclusion'], record, company_names(Panel.from_blob(blob))):
                mismatches.append({'file': 'research.json', 'field': 'conclusion', 'claim_id': e['id'],
                                   'message': '结论声明未通过重新核对：' + '；'.join(e['errors'])})
    if 'facts.json' in files and record.get('results'):  # G3-5：统一事实记录须能由研究记录重新生成
        from .fact_ledger import verify_ledger

        try:
            stored_ledger = json.loads(files['facts.json'])
        except ValueError:
            stored_ledger = None
        for msg in verify_ledger(stored_ledger, record):
            mismatches.append({'file': 'facts.json', 'field': 'facts', 'message': msg})
    # G2-05：分别报告文件完整性、可复算结果与语义核验，零结果不再笼统地算作“通过”
    files_ok = file_mismatches == 0
    if not record.get('results'):
        replay = 'missing_results' if expects_results else 'no_results'
    else:
        replay = 'replayed' if not any(m.get('result_id') or m.get('field') in ('program_digest', 'ops_version', 'dataset')
                                       for m in mismatches[file_mismatches:]) else 'mismatch'
    concl = record.get('conclusion')
    if any(m.get('field') in ('filing_evidence', 'snapshot', 'missing_inputs', 'facts', 'update_comparison') for m in mismatches):
        semantic = 'failed'
    elif not concl:
        semantic = 'not_applicable'
    else:
        semantic = 'failed' if any(m.get('field') in ('conclusion', 'hypotheses') for m in mismatches) else 'verified'
    n_claims = len((concl or {}).get('facts') or []) + len((concl or {}).get('interpretations') or [])
    if replay == 'no_results':
        summary = f'文件完整{"" if files_ok else "性有问题"}；暂无可复算结果（研究状态：{status}）'
    elif replay == 'missing_results':
        summary = '研究已完成却没有计算结果，无法复算'
    else:
        summary = (f'文件{"完整" if files_ok else "与清单不一致"}；重算 {results_checked} 个结果'
                   f'{"全部一致" if replay == "replayed" else "，存在不一致"}；'
                   + (f'结论 {n_claims} 条声明{"全部通过重新核对" if semantic == "verified" else "未全部通过"}' if concl else '无结论'))
    if any(m.get('field') == 'filing_evidence' for m in mismatches):
        summary += '；年报原文关联核验失败'
    elif replay == 'replayed' and (record.get('filing_evidence') or {}).get('reports'):
        summary += f"；年报关联 {len(record['filing_evidence']['reports'])} 份通过本地清单核对"
    ok = not mismatches and replay == 'replayed'
    return {'ok': ok, 'mode': 'g1_research', 'run_id': record.get('run_id'), 'status': status,
            'files_ok': files_ok, 'replay_status': replay, 'results_checked': results_checked,
            'semantic_status': semantic, 'claims_checked': n_claims, 'summary_zh': summary, 'mismatches': mismatches}


def cleanup_snapshots(referenced: set[str], *, keep: set[str] | None = None, root: Path | None = None) -> dict[str, Any]:
    """回收不再被任何研究记录引用的样本快照（当前在用的样本内容也保留）。"""
    base = root or SNAPSHOT_ROOT
    freed, n = 0, 0
    if base.is_dir():
        for d in base.iterdir():
            if d.is_dir() and d.name not in referenced and d.name.split('-')[0] not in (keep or set()):
                for f in d.iterdir():
                    freed += f.stat().st_size
                    f.unlink()
                d.rmdir()
                n += 1
    return {'snapshots_removed': n, 'freed_bytes': freed}
