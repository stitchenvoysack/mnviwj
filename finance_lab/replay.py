"""Offline recomputation and tamper verification for 0.1 JSON, extended DSL results, and R1 bundles."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import zipfile
from fractions import Fraction
from pathlib import Path
from typing import Any

from .core import verify as verify_v01
from .evidence import _canonical_params_view, _check_wording
from .mandatory_checks import (
    VALID_CHECK_STATUSES,
    build_expected_mandatory_specs,
    summarize_company_provenance,
)
from .samples import SAMPLES, load_sample
from .step_compare import compare_steps
from .tasks import LEGACY_DEFAULT_TASK_VERSIONS, get_task, has_task, list_task_versions
from .tools import build_chart_table_and_svg, classify_comparison_evidence, compare_recomputed_bundles

REQUIRED_BUNDLE_FILES_V02 = (
    'report.md',
    'plans.json',
    'calls.jsonl',
    'results.json',
    'members.csv',
    'claims.json',
    'evidence.json',
    'provenance.json',
)

_RATE_FIELD_MAP = {
    'observed.down_rate': ('observed', 'decrease'),
    'control.down_rate': ('control', 'decrease'),
    'observed.up_rate': ('observed', 'increase'),
    'control.up_rate': ('control', 'increase'),
}


def resolve_input(saved: dict, csv_path: Path | None = None) -> bytes:
    """Resolve raw CSV bytes for a saved single-file result (compatible with 0.1 CLI)."""
    if csv_path is not None:
        return Path(csv_path).read_bytes()
    for key in SAMPLES:
        blob, _, _ = load_sample(key)
        if hashlib.sha256(blob).hexdigest() == saved['dataset']:
            return blob
    raise ValueError('未找到对应样本，请使用 --csv 指定原始 CSV')


def _sha256_bytes(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _fraction_str(val: Fraction | None) -> str | None:
    if val is None:
        return None
    return f'{val.numerator}/{val.denominator}'


def _is_v01_flat_result(saved: dict) -> bool:
    params = saved.get('params')
    if not isinstance(params, dict):
        return False
    return 'task' not in params and 'group_by' not in params


def _recompute_from_csv_and_plan(
    blob: bytes,
    plan: dict,
    *,
    exclude_codes: list[str] | set[str] | None = None,
    task_version: str | None = None,
    metadata: dict | None = None,
) -> dict:
    ex_set = {str(c).strip() for c in (exclude_codes or []) if str(c).strip()}
    task = plan.get('task') or 'compare'
    return get_task(task, version=task_version).recompute_from_csv(blob, plan, exclude_codes=ex_set, metadata=metadata)


def _exact_stats_from_result(result: dict, *, task_version: str | None = None) -> dict[str, Any]:
    plan = result.get('params') or {}
    canon = _canonical_params_view(plan, task_version=task_version)
    task = canon.get('task') or 'compare'
    if has_task(task, version=task_version):
        return get_task(task, version=task_version).compute_exact_stats(result, canon)
    if task_version is None and has_task(task):
        return get_task(task).compute_exact_stats(result, canon)
    return get_task('compare').compute_exact_stats(result, canon)


def _compare_single_result_dicts(
    saved_res: dict,
    expected_res: dict,
    *,
    snapshot_id: str | None = None,
    plan_id: str | None = None,
    call_id: str | None = None,
    tool_name: str | None = None,
    result_id: str | None = None,
    file_name: str = 'result.json',
    saved_exact_diff_pp: str | None = None,
    saved_group_diff_pp: Any = None,
    has_group_diff_field: bool = False,
    saved_exact_groups: list[dict] | None = None,
    task_version: str | None = None,
) -> list[dict]:
    """Compare a saved result object against its freshly recomputed counterpart and localize mismatches."""
    mismatches: list[dict] = []

    def _add(field: str, expected: Any, actual: Any, message: str) -> None:
        mismatches.append(
            {
                'snapshot_id': snapshot_id,
                'plan_id': plan_id,
                'call_id': call_id,
                'tool_name': tool_name,
                'result_id': result_id or saved_res.get('id'),
                'claim_id': None,
                'file': file_name,
                'field': field,
                'expected': expected,
                'actual': actual,
                'message': message,
            }
        )

    if saved_res.get('dataset') != expected_res.get('dataset'):
        _add('dataset_sha256', expected_res.get('dataset'), saved_res.get('dataset'), '结果 dataset 摘要与原始 CSV 不一致')

    if (saved_res.get('excluded') or {}) != (expected_res.get('excluded') or {}):
        _add('excluded', expected_res.get('excluded'), saved_res.get('excluded'), '排除企业集合或排除原因与重算结果不一致')

    exp_stats = _exact_stats_from_result(expected_res, task_version=task_version)
    task_id = exp_stats['task']
    plugin = get_task(task_id, version=task_version) if has_task(task_id, version=task_version) else get_task('compare')

    exp_recs = expected_res.get('records') or []
    act_recs = saved_res.get('records') or []
    exp_by_code = {r['code']: r for r in exp_recs if isinstance(r, dict) and 'code' in r}
    act_by_code = {r['code']: r for r in act_recs if isinstance(r, dict) and 'code' in r}
    if set(exp_by_code) != set(act_by_code) or len(exp_recs) != len(act_recs):
        _add('members', sorted(exp_by_code), sorted(act_by_code), '合格成员名单与重算结果不一致')
    else:
        for code in sorted(exp_by_code):
            er, ar = exp_by_code[code], act_by_code[code]
            if not plugin.compare_member_record(code, er, ar, _add):
                break

    plugin.compare_groups(saved_res, expected_res, exp_stats, saved_exact_groups, _add)

    if has_group_diff_field:
        exp_diff_frac = _fraction_str(exp_stats['exact_diff_pp'])
        exp_diff_num = exp_stats['diff_pp']
        if saved_exact_diff_pp != exp_diff_frac:
            _add('group_diff_pp', exp_diff_frac, saved_exact_diff_pp, 'exact_diff_pp 精确分数与重算不一致')
        if (exp_diff_num is None) != (saved_group_diff_pp is None):
            _add('group_diff_pp', exp_diff_num, saved_group_diff_pp, 'group_diff_pp 与重算不一致')
        elif exp_diff_num is not None and abs(float(saved_group_diff_pp) - float(exp_diff_num)) > 1e-6:
            _add('group_diff_pp', exp_diff_num, saved_group_diff_pp, 'group_diff_pp 数值与重算不一致')

    return mismatches


def verify_single_result(saved: dict, *, csv_path: Path | str | None = None, blob: bytes | None = None,
                         metadata: dict | None = None) -> dict:
    """Verify a single downloaded JSON result (0.1 or extended DSL) completely offline."""
    csv_blob = blob if blob is not None else resolve_input(saved, Path(csv_path) if csv_path is not None else None)
    if _is_v01_flat_result(saved):
        verify_v01(csv_blob, saved)
        return {'ok': True, 'mode': 'v01', 'id': saved['id'], 'mismatches': [], 'first_mismatch': None}

    params = saved.get('params')
    if not isinstance(params, dict) or 'task' not in params:
        raise ValueError('未知或损坏的结果参数格式')

    exclude_codes = saved.get('exclude_codes')
    if exclude_codes is None:
        exclude_codes = [
            code for code, reason in (saved.get('excluded') or {}).items()
            if reason == '已按指定条件移除'
        ]
    expected = _recompute_from_csv_and_plan(csv_blob, params, exclude_codes=exclude_codes, metadata=metadata)
    mismatches = _compare_single_result_dicts(saved, expected, result_id=saved.get('id'))
    if not mismatches and saved.get('id') != expected.get('id'):
        mismatches.append(
            {
                'snapshot_id': None,
                'plan_id': None,
                'call_id': None,
                'tool_name': None,
                'result_id': saved.get('id'),
                'claim_id': None,
                'file': 'result.json',
                'field': 'id',
                'expected': expected.get('id'),
                'actual': saved.get('id'),
                'message': '结果哈希编号 id 与重算结果不一致',
            }
        )
    if mismatches:
        first = mismatches[0]
        raise ValueError(
            f"字段 {first['field']} 不一致（{first['message']}：期望 {first['expected']}，实际 {first['actual']}）"
        )
    return {'ok': True, 'mode': 'extended_dsl', 'id': saved['id'], 'mismatches': [], 'first_mismatch': None}


class _BundleReader:
    """Uniform read abstraction for directory bundles and .zip archives."""

    def __init__(self, bundle_path: Path) -> None:
        self.root = Path(bundle_path)
        self._zf: zipfile.ZipFile | None = None
        if self.root.is_file() and self.root.suffix.lower() == '.zip':
            self._zf = zipfile.ZipFile(self.root, 'r')
            self._zip_names = set(self._zf.namelist())
        elif self.root.is_dir():
            self._zip_names = set()
        else:
            raise ValueError(f'复算包路径不存在或格式不支持: {bundle_path}')

    def __enter__(self) -> _BundleReader:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._zf is not None:
            self._zf.close()

    def exists(self, rel_path: str) -> bool:
        if self._zf is not None:
            return rel_path in self._zip_names
        return (self.root / rel_path).is_file()

    def read_bytes(self, rel_path: str) -> bytes:
        if not self.exists(rel_path):
            raise ValueError(f'复算包缺少必需文件: {rel_path}')
        if self._zf is not None:
            return self._zf.read(rel_path)
        return (self.root / rel_path).read_bytes()

    def read_json(self, rel_path: str) -> Any:
        try:
            return json.loads(self.read_bytes(rel_path).decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f'文件 {rel_path} JSON 解析失败: {exc}') from exc


def _resolve_bundle_csv(reader: _BundleReader, manifest: dict, csv_path: Path | str | None) -> bytes:
    if csv_path is not None:
        return Path(csv_path).read_bytes()
    if reader.exists('dataset.csv'):
        return reader.read_bytes('dataset.csv')
    expected_sha = manifest.get('dataset_sha256')
    for key in SAMPLES:
        blob, _, _ = load_sample(key)
        if _sha256_bytes(blob) == expected_sha:
            return blob
    packaging = manifest.get('data_packaging') or {}
    hint = packaging.get('reimport_instructions') or '请使用 --csv 指定原始 CSV'
    raise ValueError(f'该导出包未随附原始数据，请使用 --csv 提供原始文件。{hint}')


def _resolve_bundle_meta(reader: _BundleReader, manifest: dict, meta_path: Path | str | None = None) -> dict | None:
    """口径元数据：研究包随附的 dataset.json；用户另行提供的元数据文件（私有样本，G3-5）；否则按数据集摘要找内置样本。"""
    if reader.exists('dataset.json'):
        meta = reader.read_json('dataset.json')
        return meta if isinstance(meta, dict) else None
    if meta_path is not None:
        meta = json.loads(Path(meta_path).read_text(encoding='utf-8'))
        return meta if isinstance(meta, dict) else None
    expected_sha = manifest.get('dataset_sha256')
    for key in SAMPLES:
        blob, _, meta = load_sample(key)
        if _sha256_bytes(blob) == expected_sha:
            return meta
    return None


def _verify_members_csv_for_plan(
    members_rows: list[dict],
    *,
    snapshot_id: str,
    plan_id: str,
    call_id: str,
    tool_name: str,
    result_id: str,
    expected_res: dict,
) -> list[dict]:
    mismatches: list[dict] = []
    plan_rows = [r for r in members_rows if r.get('plan_id') == plan_id]
    exp_recs = {r['code']: r for r in expected_res.get('records') or []}
    exp_excl = expected_res.get('excluded') or {}

    if not plan_rows:
        mismatches.append(
            {
                'snapshot_id': snapshot_id,
                'plan_id': plan_id,
                'call_id': call_id,
                'tool_name': tool_name,
                'result_id': result_id,
                'claim_id': None,
                'file': 'members.csv',
                'field': 'members.csv',
                'expected': len(exp_recs) + len(exp_excl),
                'actual': 0,
                'message': f'members.csv 缺少方案 {plan_id} 的成员记录',
            }
        )
        return mismatches

    act_eligible = {r['code']: r for r in plan_rows if str(r.get('eligible')).lower() == 'true'}
    act_excl = {r['code']: r for r in plan_rows if str(r.get('eligible')).lower() == 'false'}
    if set(act_eligible) != set(exp_recs) or set(act_excl) != set(exp_excl):
        mismatches.append(
            {
                'snapshot_id': snapshot_id,
                'plan_id': plan_id,
                'call_id': call_id,
                'tool_name': tool_name,
                'result_id': result_id,
                'claim_id': None,
                'file': 'members.csv',
                'field': 'members.csv',
                'expected': {'eligible': sorted(exp_recs), 'excluded': sorted(exp_excl)},
                'actual': {'eligible': sorted(act_eligible), 'excluded': sorted(act_excl)},
                'message': f'members.csv 中方案 {plan_id} 的合格或排除企业名单与重算不一致',
            }
        )
        return mismatches

    for code, er in sorted(exp_recs.items()):
        row = act_eligible[code]
        exp_grp = 'observed' if er.get('observed') else 'control'
        exp_hit = 'true' if bool(er.get('event_hit', er.get('down'))) else 'false'
        if row.get('group_name') != exp_grp or str(row.get('event_hit')).lower() != exp_hit:
            mismatches.append(
                {
                    'snapshot_id': snapshot_id,
                    'plan_id': plan_id,
                    'call_id': call_id,
                    'tool_name': tool_name,
                    'result_id': result_id,
                    'claim_id': None,
                    'file': 'members.csv',
                    'field': 'members.csv',
                    'expected': {'code': code, 'group_name': exp_grp, 'event_hit': exp_hit},
                    'actual': {'code': code, 'group_name': row.get('group_name'), 'event_hit': row.get('event_hit')},
                    'message': f'members.csv 中 {code} 的分组或事件结果与重算不一致',
                }
            )
            break

    return mismatches


def _json_canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def _verify_claims_against_recomputed(
    verified_claims: list[dict],
    *,
    snapshot_id: str,
    recomputed_by_rid: dict[str, dict],
    plan_id_by_rid: dict[str, str],
    call_id_by_rid: dict[str, str],
    tool_by_rid: dict[str, str],
    task_version_by_rid: dict[str, str] | None = None,
    plans_by_id: dict[str, dict] | None = None,
    results_list: list[dict] | None = None,
    manifest: dict | None = None,
    report_md: str = '',
) -> list[dict]:
    mismatches: list[dict] = []
    for entry in verified_claims:
        cid = str(entry.get('claim_id') or 'UNKNOWN')
        claim_obj = entry.get('claim') if isinstance(entry.get('claim'), dict) else {}
        kind = entry.get('kind') or claim_obj.get('kind')
        rid = str(claim_obj.get('result_id') or (entry.get('result_ids') or [''])[0]).strip()
        pid = plan_id_by_rid.get(rid)
        call_id = call_id_by_rid.get(rid)
        tool_name = tool_by_rid.get(rid) or 'claim_verification'

        def _add(field: str, expected: Any, actual: Any, message: str) -> None:
            mismatches.append(
                {
                    'snapshot_id': snapshot_id,
                    'plan_id': pid,
                    'call_id': call_id,
                    'tool_name': tool_name,
                    'result_id': rid,
                    'claim_id': cid,
                    'file': 'claims.json',
                    'field': field,
                    'expected': expected,
                    'actual': actual,
                    'message': message,
                }
            )

        wording_hits = _check_wording(entry.get('rendered_text')) or _check_wording(claim_obj.get('statement_text'))
        if wording_hits:
            _add('statement_text', 'no_disallowed_wording', wording_hits, f'声明 {cid} 含禁止的显著性/因果措辞')
            continue

        if not rid or rid not in recomputed_by_rid:
            _add('result_id', sorted(recomputed_by_rid), rid, f'声明 {cid} 引用了未知或不存在的结果编号 {rid}')
            continue

        if entry.get('plan_ids') and pid and pid not in entry['plan_ids']:
            _add('plan_id', pid, entry.get('plan_ids'), f'声明 {cid} 的 plan_ids 与结果归属不一致')
            continue

        exp_res = recomputed_by_rid[rid]
        tver = (task_version_by_rid or {}).get(rid)
        stats = _exact_stats_from_result(exp_res, task_version=tver)

        if kind == 'group_rate':
            grp_key = claim_obj.get('group') or entry.get('evidence_field')
            if grp_key not in ('observed', 'control'):
                _add('group', 'observed|control', grp_key, f'声明 {cid} 的 group 非法')
                continue
            grp = stats[grp_key]
            if grp['n'] == 0:
                _add('empty_group', '>0', 0, f'声明 {cid} 引用了空组')
                continue
            if 'n' in claim_obj and claim_obj['n'] != grp['n']:
                _add('denominator', grp['n'], claim_obj['n'], f'声明 {cid} 的分母 n 与重算结果不符')
            event = claim_obj.get('event') or stats['event']
            c_key = 'up' if event == 'increase' else 'down'
            if c_key in claim_obj and claim_obj[c_key] != grp['count']:
                _add('numerator', grp['count'], claim_obj[c_key], f'声明 {cid} 的事件数与重算结果不符')
            grp_zh = '观察组' if grp_key == 'observed' else '对照组'
            ev_zh = '上升' if stats['event'] == 'increase' else '下降'
            expected_text = f"{grp_zh}{ev_zh} {grp['count']}/{grp['n']}（{float(grp['rate']):.1%}）"
            if entry.get('rendered_text') and entry['rendered_text'] != expected_text:
                _add('rendered_text', expected_text, entry['rendered_text'], f'声明 {cid} 文本数值与重算结果不一致')

        elif kind == 'group_comparison':
            left_field = claim_obj.get('left')
            right_field = claim_obj.get('right')
            direction = claim_obj.get('direction')
            if left_field in _RATE_FIELD_MAP and right_field in _RATE_FIELD_MAP:
                l_grp, l_ev = _RATE_FIELD_MAP[left_field]
                r_grp, r_ev = _RATE_FIELD_MAP[right_field]
                if l_grp == r_grp or l_ev != stats['event'] or r_ev != stats['event']:
                    _add('left', 'distinct_groups_matching_event', (left_field, right_field), f'声明 {cid} 左右比较字段非法')
                    continue
                if stats[l_grp]['n'] == 0 or stats[r_grp]['n'] == 0:
                    _add('empty_group', '>0', 0, f'声明 {cid} 包含空组')
                    continue
                lr = stats[l_grp]['rate']
                rr = stats[r_grp]['rate']
                actual_dir = 'higher' if lr > rr else ('lower' if lr < rr else 'equal')
                if direction != actual_dir:
                    _add('direction', actual_dir, direction, f'声明 {cid} 的方向 {direction} 与实际重算 {actual_dir} 矛盾')
                diff_pp = float(100 * (lr - rr))
                l_zh = '观察组' if l_grp == 'observed' else '对照组'
                r_zh = '观察组' if r_grp == 'observed' else '对照组'
                ev_zh = '上升' if stats['event'] == 'increase' else '下降'
                dir_zh = {'higher': '高于', 'lower': '低于', 'equal': '等于'}[actual_dir]
                expected_text = (
                    f"{l_zh}{ev_zh} {stats[l_grp]['count']}/{stats[l_grp]['n']}（{float(lr):.1%}），"
                    f"{dir_zh}{r_zh} {stats[r_grp]['count']}/{stats[r_grp]['n']}（{float(rr):.1%}），"
                    f"组间差约 {diff_pp:.2f} 个百分点。"
                )
                if entry.get('rendered_text') and entry['rendered_text'] != expected_text:
                    _add('rendered_text', expected_text, entry['rendered_text'], f'声明 {cid} 渲染文本与重算不一致')
            rec_obj = entry.get('recomputed')
            if isinstance(rec_obj, dict) and 'diff_pp' in rec_obj:
                lr = stats['observed']['rate']
                rr = stats['control']['rate']
                if lr is not None and rr is not None:
                    exp_d = float(100 * (lr - rr))
                    if abs(float(rec_obj['diff_pp']) - exp_d) > 1e-6:
                        _add('group_diff_pp', exp_d, rec_obj['diff_pp'], f'声明 {cid} recomputed.diff_pp 与重算不一致')

        elif kind == 'task_claim':
            task_id = str((exp_res.get('params') or {}).get('task') or 'compare')
            tver = (task_version_by_rid or {}).get(rid)
            if not has_task(task_id, version=tver):
                _add('task', task_id, tver, f'声明 {cid} 对应的任务版本未注册: {task_id}@{tver}')
                continue
            tv = get_task(task_id, version=tver).verify_task_claim(claim_obj, stats=stats, result=exp_res)
            if not tv.get('ok'):
                failed_f = (tv.get('failed_fields') or ['claim'])[0]
                _add(failed_f, tv.get('expected'), tv.get('actual'), tv.get('reason') or f'声明 {cid} 核验失败')
                continue
            exp_text = tv.get('rendered_text')
            if exp_text and entry.get('rendered_text') and entry.get('rendered_text') != exp_text:
                _add('rendered_text', exp_text, entry.get('rendered_text'), f'声明 {cid} 文本与重算不一致')
            # G3-5：声明随附的“重算值”也须与本次重算一致（只改这一处、重算文件哈希时也能发现）
            if 'recomputed' in entry and tv.get('recomputed') is not None and \
                    _json_canon(entry.get('recomputed')) != _json_canon(tv.get('recomputed')):
                _add('recomputed', tv.get('recomputed'), entry.get('recomputed'), f'声明 {cid} 随附的重算值与本次重算不一致')

        elif kind == 'cross_plan_comparison':
            comp_rid = str(claim_obj.get('compare_result_id') or (entry.get('result_ids') or ['', ''])[-1]).strip()
            if not comp_rid or comp_rid not in recomputed_by_rid:
                _add('compare_result_id', sorted(recomputed_by_rid), comp_rid, f'声明 {cid} 引用了不存在的对比结果 {comp_rid}')
                continue
            if comp_rid == rid:
                _add('compare_result_id', f'!= {rid}', comp_rid, f'声明 {cid} 对比了相同的结果编号')
                continue
            comp_res = recomputed_by_rid[comp_rid]
            comp_tver = (task_version_by_rid or {}).get(comp_rid)
            if _canonical_params_view(exp_res.get('params'), task_version=tver) == _canonical_params_view(comp_res.get('params'), task_version=comp_tver):
                _add('compare_result_id', 'different_plan_params', comp_rid, f'声明 {cid} 的两个方案参数相同')
                continue
            prev_obs = {r['code']: r for r in exp_res.get('records') or []}
            curr_obs = {r['code']: r for r in comp_res.get('records') or []}
            moved = [
                curr_obs[c]['name']
                for c in sorted(set(prev_obs) & set(curr_obs))
                if bool(prev_obs[c].get('observed')) != bool(curr_obs[c].get('observed'))
            ]
            if 'expected_moved' in claim_obj and list(claim_obj['expected_moved']) != moved:
                _add('moved_names', moved, claim_obj['expected_moved'], f'声明 {cid} 换组名单与重算不一致')
            rec_obj = entry.get('recomputed')
            if isinstance(rec_obj, dict) and 'moved_names' in rec_obj and list(rec_obj['moved_names']) != moved:
                _add('moved_names', moved, rec_obj['moved_names'], f'声明 {cid} recomputed.moved_names 与重算不一致')

    return mismatches


def _verify_manifest_and_cross_bindings(
    *,
    manifest: dict,
    plans_data: dict,
    results_data: dict,
    claims_data: dict,
    calls_records: list[dict],
    provenance_data: dict | None,
    evidence_data: dict | None,
) -> tuple[list[dict], str | None]:
    """Cross-check study_id, snapshot_id, primary plan/result binding, and calls ownership."""
    mismatches: list[dict] = []
    m_snap = str(manifest.get('snapshot_id') or '')
    m_study = str(manifest.get('study_id') or '')

    def _add(
        *,
        file_name: str,
        field: str,
        expected: Any,
        actual: Any,
        message: str,
        plan_id: str | None = None,
        call_id: str | None = None,
        tool_name: str | None = None,
        result_id: str | None = None,
    ) -> None:
        mismatches.append(
            {
                'snapshot_id': m_snap,
                'plan_id': plan_id,
                'call_id': call_id,
                'tool_name': tool_name,
                'result_id': result_id,
                'claim_id': None,
                'file': file_name,
                'field': field,
                'expected': expected,
                'actual': actual,
                'message': message,
            }
        )

    # 1. Cross-check study_id against independent bundle files
    study_refs = [
        ('plans.json', plans_data.get('study_id')),
        ('results.json', results_data.get('study_id')),
        ('claims.json', claims_data.get('study_id')),
    ]
    if provenance_data is not None:
        study_refs.append(('provenance.json', provenance_data.get('study_id')))
    if evidence_data is not None:
        study_refs.append(('evidence.json', evidence_data.get('study_id')))
    for p in plans_data.get('plans') or []:
        if isinstance(p, dict) and p.get('study_id'):
            study_refs.append(('plans.json', p.get('study_id')))

    independent_studies = {str(val) for _, val in study_refs if val}
    if independent_studies and (len(independent_studies) > 1 or m_study not in independent_studies):
        exp_study = sorted(independent_studies)[0] if len(independent_studies) == 1 else sorted(independent_studies)
        _add(
            file_name='manifest.json',
            field='study_id',
            expected=exp_study,
            actual=m_study,
            message=f'manifest.study_id ({m_study}) 与独立研究记录 ({exp_study}) 不一致',
        )

    # 2. Cross-check snapshot_id across results, claims, provenance, evidence, and calls
    snap_candidates: list[str] = []
    for fname, obj in (
        ('results.json', results_data),
        ('claims.json', claims_data),
        ('provenance.json', provenance_data),
        ('evidence.json', evidence_data),
    ):
        if isinstance(obj, dict) and obj.get('snapshot_id'):
            snap_candidates.append(str(obj['snapshot_id']))
    for cr in calls_records:
        isum = str(cr.get('input_summary') or '')
        if 'snapshot=' in isum:
            part = isum.split('snapshot=', 1)[1].split(';', 1)[0].strip()
            if part:
                snap_candidates.append(part)
    independent_snaps = {s for s in snap_candidates if s}
    if independent_snaps and (len(independent_snaps) > 1 or m_snap not in independent_snaps):
        exp_snap = sorted(independent_snaps)[0] if len(independent_snaps) == 1 else sorted(independent_snaps)
        _add(
            file_name='manifest.json',
            field='snapshot_id',
            expected=exp_snap,
            actual=m_snap,
            message=f'manifest.snapshot_id ({m_snap}) 与独立结果/调用记录 ({exp_snap}) 不一致',
        )

    # 3. Cross-check primary_plan_id & primary_result_id against plans.json, results.json, and calls.jsonl
    plans = [p for p in (plans_data.get('plans') or []) if isinstance(p, dict)]
    primary_plans = [p for p in plans if p.get('is_primary') is True]
    expected_primary_plan_id = primary_plans[0]['plan_id'] if len(primary_plans) == 1 else None
    manifest_primary_plan_id = manifest.get('primary_plan_id')
    if len(primary_plans) != 1:
        _add(
            file_name='plans.json',
            field='primary_plan_id',
            expected='unique primary plan',
            actual=[p.get('plan_id') for p in primary_plans],
            message='plans.json 中主方案不唯一或缺失',
        )
    elif manifest_primary_plan_id != expected_primary_plan_id:
        _add(
            file_name='manifest.json',
            field='primary_plan_id',
            expected=expected_primary_plan_id,
            actual=manifest_primary_plan_id,
            plan_id=expected_primary_plan_id,
            message=f'manifest.primary_plan_id ({manifest_primary_plan_id}) 与主方案 ({expected_primary_plan_id}) 不一致',
        )

    res_list = [r for r in (results_data.get('results') or []) if isinstance(r, dict)]
    res_by_id = {str(r.get('result_id') or ''): r for r in res_list if r.get('result_id')}
    primary_results = [r for r in res_list if r.get('is_primary') is True]
    if not primary_results and expected_primary_plan_id:
        primary_results = [r for r in res_list if r.get('plan_id') == expected_primary_plan_id]
    expected_primary_result_id = primary_results[0]['result_id'] if len(primary_results) == 1 else None
    manifest_primary_result_id = manifest.get('primary_result_id')

    if len(primary_results) != 1:
        _add(
            file_name='results.json',
            field='primary_result_id',
            expected='unique primary result',
            actual=[r.get('result_id') for r in primary_results],
            plan_id=expected_primary_plan_id,
            message='results.json 中主结果不唯一或缺失',
        )
    else:
        pr_plan_id = primary_results[0].get('plan_id')
        if expected_primary_plan_id and pr_plan_id != expected_primary_plan_id:
            _add(
                file_name='results.json',
                field='primary_result_id',
                expected=expected_primary_plan_id,
                actual=pr_plan_id,
                plan_id=pr_plan_id,
                result_id=expected_primary_result_id,
                message=f'主结果 {expected_primary_result_id} 归属方案 {pr_plan_id}，与主方案 {expected_primary_plan_id} 不一致',
            )
        if manifest_primary_result_id != expected_primary_result_id:
            actual_entry = res_by_id.get(str(manifest_primary_result_id or ''))
            _add(
                file_name='manifest.json',
                field='primary_result_id',
                expected=expected_primary_result_id,
                actual=manifest_primary_result_id,
                plan_id=actual_entry.get('plan_id') if actual_entry else expected_primary_plan_id,
                result_id=str(manifest_primary_result_id or ''),
                message=(
                    f'manifest.primary_result_id ({manifest_primary_result_id}) 不属于主方案 {expected_primary_plan_id}，'
                    f'应为 {expected_primary_result_id}'
                ),
            )
        elif manifest_primary_result_id not in res_by_id:
            _add(
                file_name='manifest.json',
                field='primary_result_id',
                expected=expected_primary_result_id,
                actual=manifest_primary_result_id,
                plan_id=expected_primary_plan_id,
                result_id=str(manifest_primary_result_id or ''),
                message=f'manifest.primary_result_id ({manifest_primary_result_id}) 不存在于 results.json',
            )

    # 4. Cross-check calls.jsonl ownership for each result
    if calls_records:
        calls_by_id = {str(c.get('call_id') or ''): c for c in calls_records if c.get('call_id')}
        for r in res_list:
            cid = str(r.get('call_id') or '')
            pid = str(r.get('plan_id') or '')
            rid = str(r.get('result_id') or '')
            call_rec = calls_by_id.get(cid)
            if call_rec is None:
                _add(
                    file_name='calls.jsonl',
                    field='call_id',
                    expected=cid,
                    actual=None,
                    plan_id=pid,
                    call_id=cid,
                    tool_name=r.get('tool_name'),
                    result_id=rid,
                    message=f'calls.jsonl 缺少结果 {rid} 对应的调用记录 {cid}',
                )
            elif call_rec.get('plan_id') != pid:
                _add(
                    file_name='calls.jsonl',
                    field='plan_id',
                    expected=pid,
                    actual=call_rec.get('plan_id'),
                    plan_id=pid,
                    call_id=cid,
                    tool_name=r.get('tool_name'),
                    result_id=rid,
                    message=f'调用 {cid} 关联方案 {call_rec.get("plan_id")} 与结果 {rid} 方案 {pid} 不一致',
                )

    return mismatches, expected_primary_result_id


def _compute_sensitivity_summary_from_recomputed(
    *,
    results_list: list[dict],
    recomputed_by_rid: dict[str, dict],
    plan_id_by_rid: dict[str, str],
    expected_primary_rid: str | None,
) -> dict[str, Any]:
    """Rebuild sensitivity overlap summary purely from recomputed records, matching report.py."""
    if not expected_primary_rid or expected_primary_rid not in recomputed_by_rid:
        return {'exploratory_check_count': 0, 'overlapping_companies': []}

    primary_res = recomputed_by_rid[expected_primary_rid]
    primary_plan_id = plan_id_by_rid.get(expected_primary_rid)
    primary_recs = {r['code']: r for r in primary_res.get('records') or []}
    name_by_code: dict[str, str] = {r['code']: r['name'] for r in primary_res.get('records') or []}
    for res in recomputed_by_rid.values():
        for rec in res.get('records') or []:
            name_by_code[rec['code']] = rec['name']

    code_hits: dict[str, list[str]] = {}
    seen_extra_rids: set[str] = set()
    for res_entry in results_list:
        rid = str(res_entry.get('result_id') or '')
        if not rid or rid not in recomputed_by_rid:
            continue
        pid = plan_id_by_rid.get(rid)
        if rid == expected_primary_rid or (primary_plan_id and pid == primary_plan_id):
            continue
        if rid in seen_extra_rids:
            continue
        seen_extra_rids.add(rid)

        curr_recs = {r['code']: r for r in recomputed_by_rid[rid].get('records') or []}
        actual_removed = sorted(set(primary_recs) - set(curr_recs))
        actual_moved = [
            code
            for code in sorted(set(primary_recs) & set(curr_recs))
            if bool(primary_recs[code].get('observed')) != bool(curr_recs[code].get('observed'))
        ]
        involved_codes = sorted(set(actual_removed) | set(actual_moved))
        label = f'{pid} / {rid}'
        for code in involved_codes:
            code_hits.setdefault(code, []).append(label)

    overlapping = [
        {
            'code': code,
            'name': name_by_code.get(code, code),
            'check_count': len(refs),
            'checks': refs,
        }
        for code, refs in sorted(code_hits.items())
        if len(refs) >= 2
    ]
    return {
        'exploratory_check_count': len(seen_extra_rids),
        'overlapping_companies': overlapping,
    }


def _verify_evidence_against_recomputed(
    evidence_data: dict,
    *,
    snapshot_id: str,
    expected_primary_result_id: str | None,
    recomputed_by_rid: dict[str, dict],
    plan_id_by_rid: dict[str, str],
    call_id_by_rid: dict[str, str],
    tool_by_rid: dict[str, str],
    task_version_by_rid: dict[str, str] | None = None,
    plans_by_id: dict[str, dict] | None = None,
    results_list: list[dict] | None = None,
    manifest: dict | None = None,
    report_md: str = '',
) -> list[dict]:
    """Verify structured exploratory comparison evidence in evidence.json by full recomputation."""
    mismatches: list[dict] = []
    base_rid = str(evidence_data.get('base_result_id') or '')

    def _add(rid: str, field: str, expected: Any, actual: Any, message: str) -> None:
        mismatches.append(
            {
                'snapshot_id': snapshot_id,
                'plan_id': plan_id_by_rid.get(rid),
                'call_id': call_id_by_rid.get(rid),
                'tool_name': tool_by_rid.get(rid) or 'compare_results',
                'result_id': rid,
                'claim_id': None,
                'file': 'evidence.json',
                'field': field,
                'expected': expected,
                'actual': actual,
                'message': message,
            }
        )

    if not isinstance(evidence_data, dict):
        mismatches.append(
            {
                'snapshot_id': snapshot_id,
                'plan_id': None,
                'call_id': None,
                'tool_name': None,
                'result_id': None,
                'claim_id': None,
                'file': 'evidence.json',
                'field': 'type',
                'expected': 'object',
                'actual': 'null' if evidence_data is None else type(evidence_data).__name__,
                'message': 'evidence.json 顶层必须为 JSON 对象',
            }
        )
        return mismatches

    if expected_primary_result_id and base_rid != expected_primary_result_id:
        _add(base_rid, 'base_result_id', expected_primary_result_id, base_rid, 'evidence.json 主结果绑定不一致')
        return mismatches
    if not base_rid or base_rid not in recomputed_by_rid:
        _add(base_rid, 'base_result_id', sorted(recomputed_by_rid), base_rid, f'evidence.json 引用了不存在的主结果 {base_rid}')
        return mismatches

    expected_base_pid = plan_id_by_rid.get(base_rid)
    if expected_base_pid and evidence_data.get('base_plan_id') != expected_base_pid:
        _add(base_rid, 'base_plan_id', expected_base_pid, evidence_data.get('base_plan_id'), 'evidence.json 主方案绑定不一致')

    base_res = recomputed_by_rid[base_rid]
    base_tver = (task_version_by_rid or {}).get(base_rid)
    base_stats = _exact_stats_from_result(base_res, task_version=base_tver)
    base_bundle = {
        'result_id': base_rid,
        'unit': 'percentage_point' if base_stats['task'] == 'compare' else 'ratio',
        'summary': base_res,
    }
    base_recomp = {
        'canon_plan': _canonical_params_view(base_res.get('params'), task_version=base_tver),
        'exact_diff_pp': base_stats['exact_diff_pp'],
        'diff_pp': base_stats['diff_pp'],
    }

    raw_items = evidence_data.get('items')
    if not isinstance(raw_items, list):
        _add(
            base_rid,
            'items',
            'list',
            'null' if raw_items is None else type(raw_items).__name__,
            'evidence.json 缺少有效的 items 列表',
        )
        return mismatches

    seen_rids: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            _add(
                base_rid,
                'items',
                'object',
                'null' if item is None else type(item).__name__,
                'evidence.json.items 中的元素必须为 JSON 对象',
            )
            continue
        rid = str(item.get('result_id') or '')
        if not rid or rid not in recomputed_by_rid or rid == base_rid:
            _add(rid, 'result_id', sorted(r for r in recomputed_by_rid if r != base_rid), rid, f'证据条目引用了非法结果编号 {rid}')
            continue
        if rid in seen_rids:
            _add(rid, 'result_id', 'unique_result_id', rid, f'evidence.json 存在重复的结果编号 {rid}')
            continue
        seen_rids.add(rid)

        if item.get('base_result_id') != base_rid:
            _add(rid, 'base_result_id', base_rid, item.get('base_result_id'), f'结果 {rid} 的 base_result_id 与主结果不一致')
        if expected_base_pid and item.get('base_plan_id') != expected_base_pid:
            _add(rid, 'base_plan_id', expected_base_pid, item.get('base_plan_id'), f'结果 {rid} 的 base_plan_id 与主方案不一致')
        expected_item_pid = plan_id_by_rid.get(rid)
        if expected_item_pid and item.get('plan_id') != expected_item_pid:
            _add(rid, 'plan_id', expected_item_pid, item.get('plan_id'), f'结果 {rid} 的 plan_id ({item.get("plan_id")}) 与实际方案 ({expected_item_pid}) 不一致')

        wording_hits = _check_wording(item.get('program_note'))
        if wording_hits:
            _add(rid, 'statement_text', 'no_disallowed_wording', wording_hits, f'证据说明包含禁词: {wording_hits}')
            continue

        comp_res_obj = recomputed_by_rid[rid]
        comp_tver = (task_version_by_rid or {}).get(rid)
        comp_stats = _exact_stats_from_result(comp_res_obj, task_version=comp_tver)
        comp_bundle = {
            'result_id': rid,
            'unit': 'percentage_point' if comp_stats['task'] == 'compare' else 'ratio',
            'summary': comp_res_obj,
        }
        comp_recomp = {
            'canon_plan': _canonical_params_view(comp_res_obj.get('params'), task_version=comp_tver),
            'exact_diff_pp': comp_stats['exact_diff_pp'],
            'diff_pp': comp_stats['diff_pp'],
        }
        compared = compare_recomputed_bundles(base_bundle, base_recomp, comp_bundle, comp_recomp)
        groups = comp_res_obj.get('groups') or []
        empty_group = any(int(g.get('n') or 0) == 0 for g in groups[:2])
        req_excludes = item.get('requested_exclude_codes') or []
        exp_bucket, exp_fields = classify_comparison_evidence(
            compared,
            empty_group=empty_group,
            requested_exclude_codes=req_excludes,
        )

        if item.get('bucket') != exp_bucket:
            _add(rid, 'evidence_bucket', exp_bucket, item.get('bucket'), f'结果 {rid} 证据分类与重算不一致')
        if item.get('sensitivity_flag') != exp_fields.get('sensitivity_flag'):
            _add(rid, 'sensitivity_flag', exp_fields.get('sensitivity_flag'), item.get('sensitivity_flag'), f'结果 {rid} 敏感性标记与重算不一致')
        if bool(item.get('comparable')) != bool(exp_fields['comparable']):
            _add(rid, 'comparable', exp_fields['comparable'], item.get('comparable'), f'结果 {rid} 可比性判定与重算不一致')

        for df in ('direction_reversed', 'diff_disappeared', 'diff_emerged', 'both_zero', 'compare_direction', 'base_is_zero', 'compare_is_zero'):
            if item.get(df) != exp_fields.get(df):
                _add(rid, 'direction', exp_fields.get(df), item.get(df), f'结果 {rid} 方向状态字段 {df} 与重算不一致')
                break

        exp_b_exact = _fraction_str(compared.get('base_exact_diff_pp'))
        if item.get('base_exact_diff_pp') != exp_b_exact:
            _add(rid, 'base_exact_diff_pp', exp_b_exact, item.get('base_exact_diff_pp'), f'结果 {rid} 基准精确分数差值不一致')
        exp_b_diff = exp_fields.get('base_group_diff_pp')
        act_b_diff = item.get('base_group_diff_pp')
        if (exp_b_diff is None) != (act_b_diff is None) or (
            exp_b_diff is not None and abs(float(act_b_diff) - float(exp_b_diff)) > 1e-6
        ):
            _add(rid, 'base_group_diff_pp', exp_b_diff, act_b_diff, f'结果 {rid} 基准组间差与重算不一致')

        exp_c_diff = exp_fields.get('compare_group_diff_pp')
        act_c_diff = item.get('compare_group_diff_pp')
        if (exp_c_diff is None) != (act_c_diff is None) or (
            exp_c_diff is not None and abs(float(act_c_diff) - float(exp_c_diff)) > 1e-6
        ):
            _add(rid, 'group_diff_pp', exp_c_diff, act_c_diff, f'结果 {rid} 对照组间差与重算不一致')
        elif item.get('compare_exact_diff_pp') != _fraction_str(compared.get('compare_exact_diff_pp')):
            _add(rid, 'group_diff_pp', _fraction_str(compared.get('compare_exact_diff_pp')), item.get('compare_exact_diff_pp'), f'结果 {rid} 精确分数差值不一致')

        exp_chg = exp_fields.get('group_diff_change_pp')
        act_chg = item.get('group_diff_change_pp')
        if (exp_chg is None) != (act_chg is None) or (
            exp_chg is not None and abs(float(act_chg) - float(exp_chg)) > 1e-6
        ):
            _add(rid, 'group_diff_change_pp', exp_chg, act_chg, f'结果 {rid} 差值变化量不一致')

        if 'moved_companies' in item and item.get('moved_companies') != exp_fields.get('moved_companies'):
            _add(rid, 'moved_companies', exp_fields.get('moved_companies'), item.get('moved_companies'), f'结果 {rid} 换组名单与重算不一致')
        if 'removed_codes' in item and item.get('removed_codes') != exp_fields.get('removed_codes'):
            _add(rid, 'removed_codes', exp_fields.get('removed_codes'), item.get('removed_codes'), f'结果 {rid} 移除名单与重算不一致')

    expected_supp_rids = {
        r for r in recomputed_by_rid
        if r != base_rid and (expected_base_pid is None or plan_id_by_rid.get(r) != expected_base_pid)
    }
    missing_rids = sorted(expected_supp_rids - seen_rids)
    if missing_rids:
        _add(
            missing_rids[0],
            'items',
            sorted(expected_supp_rids),
            sorted(seen_rids),
            f"evidence.json 缺少补充结果记录: {', '.join(missing_rids)}",
        )

    has_sc_version = bool((manifest or {}).get('step_comparisons_version'))
    # 按导出时记录的对比格式版本重新生成，旧版导出包仍可核验。
    sc_version = str((manifest or {}).get('step_comparisons_version') or '') or None
    report_has_sc = bool(report_md and '追问步骤对比' in report_md)
    if has_sc_version or 'step_comparisons' in evidence_data or report_has_sc:
        expected_step_comparisons: list[dict] = []
        if plans_by_id is not None and results_list is not None:
            rid_by_pid: dict[str, str] = {}
            for res_entry in results_list:
                if isinstance(res_entry, dict) and res_entry.get('plan_id') and res_entry.get('result_id'):
                    rid_by_pid.setdefault(str(res_entry['plan_id']), str(res_entry['result_id']))
            for res_entry in results_list:
                if not isinstance(res_entry, dict):
                    continue
                t_rid = str(res_entry.get('result_id') or '')
                t_pid = str(res_entry.get('plan_id') or '')
                t_plan_rec = plans_by_id.get(t_pid)
                if not isinstance(t_plan_rec, dict):
                    continue
                if (t_plan_rec.get('assumptions') or {}).get('mode') == 'tool':
                    continue
                b_pid = t_plan_rec.get('parent_plan_id')
                if not b_pid:
                    continue
                b_plan_rec = plans_by_id.get(str(b_pid))
                b_rid = rid_by_pid.get(str(b_pid))
                if not isinstance(b_plan_rec, dict) or not b_rid:
                    continue
                if (b_plan_rec.get('assumptions') or {}).get('mode') == 'tool':
                    continue
                if b_rid not in recomputed_by_rid or t_rid not in recomputed_by_rid:
                    continue
                exp_sc = compare_steps(
                    {'plan': b_plan_rec.get('params') or {}, 'result': recomputed_by_rid[b_rid], 'e1': {'result_id': b_rid}},
                    {
                        'plan': t_plan_rec.get('params') or {},
                        'result': recomputed_by_rid[t_rid],
                        'diff': t_plan_rec.get('changes') or [],
                        'snapshot_id': snapshot_id,
                        'e1': {'result_id': t_rid},
                    },
                    version=sc_version,
                )
                if exp_sc is not None:
                    expected_step_comparisons.append(exp_sc)

        if expected_step_comparisons and 'step_comparisons' not in evidence_data:
            _add(
                base_rid,
                'step_comparisons',
                expected_step_comparisons,
                None,
                'evidence.json 缺少 step_comparisons',
            )
        elif 'step_comparisons' in evidence_data:
            step_cmps = evidence_data.get('step_comparisons')
            if not isinstance(step_cmps, list):
                _add(base_rid, 'step_comparisons', 'list', type(step_cmps).__name__, 'evidence.json step_comparisons 必须为列表')
            elif step_cmps != expected_step_comparisons:
                _add(
                    base_rid,
                    'step_comparisons',
                    expected_step_comparisons,
                    step_cmps,
                    'evidence.json step_comparisons 与按父子方案及重算结果独立生成的预期集合不一致',
                )

    return mismatches


def _verify_bundle_inventory_completeness(
    reader: _BundleReader,
    *,
    manifest: dict,
    snapshot_id: str,
    expected_primary_rid: str | None,
    recomputed_by_rid: dict[str, dict],
) -> list[dict]:
    """Ensure required files (per bundle_version / supplemental results) exist and are registered."""
    mismatches: list[dict] = []
    bundle_ver = str(manifest.get('bundle_version') or '')
    files_sha = manifest.get('files_sha256') or {}
    has_supplemental = any(r != expected_primary_rid for r in recomputed_by_rid)

    required_files: list[str] = []
    if bundle_ver == '0.2':
        required_files.extend(REQUIRED_BUNDLE_FILES_V02)
    elif has_supplemental:
        required_files.append('evidence.json')

    packaging = manifest.get('data_packaging') or {}
    for key in ('included_dataset_file', 'included_metadata_file'):
        val = packaging.get(key)
        if isinstance(val, str) and val.strip() and val not in required_files:
            required_files.append(val)

    for ch in manifest.get('charts') or []:
        for key in ('svg_file', 'table_file'):
            val = ch.get(key)
            if isinstance(val, str) and val.strip() and val not in required_files:
                required_files.append(val)

    for rel_path in required_files:
        if not reader.exists(rel_path):
            mismatches.append(
                {
                    'snapshot_id': snapshot_id,
                    'plan_id': None,
                    'call_id': None,
                    'tool_name': None,
                    'result_id': None,
                    'claim_id': None,
                    'file': rel_path,
                    'field': 'missing_file',
                    'expected': 'present',
                    'actual': 'missing',
                    'message': f'导出包缺少必需文件: {rel_path}',
                }
            )
        if rel_path not in files_sha:
            mismatches.append(
                {
                    'snapshot_id': snapshot_id,
                    'plan_id': None,
                    'call_id': None,
                    'tool_name': None,
                    'result_id': None,
                    'claim_id': None,
                    'file': rel_path,
                    'field': 'files_sha256',
                    'expected': 'registered in manifest.files_sha256',
                    'actual': 'missing',
                    'message': f'manifest.files_sha256 缺少必需文件登记: {rel_path}',
                }
            )
    return mismatches


def _verify_mandatory_checks_archive(
    *,
    reader: _BundleReader,
    manifest: dict,
    study_id: str,
    snapshot_id: str,
    plans_by_id: dict[str, dict],
    plan_id_by_rid: dict[str, str],
    recomputed_by_rid: dict[str, dict],
    provenance_data: dict | None,
) -> list[dict]:
    """Verify persisted mandatory_checks.json against recomputed primary & child results."""
    has_file = reader.exists('mandatory_checks.json')
    man_ver = manifest.get('mandatory_checks_version')
    if not has_file and man_ver is None:
        return []

    mismatches: list[dict] = []

    def _add(field: str, expected: Any, actual: Any, message: str, *, rid: str | None = None, pid: str | None = None) -> None:
        mismatches.append(
            {
                'snapshot_id': snapshot_id,
                'plan_id': pid,
                'call_id': None,
                'tool_name': 'mandatory_checks',
                'result_id': rid,
                'claim_id': None,
                'file': 'mandatory_checks.json',
                'field': field,
                'expected': expected,
                'actual': actual,
                'message': message,
            }
        )

    if not has_file:
        _add('mandatory_checks.json', 'present', 'missing', 'manifest 声明了必跑检查版本但缺少 mandatory_checks.json')
        return mismatches

    try:
        mc_data = reader.read_json('mandatory_checks.json')
    except Exception as exc:
        _add('json', 'valid json object', str(exc), f'mandatory_checks.json 解析失败: {exc}')
        return mismatches

    if not isinstance(mc_data, dict):
        _add('type', 'object', type(mc_data).__name__, 'mandatory_checks.json 顶层必须为对象')
        return mismatches

    if mc_data.get('checks_version') != 'a4-mandatory-v1':
        _add('checks_version', 'a4-mandatory-v1', mc_data.get('checks_version'), 'mandatory_checks.json 版本不受支持')
    if man_ver is not None and mc_data.get('checks_version') != man_ver:
        _add('checks_version', man_ver, mc_data.get('checks_version'), 'mandatory_checks.json 版本与 manifest 不一致')
    if mc_data.get('study_id') != study_id:
        _add('study_id', study_id, mc_data.get('study_id'), 'mandatory_checks.json study_id 不一致')
    if mc_data.get('snapshot_id') != snapshot_id:
        _add('snapshot_id', snapshot_id, mc_data.get('snapshot_id'), 'mandatory_checks.json snapshot_id 不一致')

    runs = mc_data.get('runs')
    if not isinstance(runs, list) or not runs:
        _add('runs', 'non-empty list', runs, 'mandatory_checks.json 缺少 runs 列表')
        return mismatches

    for r_idx, run in enumerate(runs):
        if not isinstance(run, dict):
            _add(f'runs[{r_idx}]', 'object', type(run).__name__, 'mandatory_checks run 必须为对象')
            continue
        p_rid = str(run.get('primary_result_id') or '')
        p_pid = str(run.get('primary_plan_id') or '')
        task_id = str(run.get('task_id') or '')
        if p_rid not in recomputed_by_rid:
            _add(f'runs[{r_idx}].primary_result_id', 'known result_id', p_rid, f'必跑检查引用的主结果 {p_rid} 不在重算结果中', rid=p_rid, pid=p_pid)
            continue
        if p_pid not in plans_by_id:
            _add(f'runs[{r_idx}].primary_plan_id', 'known plan_id', p_pid, f'必跑检查引用的主方案 {p_pid} 不在 plans.json 中', rid=p_rid, pid=p_pid)
            continue

        exp_primary = recomputed_by_rid[p_rid]
        p_plan_rec = plans_by_id[p_pid]
        p_plan = p_plan_rec.get('params') or {}
        p_task_ver = p_plan_rec.get('task_version') or (p_plan_rec.get('assumptions') or {}).get('task_version')
        if str(p_plan.get('task') or '') != task_id:
            _add(f'runs[{r_idx}].task_id', p_plan.get('task'), task_id, '必跑检查 task_id 与主方案不一致', rid=p_rid, pid=p_pid)

        checks = run.get('checks')
        if not isinstance(checks, list):
            _add(f'runs[{r_idx}].checks', 'list', checks, '必跑检查缺少 checks 列表', rid=p_rid, pid=p_pid)
            continue

        # Validate each check item structure and status enum
        for c_idx, chk in enumerate(checks):
            if not isinstance(chk, dict):
                _add(f'runs[{r_idx}].checks[{c_idx}]', 'object', type(chk).__name__, '必跑检查条目必须为对象', rid=p_rid, pid=p_pid)
                continue
            c_status = chk.get('status')
            if c_status not in VALID_CHECK_STATUSES:
                _add(
                    f'runs[{r_idx}].checks[{c_idx}].status',
                    sorted(VALID_CHECK_STATUSES),
                    c_status,
                    f'必跑检查状态 {c_status!r} 非法',
                    rid=p_rid,
                    pid=p_pid,
                )

        cnt_sum = 0
        for cnt_k, st_v in (('completed_count', 'completed'), ('skipped_count', 'skipped'), ('failed_count', 'failed')):
            actual_cnt = sum(1 for c in checks if isinstance(c, dict) and c.get('status') == st_v)
            val = run.get(cnt_k)
            if val != actual_cnt:
                _add(f'runs[{r_idx}].{cnt_k}', actual_cnt, val, f'必跑检查 {cnt_k} 与明细状态计数不一致', rid=p_rid, pid=p_pid)
            if isinstance(val, int):
                cnt_sum += val
        if cnt_sum != len(checks):
            _add(f'runs[{r_idx}].counts_sum', len(checks), cnt_sum, '必跑检查分类计数之和与 checks 条数不一致', rid=p_rid, pid=p_pid)

        expected_specs_list = build_expected_mandatory_specs(p_plan, exp_primary)
        expected_specs = {sp['check_id']: sp for sp in expected_specs_list}
        actual_cids = [str(c.get('check_id') or '') for c in checks if isinstance(c, dict)]
        if expected_specs and Counter(actual_cids) != Counter(expected_specs.keys()):
            _add(
                f'runs[{r_idx}].checks',
                sorted(expected_specs.keys()),
                actual_cids,
                f'任务 {task_id} 必跑检查清单不完整、存在重复或包含未知项',
                rid=p_rid,
                pid=p_pid,
            )

        for c_idx, chk in enumerate(checks):
            if not isinstance(chk, dict):
                continue
            cid = str(chk.get('check_id') or '')
            spec = expected_specs.get(cid)
            c_status = chk.get('status')
            c_pid = chk.get('plan_id')
            c_rid = chk.get('result_id')
            c_det = chk.get('details') if isinstance(chk.get('details'), dict) else {}
            if chk.get('ref_result_id') != p_rid:
                _add(f'runs[{r_idx}].checks[{c_idx}].ref_result_id', p_rid, chk.get('ref_result_id'), f'{cid} ref_result_id 与主结果不一致', rid=p_rid, pid=p_pid)

            if spec is not None and chk.get('check_type') != spec['check_type']:
                _add(f'runs[{r_idx}].checks[{c_idx}].check_type', spec['check_type'], chk.get('check_type'), f'{cid} check_type 与预期不一致', rid=p_rid, pid=p_pid)

            # Verify deterministic skip rules & budget-exhausted reasons
            if spec is not None:
                det_skip = spec.get('deterministic_skip')
                if det_skip is not None:
                    exp_rcode, exp_reason = det_skip
                    if c_status != 'skipped':
                        _add(f'runs[{r_idx}].checks[{c_idx}].status', 'skipped', c_status, f'{cid} 应为跳过状态（{exp_rcode}）', rid=p_rid, pid=p_pid)
                    if str(chk.get('reason') or '') != exp_reason:
                        _add(f'runs[{r_idx}].checks[{c_idx}].reason', exp_reason, chk.get('reason'), f'{cid} 跳过原因与确定性规则不一致', rid=p_rid, pid=p_pid)
                    if 'reason_code' in chk and chk.get('reason_code') != exp_rcode:
                        _add(f'runs[{r_idx}].checks[{c_idx}].reason_code', exp_rcode, chk.get('reason_code'), f'{cid} reason_code 与预期不一致', rid=p_rid, pid=p_pid)
                elif c_status == 'skipped':
                    exp_budget_reason = spec.get('budget_skip_reason') or ''
                    if not exp_budget_reason or str(chk.get('reason') or '') != exp_budget_reason:
                        _add(
                            f'runs[{r_idx}].checks[{c_idx}].reason',
                            exp_budget_reason or 'not skipped',
                            chk.get('reason'),
                            f'{cid} 跳过原因与预期不一致',
                            rid=p_rid,
                            pid=p_pid,
                        )
                    if 'reason_code' in chk and chk.get('reason_code') != 'budget_exhausted':
                        _add(f'runs[{r_idx}].checks[{c_idx}].reason_code', 'budget_exhausted', chk.get('reason_code'), f'{cid} 预算跳过 reason_code 应为 budget_exhausted', rid=p_rid, pid=p_pid)
            elif c_status == 'skipped' and not str(chk.get('reason') or '').strip():
                _add(f'runs[{r_idx}].checks[{c_idx}].reason', 'non-empty reason', chk.get('reason'), f'跳过的必跑检查 {cid} 缺少跳过原因', rid=p_rid, pid=p_pid)

            if c_status == 'completed':
                if not c_rid or str(c_rid) not in recomputed_by_rid:
                    _add(f'runs[{r_idx}].checks[{c_idx}].result_id', 'existing result_id', c_rid, f'已完成的必跑检查 {cid} 缺少有效输出 result_id', rid=p_rid, pid=p_pid)
                    continue
                exp_child = recomputed_by_rid[str(c_rid)]
                if spec is not None:
                    if spec.get('same_as_primary'):
                        if c_pid != p_pid or str(c_rid) != p_rid:
                            _add(
                                f'runs[{r_idx}].checks[{c_idx}].result_id',
                                {'plan_id': p_pid, 'result_id': p_rid},
                                {'plan_id': c_pid, 'result_id': c_rid},
                                f'{cid} 应直接绑定主方案与主结果',
                                rid=p_rid,
                                pid=p_pid,
                            )
                    else:
                        c_pid_str = str(c_pid or '')
                        if c_pid_str not in plans_by_id:
                            _add(f'runs[{r_idx}].checks[{c_idx}].plan_id', 'known plan_id', c_pid, f'{cid} plan_id 不在 plans.json 中', rid=str(c_rid), pid=p_pid)
                        else:
                            if plan_id_by_rid.get(str(c_rid)) != c_pid_str:
                                _add(f'runs[{r_idx}].checks[{c_idx}].plan_id', plan_id_by_rid.get(str(c_rid)), c_pid_str, f'{cid} plan_id 与结果 {c_rid} 所属方案不一致', rid=str(c_rid), pid=c_pid_str)
                            child_plan_rec = plans_by_id[c_pid_str]
                            if child_plan_rec.get('parent_plan_id') != p_pid:
                                _add(f'runs[{r_idx}].checks[{c_idx}].parent_plan_id', p_pid, child_plan_rec.get('parent_plan_id'), f'{cid} 子方案 parent_plan_id 与主方案不一致', rid=str(c_rid), pid=c_pid_str)
                            c_tver = child_plan_rec.get('task_version') or p_task_ver
                            exp_alt_view = _canonical_params_view(spec.get('expected_alt_plan'), task_version=str(c_tver) if c_tver else None)
                            act_alt_view = _canonical_params_view(child_plan_rec.get('params'), task_version=str(c_tver) if c_tver else None)
                            if act_alt_view != exp_alt_view:
                                _add(f'runs[{r_idx}].checks[{c_idx}].plan_params', exp_alt_view, act_alt_view, f'{cid} 子方案参数与预期扰动方案不一致', rid=str(c_rid), pid=c_pid_str)
                            act_excl = sorted(str(x) for x in ((child_plan_rec.get('assumptions') or {}).get('exclude_codes') or []))
                            exp_excl = sorted(str(x) for x in (spec.get('expected_exclude_codes') or []))
                            if act_excl != exp_excl:
                                _add(f'runs[{r_idx}].checks[{c_idx}].exclude_codes', exp_excl, act_excl, f'{cid} exclude_codes 与预期不一致', rid=str(c_rid), pid=c_pid_str)
            else:
                exp_child = None

            if cid == 'company_lookup_completeness' and c_status == 'completed':
                recs = exp_primary.get('records') or []
                metrics_objs = [r.get('metrics') for r in recs if isinstance(r, dict) and isinstance(r.get('metrics'), dict)]
                if metrics_objs:
                    tot = sum(len(m.get('series') or []) for mo in metrics_objs for m in mo.values() if isinstance(m, dict))
                    avail = sum(1 for mo in metrics_objs for m in mo.values() if isinstance(m, dict) for pt in (m.get('series') or []) if isinstance(pt, dict) and pt.get('available'))
                    miss = tot - avail
                    for k_cell, v_cell in (('total_cells', tot), ('available_cells', avail), ('missing_cells', miss)):
                        if c_det.get(k_cell) != v_cell:
                            _add(f'runs[{r_idx}].checks[{c_idx}].details.{k_cell}', v_cell, c_det.get(k_cell), f'单公司完整性 {k_cell} 与重算不一致', rid=p_rid, pid=p_pid)

            elif cid == 'company_lookup_provenance_audit' and c_status == 'completed':
                companies_prov = provenance_data.get('companies') if isinstance(provenance_data, dict) else None
                per_company_det = c_det.get('per_company') if isinstance(c_det.get('per_company'), dict) else None
                if per_company_det is not None:
                    # G2-12：多家公司对比——逐家核对
                    audit_targets = [(str(cc), per_company_det.get(str(cc)) or {}, str(cc)) for cc in (c_det.get('company_codes') or [])]
                    exp_codes = [str(r.get('code')) for r in (exp_primary.get('records') or []) if isinstance(r, dict)]
                    if [t[0] for t in audit_targets] != exp_codes:
                        _add(f'runs[{r_idx}].checks[{c_idx}].details.company_codes', exp_codes, c_det.get('company_codes'),
                             '多公司来源核验的公司清单与重算结果不一致', rid=p_rid, pid=p_pid)
                else:
                    comp_code = str(p_plan.get('company_code') or ((exp_primary.get('groups') or [{}])[0]).get('company_code') or '').strip()
                    audit_targets = [(comp_code, c_det, None)]
                for comp_code, det_i, code_arg in audit_targets:
                    comp_prov_entry = companies_prov.get(comp_code) if isinstance(companies_prov, dict) else None
                    field_prov_rows = comp_prov_entry.get('field_provenance') if isinstance(comp_prov_entry, dict) else None
                    if not isinstance(field_prov_rows, list):
                        _add(
                            f'runs[{r_idx}].checks[{c_idx}].details.sources',
                            'provenance.json field_provenance list',
                            None,
                            f'缺少 provenance.json 中 {comp_code} 的字段出处证据，无法核验来源清单',
                            rid=p_rid,
                            pid=p_pid,
                        )
                        continue
                    exp_prov = summarize_company_provenance(p_plan, exp_primary, field_prov_rows, code=code_arg)
                    for pk in ('sources', 'total_provenance_rows', 'verify_status_counts', 'api_missing_count', 'requested_field_sources', 'company_coverage'):
                        if det_i.get(pk) != exp_prov.get(pk):
                            _add(
                                f'runs[{r_idx}].checks[{c_idx}].details.{pk}',
                                exp_prov.get(pk),
                                det_i.get(pk),
                                f'公司 {comp_code} 来源核验 {pk} 与包内 provenance.json 不一致',
                                rid=p_rid,
                                pid=p_pid,
                            )

            elif cid == 'peer_compare_trim_extremes':
                p_recs = exp_primary.get('records') or []
                p_g0 = (exp_primary.get('groups') or [{}])[0]
                if len(p_recs) >= 3 and p_g0.get('target_available') and c_status == 'completed' and exp_child is not None:
                    cg0 = (exp_child.get('groups') or [{}])[0]
                    for dk, ek in (('trimmed_n', 'n'), ('trimmed_rank', 'rank'), ('trimmed_percentile_fraction', 'percentile_fraction')):
                        if c_det.get(dk) != cg0.get(ek):
                            _add(f'runs[{r_idx}].checks[{c_idx}].details.{dk}', cg0.get(ek), c_det.get(dk), f'去极值检查 {dk} 与重算不一致', rid=str(c_rid), pid=p_pid)

            elif cid.startswith('screen_cond_') and c_status == 'completed' and exp_child is not None:
                if spec is not None:
                    for sk in ('condition_index', 'metric', 'op', 'direction', 'new_threshold'):
                        if c_det.get(sk) != spec.get(sk):
                            _add(f'runs[{r_idx}].checks[{c_idx}].details.{sk}', spec.get(sk), c_det.get(sk), f'{cid} {sk} 与预期不一致', rid=str(c_rid), pid=p_pid)
                base_set = {str(r['code']) for r in (exp_primary.get('records') or []) if r.get('observed')}
                new_set = {str(r['code']) for r in (exp_child.get('records') or []) if r.get('observed')}
                if sorted(c_det.get('added_codes') or []) != sorted(new_set - base_set):
                    _add(f'runs[{r_idx}].checks[{c_idx}].details.added_codes', sorted(new_set - base_set), c_det.get('added_codes'), f'{cid} added_codes 与重算不一致', rid=str(c_rid), pid=p_pid)
                if sorted(c_det.get('removed_codes') or []) != sorted(base_set - new_set):
                    _add(f'runs[{r_idx}].checks[{c_idx}].details.removed_codes', sorted(base_set - new_set), c_det.get('removed_codes'), f'{cid} removed_codes 与重算不一致', rid=str(c_rid), pid=p_pid)

            elif cid == 'dupont_identity_check' and c_status == 'completed':
                rec0 = (exp_primary.get('records') or [{}])[0]
                if c_det.get('identity_exact') != bool(rec0.get('identity_exact')):
                    _add(f'runs[{r_idx}].checks[{c_idx}].details.identity_exact', bool(rec0.get('identity_exact')), c_det.get('identity_exact'), '杜邦恒等式检查结果与重算不一致', rid=p_rid, pid=p_pid)

            elif cid == 'dupont_reverse_order_sensitivity' and c_status == 'completed' and exp_child is not None:
                if spec is not None:
                    for sk in ('forward_order', 'reverse_order'):
                        if c_det.get(sk) != spec.get(sk):
                            _add(f'runs[{r_idx}].checks[{c_idx}].details.{sk}', spec.get(sk), c_det.get(sk), f'{cid} {sk} 与预期不一致', rid=str(c_rid), pid=p_pid)
                fwd_r = (exp_primary.get('records') or [{}])[0]
                rev_r = (exp_child.get('records') or [{}])[0]
                exp_sens = set(fwd_r.get('dominant_factors') or []) != set(rev_r.get('dominant_factors') or [])
                if c_det.get('order_sensitive') != exp_sens:
                    _add(f'runs[{r_idx}].checks[{c_idx}].details.order_sensitive', exp_sens, c_det.get('order_sensitive'), '杜邦逆序敏感性结论与重算不一致', rid=str(c_rid), pid=p_pid)

            elif cid.startswith('compare_threshold_ge_') and c_status == 'completed' and exp_child is not None:
                if spec is not None and c_det.get('threshold_pp') != spec.get('threshold_pp'):
                    _add(f'runs[{r_idx}].checks[{c_idx}].details.threshold_pp', spec.get('threshold_pp'), c_det.get('threshold_pp'), f'{cid} threshold_pp 与预期不一致', rid=str(c_rid), pid=p_pid)
                cg = exp_child.get('groups') or []
                exp_emp = len(cg) < 2 or any((g.get('n') or 0) == 0 for g in cg[:2])
                if c_det.get('empty_group') != exp_emp:
                    _add(f'runs[{r_idx}].checks[{c_idx}].details.empty_group', exp_emp, c_det.get('empty_group'), f'{cid} empty_group 与重算不一致', rid=str(c_rid), pid=p_pid)
                if not exp_emp and len(cg) >= 2 and cg[0].get('rate_fraction') is not None and cg[1].get('rate_fraction') is not None:
                    exp_diff_pp = float((Fraction(str(cg[0]['rate_fraction'])) - Fraction(str(cg[1]['rate_fraction']))) * 100)
                    act_diff_pp = c_det.get('group_diff_pp')
                    if act_diff_pp is None or abs(float(act_diff_pp) - exp_diff_pp) > 0.011:
                        _add(f'runs[{r_idx}].checks[{c_idx}].details.group_diff_pp', round(exp_diff_pp, 2), act_diff_pp, f'{cid} group_diff_pp 与重算不一致', rid=str(c_rid), pid=p_pid)

    return mismatches


def verify_bundle(bundle_path: Path | str, *, csv_path: Path | str | None = None,
                  meta_path: Path | str | None = None) -> dict:
    """Offline recompute and verify an entire R1 bundle (directory or .zip), pinpointing any tampering."""
    bp = Path(bundle_path)
    if bp.is_dir() and (bp / 'missing_inputs.json').is_file():
        return {'ok': False, 'replay_status': 'missing_inputs', 'results_checked': 0,
                'mismatches': [{'field': 'missing_inputs', 'message': '缺少授权输入，未完成复算。'}]}
    if bp.is_file() and zipfile.is_zipfile(bp):
        with zipfile.ZipFile(bp) as _zf:
            is_research = bool({'research.json', 'missing_inputs.json'} & set(_zf.namelist()))
        if is_research:
            # G1-D 研究记录导出包：按操作程序复算
            from .research_store import verify_research_bundle

            return verify_research_bundle(bp)
    with _BundleReader(Path(bundle_path)) as reader:
        manifest = reader.read_json('manifest.json')
        plans_data = reader.read_json('plans.json')
        results_data = reader.read_json('results.json')
        claims_data = reader.read_json('claims.json')
        for fname, obj in (
            ('manifest.json', manifest),
            ('plans.json', plans_data),
            ('results.json', results_data),
            ('claims.json', claims_data),
        ):
            if not isinstance(obj, dict):
                mm = {
                    'snapshot_id': manifest.get('snapshot_id') if isinstance(manifest, dict) else '',
                    'plan_id': None,
                    'call_id': None,
                    'tool_name': None,
                    'result_id': None,
                    'claim_id': None,
                    'file': fname,
                    'field': 'type',
                    'expected': 'object',
                    'actual': 'null' if obj is None else type(obj).__name__,
                    'message': f'{fname} 顶层必须为 JSON 对象',
                }
                return {
                    'ok': False,
                    'mode': 'r1_bundle',
                    'study_id': manifest.get('study_id') if isinstance(manifest, dict) else '',
                    'snapshot_id': manifest.get('snapshot_id') if isinstance(manifest, dict) else '',
                    'first_mismatch': mm,
                    'mismatches': [mm],
                    'manifest_hash_mismatches': [],
                }

        members_csv_text = reader.read_bytes('members.csv').decode('utf-8')
        semantic_mismatches: list[dict] = []
        hash_mismatches: list[dict] = []
        calls_records: list[dict] = []
        if reader.exists('calls.jsonl'):
            for line in reader.read_bytes('calls.jsonl').decode('utf-8').splitlines():
                if line.strip():
                    parsed_call = json.loads(line)
                    if not isinstance(parsed_call, dict):
                        semantic_mismatches.append(
                            {
                                'snapshot_id': str(manifest.get('snapshot_id') or ''),
                                'plan_id': None,
                                'call_id': None,
                                'tool_name': None,
                                'result_id': None,
                                'claim_id': None,
                                'file': 'calls.jsonl',
                                'field': 'type',
                                'expected': 'object',
                                'actual': 'null' if parsed_call is None else type(parsed_call).__name__,
                                'message': 'calls.jsonl 每行必须为 JSON 对象',
                            }
                        )
                    else:
                        calls_records.append(parsed_call)

        provenance_exists = reader.exists('provenance.json')
        provenance_raw = reader.read_json('provenance.json') if provenance_exists else None
        provenance_data: dict | None = provenance_raw if isinstance(provenance_raw, dict) else None

        evidence_exists = reader.exists('evidence.json')
        evidence_raw = reader.read_json('evidence.json') if evidence_exists else None
        evidence_data: dict | None = evidence_raw if isinstance(evidence_raw, dict) else None

        snapshot_id = str(manifest.get('snapshot_id') or '')
        study_id = str(manifest.get('study_id') or '')
        expected_dataset_sha = str(manifest.get('dataset_sha256') or '')

        if provenance_exists and not isinstance(provenance_raw, dict):
            semantic_mismatches.append(
                {
                    'snapshot_id': snapshot_id,
                    'plan_id': None,
                    'call_id': None,
                    'tool_name': None,
                    'result_id': None,
                    'claim_id': None,
                    'file': 'provenance.json',
                    'field': 'type',
                    'expected': 'object',
                    'actual': 'null' if provenance_raw is None else type(provenance_raw).__name__,
                    'message': 'provenance.json 顶层必须为 JSON 对象',
                }
            )
        if evidence_exists and not isinstance(evidence_raw, dict):
            semantic_mismatches.append(
                {
                    'snapshot_id': snapshot_id,
                    'plan_id': None,
                    'call_id': None,
                    'tool_name': None,
                    'result_id': None,
                    'claim_id': None,
                    'file': 'evidence.json',
                    'field': 'type',
                    'expected': 'object',
                    'actual': 'null' if evidence_raw is None else type(evidence_raw).__name__,
                    'message': 'evidence.json 顶层必须为 JSON 对象',
                }
            )

        csv_blob = _resolve_bundle_csv(reader, manifest, csv_path)
        bundle_meta = _resolve_bundle_meta(reader, manifest, meta_path)
        actual_csv_sha = _sha256_bytes(csv_blob)

        if actual_csv_sha != expected_dataset_sha:
            semantic_mismatches.append(
                {
                    'snapshot_id': snapshot_id,
                    'plan_id': None,
                    'call_id': None,
                    'tool_name': None,
                    'result_id': None,
                    'claim_id': None,
                    'file': 'manifest.json',
                    'field': 'dataset_sha256',
                    'expected': expected_dataset_sha,
                    'actual': actual_csv_sha,
                    'message': '输入原始 CSV 的 SHA-256 与研究快照声明不一致，请确认是否使用了正确的数据文件',
                }
            )
            return {
                'ok': False,
                'mode': 'r1_bundle',
                'study_id': study_id,
                'snapshot_id': snapshot_id,
                'first_mismatch': semantic_mismatches[0],
                'mismatches': semantic_mismatches,
                'manifest_hash_mismatches': [],
            }

        # Verify manifest <-> plans <-> results <-> calls <-> provenance <-> evidence cross-bindings
        binding_mismatches, expected_primary_rid = _verify_manifest_and_cross_bindings(
            manifest=manifest,
            plans_data=plans_data,
            results_data=results_data,
            claims_data=claims_data,
            calls_records=calls_records,
            provenance_data=provenance_data,
            evidence_data=evidence_data,
        )
        semantic_mismatches.extend(binding_mismatches)

        plans_by_id = {
            p['plan_id']: p
            for p in (plans_data.get('plans') or [])
            if isinstance(p, dict) and 'plan_id' in p
        }
        members_rows = list(csv.DictReader(io.StringIO(members_csv_text)))

        recomputed_by_rid: dict[str, dict] = {}
        plan_id_by_rid: dict[str, str] = {}
        call_id_by_rid: dict[str, str] = {}
        tool_by_rid: dict[str, str] = {}
        task_version_by_rid: dict[str, str] = {}
        manifest_task_versions = manifest.get('task_versions') if isinstance(manifest.get('task_versions'), dict) else {}
        calls_by_id = {
            str(cr.get('call_id') or ''): cr
            for cr in calls_records
            if isinstance(cr, dict) and cr.get('call_id')
        }
        checked_plan_ids_for_task: dict[str, str] = {}

        for res_entry in results_data.get('results') or []:
            rid = str(res_entry.get('result_id') or '')
            pid = str(res_entry.get('plan_id') or '')
            cid = str(res_entry.get('call_id') or '')
            tname = str(res_entry.get('tool_name') or 'group_compare')
            res_obj = res_entry.get('result') or {}
            plan_rec = plans_by_id.get(pid)
            if plan_rec is None:
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': pid,
                        'call_id': cid,
                        'tool_name': tname,
                        'result_id': rid,
                        'claim_id': None,
                        'file': 'plans.json',
                        'field': 'plan_id',
                        'expected': pid,
                        'actual': None,
                        'message': f'plans.json 缺少结果 {rid} 对应的方案 {pid}',
                    }
                )
                continue

            plan_params = plan_rec.get('params') or {}
            plan_assumptions = plan_rec.get('assumptions') or {}
            task_id = str(plan_params.get('task') or res_entry.get('task_id') or plan_rec.get('task_id') or 'compare')
            call_rec = calls_by_id.get(cid)

            plan_top_raw = plan_rec.get('task_version')
            plan_assump_raw = plan_assumptions.get('task_version')
            plan_top_ver = str(plan_top_raw).strip() if plan_top_raw is not None else None
            plan_assump_ver = str(plan_assump_raw).strip() if plan_assump_raw is not None else None
            if plan_top_ver is not None and plan_assump_ver is not None and plan_top_ver != plan_assump_ver:
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': pid,
                        'call_id': cid,
                        'tool_name': tname,
                        'result_id': rid,
                        'claim_id': None,
                        'file': 'plans.json',
                        'field': 'task_version',
                        'expected': plan_assump_ver,
                        'actual': plan_top_ver,
                        'message': f'plans.json 中方案 {pid} 的 task_version ({plan_top_ver}) 与 assumptions.task_version ({plan_assump_ver}) 冲突',
                    }
                )
                continue

            plan_tver = plan_top_ver if plan_top_ver is not None else plan_assump_ver
            res_raw = res_entry.get('task_version')
            res_tver = str(res_raw).strip() if res_raw is not None else None
            call_raw = call_rec.get('task_version') if isinstance(call_rec, dict) else None
            call_tver = str(call_raw).strip() if call_raw is not None else None
            man_raw = manifest_task_versions.get(task_id)
            man_tver = str(man_raw).strip() if man_raw is not None else None

            declared_sources: list[tuple[str, str]] = []
            if plan_tver is not None:
                declared_sources.append(('plans.json', plan_tver))
            if res_tver is not None:
                declared_sources.append(('results.json', res_tver))
            if call_tver is not None:
                declared_sources.append(('calls.jsonl', call_tver))
            if man_tver is not None:
                declared_sources.append(('manifest.json', man_tver))

            distinct_declared = {v for _, v in declared_sources}
            if len(distinct_declared) > 1 or (
                not any(src != 'manifest.json' for src, _ in declared_sources)
                and man_tver is not None
                and task_id in LEGACY_DEFAULT_TASK_VERSIONS
                and man_tver != LEGACY_DEFAULT_TASK_VERSIONS[task_id]
            ):
                if len(distinct_declared) == 1 and man_tver is not None and task_id in LEGACY_DEFAULT_TASK_VERSIONS:
                    expected_ver = LEGACY_DEFAULT_TASK_VERSIONS[task_id]
                else:
                    ver_counts: dict[str, int] = {}
                    for _, dv in declared_sources:
                        ver_counts[dv] = ver_counts.get(dv, 0) + 1
                    expected_ver = max(
                        ver_counts,
                        key=lambda dv: (ver_counts[dv], dv == plan_tver, dv == res_tver, dv == call_tver),
                    )
                for src_file, src_ver in declared_sources:
                    if src_ver != expected_ver:
                        semantic_mismatches.append(
                            {
                                'snapshot_id': snapshot_id,
                                'plan_id': pid,
                                'call_id': cid,
                                'tool_name': tname,
                                'result_id': rid,
                                'claim_id': None,
                                'file': src_file,
                                'field': 'task_version',
                                'expected': expected_ver,
                                'actual': src_ver,
                                'message': f'{src_file} 中 {rid} 的任务版本 ({src_ver}) 与一致版本 ({expected_ver}) 冲突',
                            }
                        )
                continue

            resolved_ver = res_tver or plan_tver or call_tver or man_tver
            if not resolved_ver:
                if task_id in LEGACY_DEFAULT_TASK_VERSIONS:
                    resolved_ver = LEGACY_DEFAULT_TASK_VERSIONS[task_id]
                else:
                    semantic_mismatches.append(
                        {
                            'snapshot_id': snapshot_id,
                            'plan_id': pid,
                            'call_id': cid,
                            'tool_name': tname,
                            'result_id': rid,
                            'claim_id': None,
                            'file': 'results.json',
                            'field': 'task_version',
                            'expected': 'explicit task_version',
                            'actual': None,
                            'message': f'结果 {rid}（任务 {task_id}）缺少任务版本 task_version，且非受支持的历史约定任务',
                        }
                    )
                    continue

            prev_tid_ver = checked_plan_ids_for_task.get(task_id)
            if prev_tid_ver is not None and prev_tid_ver != str(resolved_ver):
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': pid,
                        'call_id': cid,
                        'tool_name': tname,
                        'result_id': rid,
                        'claim_id': None,
                        'file': 'results.json',
                        'field': 'task_version',
                        'expected': prev_tid_ver,
                        'actual': str(resolved_ver),
                        'message': f'研究内同任务 {task_id} 存在版本冲突: {prev_tid_ver} vs {resolved_ver}',
                    }
                )
                continue
            checked_plan_ids_for_task[task_id] = str(resolved_ver)

            try:
                versioned_plugin = get_task(task_id, version=str(resolved_ver))
            except KeyError:
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': pid,
                        'call_id': cid,
                        'tool_name': tname,
                        'result_id': rid,
                        'claim_id': None,
                        'file': 'results.json',
                        'field': 'task_version',
                        'expected': list_task_versions(task_id),
                        'actual': f'{task_id}@{resolved_ver}',
                        'message': f'不支持或未注册的任务版本 {task_id}@{resolved_ver}，禁止静默套用其他版本重算',
                    }
                )
                continue

            if _canonical_params_view(plan_params, task_version=str(resolved_ver)) != _canonical_params_view(res_obj.get('params'), task_version=str(resolved_ver)):
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': pid,
                        'call_id': cid,
                        'tool_name': tname,
                        'result_id': rid,
                        'claim_id': None,
                        'file': 'results.json',
                        'field': 'plan_params',
                        'expected': _canonical_params_view(plan_params, task_version=str(resolved_ver)),
                        'actual': _canonical_params_view(res_obj.get('params'), task_version=str(resolved_ver)),
                        'message': f'results.json 中 {rid} 的方案参数与 plans.json 不一致',
                    }
                )
                continue

            exclude_codes = (plan_rec.get('assumptions') or {}).get('exclude_codes') or res_entry.get('exclude_codes') or []
            ex_set = {str(c).strip() for c in exclude_codes if str(c).strip()}
            exp_res = versioned_plugin.recompute_from_csv(csv_blob, plan_params, exclude_codes=ex_set, metadata=bundle_meta)
            recomputed_by_rid[rid] = exp_res
            plan_id_by_rid[rid] = pid
            call_id_by_rid[rid] = cid
            tool_by_rid[rid] = tname
            task_version_by_rid[rid] = str(resolved_ver)

            semantic_mismatches.extend(
                _compare_single_result_dicts(
                    res_obj,
                    exp_res,
                    snapshot_id=snapshot_id,
                    plan_id=pid,
                    call_id=cid,
                    tool_name=tname,
                    result_id=rid,
                    file_name='results.json',
                    saved_exact_diff_pp=res_entry.get('exact_diff_pp'),
                    saved_group_diff_pp=res_entry.get('group_diff_pp'),
                    has_group_diff_field=True,
                    saved_exact_groups=res_entry.get('exact_groups'),
                    task_version=str(resolved_ver),
                )
            )

            semantic_mismatches.extend(
                _verify_members_csv_for_plan(
                    members_rows,
                    snapshot_id=snapshot_id,
                    plan_id=pid,
                    call_id=cid,
                    tool_name=tname,
                    result_id=rid,
                    expected_res=exp_res,
                )
            )

        # Cross-check manifest.task_versions and any unlinked calls.jsonl rows
        for m_tid, m_tver in manifest_task_versions.items():
            m_ver_str = str(m_tver).strip() if m_tver is not None else ''
            expected_tver = checked_plan_ids_for_task.get(m_tid)
            if expected_tver is not None and m_ver_str != expected_tver:
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': None,
                        'call_id': None,
                        'tool_name': 'manifest',
                        'result_id': None,
                        'claim_id': None,
                        'file': 'manifest.json',
                        'field': 'task_version',
                        'expected': expected_tver,
                        'actual': m_ver_str,
                        'message': f'manifest.json 中任务 {m_tid} 的版本 ({m_ver_str}) 与结果版本 ({expected_tver}) 冲突',
                    }
                )
            elif not m_ver_str or not has_task(m_tid, version=m_ver_str):
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': None,
                        'call_id': None,
                        'tool_name': 'manifest',
                        'result_id': None,
                        'claim_id': None,
                        'file': 'manifest.json',
                        'field': 'task_version',
                        'expected': list_task_versions(m_tid),
                        'actual': m_ver_str,
                        'message': f'manifest.json 声明了未注册或无效的任务版本 {m_tid}@{m_ver_str}',
                    }
                )
        for cr in calls_records:
            if not isinstance(cr, dict):
                continue
            cr_cid = str(cr.get('call_id') or '')
            cr_pid = str(cr.get('plan_id') or '')
            cr_raw_ver = cr.get('task_version')
            if cr_raw_ver is None:
                continue
            cr_ver = str(cr_raw_ver).strip()
            p_rec = plans_by_id.get(cr_pid)
            p_tid = str(cr.get('task_id') or ((p_rec or {}).get('params') or {}).get('task') or (p_rec or {}).get('task_id') or 'compare')
            exp_ver = None
            if isinstance(p_rec, dict):
                raw_pv = p_rec.get('task_version') or (p_rec.get('assumptions') or {}).get('task_version')
                if raw_pv is not None:
                    exp_ver = str(raw_pv).strip()
            if exp_ver is None:
                exp_ver = checked_plan_ids_for_task.get(p_tid)
            if exp_ver is not None and cr_ver != exp_ver:
                # Only add if not already emitted for this call_id above
                if not any(m.get('file') == 'calls.jsonl' and m.get('field') == 'task_version' and m.get('call_id') == cr_cid for m in semantic_mismatches):
                    semantic_mismatches.append(
                        {
                            'snapshot_id': snapshot_id,
                            'plan_id': cr_pid or None,
                            'call_id': cr_cid or None,
                            'tool_name': str(cr.get('tool_name') or 'call'),
                            'result_id': None,
                            'claim_id': None,
                            'file': 'calls.jsonl',
                            'field': 'task_version',
                            'expected': exp_ver,
                            'actual': cr_ver,
                            'message': f'calls.jsonl 中 {cr_cid} 的任务版本 ({cr_ver}) 与方案/清单版本 ({exp_ver}) 冲突',
                        }
                    )

        # Verify charts tables
        for ch in manifest.get('charts') or []:
            rid = str(ch.get('result_id') or '')
            comp_rid = ch.get('compare_result_id')
            tbl_rel = ch.get('table_file')
            svg_rel = ch.get('svg_file')
            pid = plan_id_by_rid.get(rid)
            cid = call_id_by_rid.get(rid)
            if not tbl_rel or not reader.exists(tbl_rel) or (svg_rel and not reader.exists(svg_rel)):
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': pid,
                        'call_id': cid,
                        'tool_name': 'plot',
                        'result_id': rid,
                        'claim_id': None,
                        'file': tbl_rel or svg_rel or 'manifest.json',
                        'field': 'chart_table',
                        'expected': 'present',
                        'actual': 'missing',
                        'message': f'导出包缺少图表文件 {tbl_rel or svg_rel}',
                    }
                )
                continue
            if rid in recomputed_by_rid and (not comp_rid or comp_rid in recomputed_by_rid):
                exp_bdl = {'result_id': rid, 'params': recomputed_by_rid[rid]['params'], 'summary': recomputed_by_rid[rid]}
                exp_comp = (
                    {'result_id': comp_rid, 'params': recomputed_by_rid[comp_rid]['params'], 'summary': recomputed_by_rid[comp_rid]}
                    if comp_rid
                    else None
                )
                exp_rows, _ = build_chart_table_and_svg(ch['chart_type'], exp_bdl, exp_comp)
                act_rows = reader.read_json(tbl_rel)
                act_sha = _sha256_bytes(
                    json.dumps(act_rows, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                )[:16]
                if act_rows != exp_rows or act_sha != ch.get('table_sha256'):
                    semantic_mismatches.append(
                        {
                            'snapshot_id': snapshot_id,
                            'plan_id': pid,
                            'call_id': cid,
                            'tool_name': 'plot',
                            'result_id': rid,
                            'claim_id': None,
                            'file': tbl_rel,
                            'field': 'chart_table',
                            'expected': exp_rows,
                            'actual': act_rows,
                            'message': f'图表底表 {tbl_rel} 与重算结果或 table_sha256 不一致',
                        }
                    )

        # Verify verified_claims against recomputed results
        semantic_mismatches.extend(
            _verify_claims_against_recomputed(
                claims_data.get('verified_claims') or [],
                snapshot_id=snapshot_id,
                recomputed_by_rid=recomputed_by_rid,
                plan_id_by_rid=plan_id_by_rid,
                call_id_by_rid=call_id_by_rid,
                tool_by_rid=tool_by_rid,
                task_version_by_rid=task_version_by_rid,
            )
        )

        # Verify required files & manifest inventory completeness before checking evidence details
        semantic_mismatches.extend(
            _verify_bundle_inventory_completeness(
                reader,
                manifest=manifest,
                snapshot_id=snapshot_id,
                expected_primary_rid=expected_primary_rid,
                recomputed_by_rid=recomputed_by_rid,
            )
        )

        # Verify evidence.json against recomputed exploratory comparisons
        if evidence_data is not None:
            report_md_text = reader.read_bytes('report.md').decode('utf-8', errors='replace') if reader.exists('report.md') else ''
            semantic_mismatches.extend(
                _verify_evidence_against_recomputed(
                    evidence_data,
                    snapshot_id=snapshot_id,
                    expected_primary_result_id=expected_primary_rid,
                    recomputed_by_rid=recomputed_by_rid,
                    plan_id_by_rid=plan_id_by_rid,
                    call_id_by_rid=call_id_by_rid,
                    tool_by_rid=tool_by_rid,
                    task_version_by_rid=task_version_by_rid,
                    plans_by_id=plans_by_id,
                    results_list=results_data.get('results') or [],
                    manifest=manifest,
                    report_md=report_md_text,
                )
            )

        # Verify manifest.sensitivity_summary strictly from recomputed members
        if manifest.get('sensitivity_summary') is not None:
            exp_sensitivity = _compute_sensitivity_summary_from_recomputed(
                results_list=results_data.get('results') or [],
                recomputed_by_rid=recomputed_by_rid,
                plan_id_by_rid=plan_id_by_rid,
                expected_primary_rid=expected_primary_rid,
            )
            if manifest['sensitivity_summary'] != exp_sensitivity:
                semantic_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': plan_id_by_rid.get(expected_primary_rid or ''),
                        'call_id': None,
                        'tool_name': None,
                        'result_id': expected_primary_rid,
                        'claim_id': None,
                        'file': 'manifest.json',
                        'field': 'sensitivity_summary',
                        'expected': exp_sensitivity,
                        'actual': manifest['sensitivity_summary'],
                        'message': 'manifest.sensitivity_summary 与按成员重算的重叠敏感性汇总不一致',
                    }
                )

        semantic_mismatches.extend(
            _verify_mandatory_checks_archive(
                reader=reader,
                manifest=manifest,
                study_id=study_id,
                snapshot_id=snapshot_id,
                plans_by_id=plans_by_id,
                plan_id_by_rid=plan_id_by_rid,
                recomputed_by_rid=recomputed_by_rid,
                provenance_data=provenance_data,
            )
        )

        # Verify manifest file SHA-256 inventory (catches report.md / calls.jsonl / any file tampering)
        for rel_path, expected_sha in sorted((manifest.get('files_sha256') or {}).items()):
            if not reader.exists(rel_path):
                hash_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': None,
                        'call_id': None,
                        'tool_name': None,
                        'result_id': None,
                        'claim_id': None,
                        'file': rel_path,
                        'field': 'file_sha256',
                        'expected': expected_sha,
                        'actual': 'missing',
                        'message': f'manifest 登记文件缺失: {rel_path}',
                    }
                )
                continue
            actual_sha = _sha256_bytes(reader.read_bytes(rel_path))
            if actual_sha != expected_sha:
                hash_mismatches.append(
                    {
                        'snapshot_id': snapshot_id,
                        'plan_id': None,
                        'call_id': None,
                        'tool_name': None,
                        'result_id': None,
                        'claim_id': None,
                        'file': rel_path,
                        'field': 'file_sha256',
                        'expected': expected_sha,
                        'actual': actual_sha,
                        'message': f'文件 {rel_path} 哈希校验失败（内容已被修改）',
                    }
                )

        # G2-7：按操作程序复算（manifest 声明了才检查；旧包没有该记录，仍只按任务插件复算）
        quick_ops: dict | None = None
        if manifest.get('quick_ops_format'):
            from .ops.quick_record import verify_ops_file

            if not reader.exists('ops.json'):
                semantic_mismatches.append({'snapshot_id': snapshot_id, 'plan_id': None, 'call_id': None, 'tool_name': None,
                                            'result_id': None, 'claim_id': None, 'file': 'ops.json', 'field': 'file',
                                            'expected': 'present', 'actual': 'missing',
                                            'message': 'manifest 声明了操作程序记录，但研究包中没有 ops.json'})
            else:
                ops_bad, quick_ops = verify_ops_file(
                    reader.read_json('ops.json'), plans_data.get('plans') or [], results_data.get('results') or [],
                    csv_blob, _resolve_bundle_meta(reader, manifest, meta_path),
                    meta_in_bundle=reader.exists('dataset.json') or meta_path is not None)
                for m in ops_bad:
                    semantic_mismatches.append({'snapshot_id': snapshot_id, 'call_id': None, 'tool_name': None,
                                                'claim_id': None, 'expected': None, 'actual': None, **m})
                # G2-13 A5：报告开头的一句话回答须与 ops.json 中已核验的回答一致（旧包没有 answer，跳过）
                from .ops.quick_record import answer_lead

                report_text = reader.read_bytes('report.md').decode('utf-8', errors='replace') if reader.exists('report.md') else ''
                for e in (reader.read_json('ops.json') or {}).get('entries') or []:
                    lead = answer_lead(e.get('answer')) if isinstance(e, dict) else None
                    if lead and lead not in report_text:
                        semantic_mismatches.append({'snapshot_id': snapshot_id, 'plan_id': e.get('plan_id'), 'call_id': None,
                                                    'tool_name': None, 'result_id': e.get('result_id'), 'claim_id': None,
                                                    'file': 'report.md', 'field': 'answer', 'expected': lead, 'actual': None,
                                                    'message': '报告中的回答与操作程序记录里已核验的回答不一致'})

        all_mismatches = semantic_mismatches + hash_mismatches
        return {
            'ok': not all_mismatches,
            'mode': 'r1_bundle',
            'quick_ops': quick_ops,
            'study_id': study_id,
            'snapshot_id': snapshot_id,
            'verified_results': len(recomputed_by_rid),
            'verified_claims': len(claims_data.get('verified_claims') or []),
            'first_mismatch': all_mismatches[0] if all_mismatches else None,
            'mismatches': all_mismatches,
            'semantic_mismatches': semantic_mismatches,
            'manifest_hash_mismatches': hash_mismatches,
        }


def _format_mismatch_message(first: dict) -> str:
    parts = []
    if first.get('snapshot_id'):
        parts.append(f"snapshot={first['snapshot_id']}")
    if first.get('plan_id'):
        parts.append(f"plan={first['plan_id']}")
    if first.get('tool_name'):
        parts.append(f"tool={first['tool_name']}")
    if first.get('result_id'):
        parts.append(f"result={first['result_id']}")
    if first.get('claim_id'):
        parts.append(f"claim={first['claim_id']}")
    if first.get('file'):
        parts.append(f"file={first['file']}")
    if first.get('field'):
        parts.append(f"field={first['field']}")
    loc = ' '.join(parts)
    return f"{first.get('message') or '核验不一致'} ({loc})"


def main() -> None:
    parser = argparse.ArgumentParser(description='离线复算下载的财报研究记录或 R1 导出包')
    parser.add_argument('target', type=Path, help='单个结果 JSON 文件，或 R1 导出包目录 / .zip')
    parser.add_argument('--csv', type=Path, help='本地原始 CSV 文件路径（非可分享包必填）')
    parser.add_argument('--meta', type=Path, help='本地口径元数据 JSON（私有样本的包不随附 dataset.json 时用于操作程序复算）')
    parser.add_argument('--json', action='store_true', dest='as_json', help='以 JSON 格式输出复算与定位结果')
    args = parser.parse_args()

    target: Path = args.target
    try:
        if target.is_dir() or (target.is_file() and target.suffix.lower() == '.zip'):
            verdict = verify_bundle(target, csv_path=args.csv, meta_path=args.meta)
            if args.as_json:
                print(json.dumps(verdict, ensure_ascii=False, indent=2))
                if not verdict['ok']:
                    parser.exit(1)
                return
            if verdict.get('mode') == 'g1_research':
                # 研究包：分层报告文件完整性、可复算结果与语义核验
                print(verdict['summary_zh'])
                if not verdict['ok']:
                    for m in verdict['mismatches'][:10]:
                        print(' -', m.get('claim_id') or m.get('result_id') or m.get('file') or '', m.get('message'))
                    parser.exit(1)
                return
            if not verdict['ok']:
                raise ValueError(_format_mismatch_message(verdict['first_mismatch']))
            print('复算一致', verdict['study_id'])
            return

        saved = json.loads(target.read_text(encoding='utf-8'))
        metadata = json.loads(args.meta.read_text(encoding='utf-8')) if args.meta is not None else None
        verdict = verify_single_result(saved, csv_path=args.csv, metadata=metadata)
        if args.as_json:
            print(json.dumps(verdict, ensure_ascii=False, indent=2))
            return
        print('复算一致', saved['id'])
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, f'复算失败。{exc}\n')


if __name__ == '__main__':
    main()
