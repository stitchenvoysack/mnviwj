# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Independent research workflow service decoupling study state from UI frameworks."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import threading
import uuid
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol, TypeVar

from .core import decode_csv_bytes
from .dictionary import DICT_VERSION
from .evidence import (
    _create_study_in_con,
    _register_execution_in_con,
    get_result_record,
    list_study_executions,
)
from .intent import interpret_question
from .mandatory_checks import (
    MANDATORY_CHECKS_VERSION,
    find_existing_mandatory_run,
    load_study_mandatory_checks,
    run_task_mandatory_checks,
    save_mandatory_checks_run,
)
from .query import execute_confirmed_plan, resolve_ops_source
from .report import build_report_bundle_zip, generate_study_report
from .schema import normalize_stock_code
from .storage import _authorize_snapshot, _connect, init_db, run_db_write
from .tasks import get_task, has_task
from .tools import ToolRunner

_T = TypeVar('_T')


class StaleCandidateError(ValueError):
    """Raised when confirming an outdated, canceled, edited, or superseded candidate."""


def _now_ts() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(prefix: str) -> str:
    return f'{prefix}_{uuid.uuid4().hex[:12]}'


def compute_candidate_digest(
    *,
    snapshot_id: str,
    dataset_key: str,
    mode: str,
    question: str,
    parent_result_id: str | None,
    revision: int,
    plan: dict | None,
) -> str:
    """Compute a deterministic digest binding a parsed candidate to its exact inputs and revision."""
    payload = {
        'snapshot_id': snapshot_id,
        'dataset_key': dataset_key,
        'mode': mode,
        'question': str(question or '').strip(),
        'parent_result_id': parent_result_id,
        'revision': int(revision),
        'plan': plan,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:16]


def _compute_moved_companies(prev_exec: dict | None, curr_exec: dict) -> list[dict]:
    if prev_exec is None:
        return []
    prev_recs = {r['code']: r for r in ((prev_exec.get('result') or {}).get('records') or [])}
    curr_recs = {r['code']: r for r in ((curr_exec.get('result') or {}).get('records') or [])}
    moved: list[dict] = []
    for code in sorted(set(prev_recs) & set(curr_recs)):
        if bool(prev_recs[code].get('observed')) != bool(curr_recs[code].get('observed')):
            moved.append(
                {
                    'code': code,
                    'name': curr_recs[code].get('name'),
                    'from_observed': bool(prev_recs[code].get('observed')),
                    'to_observed': bool(curr_recs[code].get('observed')),
                }
            )
    return moved


def _hydrate_execution_from_e1_item(
    item: dict,
    prev_exec: dict | None,
    op_exec: dict | None = None,
) -> dict:
    result_obj = item.get('result') or {}
    member_count = len(result_obj.get('records') or []) + len(result_obj.get('excluded') or {})
    src = op_exec or {}
    exec_obj = {
        'plan': deepcopy(item['plan']),
        'parent_plan_id': item.get('parent_plan_id'),
        'diff': deepcopy(item.get('diff') or []),
        'same_universe': src.get('same_universe'),
        'mode': item.get('mode'),
        'model_version': item.get('model_version'),
        'prompt_version': item.get('prompt_version'),
        'confirmed': True,
        'snapshot_id': item['snapshot_id'],
        'result': deepcopy(result_obj),
        'universe_digest': item.get('universe_digest'),
        'moved_companies': deepcopy(src.get('moved_companies') or []),
        'universe_changes': deepcopy(src.get('universe_changes') or {'added': [], 'removed': []}),
        'group_diff_pp': item.get('group_diff_pp'),
        'exclude_codes': list(item.get('exclude_codes') or []),
        'e1': {
            'study_id': item['study_id'],
            'plan_id': item['plan_id'],
            'call_id': item['call_id'],
            'result_id': item['result_id'],
            'member_count': member_count,
        },
    }
    if not exec_obj['moved_companies']:
        exec_obj['moved_companies'] = _compute_moved_companies(prev_exec, exec_obj)
    return exec_obj


class StudyStore(Protocol):
    """Thin storage primitive contract with zero workflow/validation business logic."""

    def authorize_snapshot(self, session_id: str, *, snapshot_id: str) -> None:
        ...

    def get_workspace_raw(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None = None,
    ) -> dict[str, Any]:
        ...

    def save_draft(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None,
        pending_candidate: dict[str, Any] | None,
        pending_clarification: dict[str, Any] | None,
    ) -> None:
        ...

    def reset_workspace(self, session_id: str, *, dataset_key: str) -> None:
        ...

    def find_operation(self, operation_id: str) -> dict[str, Any] | None:
        ...

    def list_study_executions(self, session_id: str, *, study_id: str) -> list[dict[str, Any]]:
        ...

    def get_execution_source(self, snapshot_id: str) -> dict[str, Any]:
        ...

    def run_serialized(self, fn: Callable[[], _T]) -> _T:
        ...

    def commit_execution_atomic(
        self,
        *,
        session_id: str,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None,
        question: str,
        candidate: dict[str, Any],
        execution: dict[str, Any],
        parent_plan_id: str | None,
        round_no: int,
        operation_id: str,
        revision_before: int,
        revision_after: int,
        candidate_digest: str,
    ) -> dict[str, Any]:
        ...

    def build_export_bundle(
        self,
        session_id: str,
        *,
        study_id: str,
        raw_csv_blob: bytes | None = None,
        raw_metadata: dict[str, Any] | None = None,
        research_session: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ...

    def get_result_record(self, session_id: str, *, result_id: str) -> dict[str, Any]:
        ...


class InMemoryStudyStore:
    """In-memory StudyStore implementing identical storage primitives & evidence recording as DuckDB."""

    def __init__(
        self,
        *,
        blobs_by_snapshot: dict[str, bytes] | None = None,
        owner_by_snapshot: dict[str, str | None] | None = None,
        executor: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._blobs = dict(blobs_by_snapshot or {})
        self._owners = dict(owner_by_snapshot or {})
        self._executor = executor
        self._drafts: dict[tuple[str, str], dict[str, Any]] = {}
        self._studies: dict[str, dict[str, Any]] = {}
        self._operations: dict[str, dict[str, Any]] = {}
        self._results: dict[str, dict[str, Any]] = {}

    def authorize_snapshot(self, session_id: str, *, snapshot_id: str) -> None:
        with self._lock:
            if snapshot_id in self._owners:
                owner = self._owners[snapshot_id]
                if owner is not None and owner != session_id:
                    raise PermissionError(f'无权访问其他会话的快照: {snapshot_id}')

    def _company_meta_for_snapshot(self, snapshot_id: str) -> tuple[str, dict[str, tuple[str, str]]]:
        blob = self._blobs.get(snapshot_id)
        if not blob:
            return '', {}
        digest = hashlib.sha256(blob).hexdigest()
        text = decode_csv_bytes(blob)
        meta: dict[str, tuple[str, str]] = {}
        for row in csv.DictReader(io.StringIO(text)):
            code = str(row.get('code') or '').strip()
            name = str(row.get('name') or '').strip()
            if code and code not in meta:
                _, _, company_id = normalize_stock_code(code)
                meta[code] = (company_id, name)
        return digest, meta

    def get_workspace_raw(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if study_id is not None:
                st_rec = self._studies.get(study_id)
                if st_rec is None:
                    raise KeyError(f'研究记录不存在: {study_id}')
                if st_rec['session_id'] != session_id:
                    raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
                if st_rec['snapshot_id'] != snapshot_id:
                    raise ValueError('URL 中的研究编号与当前数据样本快照不一致，未自动恢复。')
                self._drafts[(session_id, dataset_key)] = {
                    'session_id': session_id,
                    'dataset_key': dataset_key,
                    'snapshot_id': snapshot_id,
                    'active_study_id': study_id,
                    'pending_candidate': deepcopy(st_rec['pending_candidate']),
                    'pending_clarification': deepcopy(st_rec['pending_clarification']),
                }
                return {
                    'study_id': st_rec['study_id'],
                    'snapshot_id': snapshot_id,
                    'dataset_key': dataset_key,
                    'revision': int(st_rec['revision']),
                    'last_result_id': st_rec['last_result_id'],
                    'executions': deepcopy(st_rec['executions']),
                    'pending_candidate': deepcopy(st_rec['pending_candidate']),
                    'pending_clarification': deepcopy(st_rec['pending_clarification']),
                }

            draft = self._drafts.get((session_id, dataset_key))
            if draft and draft.get('snapshot_id') == snapshot_id:
                active_sid = draft.get('active_study_id')
                st_rec = self._studies.get(active_sid) if active_sid else None
                if st_rec is not None:
                    return {
                        'study_id': st_rec['study_id'],
                        'snapshot_id': snapshot_id,
                        'dataset_key': dataset_key,
                        'revision': int(st_rec['revision']),
                        'last_result_id': st_rec['last_result_id'],
                        'executions': deepcopy(st_rec['executions']),
                        'pending_candidate': deepcopy(draft.get('pending_candidate')),
                        'pending_clarification': deepcopy(draft.get('pending_clarification')),
                    }
                return {
                    'study_id': None,
                    'snapshot_id': snapshot_id,
                    'dataset_key': dataset_key,
                    'revision': 0,
                    'last_result_id': None,
                    'executions': [],
                    'pending_candidate': deepcopy(draft.get('pending_candidate')),
                    'pending_clarification': deepcopy(draft.get('pending_clarification')),
                }

            return {
                'study_id': None,
                'snapshot_id': snapshot_id,
                'dataset_key': dataset_key,
                'revision': 0,
                'last_result_id': None,
                'executions': [],
                'pending_candidate': None,
                'pending_clarification': None,
            }

    def get_study_last_result_id(self, session_id: str, *, study_id: str) -> str | None:
        with self._lock:
            st_rec = self._studies.get(study_id)
            if st_rec is None:
                raise KeyError(f'研究记录不存在: {study_id}')
            if st_rec['session_id'] != session_id:
                raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
            return st_rec.get('last_result_id')

    def save_draft(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None,
        pending_candidate: dict[str, Any] | None,
        pending_clarification: dict[str, Any] | None,
    ) -> None:
        with self._lock:
            self._drafts[(session_id, dataset_key)] = {
                'session_id': session_id,
                'dataset_key': dataset_key,
                'snapshot_id': snapshot_id,
                'active_study_id': study_id,
                'pending_candidate': deepcopy(pending_candidate),
                'pending_clarification': deepcopy(pending_clarification),
            }
            if study_id and study_id in self._studies:
                st_rec = self._studies[study_id]
                if st_rec['session_id'] == session_id:
                    st_rec['pending_candidate'] = deepcopy(pending_candidate)
                    st_rec['pending_clarification'] = deepcopy(pending_clarification)

    def reset_workspace(self, session_id: str, *, dataset_key: str) -> None:
        with self._lock:
            self._drafts.pop((session_id, dataset_key), None)

    def find_operation(self, operation_id: str) -> dict[str, Any] | None:
        with self._lock:
            op = self._operations.get(operation_id)
            return deepcopy(op) if op is not None else None

    def list_study_executions(self, session_id: str, *, study_id: str) -> list[dict[str, Any]]:
        with self._lock:
            st_rec = self._studies.get(study_id)
            if st_rec is None:
                raise KeyError(f'研究记录不存在: {study_id}')
            if st_rec['session_id'] != session_id:
                raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
            return deepcopy(st_rec['executions'])

    def get_execution_source(self, snapshot_id: str) -> dict[str, Any]:
        with self._lock:
            return {
                'blob': self._blobs.get(snapshot_id),
                'executor': self._executor,
            }

    def run_serialized(self, fn: Callable[[], _T]) -> _T:
        with self._lock:
            return fn()

    def commit_execution_atomic(
        self,
        *,
        session_id: str,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None,
        question: str,
        candidate: dict[str, Any],
        execution: dict[str, Any],
        parent_plan_id: str | None,
        round_no: int,
        operation_id: str,
        revision_before: int,
        revision_after: int,
        candidate_digest: str,
    ) -> dict[str, Any]:
        with self._lock:
            active_sid = study_id or _new_id('ST')
            plan_id = _new_id('PL')
            call_id = _new_id('CL')
            result_id = _new_id('RS')

            result = execution.get('result') or {}
            plan = execution['plan']
            records = result.get('records') or []
            excluded = result.get('excluded') or {}
            dataset_sha256, comp_meta = self._company_meta_for_snapshot(snapshot_id)

            member_rows: list[dict[str, Any]] = []
            for rec in records:
                code = str(rec['code'])
                company_id, cname = comp_meta.get(code, (f'SIM:{code}', rec.get('name')))
                metric_val = rec.get('gap_pp') if 'gap_pp' in rec else rec.get('metric_value')
                next_out = rec.get('next_roa_pct') if 'next_roa_pct' in rec else rec.get('next_outcome_pct')
                member_rows.append(
                    {
                        'company_id': company_id,
                        'code': code,
                        'name': cname or rec.get('name'),
                        'year': int(plan['year']),
                        'eligible': True,
                        'exclude_reason': None,
                        'group_name': 'observed' if rec.get('observed') else 'control',
                        'metric_value': float(metric_val) if metric_val is not None else None,
                        'next_outcome': float(next_out) if next_out is not None else None,
                    }
                )
            for code, reason in excluded.items():
                code_str = str(code)
                company_id, cname = comp_meta.get(code_str, (f'SIM:{code_str}', None))
                member_rows.append(
                    {
                        'company_id': company_id,
                        'code': code_str,
                        'name': cname,
                        'year': int(plan['year']),
                        'eligible': False,
                        'exclude_reason': str(reason),
                        'group_name': None,
                        'metric_value': None,
                        'next_outcome': None,
                    }
                )
            member_rows.sort(key=lambda m: m['company_id'])

            reg = {
                'study_id': active_sid,
                'plan_id': plan_id,
                'call_id': call_id,
                'result_id': result_id,
                'member_count': len(member_rows),
            }
            committed_exec = deepcopy(execution)
            committed_exec['e1'] = reg

            if active_sid not in self._studies:
                self._studies[active_sid] = {
                    'study_id': active_sid,
                    'session_id': session_id,
                    'snapshot_id': snapshot_id,
                    'dataset_key': dataset_key,
                    'question': question,
                    'revision': 0,
                    'last_result_id': None,
                    'executions': [],
                    'pending_candidate': None,
                    'pending_clarification': None,
                }
            st_rec = self._studies[active_sid]
            st_rec['revision'] = int(revision_after)
            st_rec['last_result_id'] = result_id
            st_rec['pending_candidate'] = None
            st_rec['pending_clarification'] = None
            st_rec['executions'].append(deepcopy(committed_exec))

            self._drafts[(session_id, dataset_key)] = {
                'session_id': session_id,
                'dataset_key': dataset_key,
                'snapshot_id': snapshot_id,
                'active_study_id': active_sid,
                'pending_candidate': None,
                'pending_clarification': None,
            }
            self._operations[operation_id] = {
                'operation_id': operation_id,
                'study_id': active_sid,
                'session_id': session_id,
                'snapshot_id': snapshot_id,
                'dataset_key': dataset_key,
                'revision_before': int(revision_before),
                'revision_after': int(revision_after),
                'candidate_digest': candidate_digest,
                'result_id': result_id,
                'execution': deepcopy(committed_exec),
            }

            summary_payload = {
                'result_id_v01': result.get('id'),
                'dataset': result.get('dataset'),
                'snapshot_id': snapshot_id,
                'version': result.get('version'),
                'params': deepcopy(result.get('params')),
                'groups': deepcopy(result.get('groups')),
                'records': deepcopy(result.get('records')),
                'excluded': deepcopy(result.get('excluded')),
                'group_diff_pp': committed_exec.get('group_diff_pp'),
            }
            unit = 'percentage_point' if plan.get('task') == 'compare' else 'ratio'
            task_id = str(plan.get('task') or 'compare').strip() or 'compare'
            task_version = get_task(task_id).task_version if has_task(task_id) else None
            assumptions = {
                'mode': committed_exec.get('mode'),
                'universe_digest': committed_exec.get('universe_digest'),
                'exclude_codes': list(committed_exec.get('exclude_codes') or []),
                'task_id': task_id,
                'task_version': task_version,
            }
            self._results[result_id] = {
                'result_id': result_id,
                'call_id': call_id,
                'summary': summary_payload,
                'unit': unit,
                'plan_id': plan_id,
                'call_params': deepcopy(plan),
                'study_id': active_sid,
                'params': deepcopy(plan),
                'assumptions': assumptions,
                'task_id': task_id,
                'task_version': task_version,
                'session_id': session_id,
                'snapshot_id': snapshot_id,
                'snapshot_dataset_sha256': dataset_sha256 or (result.get('dataset') or ''),
                'members': member_rows,
            }
            return {
                'study_id': active_sid,
                'e1': reg,
                'execution': deepcopy(committed_exec),
            }

    def build_export_bundle(
        self,
        session_id: str,
        *,
        study_id: str,
        raw_csv_blob: bytes | None = None,
        raw_metadata: dict[str, Any] | None = None,
        research_session: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            st_rec = self._studies.get(study_id)
            if st_rec is None:
                raise KeyError(f'研究记录不存在: {study_id}')
            if st_rec['session_id'] != session_id:
                raise PermissionError(f'跨会话禁止导出研究: {study_id}')
            executions = st_rec['executions']
            result_ids = tuple((e.get('e1') or {}).get('result_id') for e in executions)
            revision = int(st_rec['revision'])
            return {
                'study_id': study_id,
                'revision': revision,
                'result_ids': result_ids,
                'snapshot_id': st_rec['snapshot_id'],
                'manifest': {
                    'study_id': study_id,
                    'snapshot_id': st_rec['snapshot_id'],
                    'revision': revision,
                    'result_ids': list(result_ids),
                    'data_packaging': {'shareable': raw_csv_blob is not None},
                },
                'report_md': f"# 研究导出 {study_id}\n- 修订号: {revision}\n- 执行轮数: {len(executions)}\n",
                'provenance': {'companies': []},
                'zip_bytes': json.dumps(
                    {
                        'study_id': study_id,
                        'snapshot_id': st_rec['snapshot_id'],
                        'revision': revision,
                        'result_ids': list(result_ids),
                    },
                    ensure_ascii=False,
                ).encode('utf-8'),
            }

    def get_result_record(self, session_id: str, *, result_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self._results.get(result_id)
            if rec is None:
                raise KeyError(f'未知结果编号: {result_id}')
            if rec['session_id'] != session_id:
                raise PermissionError(f'跨会话禁止访问结果编号: {result_id}')
            return deepcopy(rec)


class DuckDBStudyStore:
    """Persistent DuckDB-backed StudyStore routing all writes through storage.run_db_write."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    @staticmethod
    def _loads_opt(text: str | None) -> Any:
        if not text:
            return None
        return json.loads(text)

    @staticmethod
    def _dumps_opt(obj: Any) -> str | None:
        if obj is None:
            return None
        return json.dumps(obj, sort_keys=True, ensure_ascii=False)

    def authorize_snapshot(self, session_id: str, *, snapshot_id: str) -> None:
        init_db(self.db_path)
        with _connect(self.db_path, read_only=True) as con:
            _authorize_snapshot(con, snapshot_id, session_id=session_id)

    def _load_executions(self, study_id: str, *, session_id: str) -> list[dict[str, Any]]:
        items = list_study_executions(self.db_path, study_id, session_id=session_id)
        with _connect(self.db_path, read_only=True) as con:
            op_rows = con.execute(
                'SELECT result_id, execution_json FROM study_operations WHERE study_id = ?',
                [study_id],
            ).fetchall()
        op_exec_by_rid = {r[0]: json.loads(r[1]) for r in op_rows}
        hydrated: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            prev_exec = hydrated[idx - 1] if idx > 0 else None
            hydrated.append(
                _hydrate_execution_from_e1_item(
                    item,
                    prev_exec,
                    op_exec=op_exec_by_rid.get(item['result_id']),
                )
            )
        return hydrated

    def get_workspace_raw(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None = None,
    ) -> dict[str, Any]:
        init_db(self.db_path)
        if study_id is not None:
            with _connect(self.db_path, read_only=True) as con:
                row = con.execute(
                    'SELECT session_id, snapshot_id FROM studies WHERE study_id = ?',
                    [study_id],
                ).fetchone()
                if row is None:
                    raise KeyError(f'研究记录不存在: {study_id}')
                if row[0] != session_id:
                    raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
                if row[1] != snapshot_id:
                    raise ValueError('URL 中的研究编号与当前数据样本快照不一致，未自动恢复。')
                state_row = con.execute(
                    '''SELECT revision, last_result_id, pending_candidate_json, pending_clarification_json
                       FROM study_state WHERE study_id = ?''',
                    [study_id],
                ).fetchone()

            executions = self._load_executions(study_id, session_id=session_id)
            revision = int(state_row[0]) if state_row else len(executions)
            last_result_id = (
                state_row[1]
                if state_row and state_row[1] is not None
                else (executions[-1]['e1']['result_id'] if executions else None)
            )
            pending_cand = self._loads_opt(state_row[2]) if state_row else None
            pending_clar = self._loads_opt(state_row[3]) if state_row else None
            self.save_draft(
                session_id,
                snapshot_id=snapshot_id,
                dataset_key=dataset_key,
                study_id=study_id,
                pending_candidate=pending_cand,
                pending_clarification=pending_clar,
            )
            return {
                'study_id': study_id,
                'snapshot_id': snapshot_id,
                'dataset_key': dataset_key,
                'revision': revision,
                'last_result_id': last_result_id,
                'executions': executions,
                'pending_candidate': pending_cand,
                'pending_clarification': pending_clar,
            }

        with _connect(self.db_path, read_only=True) as con:
            draft_row = con.execute(
                '''SELECT snapshot_id, active_study_id, pending_candidate_json, pending_clarification_json
                   FROM study_drafts
                   WHERE session_id = ? AND dataset_key = ?''',
                [session_id, dataset_key],
            ).fetchone()

        if draft_row is None or draft_row[0] != snapshot_id:
            return {
                'study_id': None,
                'snapshot_id': snapshot_id,
                'dataset_key': dataset_key,
                'revision': 0,
                'last_result_id': None,
                'executions': [],
                'pending_candidate': None,
                'pending_clarification': None,
            }

        active_study_id = draft_row[1]
        pending_cand = self._loads_opt(draft_row[2])
        pending_clar = self._loads_opt(draft_row[3])
        if not active_study_id:
            return {
                'study_id': None,
                'snapshot_id': snapshot_id,
                'dataset_key': dataset_key,
                'revision': 0,
                'last_result_id': None,
                'executions': [],
                'pending_candidate': pending_cand,
                'pending_clarification': pending_clar,
            }

        with _connect(self.db_path, read_only=True) as con:
            state_row = con.execute(
                '''SELECT revision, last_result_id
                   FROM study_state WHERE study_id = ? AND session_id = ?''',
                [active_study_id, session_id],
            ).fetchone()
        executions = self._load_executions(active_study_id, session_id=session_id)
        revision = int(state_row[0]) if state_row else len(executions)
        last_result_id = (
            state_row[1]
            if state_row and state_row[1] is not None
            else (executions[-1]['e1']['result_id'] if executions else None)
        )
        return {
            'study_id': active_study_id,
            'snapshot_id': snapshot_id,
            'dataset_key': dataset_key,
            'revision': revision,
            'last_result_id': last_result_id,
            'executions': executions,
            'pending_candidate': pending_cand,
            'pending_clarification': pending_clar,
        }

    def get_study_last_result_id(self, session_id: str, *, study_id: str) -> str | None:
        init_db(self.db_path)
        with _connect(self.db_path, read_only=True) as con:
            row = con.execute(
                'SELECT session_id FROM studies WHERE study_id = ?',
                [study_id],
            ).fetchone()
            if row is None:
                raise KeyError(f'研究记录不存在: {study_id}')
            if row[0] != session_id:
                raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
            state_row = con.execute(
                'SELECT last_result_id FROM study_state WHERE study_id = ? AND session_id = ?',
                [study_id, session_id],
            ).fetchone()
        return str(state_row[0]) if state_row and state_row[0] is not None else None

    def save_draft(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None,
        pending_candidate: dict[str, Any] | None,
        pending_clarification: dict[str, Any] | None,
    ) -> None:
        init_db(self.db_path)
        cand_json = self._dumps_opt(pending_candidate)
        clar_json = self._dumps_opt(pending_clarification)
        now = _now_ts()

        def _write() -> None:
            with _connect(self.db_path) as con:
                con.execute(
                    '''INSERT OR REPLACE INTO study_drafts(
                        session_id, dataset_key, snapshot_id, active_study_id,
                        pending_candidate_json, pending_clarification_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)''',
                    [session_id, dataset_key, snapshot_id, study_id, cand_json, clar_json, now],
                )
                if study_id:
                    con.execute(
                        '''UPDATE study_state
                           SET pending_candidate_json = ?, pending_clarification_json = ?, updated_at = ?
                           WHERE study_id = ? AND session_id = ?''',
                        [cand_json, clar_json, now, study_id, session_id],
                    )

        run_db_write(self.db_path, _write)

    def reset_workspace(self, session_id: str, *, dataset_key: str) -> None:
        init_db(self.db_path)

        def _clear() -> None:
            with _connect(self.db_path) as con:
                con.execute(
                    'DELETE FROM study_drafts WHERE session_id = ? AND dataset_key = ?',
                    [session_id, dataset_key],
                )

        run_db_write(self.db_path, _clear)

    def find_operation(self, operation_id: str) -> dict[str, Any] | None:
        init_db(self.db_path)
        with _connect(self.db_path, read_only=True) as con:
            row = con.execute(
                '''SELECT o.operation_id, o.study_id, o.session_id, o.revision_before,
                          o.revision_after, o.candidate_digest, o.result_id, o.execution_json,
                          s.snapshot_id, st.dataset_key
                   FROM study_operations o
                   JOIN studies s ON s.study_id = o.study_id
                   LEFT JOIN study_state st ON st.study_id = o.study_id
                   WHERE o.operation_id = ?''',
                [operation_id],
            ).fetchone()
        if row is None:
            return None
        return {
            'operation_id': row[0],
            'study_id': row[1],
            'session_id': row[2],
            'revision_before': int(row[3]),
            'revision_after': int(row[4]),
            'candidate_digest': row[5],
            'result_id': row[6],
            'execution': json.loads(row[7]),
            'snapshot_id': row[8],
            'dataset_key': row[9],
        }

    def list_study_executions(self, session_id: str, *, study_id: str) -> list[dict[str, Any]]:
        init_db(self.db_path)
        return self._load_executions(study_id, session_id=session_id)

    def get_execution_source(self, snapshot_id: str) -> dict[str, Any]:
        return {'db_path': self.db_path}

    def run_serialized(self, fn: Callable[[], _T]) -> _T:
        return run_db_write(self.db_path, fn)

    def commit_execution_atomic(
        self,
        *,
        session_id: str,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None,
        question: str,
        candidate: dict[str, Any],
        execution: dict[str, Any],
        parent_plan_id: str | None,
        round_no: int,
        operation_id: str,
        revision_before: int,
        revision_after: int,
        candidate_digest: str,
    ) -> dict[str, Any]:
        init_db(self.db_path)

        def _persist() -> dict[str, Any]:
            now = _now_ts()
            with _connect(self.db_path) as con:
                con.execute('BEGIN TRANSACTION')
                try:
                    active_sid = study_id
                    if not active_sid:
                        active_sid = _create_study_in_con(
                            con,
                            session_id=session_id,
                            question=question,
                            snapshot_id=snapshot_id,
                            dict_version=DICT_VERSION,
                            model_version=candidate.get('model_version'),
                            prompt_version=candidate.get('prompt_version'),
                        )
                    reg = _register_execution_in_con(
                        con,
                        study_id=active_sid,
                        session_id=session_id,
                        execution=execution,
                        parent_plan_id=parent_plan_id,
                        round_no=round_no,
                        tool_name='group_compare',
                        is_primary=(parent_plan_id is None),
                    )
                    committed_exec = deepcopy(execution)
                    if '_ops' in committed_exec:
                        from .ops.confirmed import save
                        save(con, active_sid, reg['result_id'], committed_exec.pop('_ops'))
                    committed_exec['e1'] = reg
                    exec_json = json.dumps(committed_exec, sort_keys=True, ensure_ascii=False)
                    con.execute(
                        '''INSERT INTO study_operations(
                            operation_id, study_id, session_id, revision_before, revision_after,
                            candidate_digest, result_id, execution_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                        [
                            operation_id,
                            active_sid,
                            session_id,
                            int(revision_before),
                            int(revision_after),
                            candidate_digest,
                            reg['result_id'],
                            exec_json,
                            now,
                        ],
                    )
                    con.execute(
                        '''INSERT OR REPLACE INTO study_state(
                            study_id, session_id, snapshot_id, dataset_key, revision,
                            last_result_id, pending_candidate_json, pending_clarification_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                        [
                            active_sid,
                            session_id,
                            snapshot_id,
                            dataset_key,
                            int(revision_after),
                            reg['result_id'],
                            None,
                            None,
                            now,
                        ],
                    )
                    con.execute(
                        '''INSERT OR REPLACE INTO study_drafts(
                            session_id, dataset_key, snapshot_id, active_study_id,
                            pending_candidate_json, pending_clarification_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)''',
                        [session_id, dataset_key, snapshot_id, active_sid, None, None, now],
                    )
                    con.execute('COMMIT')
                except Exception:
                    con.execute('ROLLBACK')
                    raise
            return {
                'study_id': active_sid,
                'e1': reg,
                'execution': committed_exec,
            }

        return run_db_write(self.db_path, _persist)

    def build_export_bundle(
        self,
        session_id: str,
        *,
        study_id: str,
        raw_csv_blob: bytes | None = None,
        raw_metadata: dict[str, Any] | None = None,
        research_session: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        init_db(self.db_path)
        with _connect(self.db_path, read_only=True) as con:
            row = con.execute(
                'SELECT session_id FROM studies WHERE study_id = ?',
                [study_id],
            ).fetchone()
            if row is None:
                raise KeyError(f'研究记录不存在: {study_id}')
            if row[0] != session_id:
                raise PermissionError(f'跨会话禁止导出研究: {study_id}')
            state_row = con.execute(
                'SELECT revision FROM study_state WHERE study_id = ?',
                [study_id],
            ).fetchone()
        executions = list_study_executions(self.db_path, study_id, session_id=session_id)
        result_ids = tuple(item['result_id'] for item in executions)
        revision = int(state_row[0]) if state_row else len(executions)

        effective_research_session = (
            research_session
            if research_session is not None
            else self.load_latest_agent_run(session_id, study_id=study_id)
        )

        bundle = generate_study_report(
            self.db_path,
            study_id=study_id,
            session_id=session_id,
            raw_csv_blob=raw_csv_blob,
            raw_metadata=raw_metadata,
            research_session=effective_research_session,
        )
        zip_bytes = build_report_bundle_zip(bundle)
        return {
            'study_id': study_id,
            'revision': revision,
            'result_ids': result_ids,
            'snapshot_id': bundle['manifest']['snapshot_id'],
            'report_md': bundle['report_md'],
            'manifest': bundle['manifest'],
            'provenance': bundle['provenance'],
            'zip_bytes': zip_bytes,
        }

    def get_result_record(self, session_id: str, *, result_id: str) -> dict[str, Any]:
        return get_result_record(self.db_path, result_id, session_id=session_id)

    def load_latest_agent_run(self, session_id: str, *, study_id: str) -> dict[str, Any] | None:
        init_db(self.db_path)
        with _connect(self.db_path, read_only=True) as con:
            row = con.execute('SELECT session_id FROM studies WHERE study_id = ?', [study_id]).fetchone()
            if row is None:
                raise KeyError(f'研究记录不存在: {study_id}')
            if row[0] != session_id:
                raise PermissionError(f'跨会话禁止访问研究助手记录: {study_id}')
            ar_row = con.execute(
                '''SELECT run_id, payload_json
                   FROM agent_runs
                   WHERE study_id = ?
                   ORDER BY created_at DESC, run_id DESC
                   LIMIT 1''',
                [study_id],
            ).fetchone()
        if ar_row is None:
            return None
        obj = json.loads(ar_row[1])
        obj['run_id'] = ar_row[0]
        return obj


class StudyService:
    """Framework-agnostic orchestration layer owning all study workflow rules, validation, idempotency, and caching."""

    def __init__(self, store: StudyStore) -> None:
        self.store = store
        self._export_lock = threading.RLock()
        # G4.1：导出缓存双限 LRU——条目与字节同时设限，防止不同研究各自累积占满内存。
        self._exports: dict[str, dict[str, Any]] = OrderedDict()
        self._exports_bytes = 0

    _EXPORT_MAX_ITEMS = 16
    _EXPORT_MAX_BYTES = 64 * 1024 * 1024

    @staticmethod
    def _bundle_size(bundle: dict[str, Any]) -> int:
        return len(bundle.get('zip_bytes') or b'') + len(bundle.get('report_md') or '')

    def _exports_put(self, study_id: str, entry: dict[str, Any]) -> None:
        with self._export_lock:
            old = self._exports.pop(study_id, None)
            if old:
                self._exports_bytes -= self._bundle_size(old['bundle'])
            self._exports[study_id] = entry
            self._exports_bytes += self._bundle_size(entry['bundle'])
            while self._exports and (len(self._exports) > self._EXPORT_MAX_ITEMS
                                     or self._exports_bytes > self._EXPORT_MAX_BYTES):
                _, evicted = self._exports.popitem(last=False)
                self._exports_bytes -= self._bundle_size(evicted['bundle'])

    @classmethod
    def _hydrate_executions(cls, executions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = list(executions or [])
        for idx, ex in enumerate(out):
            if idx > 0 and not ex.get('moved_companies'):
                ex['moved_companies'] = _compute_moved_companies(out[idx - 1], ex)
            plan = ex.get('plan') or {}
            res = ex.get('result')
            if plan.get('task') == 'compare' and isinstance(res, dict) and 'stat_test' not in res and 'display_stat_test' not in ex:
                try:
                    st = get_task('compare').compute_exact_stats(res, plan).get('stat_test')
                except Exception:  # noqa: BLE001 - display-only field
                    st = None
                if isinstance(st, dict):
                    ex['display_stat_test'] = st
        return out

    @staticmethod
    def _select_parent_execution(
        executions: list[dict[str, Any]],
        last_result_id: str | None,
    ) -> dict[str, Any] | None:
        if not executions:
            return None
        if last_result_id:
            matched = next(
                (ex for ex in executions if (ex.get('e1') or {}).get('result_id') == last_result_id),
                None,
            )
            if matched is not None:
                return matched
        return executions[-1]

    @classmethod
    def _hydrate_workspace(cls, raw_ws: dict[str, Any]) -> dict[str, Any]:
        executions = cls._hydrate_executions(list(raw_ws.get('executions') or []))
        last_rid = raw_ws.get('last_result_id')
        return {
            'study_id': raw_ws.get('study_id'),
            'snapshot_id': raw_ws.get('snapshot_id'),
            'dataset_key': raw_ws.get('dataset_key'),
            'revision': int(raw_ws.get('revision') or 0),
            'last_result_id': last_rid,
            'executions': executions,
            'parent_execution': cls._select_parent_execution(executions, last_rid),
            'pending_candidate': raw_ws.get('pending_candidate'),
            'pending_clarification': raw_ws.get('pending_clarification'),
        }

    def _build_replay_response(
        self,
        existing_op: dict[str, Any],
        *,
        session_id: str,
        candidate_digest: str,
        dataset_key: str,
    ) -> dict[str, Any]:
        if existing_op['session_id'] != session_id:
            raise PermissionError(f"跨会话禁止重放操作: {existing_op['operation_id']}")
        if existing_op['candidate_digest'] != candidate_digest:
            raise StaleCandidateError('操作编号与候选方案摘要不一致，拒绝重复执行')
        existing_sid = existing_op['study_id']
        executions = self._hydrate_executions(
            self.store.list_study_executions(session_id, study_id=existing_sid)
        )
        op_rid = ((existing_op.get('execution') or {}).get('e1') or {}).get('result_id')
        return {
            'status': 'already_executed',
            'idempotent_replay': True,
            'study_id': existing_sid,
            'revision': int(existing_op['revision_after']),
            'operation_id': existing_op['operation_id'],
            'execution': deepcopy(existing_op['execution']),
            'executions': executions,
            'parent_execution': self._select_parent_execution(executions, op_rid) or deepcopy(existing_op['execution']),
        }

    @staticmethod
    def _validate_pending_candidate(
        ws: dict[str, Any],
        *,
        candidate_digest: str,
        operation_id: str,
        expected_revision: int,
        question: str | None,
        mode: str | None,
    ) -> dict[str, Any]:
        current_rev = int(ws['revision'])
        pending = ws.get('pending_candidate')
        if not isinstance(pending, dict):
            raise StaleCandidateError('当前没有待确认的候选方案（可能已被取消、执行或过期），请重新解析。')
        if int(expected_revision) != current_rev:
            raise StaleCandidateError(f'研究状态已推进（当前修订 {current_rev} ≠ 提交修订 {expected_revision}），请基于最新结果重新解析。')
        if pending.get('candidate_digest') != candidate_digest:
            raise StaleCandidateError('候选方案已变更或过期，请重新解析后确认。')
        if pending.get('operation_id') != operation_id:
            raise StaleCandidateError('候选操作编号已失效，请重新解析后确认。')
        if question is not None and question.strip() != str(pending.get('question') or '').strip():
            raise StaleCandidateError('研究问题已修改，请重新解析后再确认。')
        if mode is not None and mode != pending.get('mode'):
            raise StaleCandidateError('解析模式已切换，请重新解析后再确认。')
        candidate = deepcopy(pending.get('candidate') or {})
        if candidate.get('status') not in ('executable', 'executable_with_defaults') or not (
            (candidate.get('validation') or {}).get('ok') is True
        ):
            raise StaleCandidateError('当前候选方案不可直接执行，请先澄清或重新解析。')
        parent_exec = ws.get('parent_execution')
        if (parent_exec or {}).get('e1', {}).get('result_id') != ws.get('last_result_id'):
            raise StaleCandidateError('父结果引用已过期，请刷新后重试。')
        return pending

    def open_workspace(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None = None,
    ) -> dict[str, Any]:
        if not session_id:
            raise ValueError('必须提供有效的 session_id')
        raw_ws = self.store.get_workspace_raw(
            session_id,
            snapshot_id=snapshot_id,
            dataset_key=dataset_key,
            study_id=study_id,
        )
        return self._hydrate_workspace(raw_ws)

    @staticmethod
    def _find_execution(ws: dict[str, Any], result_id: str | None) -> dict[str, Any] | None:
        if not result_id:
            return None
        return next((e for e in ws.get('executions') or []
                     if (e.get('e1') or {}).get('result_id') == result_id and e.get('mode') != 'tool'), None)

    def parse_question(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        context: dict[str, Any],
        question: str,
        mode: str = 'rule',
        backend: Any | None = None,
        study_id: str | None = None,
        base_result_id: str | None = None,
    ) -> dict[str, Any]:
        ws = self.open_workspace(
            session_id,
            snapshot_id=snapshot_id,
            dataset_key=dataset_key,
            study_id=study_id,
        )
        # 从较早的成果接着问：以该成果的方案为基础；没有指定时接最新一步
        base_exec = self._find_execution(ws, base_result_id)
        parent_exec = base_exec or ws.get('parent_execution')
        parent_plan = parent_exec['plan'] if parent_exec else None
        parent_plan_id = parent_exec['e1']['plan_id'] if (parent_exec and parent_exec.get('e1')) else None
        parent_result_id = ws.get('last_result_id')

        pending_clar = ws.get('pending_clarification')
        expected_clar_sig = (snapshot_id, dataset_key, mode, parent_result_id)
        if not isinstance(pending_clar, dict) or tuple(pending_clar.get('base_sig') or ()) != expected_clar_sig:
            pending_clar = None

        candidate = interpret_question(
            question,
            context,
            parent_plan=parent_plan,
            parent_plan_id=parent_plan_id,
            backend=backend,
            pending_clarification=pending_clar,
            annual_only=True,
        )
        revision = int(ws['revision'])
        digest = compute_candidate_digest(
            snapshot_id=snapshot_id,
            dataset_key=dataset_key,
            mode=mode,
            question=question,
            parent_result_id=parent_result_id,
            revision=revision,
            plan=candidate.get('plan'),
        )
        operation_id = _new_id('OP')

        next_clarification: dict[str, Any] | None = None
        if candidate.get('status') == 'clarify':
            prior_orig = str((pending_clar or {}).get('original_question') or '').strip()
            next_clarification = {
                **(candidate.get('clarification') or {}),
                'original_question': prior_orig or str(question or '').strip(),
                'base_sig': [snapshot_id, dataset_key, mode, parent_result_id],
            }

        pending_record = {
            'candidate': deepcopy(candidate),
            'candidate_digest': digest,
            'operation_id': operation_id,
            'expected_revision': revision,
            'question': str(question or '').strip(),
            'mode': mode,
            'parent_result_id': parent_result_id,
            'snapshot_id': snapshot_id,
            'dataset_key': dataset_key,
            **({'base_result_id': base_result_id} if base_exec else {}),
        }
        stored_pending = pending_record if candidate.get('status') in ('executable', 'executable_with_defaults') else None
        self.store.save_draft(
            session_id,
            snapshot_id=snapshot_id,
            dataset_key=dataset_key,
            study_id=ws.get('study_id'),
            pending_candidate=stored_pending,
            pending_clarification=next_clarification,
        )
        return {
            'study_id': ws.get('study_id'),
            'revision': revision,
            'candidate': candidate,
            'candidate_digest': digest,
            'operation_id': operation_id,
            'expected_revision': revision,
            'pending_clarification': next_clarification,
            'parent_result_id': parent_result_id,
        }

    def cancel_candidate(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        study_id: str | None = None,
    ) -> dict[str, Any]:
        ws = self.open_workspace(
            session_id,
            snapshot_id=snapshot_id,
            dataset_key=dataset_key,
            study_id=study_id,
        )
        self.store.save_draft(
            session_id,
            snapshot_id=snapshot_id,
            dataset_key=dataset_key,
            study_id=ws.get('study_id'),
            pending_candidate=None,
            pending_clarification=None,
        )
        return {
            'study_id': ws.get('study_id'),
            'revision': int(ws['revision']),
            'executions': ws['executions'],
        }

    def reset_workspace(self, session_id: str, *, dataset_key: str) -> dict[str, Any]:
        self.store.reset_workspace(session_id, dataset_key=dataset_key)
        return {
            'study_id': None,
            'revision': 0,
            'executions': [],
            'pending_candidate': None,
            'pending_clarification': None,
        }

    def confirm_and_execute(
        self,
        session_id: str,
        *,
        snapshot_id: str,
        dataset_key: str,
        context: dict[str, Any],
        candidate_digest: str,
        operation_id: str,
        expected_revision: int,
        question: str | None = None,
        mode: str | None = None,
        study_id: str | None = None,
        ops_source: tuple[bytes, dict | None] | None = None,
    ) -> dict[str, Any]:
        # 1. Authorize snapshot and fast-path operation idempotency check
        self.store.authorize_snapshot(session_id, snapshot_id=snapshot_id)
        existing_op = self.store.find_operation(operation_id)
        if existing_op is not None:
            return self._build_replay_response(
                existing_op,
                session_id=session_id,
                candidate_digest=candidate_digest,
                dataset_key=dataset_key,
            )

        # 2. Pre-validate workspace & pending candidate before executing compute
        ws_pre = self.open_workspace(
            session_id,
            snapshot_id=snapshot_id,
            dataset_key=dataset_key,
            study_id=study_id,
        )
        pending_pre = self._validate_pending_candidate(
            ws_pre,
            candidate_digest=candidate_digest,
            operation_id=operation_id,
            expected_revision=expected_revision,
            question=question,
            mode=mode,
        )
        candidate = deepcopy(pending_pre['candidate'])
        parent_exec_pre = self._find_execution(ws_pre, pending_pre.get('base_result_id')) or ws_pre.get('parent_execution')

        # 3. Compute deterministic query result OUTSIDE write lock/transaction
        source = self.store.get_execution_source(snapshot_id)
        if ops_source is None and source.get('db_path') is not None:
            ops_source = resolve_ops_source(source['db_path'], snapshot_id, session_id)
        custom_executor = source.get('executor')
        if custom_executor is not None:
            execution = custom_executor(
                candidate,
                confirmed=True,
                context=context,
                snapshot_id=snapshot_id,
                session_id=session_id,
                parent_execution=parent_exec_pre,
            )
        else:
            execution = execute_confirmed_plan(
                candidate,
                confirmed=True,
                context=context,
                ops_source=ops_source,
                db_path=source.get('db_path'),
                blob=source.get('blob'),
                snapshot_id=snapshot_id,
                session_id=session_id,
                parent_execution=parent_exec_pre,
            )
        if not execution.get('moved_companies') and parent_exec_pre is not None:
            execution['moved_companies'] = _compute_moved_companies(parent_exec_pre, execution)

        # 4. Serialized commit: re-check idempotency + revision, then atomically persist study/evidence/operation
        def _commit() -> dict[str, Any]:
            raced_op = self.store.find_operation(operation_id)
            if raced_op is not None:
                return self._build_replay_response(
                    raced_op,
                    session_id=session_id,
                    candidate_digest=candidate_digest,
                    dataset_key=dataset_key,
                )

            ws_inner = self.open_workspace(
                session_id,
                snapshot_id=snapshot_id,
                dataset_key=dataset_key,
                study_id=study_id,
            )
            pending_inner = self._validate_pending_candidate(
                ws_inner,
                candidate_digest=candidate_digest,
                operation_id=operation_id,
                expected_revision=expected_revision,
                question=question,
                mode=mode,
            )
            rev_before = int(ws_inner['revision'])
            rev_after = rev_before + 1
            prev_execs = ws_inner['executions']
            base = self._find_execution(ws_inner, pending_inner.get('base_result_id'))
            parent_plan_id = (base or prev_execs[-1])['e1']['plan_id'] if prev_execs else None
            study_question = str(pending_inner.get('question') or candidate.get('summary_zh') or '自然语言研究')

            committed = self.store.commit_execution_atomic(
                session_id=session_id,
                snapshot_id=snapshot_id,
                dataset_key=dataset_key,
                study_id=ws_inner.get('study_id'),
                question=study_question,
                candidate=candidate,
                execution=execution,
                parent_plan_id=parent_plan_id,
                round_no=len(prev_execs) + 1,
                operation_id=operation_id,
                revision_before=rev_before,
                revision_after=rev_after,
                candidate_digest=candidate_digest,
            )
            active_sid = committed['study_id']
            with self._export_lock:
                old = self._exports.pop(active_sid, None)
                if old:
                    self._exports_bytes -= self._bundle_size(old['bundle'])

            executions_after = self._hydrate_executions(
                self.store.list_study_executions(session_id, study_id=active_sid)
            )
            committed_rid = ((committed['execution'] or {}).get('e1') or {}).get('result_id')
            return {
                'status': 'executed',
                'idempotent_replay': False,
                'study_id': active_sid,
                'revision': rev_after,
                'operation_id': operation_id,
                'execution': committed['execution'],
                'executions': executions_after,
                'parent_execution': self._select_parent_execution(executions_after, committed_rid) or committed['execution'],
            }

        return self.store.run_serialized(_commit)

    def get_export_signature(self, session_id: str, *, study_id: str) -> tuple[Any, ...]:
        """Return a persisted export freshness signature independent of UI session history."""
        if hasattr(self.store, 'db_path'):
            init_db(self.store.db_path)
            with _connect(self.store.db_path, read_only=True) as con:
                row = con.execute('SELECT session_id FROM studies WHERE study_id = ?', [study_id]).fetchone()
                if row is None:
                    raise KeyError(f'研究记录不存在: {study_id}')
                if row[0] != session_id:
                    raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
                state_row = con.execute(
                    'SELECT revision FROM study_state WHERE study_id = ? AND session_id = ?',
                    [study_id, session_id],
                ).fetchone()
            execs = list_study_executions(self.store.db_path, study_id, session_id=session_id)
            rev = int(state_row[0]) if state_row else len(execs)
            rids = tuple(item['result_id'] for item in execs)
            mc_ids = tuple(r.get('run_id') for r in self.list_mandatory_checks(session_id, study_id=study_id))
            ar_latest = self.get_latest_agent_run(session_id, study_id=study_id)
            ar_id = ar_latest.get('run_id') if isinstance(ar_latest, dict) else None
            return (rev, rids, mc_ids, ar_id)
        with self.store._lock:
            st_rec = self.store._studies.get(study_id)
            if st_rec is None:
                raise KeyError(f'研究记录不存在: {study_id}')
            if st_rec['session_id'] != session_id:
                raise PermissionError(f'跨会话禁止访问研究记录: {study_id}')
            rids = tuple((e.get('e1') or {}).get('result_id') for e in (st_rec.get('executions') or []))
            return (int(st_rec.get('revision') or 0), rids, (), None)

    def export_study(
        self,
        session_id: str,
        *,
        study_id: str,
        raw_csv_blob: bytes | None = None,
        raw_metadata: dict[str, Any] | None = None,
        research_session: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # G4-2：新鲜度判断移到构建之前。export_sig 含修订号、结果集合、必跑检查与最新探索，
        # 叠加原始样本哈希与授权键；命中时跳过整个 build_export_bundle（报告生成与压缩）。
        # 新鲜度只看签名与输入，不看产物文件哈希：后者含生成时间，跨秒构建会误判失效。
        pre_key = None
        if research_session is None:
            pre_key = (
                self.get_export_signature(session_id, study_id=study_id),
                hashlib.sha256(raw_csv_blob).hexdigest() if raw_csv_blob is not None else None,
                __import__('finance_lab.export_policy', fromlist=['cache_key']).cache_key(raw_metadata),
            )
            with self._export_lock:
                cached = self._exports.get(study_id)
                if cached and cached.get('pre_key') == pre_key:
                    self._exports.move_to_end(study_id)
                    return deepcopy(cached['bundle'])
        bundle = self.store.build_export_bundle(
            session_id,
            study_id=study_id,
            raw_csv_blob=raw_csv_blob,
            raw_metadata=raw_metadata,
            research_session=research_session,
        )
        export_sig = self.get_export_signature(session_id, study_id=study_id)
        bundle['export_sig'] = export_sig
        files_sha = (bundle.get('manifest') or {}).get('files_sha256') or {}
        cache_key = (
            export_sig,
            (bundle.get('manifest') or {}).get('mandatory_checks_version'),
            files_sha.get('mandatory_checks.json'),
            files_sha.get('evidence.json'),
            # B7 审阅 01：授权判定变化时不复用缓存里的旧包
            json.dumps((bundle.get('manifest') or {}).get('data_packaging'), sort_keys=True, ensure_ascii=False),
            # G3-2：授权判定与来源登记表也进缓存键，修改授权后旧缓存失效
            __import__('finance_lab.export_policy', fromlist=['cache_key']).cache_key(raw_metadata),
        )
        self._exports_put(study_id, {'cache_key': cache_key, 'pre_key': pre_key, 'bundle': deepcopy(bundle)})
        return bundle

    def trace_result(self, session_id: str, *, result_id: str) -> dict[str, Any]:
        return self.store.get_result_record(session_id, result_id=result_id)

    def run_mandatory_checks(
        self,
        session_id: str,
        *,
        study_id: str,
        snapshot_id: str,
        dataset_key: str,
        context: dict[str, Any] | None = None,
        max_calls: int = 16,
        force_rerun: bool = False,
        target_result_id: str | None = None,
    ) -> dict[str, Any]:
        """Run deterministic per-task mandatory checks for an already-confirmed study."""
        self.store.authorize_snapshot(session_id, snapshot_id=snapshot_id)
        execs = list_study_executions(self.store.db_path, study_id, session_id=session_id)
        if not execs:
            raise ValueError(f'研究 {study_id} 尚无已确认的执行结果，无法运行必跑检查')
        if target_result_id is not None:
            target = next((ex for ex in execs if ex['result_id'] == target_result_id), None)
            if target is None:
                raise ValueError(f'研究 {study_id} 中不存在目标结果 {target_result_id}')
        else:
            last_rid = self.store.get_study_last_result_id(session_id, study_id=study_id)
            target = next((ex for ex in execs if last_rid is not None and ex['result_id'] == last_rid), None)
            if target is None:
                target = next((ex for ex in execs if ex.get('is_primary')), execs[0])
        options = {'max_calls': int(max_calls)}

        if not force_rerun:
            existing = find_existing_mandatory_run(
                self.store.db_path,
                study_id=study_id,
                primary_result_id=target['result_id'],
                checks_version=MANDATORY_CHECKS_VERSION,
                options=options,
            )
            if existing is not None:
                return existing

        def _exec_mandatory() -> dict[str, Any]:
            runner = ToolRunner(
                self.store.db_path,
                study_id=study_id,
                session_id=session_id,
                snapshot_id=snapshot_id,
                max_calls=int(max_calls),
            )
            res = run_task_mandatory_checks(
                self.store.db_path,
                session_id=session_id,
                snapshot_id=snapshot_id,
                study_id=study_id,
                primary_plan_id=target['plan_id'],
                primary_result_id=target['result_id'],
                primary_plan=target['plan'],
                primary_result=target['result'],
                runner=runner,
                start_round_no=len(execs) + 1,
                max_calls_remaining=lambda: max(0, int(max_calls) - runner.used_calls),
            )
            saved = save_mandatory_checks_run(
                self.store.db_path,
                study_id=study_id,
                snapshot_id=snapshot_id,
                primary_plan_id=target['plan_id'],
                primary_result_id=target['result_id'],
                task_id=str(res['task_id']),
                checks_version=MANDATORY_CHECKS_VERSION,
                options=options,
                payload=res,
            )
            with self._export_lock:
                old = self._exports.pop(study_id, None)
                if old:
                    self._exports_bytes -= self._bundle_size(old['bundle'])
            return saved

        return self.store.run_serialized(_exec_mandatory)

    def list_mandatory_checks(self, session_id: str, *, study_id: str) -> list[dict[str, Any]]:
        """Return all persisted mandatory check batches for a study."""
        return load_study_mandatory_checks(self.store.db_path, study_id, session_id=session_id)

    def get_latest_agent_run(self, session_id: str, *, study_id: str) -> dict[str, Any] | None:
        """返回指定快答最新保存的旧助手历史记录（只读）。"""
        if hasattr(self.store, 'load_latest_agent_run'):
            return self.store.load_latest_agent_run(session_id, study_id=study_id)
        return None
