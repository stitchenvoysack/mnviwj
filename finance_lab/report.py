# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""R1 verifiable research report generator and reproducible export bundle builder."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .core import ROOT
from .dictionary import DICT_VERSION
from .evidence import (
    _check_wording,
    _load_result_bundle,
    _recompute_and_validate_bundle,
    make_scoped_claim_id,
    register_claim,
    verify_claim,
)
from .mandatory_checks import MANDATORY_CHECKS_VERSION, load_study_mandatory_checks
from .step_compare import COMPARE_VERSION, compare_steps
from .samples import SAMPLES, load_sample
from .skills import SKILLS_VERSION
from .storage import RULE_VERSION, _authorize_snapshot, _connect, get_field_provenance, init_db
from .tasks import LEGACY_DEFAULT_TASK_VERSIONS, get_task, has_task
from .tasks.base import fraction_str as _fraction_str
from .tools import build_chart_table_and_svg, classify_comparison_evidence, compare_recomputed_bundles

BUNDLE_VERSION = '0.2'
LEGACY_AGENT_PROMPT_VERSION = 'c2-agent-v3'
REPORT_FORMAT_VERSION = 'r1-v1'

_PUBLIC_LICENSE_SCOPES = frozenset({'public', 'shareable', 'public_research'})
_RESTRICTED_LICENSE_SCOPES = frozenset({'local', 'restricted', 'private'})

_VERIFY_STATUS_ZH = {
    'verified': '已核对原文',
    'auto_verified': '自动校验通过',
    'mismatch': '有冲突',
    'declared': '自报未核验',
}

_METRIC_LABELS_ZH = {
    'ar_minus_revenue_growth_pp': '应收减营收增速差',
    'ar_growth_pct': '应收账款增速',
    'revenue_growth_pct': '营业收入增速',
    'roa': '次年 ROA',
    'net_margin': '次年净利率',
}

_OP_SYMBOLS = {
    'gt': '>',
    'ge': '>=',
    'lt': '<',
    'le': '<=',
}

_MEMBERS_CSV_FIELDS = [
    'plan_id',
    'result_id',
    'company_id',
    'code',
    'name',
    'year',
    'eligible',
    'exclude_reason',
    'group_name',
    'metric_value',
    'next_outcome',
    'event_hit',
]


def _utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def _sha256_bytes(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode('utf-8'))


def _canonical_json(payload: Any, *, indent: int | None = 2) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=indent)


def _git_commit_short() -> str | None:
    try:
        proc = subprocess.run(
            ['git', 'rev-parse', '--short', 'HEAD'],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0:
            val = proc.stdout.strip()
            return val or None
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _resolve_recorded_task_version(
    task_id: str,
    assumptions: dict[str, Any] | None,
    *,
    context_label: str,
) -> str:
    raw_ver = (assumptions or {}).get('task_version')
    if isinstance(raw_ver, str) and raw_ver.strip():
        ver = raw_ver.strip()
    elif task_id in LEGACY_DEFAULT_TASK_VERSIONS:
        ver = LEGACY_DEFAULT_TASK_VERSIONS[task_id]
    else:
        raise ValueError(f'{context_label} 缺少已记录的 task_version（任务 {task_id}）')
    if not has_task(task_id, version=ver):
        raise ValueError(f'{context_label} 引用的任务版本未注册: {task_id}@{ver}')
    return ver


def _build_exact_groups_info(
    recomp: dict,
    summary_groups: list[dict],
    task: str,
    *,
    task_version: str | None = None,
) -> list[dict]:
    ver = task_version or recomp.get('task_version')
    if has_task(task, version=ver):
        return get_task(task, version=ver).build_exact_groups(recomp, summary_groups)
    return get_task('compare').build_exact_groups(recomp, summary_groups)


def _determine_shareability(
    con,
    *,
    snapshot_info: dict,
    snapshot_id: str,
    dataset_sha256: str,
) -> tuple[bool, str]:
    sample_key = snapshot_info.get('sample_key')
    owner_session = snapshot_info.get('owner_session')
    if sample_key in SAMPLES and owner_session is None:
        return True, f'内置公开或教学可分享样本 ({sample_key})'
    if owner_session is not None:
        return False, f'会话私有上传样本 (owner_session={owner_session})，仅保留本地复算指引'

    rows = con.execute(
        '''SELECT DISTINCT s.license_scope
           FROM sources s
           WHERE s.content_sha256 = ?
              OR s.source_id IN (
                  SELECT DISTINCT fs.source_id
                  FROM field_sources fs
                  WHERE fs.snapshot_id = ?
              )''',
        [dataset_sha256, snapshot_id],
    ).fetchall()
    scopes = {str(r[0]).strip().lower() for r in rows if r and r[0]}
    if scopes & _RESTRICTED_LICENSE_SCOPES:
        return False, f"受限许可范围 ({', '.join(sorted(scopes))})，导出包不附带原始数据"
    if scopes and scopes <= _PUBLIC_LICENSE_SCOPES:
        return True, f"已标记为可公开分享范围 ({', '.join(sorted(scopes))})"
    return False, '未标记为公开可分发样本，仅在本地环境按哈希核对后复算'


def _resolve_shareable_dataset(
    *,
    sample_key: str | None,
    dataset_sha256: str,
    raw_csv_blob: bytes | None,
    raw_metadata: dict | None,
) -> tuple[bytes | None, dict | None]:
    if raw_csv_blob is not None:
        if _sha256_bytes(raw_csv_blob) != dataset_sha256:
            raise ValueError('传入的 raw_csv_blob 与研究快照 dataset_sha256 不一致，拒绝打包')
        return raw_csv_blob, raw_metadata
    if sample_key in SAMPLES:
        blob, _, meta = load_sample(sample_key)
        if _sha256_bytes(blob) == dataset_sha256:
            return blob, raw_metadata or meta
    for key in SAMPLES:
        blob, _, meta = load_sample(key)
        if _sha256_bytes(blob) == dataset_sha256:
            return blob, raw_metadata or meta
    return None, raw_metadata


def _load_study_snapshot_financials(
    con,
    *,
    snapshot_id: str,
    codes: list[str],
) -> dict[str, list[dict]]:
    if not codes:
        return {}
    placeholders = ','.join('?' for _ in codes)
    rows = con.execute(
        f'''SELECT c.code, f.display_name, f.year, f.report_date, f.industry_name,
                   f.scope, f.currency,
                   CAST(f.ar AS VARCHAR), CAST(f.revenue AS VARCHAR),
                   CAST(f.assets AS VARCHAR), CAST(f.profit AS VARCHAR)
            FROM financials f
            JOIN companies c ON c.company_id = f.company_id
            WHERE f.snapshot_id = ? AND c.code IN ({placeholders})
            ORDER BY c.code, f.year''',
        [snapshot_id, *codes],
    ).fetchall()
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r[0], []).append(
            {
                'code': r[0],
                'name': r[1],
                'year': int(r[2]),
                'report_date': r[3].isoformat() if hasattr(r[3], 'isoformat') else str(r[3]),
                'industry': r[4],
                'scope': r[5],
                'currency': r[6],
                'ar': r[7],
                'revenue': r[8],
                'assets': r[9],
                'profit': r[10],
            }
        )
    return out


def _evaluate_or_register_claim(
    db_path: Path | str,
    claim: dict,
    *,
    session_id: str,
    persist_claims: bool,
) -> dict:
    if persist_claims:
        verdict = register_claim(db_path, claim, session_id=session_id)
    else:
        verdict = verify_claim(db_path, claim, session_id=session_id)
    verdict.pop('_result_ids', None)
    return verdict


def _build_auto_claims_for_study(
    *,
    study_id: str,
    executions: list[dict],
) -> list[dict]:
    if not executions:
        return []
    primary = next((ex for ex in executions if ex['is_primary']), executions[0])
    p_recomp = primary['recomp']
    p_plan = p_recomp['canon_plan']
    task = p_plan.get('task') or 'compare'
    task_version = p_recomp.get('task_version')
    auto_claims: list[dict] = (
        get_task(task, version=task_version).build_auto_claims(study_id, primary, make_scoped_claim_id)
        if has_task(task, version=task_version)
        else []
    )
    idx_counter = len(auto_claims) + 1

    for ex in executions:
        if ex['plan_id'] == primary['plan_id']:
            continue
        if ex['recomp']['canon_plan'] == p_plan:
            # Exclude-only sensitivity (identical DSL plan params) is tracked in sensitivity evidence, not cross_plan_comparison
            continue
        auto_claims.append(
            {
                'claim_id': make_scoped_claim_id(study_id, f'K{idx_counter:02d}'),
                'kind': 'cross_plan_comparison',
                'result_id': primary['result_id'],
                'compare_result_id': ex['result_id'],
                '_auto_generated': True,
            }
        )
        idx_counter += 1

    return auto_claims


def _analyze_sensitivity_overlaps(executions: list[dict]) -> dict[str, Any]:
    """Identify repeated company codes strictly from E1 persisted member differences (deduped by result_id)."""
    code_hits: dict[str, list[str]] = {}
    name_by_code: dict[str, str] = {}
    for ex in executions:
        for rec in ex['summary'].get('records') or []:
            name_by_code[rec['code']] = rec['name']

    primary = next((ex for ex in executions if ex['is_primary']), executions[0]) if executions else None
    primary_recs = {
        r['code']: r for r in ((primary or {}).get('summary') or {}).get('records') or []
    }

    seen_extra_rids: set[str] = set()
    for ex in executions:
        if primary is not None and (ex['plan_id'] == primary['plan_id'] or ex['result_id'] == primary['result_id']):
            continue
        rid = ex['result_id']
        if rid in seen_extra_rids:
            continue
        seen_extra_rids.add(rid)

        curr_recs = {r['code']: r for r in ex['summary'].get('records') or []}
        actual_removed = sorted(set(primary_recs) - set(curr_recs))
        actual_moved = [
            code
            for code in sorted(set(primary_recs) & set(curr_recs))
            if bool(primary_recs[code].get('observed')) != bool(curr_recs[code].get('observed'))
        ]
        involved_codes = sorted(set(actual_removed) | set(actual_moved))
        label = f"{ex['plan_id']} / {rid}"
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


def _build_verified_evidence(
    *,
    study_id: str,
    snapshot_id: str,
    executions: list[dict],
    primary_exec: dict,
    executions_by_id: dict[str, dict],
    research_session: dict | None,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Recompute all exploratory comparisons from E1 records and quarantine external notes."""
    bucket_keys = (
        ('supporting_evidence', 'supporting'),
        ('contrary_evidence', 'contrary'),
        ('alternative_perspective_evidence', 'alternative_perspective'),
        ('inconclusive_evidence', 'inconclusive'),
    )

    caller_entries_by_rid: dict[str, list[tuple[str, dict]]] = {}
    quarantined_notes: list[tuple[str, str]] = []

    if isinstance(research_session, dict):
        for field_name, declared_bucket in bucket_keys:
            raw_items = research_session.get(field_name) or []
            if not isinstance(raw_items, list):
                raise ValueError(f'research_session.{field_name} 必须为列表')
            for item in raw_items:
                if not isinstance(item, dict):
                    raise ValueError(f'research_session.{field_name} 条目必须为字典')
                rid = str(item.get('result_id') or '').strip()
                if not rid or rid not in executions_by_id:
                    raise ValueError(f'证据引用了未知或不属于本研究的结果编号: {rid or "EMPTY"}')
                if rid == primary_exec['result_id']:
                    raise ValueError(f'证据禁止引用主结果自身 ({rid}) 作为补充对照')
                caller_entries_by_rid.setdefault(rid, []).append((declared_bucket, item))

        raw_steps = research_session.get('steps') or []
        if not isinstance(raw_steps, list):
            raise ValueError('research_session.steps 必须为列表')
        primary_codes = {r['code'] for r in primary_exec['summary'].get('records') or []}
        primary_obs_map = {r['code']: bool(r.get('observed')) for r in primary_exec['summary'].get('records') or []}
        for step in raw_steps:
            if not isinstance(step, dict):
                raise ValueError('research_session.steps 条目必须为字典')
            if step.get('tool_name') != 'group_compare' or step.get('is_primary'):
                continue
            s_rid = str(step.get('result_id') or '').strip()
            s_pid = str(step.get('plan_id') or '').strip()
            if not s_rid or s_rid not in executions_by_id:
                raise ValueError(f'research_session.steps 引用了未知或不属于本研究的结果编号: {s_rid or "EMPTY"}')
            matched_ex = executions_by_id[s_rid]
            if s_pid and s_pid != matched_ex['plan_id']:
                raise ValueError(f'research_session.steps 中结果 {s_rid} 的方案编号 {s_pid} 与实测 {matched_ex["plan_id"]} 不一致')
            step_moved = sorted(
                {str(m.get('code') or '').strip() for m in (step.get('moved_companies') or []) if isinstance(m, dict) and m.get('code')}
            )
            step_removed = sorted({str(c).strip() for c in (step.get('removed_codes') or []) if str(c).strip()})
            curr_obs_map = {r['code']: bool(r.get('observed')) for r in matched_ex['summary'].get('records') or []}
            actual_moved = sorted(
                c for c in (set(primary_obs_map) & set(curr_obs_map)) if primary_obs_map[c] != curr_obs_map[c]
            )
            actual_removed = sorted(primary_codes - set(curr_obs_map))
            mismatch_msgs = []
            if step_moved and step_moved != actual_moved:
                mismatch_msgs.append(f'传入换组 {step_moved} 与实测 {actual_moved} 不符')
            if step_removed and step_removed != actual_removed:
                mismatch_msgs.append(f'传入移除 {step_removed} 与实测 {actual_removed} 不符')
            step_reason = str(step.get('reason') or '').strip()
            if mismatch_msgs or step_reason:
                detail = '；'.join(mismatch_msgs) if mismatch_msgs else step_reason
                if mismatch_msgs:
                    detail += '，敏感性统计与正文已仅按已登记成员重算'
                quarantined_notes.append((f'外部步骤记录 ({s_rid})', detail))

    verified_items: list[dict[str, Any]] = []
    for ex in executions:
        if ex['plan_id'] == primary_exec['plan_id']:
            continue
        rid = ex['result_id']
        comp_res = compare_recomputed_bundles(
            primary_exec['bundle'],
            primary_exec['recomp'],
            ex['bundle'],
            ex['recomp'],
        )
        groups = ex['summary'].get('groups') or []
        empty_group = any(int(g.get('n') or 0) == 0 for g in groups[:2])
        req_excludes = list(ex.get('exclude_codes') or [])
        actual_bucket, ev_fields = classify_comparison_evidence(
            comp_res,
            empty_group=empty_group,
            requested_exclude_codes=req_excludes,
        )

        # Quarantine any external text or mismatched claim from research_session into Section 8
        for declared_bucket, caller_item in caller_entries_by_rid.get(rid, []):
            ext_texts = []
            for tk in ('classification_note', 'reason', 'inconclusive_reason'):
                val = str(caller_item.get(tk) or '').strip()
                if val:
                    ext_texts.append(f'{tk}={val}')
            diff_notes = []
            if declared_bucket != actual_bucket:
                diff_notes.append(f'传入分类 `{declared_bucket}` 与实测 `{actual_bucket}` 不符')
            c_base = caller_item.get('base_group_diff_pp')
            c_comp = caller_item.get('compare_group_diff_pp')
            a_base = ev_fields.get('base_group_diff_pp')
            a_comp = ev_fields.get('compare_group_diff_pp')
            if isinstance(c_base, (int, float)) and a_base is not None and abs(float(c_base) - float(a_base)) > 1e-4:
                diff_notes.append(f'传入基准差值 {c_base} 与实测 {a_base:.2f} 不符')
            if isinstance(c_comp, (int, float)) and a_comp is not None and abs(float(c_comp) - float(a_comp)) > 1e-4:
                diff_notes.append(f'传入对照差值 {c_comp} 与实测 {a_comp:.2f} 不符')
            if ext_texts or diff_notes:
                parts = list(ext_texts)
                if diff_notes:
                    parts.append('[' + '；'.join(diff_notes) + '，第四节正文已按程序实测重算覆盖]')
                quarantined_notes.append((f'外部传入证据说明 ({rid})', ' · '.join(parts)))

        verified_items.append(
            {
                'result_id': rid,
                'plan_id': ex['plan_id'],
                'base_result_id': primary_exec['result_id'],
                'base_plan_id': primary_exec['plan_id'],
                'bucket': actual_bucket,
                'comparable': ev_fields['comparable'],
                'comparability_reason': ev_fields['comparability_reason'],
                'base_exact_diff_pp': _fraction_str(comp_res.get('base_exact_diff_pp')),
                'compare_exact_diff_pp': _fraction_str(comp_res.get('compare_exact_diff_pp')),
                'base_group_diff_pp': ev_fields['base_group_diff_pp'],
                'compare_group_diff_pp': ev_fields['compare_group_diff_pp'],
                'base_is_zero': ev_fields['base_is_zero'],
                'compare_is_zero': ev_fields['compare_is_zero'],
                'group_diff_change_pp': ev_fields['group_diff_change_pp'],
                'direction_reversed': ev_fields['direction_reversed'],
                'diff_disappeared': ev_fields['diff_disappeared'],
                'diff_emerged': ev_fields['diff_emerged'],
                'both_zero': ev_fields['both_zero'],
                'compare_direction': ev_fields['compare_direction'],
                'sensitivity_flag': ev_fields['sensitivity_flag'],
                'inconclusive_reason': ev_fields['inconclusive_reason'],
                'moved_companies': ev_fields['moved_companies'],
                'removed_codes': ev_fields['removed_codes'],
                'requested_exclude_codes': req_excludes,
                'program_note': ev_fields['program_note'],
            }
        )

    step_comparisons: list[dict[str, Any]] = []
    executions_by_pid = {ex['plan_id']: ex for ex in executions}
    for ex in executions:
        if ex.get('mode') == 'tool' or not ex.get('parent_plan_id'):
            continue
        parent_ex = executions_by_pid.get(ex['parent_plan_id'])
        if parent_ex is None or parent_ex.get('mode') == 'tool':
            continue
        sc = compare_steps(
            {'plan': parent_ex['plan'], 'result': parent_ex['summary'], 'e1': {'result_id': parent_ex['result_id']}},
            {
                'plan': ex['plan'],
                'result': ex['summary'],
                'diff': ex.get('diff') or [],
                'snapshot_id': snapshot_id,
                'e1': {'result_id': ex['result_id']},
            },
        )
        if sc is not None:
            step_comparisons.append(sc)

    out_evidence: dict[str, Any] = {
        'study_id': study_id,
        'snapshot_id': snapshot_id,
        'base_result_id': primary_exec['result_id'],
        'base_plan_id': primary_exec['plan_id'],
        'items': verified_items,
    }
    if step_comparisons:
        out_evidence['step_comparisons'] = step_comparisons

    return out_evidence, quarantined_notes


def _format_plan_condition_zh(
    plan: dict,
    exclude_codes: list[str] | None = None,
    *,
    task_version: str | None = None,
) -> str:
    task = plan.get('task') or 'compare'
    plugin = get_task(task, version=task_version) if has_task(task, version=task_version) else get_task('compare')
    return plugin.format_condition(
        plan,
        metric_labels=_METRIC_LABELS_ZH,
        op_symbols=_OP_SYMBOLS,
        exclude_codes=exclude_codes,
    )


def _format_group_summary_cell(recomp: dict, summary_groups: list[dict], group_key: str) -> str:
    task = recomp['canon_plan'].get('task') or 'compare'
    t_ver = recomp.get('task_version')
    plugin = get_task(task, version=t_ver) if has_task(task, version=t_ver) else get_task('compare')
    return plugin.format_group_summary(recomp, summary_groups, group_key)


def _format_diff_cell(recomp: dict) -> str:
    task = recomp['canon_plan'].get('task') or 'compare'
    t_ver = recomp.get('task_version')
    plugin = get_task(task, version=t_ver) if has_task(task, version=t_ver) else get_task('compare')
    return plugin.format_diff(recomp)


def _describe_evidence_item(item: dict) -> str:
    bucket = item.get('bucket')
    rid = item.get('result_id') or '-'
    note = item.get('program_note') or ''
    s_flag = item.get('sensitivity_flag')
    base_diff = item.get('base_group_diff_pp')
    comp_diff = item.get('compare_group_diff_pp')
    diff_txt = ''
    if base_diff is not None or comp_diff is not None:
        b_s = f'{base_diff:+.2f}' if base_diff is not None else '无'
        c_s = f'{comp_diff:+.2f}' if comp_diff is not None else '无'
        diff_txt = f'（基准差值 {b_s} pp -> 对照差值 {c_s} pp）'

    if bucket == 'contrary':
        if s_flag == 'gap_emerged_from_zero' or item.get('diff_emerged'):
            tag = '对样本或门槛敏感（基准无差值，调整后出现非零差值）'
        elif item.get('direction_reversed'):
            tag = '方向反转'
        elif item.get('diff_disappeared'):
            tag = '组间差值消失（归零）'
        else:
            tag = '相反或敏感证据'
    elif bucket == 'supporting':
        if s_flag == 'gap_narrowed_below_60pct':
            tag = '方向一致但差值明显收窄（敏感性提示）'
        else:
            tag = '方向一致（支持性检查）'
    elif bucket == 'alternative_perspective':
        tag = '替代视角（与主分析估计对象不同，不直接比较，不构成主分析反证）'
    else:
        tag = '无法估计或结论未定（空组/剔除未命中/双零差值）'

    return f'- [{rid}] **{tag}**{diff_txt}：{note}'


def _collect_and_export_charts(
    *,
    study_id: str,
    executions: list[dict],
    executions_by_id: dict[str, dict],
    research_session: dict | None,
) -> tuple[list[dict], dict[str, bytes]]:
    chart_specs: list[dict[str, Any]] = []
    seen_specs: set[tuple[str, str, str | None]] = set()

    if isinstance(research_session, dict):
        for ch in research_session.get('charts') or []:
            ctype = str(ch.get('chart_type') or 'group_rate_bar')
            rid = str(ch.get('result_id') or '').strip()
            comp_rid = str(ch.get('compare_result_id')).strip() if ch.get('compare_result_id') else None
            if rid and (ctype, rid, comp_rid) not in seen_specs:
                seen_specs.add((ctype, rid, comp_rid))
                chart_specs.append(
                    {
                        'chart_type': ctype,
                        'result_id': rid,
                        'compare_result_id': comp_rid,
                        'disk_chart_path': ch.get('chart_path'),
                        'disk_table_path': ch.get('table_path'),
                    }
                )

    for ex in executions:
        cp = ex.get('chart_path')
        if cp:
            p = Path(cp)
            name = p.stem
            # Infer chart_type / compare_result_id only if not already added
            inferred_type = 'group_rate_bar'
            inferred_comp = None
            for ct in ('sensitivity_compare', 'company_scatter', 'group_rate_bar'):
                if f'_{ct}_' in name:
                    inferred_type = ct
                    break
            if '_vs_' in name:
                after_vs = name.split('_vs_', 1)[1]
                for ct in ('sensitivity_compare', 'company_scatter', 'group_rate_bar'):
                    if f'_{ct}_' in after_vs:
                        inferred_comp = after_vs.split(f'_{ct}_', 1)[0]
                        break
            key = (inferred_type, ex['result_id'], inferred_comp)
            if key not in seen_specs:
                seen_specs.add(key)
                chart_specs.append(
                    {
                        'chart_type': inferred_type,
                        'result_id': ex['result_id'],
                        'compare_result_id': inferred_comp,
                        'disk_chart_path': cp,
                        'disk_table_path': str(p.with_suffix('').with_suffix('.table.json'))
                        if cp.endswith('.svg')
                        else None,
                    }
                )

    manifests: list[dict] = []
    file_bytes: dict[str, bytes] = {}
    for spec in chart_specs:
        rid = spec['result_id']
        comp_rid = spec.get('compare_result_id')
        bdl = executions_by_id.get(rid)
        if bdl is None:
            continue
        comp_bdl = executions_by_id.get(comp_rid) if comp_rid else None
        expected_rows, expected_svg = build_chart_table_and_svg(spec['chart_type'], bdl['bundle'], comp_bdl['bundle'] if comp_bdl else None)

        svg_bytes = expected_svg.encode('utf-8')
        table_text = _canonical_json(expected_rows, indent=2)
        disk_cp = spec.get('disk_chart_path')
        disk_tp = spec.get('disk_table_path')
        if disk_cp and Path(disk_cp).is_file():
            svg_bytes = Path(disk_cp).read_bytes()
        if disk_tp and Path(disk_tp).is_file():
            table_text = Path(disk_tp).read_text(encoding='utf-8')

        table_rows_parsed = json.loads(table_text)
        tbl_sha = _sha256_bytes(
            json.dumps(table_rows_parsed, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        )[:16]
        svg_sha = _sha256_bytes(svg_bytes)[:16]
        stem = (
            f"{rid}_vs_{comp_rid}_{spec['chart_type']}_{tbl_sha}"
            if comp_rid
            else f"{rid}_{spec['chart_type']}_{tbl_sha}"
        )
        svg_rel = f'charts/{stem}.svg'
        tbl_rel = f'charts/{stem}.table.json'
        file_bytes[svg_rel] = svg_bytes
        file_bytes[tbl_rel] = table_text.encode('utf-8')
        manifests.append(
            {
                'chart_type': spec['chart_type'],
                'result_id': rid,
                'compare_result_id': comp_rid,
                'svg_file': svg_rel,
                'table_file': tbl_rel,
                'table_sha256': tbl_sha,
                'svg_sha256': svg_sha,
                'study_id': study_id,
            }
        )

    return manifests, file_bytes


def generate_study_report(
    db_path: Path | str,
    *,
    study_id: str,
    session_id: str,
    output_dir: Path | str | None = None,
    research_session: dict | None = None,
    claims: list[dict] | None = None,
    narrative: str | None = None,
    raw_csv_blob: bytes | None = None,
    raw_metadata: dict | None = None,
    persist_claims: bool = True,
) -> dict:
    """Generate a verified R1 study report and reproducible bundle from DuckDB records."""
    if not session_id or not isinstance(session_id, str):
        raise ValueError('必须提供有效的 session_id')

    init_db(db_path)
    with _connect(db_path, read_only=True) as con:
        study_row = con.execute(
            '''SELECT study_id, session_id, question, snapshot_id, dict_version,
                      model_version, prompt_version, status, created_at
               FROM studies WHERE study_id = ?''',
            [study_id],
        ).fetchone()
        if study_row is None:
            raise KeyError(f'研究记录不存在: {study_id}')
        if study_row[1] != session_id:
            raise PermissionError(f'跨会话禁止生成或访问研究报告: {study_id}')

        snapshot_id = study_row[3]
        snapshot_info = _authorize_snapshot(con, snapshot_id, session_id=session_id)
    mandatory_runs = load_study_mandatory_checks(db_path, study_id, session_id=session_id)
    with _connect(db_path, read_only=True) as con:

        plan_rows = con.execute(
            '''SELECT plan_id, parent_plan_id, params_json, changes_json,
                      assumptions_json, is_primary, created_at
               FROM plans
               WHERE study_id = ?
               ORDER BY is_primary DESC, created_at ASC, plan_id ASC''',
            [study_id],
        ).fetchall()

        exec_rows = con.execute(
            '''SELECT p.plan_id, p.parent_plan_id, p.params_json, p.changes_json,
                      p.assumptions_json, p.is_primary,
                      c.call_id, c.round_no, c.tool_name,
                      r.result_id, r.chart_path
               FROM plans p
               JOIN calls c ON c.plan_id = p.plan_id
               JOIN results r ON r.call_id = c.call_id
               WHERE p.study_id = ?
               ORDER BY c.round_no ASC, p.created_at ASC, r.result_id ASC''',
            [study_id],
        ).fetchall()
        if not exec_rows:
            raise ValueError(f'研究 {study_id} 尚无已登记的执行结果，无法生成报告')

        call_rows = con.execute(
            '''SELECT c.call_id, c.plan_id, c.round_no, c.tool_name, c.params_json,
                      c.input_summary, c.started_at, c.ended_at, c.error, c.retry_no
               FROM calls c
               LEFT JOIN plans p ON p.plan_id = c.plan_id
               WHERE p.study_id = ? OR c.plan_id IN (?, ?)
               ORDER BY c.round_no ASC, c.started_at ASC, c.call_id ASC''',
            [study_id, f'AUDIT:{study_id}', f'TOOL:{study_id}'],
        ).fetchall()

        bundles_by_rid: dict[str, dict] = {}
        for row in exec_rows:
            rid = row[9]
            bundles_by_rid[rid] = _load_result_bundle(con, rid, session_id=session_id)

        existing_claim_rows = con.execute(
            '''SELECT DISTINCT cl.claim_id, cl.claim_type, cl.template, cl.evidence_field, cl.verify_status
               FROM claims cl
               JOIN claim_refs cr ON cr.claim_id = cl.claim_id
               JOIN results r ON r.result_id = cr.result_id
               JOIN calls c ON c.call_id = r.call_id
               JOIN plans p ON p.plan_id = c.plan_id
               WHERE p.study_id = ?
               ORDER BY cl.claim_id ASC''',
            [study_id],
        ).fetchall()

        existing_claim_refs: dict[str, list[tuple[str, str]]] = {}
        for cl_row in existing_claim_rows:
            cid = cl_row[0]
            refs = con.execute(
                'SELECT result_id, field FROM claim_refs WHERE claim_id = ? ORDER BY result_id, field',
                [cid],
            ).fetchall()
            existing_claim_refs[cid] = [(r[0], r[1]) for r in refs]

        shareable, share_reason = _determine_shareability(
            con,
            snapshot_info=snapshot_info,
            snapshot_id=snapshot_id,
            dataset_sha256=snapshot_info['dataset_sha256'],
        )
        # B7 审阅 01：与深入研究同一套来源授权判定。转发授权未确认的来源（EDINET、OpenDART 等）
        # 导出包只含来源、定位、哈希与补齐说明，不含样本、逐公司原值、报告或结果。
        from .research_store import period_permissions
        _perm_meta = _resolve_shareable_dataset(
            sample_key=snapshot_info.get('sample_key'), dataset_sha256=snapshot_info['dataset_sha256'],
            raw_csv_blob=raw_csv_blob, raw_metadata=raw_metadata)[1]
        denied_sources = period_permissions(_perm_meta) if isinstance(_perm_meta, dict) else []
        if denied_sources:
            shareable = False
            share_reason = f'来源转发授权未确认（{"、".join(denied_sources)}），导出包只含定位与补齐说明，未完成复算'

        # Gather all member codes touched across all plans
        all_codes_set: set[str] = set()
        for bdl in bundles_by_rid.values():
            for m in bdl['members']:
                all_codes_set.add(m['code'])
        all_codes = sorted(all_codes_set)
        financials_by_code = _load_study_snapshot_financials(
            con, snapshot_id=snapshot_id, codes=all_codes
        )

    # Recompute & verify every execution result strictly before rendering anything
    executions: list[dict] = []
    executions_by_id: dict[str, dict] = {}
    for row in exec_rows:
        rid = row[9]
        bdl = bundles_by_rid[rid]
        recomp = _recompute_and_validate_bundle(bdl)
        if not recomp['ok']:
            raise ValueError(
                f"研究 {study_id} 的结果 {rid} 核验失败，禁止生成报告: {', '.join(recomp['failed_fields'])}"
            )
        assumptions = json.loads(row[4]) if row[4] else {}
        diff_list = json.loads(row[3]) if row[3] else []
        plan_obj = json.loads(row[2])
        ex_item = {
            'plan_id': row[0],
            'parent_plan_id': row[1],
            'plan': plan_obj,
            'diff': diff_list,
            'assumptions': assumptions,
            'mode': assumptions.get('mode'),
            'universe_digest': assumptions.get('universe_digest'),
            'exclude_codes': assumptions.get('exclude_codes') or [],
            'is_primary': bool(row[5]),
            'call_id': row[6],
            'round_no': int(row[7]),
            'tool_name': row[8],
            'result_id': rid,
            'chart_path': row[10],
            'bundle': bdl,
            'summary': bdl['summary'],
            'recomp': recomp,
            'task_version': recomp.get('task_version'),
        }
        executions.append(ex_item)
        executions_by_id[rid] = ex_item

    primary_exec = next((ex for ex in executions if ex['is_primary']), executions[0])

    # Evaluate claims: existing DB claims + auto claims + caller supplied claims
    verified_claims: list[dict] = []
    rejected_claims: list[dict] = []
    seen_claim_ids: set[str] = set()

    candidate_claims: list[dict] = []
    if claims:
        candidate_claims.extend(deepcopy_list_of_dicts(claims))
    else:
        for cid, ctype, tmpl, ev_field, _status in existing_claim_rows:
            refs = existing_claim_refs.get(cid, [])
            if refs:
                traced_rids = [r[0] for r in refs]
                plan_ids = [bundles_by_rid[r]['plan_id'] for r in traced_rids if r in bundles_by_rid]
                stored_claim: dict[str, Any] = {
                    'claim_id': cid,
                    'kind': ctype,
                    'result_id': traced_rids[0],
                }
                if len(traced_rids) >= 2:
                    stored_claim['compare_result_id'] = traced_rids[1]
                verified_claims.append(
                    {
                        'claim_id': cid,
                        'kind': ctype,
                        'auto_generated': False,
                        'result_ids': traced_rids,
                        'plan_ids': plan_ids,
                        'rendered_text': tmpl,
                        'verify_status': 'verified',
                        'evidence_field': ev_field,
                        'claim': stored_claim,
                    }
                )
                seen_claim_ids.add(cid)

    caller_claim_ids = {str(c.get('claim_id') or '').strip() for c in candidate_claims if isinstance(c, dict)}
    auto_claims = _build_auto_claims_for_study(study_id=study_id, executions=executions)
    for ac in auto_claims:
        # Always include auto claims unless the caller explicitly supplied that same claim_id
        if ac['claim_id'] not in caller_claim_ids:
            candidate_claims.append(ac)

    for cl in candidate_claims:
        is_auto = bool(cl.pop('_auto_generated', False))
        verdict = _evaluate_or_register_claim(
            db_path, cl, session_id=session_id, persist_claims=persist_claims
        )
        cid = verdict['claim_id']
        if verdict['ok']:
            rids = [str(cl.get('result_id'))]
            if cl.get('kind') == 'cross_plan_comparison' and cl.get('compare_result_id'):
                rids.append(str(cl['compare_result_id']))
            plan_ids = [bundles_by_rid[r]['plan_id'] for r in rids if r in bundles_by_rid]
            entry = {
                'claim_id': cid,
                'kind': cl.get('kind'),
                'auto_generated': is_auto,
                'result_ids': rids,
                'plan_ids': plan_ids,
                'rendered_text': verdict['rendered_text'],
                'recomputed': verdict['recomputed'],
                'verify_status': 'verified',
                'claim': cl,
            }
            # Replace placeholder entry if same claim_id existed from DB preload
            verified_claims = [c for c in verified_claims if c['claim_id'] != cid]
            verified_claims.append(entry)
            seen_claim_ids.add(cid)
        else:
            rejected_claims.append(
                {
                    'claim_id': cid,
                    'kind': cl.get('kind'),
                    'result_id': cl.get('result_id'),
                    'compare_result_id': cl.get('compare_result_id'),
                    'verify_status': 'rejected',
                    'error_code': verdict.get('error_code'),
                    'failed_fields': verdict.get('failed_fields') or [],
                    'reason': verdict.get('reason'),
                    'claim': cl,
                }
            )

    # Field-level provenance per company
    provenance_companies: dict[str, dict] = {}
    for code in all_codes:
        field_rows = get_field_provenance(db_path, snapshot_id, code, session_id=session_id)
        fin_rows = financials_by_code.get(code, [])
        company_name = fin_rows[0]['name'] if fin_rows else (
            field_rows[0]['name'] if field_rows else code
        )
        missing_verification_fields: list[str] = []
        if not field_rows:
            missing_verification_fields.append('缺原文来源映射记录（field_sources）')
        else:
            for fr in field_rows:
                if fr['verify_status'] != 'verified':
                    missing_verification_fields.append(f"{fr['year']} {fr['field']}: {fr['verify_status']}")
        provenance_companies[code] = {
            'code': code,
            'name': company_name,
            'financials': fin_rows,
            'field_provenance': field_rows,
            'missing_verification_gaps': missing_verification_fields,
        }

    # Build plans.json payload
    plans_payload = []
    plan_versions_by_id: dict[str, tuple[str, str | None]] = {}
    task_versions_manifest: dict[str, str] = {}
    for pr in plan_rows:
        p_params = json.loads(pr[2])
        p_assump = json.loads(pr[4]) if pr[4] else {}
        t_id = str(p_params.get('task') or p_assump.get('task_id') or 'compare')
        t_ver = _resolve_recorded_task_version(
            t_id,
            p_assump,
            context_label=f'研究 {study_id} 的方案 {pr[0]}',
        )
        prev_ver = task_versions_manifest.get(t_id)
        if prev_ver is not None and prev_ver != t_ver:
            raise ValueError(f'研究 {study_id} 内任务 {t_id} 存在冲突版本: {prev_ver} vs {t_ver}')
        p_assump['task_id'] = t_id
        p_assump['task_version'] = t_ver
        task_versions_manifest[t_id] = t_ver
        plan_versions_by_id[pr[0]] = (t_id, t_ver)
        plans_payload.append(
            {
                'plan_id': pr[0],
                'study_id': study_id,
                'parent_plan_id': pr[1],
                'task_id': t_id,
                'task_version': t_ver,
                'params': p_params,
                'changes': json.loads(pr[3]) if pr[3] else [],
                'assumptions': p_assump,
                'is_primary': bool(pr[5]),
                'created_at': pr[6].isoformat() if hasattr(pr[6], 'isoformat') else str(pr[6]),
            }
        )

    # Build calls.jsonl lines
    calls_records = []
    for cr in call_rows:
        t_id_ver = plan_versions_by_id.get(cr[1])
        rec_call = {
            'call_id': cr[0],
            'plan_id': cr[1],
            'round_no': int(cr[2]),
            'tool_name': cr[3],
            'params': json.loads(cr[4]) if cr[4] else {},
            'input_summary': cr[5],
            'started_at': cr[6].isoformat() if hasattr(cr[6], 'isoformat') else str(cr[6]),
            'ended_at': cr[7].isoformat() if cr[7] is not None and hasattr(cr[7], 'isoformat') else (str(cr[7]) if cr[7] is not None else None),
            'error': cr[8],
            'retry_no': int(cr[9]),
        }
        if t_id_ver is not None:
            rec_call['task_id'] = t_id_ver[0]
            rec_call['task_version'] = t_id_ver[1]
        calls_records.append(rec_call)
    calls_jsonl_text = '\n'.join(json.dumps(c, ensure_ascii=False, sort_keys=True) for c in calls_records)
    if calls_jsonl_text:
        calls_jsonl_text += '\n'

    # Build results.json payload
    results_payload = []
    for ex in executions:
        recomp = ex['recomp']
        task = recomp['canon_plan'].get('task') or 'compare'
        _, p_tver = plan_versions_by_id.get(ex['plan_id'], (task, None))
        t_ver = recomp.get('task_version') or p_tver
        if not isinstance(t_ver, str) or not t_ver:
            t_ver = _resolve_recorded_task_version(
                task,
                ex.get('assumptions'),
                context_label=f"研究 {study_id} 的结果 {ex['result_id']}",
            )
        if p_tver is not None and t_ver != p_tver:
            raise ValueError(
                f"研究 {study_id} 的结果 {ex['result_id']} 版本 {t_ver} 与方案 {ex['plan_id']} 版本 {p_tver} 冲突"
            )
        prev_ver = task_versions_manifest.get(task)
        if prev_ver is not None and prev_ver != t_ver:
            raise ValueError(f'研究 {study_id} 内任务 {task} 存在冲突版本: {prev_ver} vs {t_ver}')
        task_versions_manifest[task] = t_ver
        exact_groups = _build_exact_groups_info(recomp, ex['summary'].get('groups') or [], task, task_version=t_ver)
        res_entry = {
            'result_id': ex['result_id'],
            'call_id': ex['call_id'],
            'plan_id': ex['plan_id'],
            'parent_plan_id': ex['parent_plan_id'],
            'task_id': task,
            'task_version': t_ver,
            'is_primary': ex['is_primary'],
            'round_no': ex['round_no'],
            'tool_name': ex['tool_name'],
            'exclude_codes': ex['exclude_codes'],
            'universe_digest': ex['universe_digest'],
            'exact_diff_pp': _fraction_str(recomp['exact_diff_pp']),
            'group_diff_pp': recomp['diff_pp'],
            'exact_groups': exact_groups,
            'result': ex['summary'],
        }
        res_entry['content_sha256'] = _sha256_text(_canonical_json(res_entry, indent=None))[:16]
        results_payload.append(res_entry)

    # Build members.csv text (program-generated from verified bundles + members)
    members_buf = io.StringIO()
    writer = csv.DictWriter(members_buf, fieldnames=_MEMBERS_CSV_FIELDS, lineterminator='\n')
    writer.writeheader()
    for ex in executions:
        bdl = ex['bundle']
        hit_map = {
            r['code']: bool(r.get('event_hit', r.get('down')))
            for r in (bdl['summary'].get('records') or [])
        }
        for m in sorted(bdl['members'], key=lambda item: (item['code'], item['year'])):
            writer.writerow(
                {
                    'plan_id': ex['plan_id'],
                    'result_id': ex['result_id'],
                    'company_id': m['company_id'],
                    'code': m['code'],
                    'name': m['name'] or '',
                    'year': m['year'],
                    'eligible': 'true' if m['eligible'] else 'false',
                    'exclude_reason': m['exclude_reason'] or '',
                    'group_name': m['group_name'] or '',
                    'metric_value': '' if m['metric_value'] is None else repr(m['metric_value']),
                    'next_outcome': '' if m['next_outcome'] is None else repr(m['next_outcome']),
                    'event_hit': ('true' if hit_map[m['code']] else 'false') if m['eligible'] and m['code'] in hit_map else '',
                }
            )
    members_csv_text = members_buf.getvalue()

    # Collect charts
    charts_manifest, chart_file_bytes = _collect_and_export_charts(
        study_id=study_id,
        executions=executions,
        executions_by_id=executions_by_id,
        research_session=research_session,
    )

    # Recompute & verify all exploratory comparisons strictly from E1 records
    verified_evidence, quarantined_evidence_notes = _build_verified_evidence(
        study_id=study_id,
        snapshot_id=snapshot_id,
        executions=executions,
        primary_exec=primary_exec,
        executions_by_id=executions_by_id,
        research_session=research_session,
    )

    # Analyze sensitivity & single-company overlap strictly from E1 persisted member differences
    sensitivity_meta = _analyze_sensitivity_overlaps(executions)

    # Resolve run mode & metadata
    run_mode = (
        (research_session or {}).get('run_mode')
        or primary_exec.get('mode')
        or 'controlled'
    )
    model_version = study_row[5] or (research_session or {}).get('model_version')
    prompt_version = study_row[6] or (research_session or {}).get('prompt_version')
    if not prompt_version and research_session is not None:
        prompt_version = LEGACY_AGENT_PROMPT_VERSION

    # G2-7：编译后的操作程序及其运行结果，复核时按操作程序再算一遍并与任务结果核对。
    # G2-13 A5：在渲染报告之前生成，报告开头的一句话回答与 ops.json 中的 answer 同源（页面也读同一份）。
    quick_ops_format: str | None = None
    ops_file: dict | None = None
    ops_blob, ops_meta = _resolve_shareable_dataset(
        sample_key=snapshot_info.get('sample_key'),
        dataset_sha256=snapshot_info['dataset_sha256'],
        raw_csv_blob=raw_csv_blob,
        raw_metadata=raw_metadata,
    )
    if ops_blob is not None:
        from . import semantics as _sem
        from .ops.quick_record import QUICK_OPS_FORMAT, build_ops_file

        from .ops.confirmed import load
        with _connect(db_path, read_only=True) as con:
            stored = load(con, study_id, snapshot_info['dataset_sha256'], ops_meta)
        ops_file = build_ops_file(plans_payload, results_payload, ops_blob, ops_meta,
                                  _sem.normalize_template((ops_meta or {}).get('statement_template')), stored=stored)
        quick_ops_format = QUICK_OPS_FORMAT

    # Render report.md strictly separating verified facts from unverified narrative
    report_md = _render_report_markdown(
        study_id=study_id,
        question=study_row[2],
        snapshot_id=snapshot_id,
        snapshot_info=snapshot_info,
        model_version=model_version,
        prompt_version=prompt_version,
        run_mode=run_mode,
        shareable=shareable,
        share_reason=share_reason,
        executions=executions,
        primary_exec=primary_exec,
        verified_claims=verified_claims,
        rejected_claims=rejected_claims,
        verified_evidence=verified_evidence,
        quarantined_evidence_notes=quarantined_evidence_notes,
        provenance_companies=provenance_companies,
        sensitivity_meta=sensitivity_meta,
        mandatory_runs=mandatory_runs,
        research_session=research_session,
        narrative=narrative,
        charts_manifest=charts_manifest,
        quick_answers=[(e['result_id'], e['answer']) for e in (ops_file or {}).get('entries') or [] if e.get('answer')],
    )

    # Assemble package files (bytes)
    claims_payload = {
        'study_id': study_id,
        'snapshot_id': snapshot_id,
        'verified_claims': verified_claims,
        'rejected_claims': rejected_claims,
    }
    provenance_payload = {
        'study_id': study_id,
        'snapshot_id': snapshot_id,
        'dataset_sha256': snapshot_info['dataset_sha256'],
        'companies': provenance_companies,
    }

    files_bytes: dict[str, bytes] = {
        'report.md': report_md.encode('utf-8'),
        'plans.json': _canonical_json({'study_id': study_id, 'plans': plans_payload}).encode('utf-8'),
        'calls.jsonl': calls_jsonl_text.encode('utf-8'),
        'results.json': _canonical_json(
            {'bundle_version': BUNDLE_VERSION, 'study_id': study_id, 'snapshot_id': snapshot_id, 'results': results_payload}
        ).encode('utf-8'),
        'members.csv': members_csv_text.encode('utf-8'),
        'claims.json': _canonical_json(claims_payload).encode('utf-8'),
        'evidence.json': _canonical_json(verified_evidence).encode('utf-8'),
        'provenance.json': _canonical_json(provenance_payload).encode('utf-8'),
    }
    if mandatory_runs:
        files_bytes['mandatory_checks.json'] = _canonical_json(
            {
                'checks_version': MANDATORY_CHECKS_VERSION,
                'study_id': study_id,
                'snapshot_id': snapshot_id,
                'runs': mandatory_runs,
            }
        ).encode('utf-8')
    files_bytes.update(chart_file_bytes)

    # Environment lock files if present in repository root
    env_locks: list[str] = []
    for lock_name in ('requirements.lock.txt', 'source.lock.txt'):
        lock_path = ROOT / lock_name
        if lock_path.is_file():
            rel = f'env/{lock_name}'
            files_bytes[rel] = lock_path.read_bytes()
            env_locks.append(rel)

    # Shareable vs local-only dataset packaging
    included_dataset_file: str | None = None
    included_metadata_file: str | None = None
    if shareable:
        csv_blob, meta_obj = _resolve_shareable_dataset(
            sample_key=snapshot_info.get('sample_key'),
            dataset_sha256=snapshot_info['dataset_sha256'],
            raw_csv_blob=raw_csv_blob,
            raw_metadata=raw_metadata,
        )
        if csv_blob is not None:
            files_bytes['dataset.csv'] = csv_blob
            included_dataset_file = 'dataset.csv'
        if isinstance(meta_obj, dict):
            files_bytes['dataset.json'] = _canonical_json(meta_obj).encode('utf-8')
            included_metadata_file = 'dataset.json'

    data_packaging: dict[str, Any] = {
        'shareable': shareable,
        'reason': share_reason,
        'sample_key': snapshot_info.get('sample_key'),
        'included_dataset_file': included_dataset_file,
        'included_metadata_file': included_metadata_file,
        'expected_dataset_sha256': snapshot_info['dataset_sha256'],
        'expected_metadata_sha256': snapshot_info['metadata_sha256'],
        'expected_row_count': int(snapshot_info['row_count']),
        'reimport_instructions': (
            '本导出包不含原始私有/本地 dataset.csv，但 report.md 第六节与 provenance.json 含逐企业财务原值，仅供本地使用；离线复算请使用原始 CSV 与口径元数据执行（只给 CSV 时操作程序不复算，不算通过）：'
            f'.isolated/bin/python -m finance_lab.replay <bundle_dir_or_zip> --csv <原始CSV路径> --meta <口径元数据JSON路径> '
            f"(预期 dataset_sha256={snapshot_info['dataset_sha256']})"
            if not shareable
            else '本导出包已随附可分享样本 dataset.csv，可直接执行离线复算。'
        ),
    }

    if ops_file is not None:
        files_bytes['ops.json'] = _canonical_json(ops_file).encode('utf-8')

    if denied_sources:
        from .research_store import missing_inputs_payload
        files_bytes = {'missing_inputs.json': _canonical_json(
            {**missing_inputs_payload(_perm_meta, denied_sources, kind='研究'),
             'dataset_sha256': snapshot_info['dataset_sha256'], 'study_id': study_id}).encode('utf-8')}
        data_packaging = {
            'shareable': False, 'reason': share_reason, 'sample_key': snapshot_info.get('sample_key'),
            'included_dataset_file': None, 'included_metadata_file': None,
            'expected_dataset_sha256': snapshot_info['dataset_sha256'],
            'expected_metadata_sha256': snapshot_info['metadata_sha256'],
            'expected_row_count': int(snapshot_info['row_count']),
            'replay_status': 'missing_inputs', 'denied_sources': denied_sources,
            'reimport_instructions': '未完成复算：缺少授权输入。请在持有原始快照的本机按研究编号复算。',
        }
        charts_manifest, sensitivity_meta, env_locks = [], None, []

    files_sha256 = {
        rel_path: _sha256_bytes(blob)
        for rel_path, blob in sorted(files_bytes.items())
    }

    manifest = {
        'bundle_version': BUNDLE_VERSION,
        'report_format_version': REPORT_FORMAT_VERSION,
        'generated_at': _utc_iso(),
        'study_id': study_id,
        'snapshot_id': snapshot_id,
        'sample_key': snapshot_info.get('sample_key'),
        'dataset_sha256': snapshot_info['dataset_sha256'],
        'metadata_sha256': snapshot_info['metadata_sha256'],
        'rule_version': snapshot_info.get('rule_version') or RULE_VERSION,
        'task_versions': task_versions_manifest,
        'dict_version': study_row[4] or DICT_VERSION,
        'skills_version': SKILLS_VERSION,
        'agent_prompt_version': prompt_version if research_session is not None else None,
        'git_commit': _git_commit_short(),
        'run_mode': run_mode,
        'model_version': model_version,
        'prompt_version': prompt_version,
        'primary_plan_id': primary_exec['plan_id'],
        'primary_result_id': primary_exec['result_id'],
        'data_packaging': data_packaging,
        'environment_locks': env_locks,
        'charts': charts_manifest,
        'sensitivity_summary': sensitivity_meta,
        'files_sha256': files_sha256,
    }
    if mandatory_runs:
        manifest['mandatory_checks_version'] = MANDATORY_CHECKS_VERSION
    if quick_ops_format:
        manifest['quick_ops_format'] = quick_ops_format
    manifest['step_comparisons_version'] = COMPARE_VERSION
    manifest_text = _canonical_json(manifest)
    files_bytes['manifest.json'] = manifest_text.encode('utf-8')

    out_dir_path: Path | None = None
    if output_dir is not None:
        out_dir_path = Path(output_dir)
        out_dir_path.mkdir(parents=True, exist_ok=True)
        for rel_path, blob in files_bytes.items():
            target = out_dir_path / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)

    return {
        'study_id': study_id,
        'snapshot_id': snapshot_id,
        'shareable': shareable,
        'output_dir': str(out_dir_path) if out_dir_path is not None else None,
        # G3-2：外发的 Markdown 与导出包同一判定；授权未确认时只给最小清单（页面查看不受影响）
        'report_md': (__import__('finance_lab.export_policy', fromlist=['minimal_report_md'])
                      .minimal_report_md(_perm_meta, kind='快速回答', ident=study_id) if denied_sources else report_md),
        'manifest': manifest,
        'plans': plans_payload,
        'calls': calls_records,
        'results': results_payload,
        'claims': claims_payload,
        'evidence': verified_evidence,
        'provenance': provenance_payload,
        'sensitivity_summary': sensitivity_meta,
        'files': files_bytes,
    }


def deepcopy_list_of_dicts(items: list[dict]) -> list[dict]:
    return [json.loads(json.dumps(item, ensure_ascii=False)) for item in items]


def build_report_bundle_zip(report_bundle: dict) -> bytes:
    """Package all generated report bundle files deterministically into an in-memory ZIP archive."""
    files = report_bundle.get('files') or {}
    buf = io.BytesIO()
    fixed_dt = (2026, 12, 13, 0, 0, 0)
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path in sorted(files):
            zi = zipfile.ZipInfo(filename=rel_path, date_time=fixed_dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, files[rel_path])
    return buf.getvalue()


def _render_report_markdown(
    *,
    study_id: str,
    question: str,
    snapshot_id: str,
    snapshot_info: dict,
    model_version: str | None,
    prompt_version: str | None,
    run_mode: str,
    shareable: bool,
    share_reason: str,
    executions: list[dict],
    primary_exec: dict,
    verified_claims: list[dict],
    rejected_claims: list[dict],
    verified_evidence: dict[str, Any],
    quarantined_evidence_notes: list[tuple[str, str]],
    provenance_companies: dict[str, dict],
    sensitivity_meta: dict[str, Any],
    mandatory_runs: list[dict] | None = None,
    research_session: dict | None,
    narrative: str | None,
    charts_manifest: list[dict],
    quick_answers: list[tuple[str, dict]] | None = None,
) -> str:
    lines: list[str] = []
    lines.append(f'# 财报研究可核验报告 · {study_id}')
    lines.append('')
    lines.append('> 本报告正文中的所有指标数值、样本名单、分子分母与组间差均由程序从只读 E1 结果与成员表重算回填；未经程序核验的解释与后续线索集中在文末人工审阅区。')
    lines.append('')
    if quick_answers:  # G2-13 A5：与页面相同的一句话回答（按操作程序结果生成并逐条核对，见 ops.json 的 answer）
        from .ops.quick_record import answer_lead

        lines.append('## 回答')
        for rid, ans in quick_answers:
            lead = answer_lead(ans)
            if lead:
                lines.append(f'- {lead}（结果 `{rid}`）' if len(quick_answers) > 1 else lead)
        lines.append('')

    lines.append('## 1. 研究元数据与数据口径')
    lines.append(f'- **研究问题**：{question}')
    lines.append(f'- **研究编号**：`{study_id}` · **数据快照**：`{snapshot_id}`')
    lines.append(f"- **数据来源与单位**：{snapshot_info.get('source_summary') or '-'} · 单位：{snapshot_info.get('unit')} · 合并范围：{snapshot_info.get('scope')}")
    lines.append(f"- **行业分类与版本**：{snapshot_info.get('industry_standard')}（{snapshot_info.get('industry_version')}）")
    lines.append(f'- **运行方式**：`{run_mode}` · **模型版本**：`{model_version or "none"}` · **提示版本**：`{prompt_version or "none"}`')
    lines.append(f'- **字典与规则版本**：指标字典 `{DICT_VERSION}` · 方法指南 `{SKILLS_VERSION}` · 计算规则 `{RULE_VERSION}`')
    lines.append(
        f'- **数据打包边界**：{"可分享（随包附带 dataset.csv）" if shareable else "仅本地（不打包原始 dataset.csv，但第 6 节与 provenance.json 含逐企业原值，仅供本地使用；复算需附 --csv 与 --meta）"} — {share_reason}'
    )
    lines.append('')

    # Primary execution section
    p_sum = primary_exec['summary']
    p_recomp = primary_exec['recomp']
    p_plan = p_recomp['canon_plan']
    lines.append('## 2. 主分析实测结果（程序回填）')
    p_task = p_plan.get('task') or 'compare'
    p_tver = p_recomp.get('task_version')
    lines.append(f"- **主方案编号**：`{primary_exec['plan_id']}` · **主结果编号**：`{primary_exec['result_id']}`")
    if p_plan.get('group_by'):
        lines.append(f"- **筛选条件**：基准年 `{p_plan.get('year')}` · 行业 `{p_plan.get('industry')}` · 分组指标 `{(p_plan.get('group_by') or {}).get('metric')}` `{((p_plan.get('group_by') or {}).get('op'))}` `{((p_plan.get('group_by') or {}).get('threshold_pp'))}`")
    else:
        lines.append(f"- **查询范围**：基准年 `{p_plan.get('year')}` · 行业 `{p_plan.get('industry')}` · {_format_plan_condition_zh(p_plan, primary_exec.get('exclude_codes'), task_version=p_tver)}")
    recs = p_sum.get('records') or []
    excluded = p_sum.get('excluded') or {}
    lines.append(f'- **样本资格**：合格 `{len(recs)}` 家，排除 `{len(excluded)}` 家。')
    if excluded:
        ex_str = '；'.join(f'`{code}`（{reason}）' for code, reason in sorted(excluded.items()))
        lines.append(f'- **排除明细**：{ex_str}')

    p_plugin = get_task(p_task, version=p_tver) if has_task(p_task, version=p_tver) else get_task('compare')
    lines.extend(p_plugin.render_primary_lines(primary_exec, p_sum, p_recomp))
    lines.append('')

    # Claims verification ledger
    lines.append('## 3. 结构化声明核验与拦截记录')
    if verified_claims:
        lines.append('### 已通过 E1 核验的声明')
        for vc in verified_claims:
            lines.append(f"- `{vc['claim_id']}`（引用 `{', '.join(vc.get('result_ids') or [])}`）：{vc['rendered_text']}")
    else:
        lines.append('- 当前主结果类型或样本状态无对应的标准比例/跨方案已核验声明。')
    if rejected_claims:
        lines.append('### 核验未通过（已拦截、未发布至实测结论）')
        for rc in rejected_claims:
            lines.append(
                f"- `{rc['claim_id']}` [状态：`rejected` · 错误码：`{rc['error_code']}` · 失败字段：`{', '.join(rc['failed_fields'])}`]：{rc['reason']}"
            )
    step_cmps = verified_evidence.get('step_comparisons') or []
    if step_cmps:
        lines.append('### 追问步骤对比（按精确分数复核）')
        for sc in step_cmps:
            lines.append(
                f"- 对比 `{sc.get('base_result_id')}`（{sc.get('base_label')}）与 `{sc.get('target_result_id')}`（{sc.get('target_label')}）：{sc.get('summary_zh')}"
            )
    lines.append('')

    # Exploratory & sensitivity findings
    lines.append('## 4. 探索性补充检查与敏感性汇总')
    extra_execs = [ex for ex in executions if ex['plan_id'] != primary_exec['plan_id']]
    if not extra_execs and not mandatory_runs:
        lines.append('- 本次研究仅执行了主分析，未运行额外补充检查。')
    elif extra_execs:
        lines.append('| 轮次 | 方案 / 结果编号 | 条件与口径 | 观察组 | 对照组 | 差值/单位 | 样本变动 |')
        lines.append('|---:|---|---|---|---|---:|---|')
        p_recs = {r['code']: r for r in p_sum.get('records') or []}
        for ex in extra_execs:
            rc = ex['recomp']
            pl = rc['canon_plan']
            cond = _format_plan_condition_zh(pl, ex.get('exclude_codes'), task_version=rc.get('task_version'))
            s_groups = ex['summary'].get('groups') or []
            obs_s = _format_group_summary_cell(rc, s_groups, 'observed')
            ctrl_s = _format_group_summary_cell(rc, s_groups, 'control')
            diff_s = _format_diff_cell(rc)
            curr_recs = {r['code']: r for r in ex['summary'].get('records') or []}
            moved = [
                f"{curr_recs[c]['name']}({c})"
                for c in sorted(set(p_recs) & set(curr_recs))
                if bool(p_recs[c].get('observed')) != bool(curr_recs[c].get('observed'))
            ]
            change_parts = []
            if ex['exclude_codes']:
                change_parts.append('移除 ' + ','.join(ex['exclude_codes']))
            if moved:
                change_parts.append('换组 ' + '、'.join(moved))
            lines.append(
                f"| {ex['round_no']} | `{ex['plan_id']}` / `{ex['result_id']}` | {cond} | {obs_s} | {ctrl_s} | {diff_s} | {'；'.join(change_parts) or '无'} |"
            )

    if mandatory_runs:
        lines.append('')
        lines.append(f'### 必跑检查清单（版本 `{MANDATORY_CHECKS_VERSION}`）')
        status_zh_map = {'completed': '已完成', 'skipped': '已跳过', 'failed': '失败'}
        for mrun in mandatory_runs:
            lines.append(
                f"- **批次 {mrun.get('batch_no', 1)}**（主结果 `{mrun.get('primary_result_id')}` · 完成 `{mrun.get('completed_count')}` · 跳过 `{mrun.get('skipped_count')}` · 失败 `{mrun.get('failed_count')}`）"
            )
            for chk in mrun.get('checks') or []:
                st_zh = status_zh_map.get(str(chk.get('status')), str(chk.get('status')))
                res_ref = f" · 输出 `{chk['result_id']}`" if chk.get('result_id') else ''
                lines.append(
                    f"  - `{chk.get('check_id')}` [{st_zh} · 引用 `{chk.get('ref_result_id')}`{res_ref}]：{chk.get('summary_zh') or chk.get('reason')}"
                )

    ev_items = verified_evidence.get('items') or []
    if isinstance(research_session, dict) or ev_items:
        lines.append('')
        lines.append('### 证据分类与敏感性解读（严格区分零差值敏感性与不可比视角）')
        bucket_defs = [
            ('supporting', '支持性一致性检查'),
            ('contrary', '敏感性或反证检查'),
            ('alternative_perspective', '替代视角检查（不与主分析直接比较）'),
            ('inconclusive', '结论未定 / 不可估计检查'),
        ]
        has_any_ev = False
        for b_key, title in bucket_defs:
            items = [it for it in ev_items if it.get('bucket') == b_key]
            if items:
                has_any_ev = True
                lines.append(f'**{title}**')
                for it in items:
                    lines.append(_describe_evidence_item(it))
        if not has_any_ev:
            lines.append('- 本次代理会话未产生对比证据条目。')

    overlaps = sensitivity_meta.get('overlapping_companies') or []
    if overlaps:
        lines.append('')
        lines.append('> **重叠敏感性提示（去重说明）**：以下公司/企业同时触发多项补充检查，相关结果反映对同一关键样本的敏感性，**不应当作多份相互独立的证据叠加计算**：')
        for ov in overlaps:
            lines.append(
                f"> - `{ov['name']}({ov['code']})` 共涉及 `{ov['check_count']}` 项检查（{', '.join(ov['checks'])}）"
            )
    lines.append('')

    # Charts inventory
    if charts_manifest:
        lines.append('## 5. 可复核图表与底表清单')
        for ch in charts_manifest:
            comp_txt = f" vs `{ch['compare_result_id']}`" if ch.get('compare_result_id') else ''
            lines.append(
                f"- `{ch['chart_type']}`（引用 `{ch['result_id']}`{comp_txt}）：图形 `{ch['svg_file']}` · 底表 `{ch['table_file']}` · 底表摘要 `{ch['table_sha256']}`"
            )
        lines.append('')

    # Source provenance traceback
    lines.append('## 6. 原值、年报页码与核验编号溯源')
    raw_unit = str(snapshot_info.get('unit') or '元')
    unit_header = (
        f'单位：元（原始数据单位为{raw_unit}，已按标准口径换算）'
        if raw_unit != '元'
        else '单位：元（CNY）'
    )
    for code, cdata in provenance_companies.items():
        lines.append(f"### {cdata['name']}（`{code}`）")
        fin_rows = cdata['financials']
        if fin_rows:
            lines.append(f'| 年度 | 报告期 | 应收账款 (`ar`) | 营业收入 (`revenue`) | 总资产 (`assets`) | 净利润 (`profit`) | {unit_header} |')
            lines.append('|---:|---|---:|---:|---:|---:|---|')
            for fr in fin_rows:
                unit_cell = f'元（原 {raw_unit}）' if raw_unit != '元' else fr['currency']
                lines.append(
                    f"| {fr['year']} | {fr['report_date']} | {fr['ar']} | {fr['revenue']} | {fr['assets']} | {fr['profit']} | {unit_cell} |"
                )
        fp_rows = cdata['field_provenance']
        if fp_rows:
            all_unverified_plain = all(
                fpr['verify_status'] == 'declared'
                and not fpr.get('matched_verification_ids')
                and not fpr.get('pages')
                for fpr in fp_rows
            )
            if all_unverified_plain:
                lines.append(f'- **原文核验汇总**：共 `{len(fp_rows)}` 项财报字段均为自报数据（declared，未核验，未附年报原文核对记录）。')
            else:
                lines.append('| 年度 | 字段 | 原文页码 | 核验状态 | 核验编号 / 依据 | 来源文档 |')
                lines.append('|---:|---|---|---|---|---|')
                for fpr in fp_rows:
                    vids = ', '.join(fpr['matched_verification_ids']) if fpr['matched_verification_ids'] else '未核验'
                    basis = fpr['verification_basis'] or '-'
                    pages = fpr['pages'] or '-'
                    loc = fpr['location'] or '-'
                    zh_status = fpr.get('verify_status_zh') or _VERIFY_STATUS_ZH.get(fpr['verify_status'], fpr['verify_status'])
                    lines.append(
                        f"| {fpr['year']} | `{fpr['field']}` | {pages} | `{fpr['verify_status']}`（{zh_status}） | `{vids}` ({basis}) | {loc} |"
                    )
        gaps = cdata['missing_verification_gaps']
        if gaps:
            lines.append(f"- **证据缺口标注**：{'；'.join(gaps)}")
        lines.append('')

    # Boundaries & limitations
    lines.append('## 7. 研究范围、边界与复算说明')
    lines.append('- **统计方法边界**：首版仅支持描述性分组比较与比例/均值差异追踪，不作因果推断或统计显著性声明；**仅为财报指标对比，不构成投资建议**。')
    lines.append('- **探索路径说明**：自主探索性检查由研究模型选择，受模型随机性影响，重复运行可能选择了不同的检验路径。')
    sample_key = snapshot_info.get('sample_key')
    if sample_key == 'demo':
        lines.append('- **样本边界**：当前使用六家虚构模拟企业样本，仅用于方法演示、口接口径测试与可复算验证，不代表真实行业规律。')
    elif sample_key == 'annual':
        lines.append('- **样本边界**：当前为两家公开年报小样本（贵州茅台、山西汾酒），差异只描述这两家企业，不代表全部制造业或白酒行业整体。')
    else:
        lines.append(f"- **样本边界**：当前样本覆盖 {snapshot_info.get('row_count', 0)} 行面板记录，结论仅适用于当前入库企业与年份窗口。")

    run_metrics = (research_session or {}).get('run_metrics') if isinstance(research_session, dict) else None
    if isinstance(run_metrics, dict):
        lines.append(
            f"- **模型运行观测边界**：本次会话记录 `executed_checks={run_metrics.get('executed_checks', 0)}`、"
            f"`completed_comparisons={run_metrics.get('completed_comparisons', 0)}`、"
            f"`rejected_requests={run_metrics.get('rejected_requests', 0)}`、"
            f"`skipped_requests={run_metrics.get('skipped_requests', 0)}`；该次数属于单次小规模运行观测，不能外推为长期模型成功率。"
        )
    lines.append(f"- **离线复算命令**：`python -m finance_lab.replay <导出包路径> {'--csv <原始CSV> --meta <口径元数据JSON>' if not shareable else ''}`")
    if not shareable:
        lines.append('- **本地数据提醒**：当前导出包已省略 `dataset.csv`，但报告第 6 节与 `provenance.json` 仍包含逐企业财务原值，**仅供本地使用，请勿作为公开样例直接对外分发**。')
    lines.append('')

    # Unverified manual review zone (strictly separated from verified facts)
    lines.append('## 8. 人工审阅区：模型说明与待核实假设（未自动核验）')
    lines.append('> 本节内容来自模型自由生成文本、外部传入说明、停止说明或待核实线索，**未经程序自动数值核验**；未实测的单家企业影响推测仅作为后续研究线索，不构成已实测发现。')
    review_items: list[tuple[str, str]] = list(quarantined_evidence_notes)
    if isinstance(research_session, dict):
        if research_session.get('stop_reason') or research_session.get('stop_explanation'):
            review_items.append(
                ('停止原因说明', f"[{research_session.get('stop_reason') or '-'}] {research_session.get('stop_explanation') or ''}")
            )
        if research_session.get('research_summary'):
            review_items.append(('模型研究小结', str(research_session['research_summary'])))
    if narrative and str(narrative).strip():
        review_items.append(('补充文字叙述', str(narrative).strip()))

    if not review_items:
        lines.append('- 无附加待审阅文字说明。')
    else:
        for label, text in review_items:
            wording_hits = _check_wording(text)
            warn = (
                f" `[措辞告警：含显著性/因果禁词 {', '.join(wording_hits)}，需人工改写]`"
                if wording_hits
                else ''
            )
            lines.append(f'- **{label}**{warn}：{text}')
    lines.append('')
    return '\n'.join(lines)
