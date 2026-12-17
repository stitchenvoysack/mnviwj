# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B1-3 verification: finance_lab/tasks plugin registry, intent_model split, and 3-way extensibility proofs."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from finance_lab.core import ROOT, run as run_v01
from finance_lab.dictionary import DICT_VERSION, INDICATOR_DICTIONARY
from finance_lab.evidence import _canonical_params_view, create_study, register_execution
from finance_lab.import_csv import parse_and_validate_csv
from finance_lab.intent import (
    ALLOWED_TASKS,
    ModelIntentBackend as ModelFromIntent,
    _normalize_model_candidate as norm_from_intent,
    _validate_changes_schema,
    validate_plan,
)
from finance_lab.intent_model import (
    ModelIntentBackend as ModelFromSplit,
    _normalize_model_candidate as norm_from_split,
)
from finance_lab.metrics_engine import evaluate_metric
from finance_lab.compat.task_executor import compute_metric
from finance_lab.query import execute_confirmed_plan
from finance_lab.replay import _exact_stats_from_result, _recompute_from_csv_and_plan, verify_bundle
from finance_lab.report import (
    _build_exact_groups_info,
    _format_diff_cell,
    _format_group_summary_cell,
    _format_plan_condition_zh,
    build_report_bundle_zip,
    generate_study_report,
)
from finance_lab.samples import load_sample
from finance_lab.schema import FIELD_REGISTRY, is_registered_field
from finance_lab.storage import get_snapshot_coverage, import_snapshot, init_db
from finance_lab.tasks import (
    OPS_MAP,
    TaskPlugin,
    allowed_task_ids,
    get_task,
    get_task_contracts,
    has_task,
    list_tasks,
    register_task,
    unregister_task,
    validate_group_by_clause,
)
from finance_lab.tools import get_tool_schemas


def test_task_registry_and_intent_model_split():
    assert set(allowed_task_ids()) >= {'compare', 'screen'}
    assert 'compare' in ALLOWED_TASKS and 'screen' in ALLOWED_TASKS
    assert has_task('compare') and has_task('screen')
    assert len(list_tasks()) >= 2

    contracts = get_task_contracts()
    assert contracts['compare']['requires_outcome'] is True
    assert contracts['screen']['requires_outcome'] is False

    schemas = get_tool_schemas()
    assert 'compare' in schemas['group_compare']['supported_tasks']
    assert 'screen' in schemas['group_compare']['supported_tasks']
    assert contracts == schemas['group_compare']['task_contracts']

    # intent_model.py split keeps identical class/function references in intent.py
    assert ModelFromIntent is ModelFromSplit
    assert norm_from_intent is norm_from_split

    # Pre-B1 frozen ZIPs stay green under task plugin dispatch
    frozen_dir = ROOT / 'tests' / 'fixtures' / 'b0_frozen'
    assert verify_bundle(frozen_dir / 'demo_bundle.zip')['ok'] is True
    assert verify_bundle(frozen_dir / 'annual_bundle.zip')['ok'] is True
    assert verify_bundle(frozen_dir / 'private_bundle.zip', csv_path=frozen_dir / 'private.csv')['ok'] is True


def test_extensibility_add_one_field_via_registry_only(tmp_path):
    """Proof 1: adding a new field requires only registering it in schema.py (zero edits to parser/storage/query)."""
    custom_field = 'test_contract_liabilities'
    assert custom_field not in FIELD_REGISTRY
    FIELD_REGISTRY[custom_field] = {
        'field_id': custom_field,
        'zh_name': '测试合同负债',
        'statement': '资产负债表',
        'scope': '合并报表',
        'timing': '期末余额',
        'unit': '元',
        'api_endpoint': 'stock_balance_sheet_by_yearly_em',
        'api_col': 'CONTRACT_LIAB',
        'sign_rule': '非负',
        'missing_rule': '留空',
        'is_core': False,
        'verify_method': '年报资产负债表原文',
    }
    try:
        assert is_registered_field(custom_field) is True
        csv_blob = (
            f'code,name,industry,year,ar,revenue,assets,profit,{custom_field}\n'
            '600519,示例酒企,白酒制造业,2023,100,1000,2000,300,250\n'
        ).encode('utf-8')
        meta = {
            'schema_version': '2.0',
            'source': 'ext-field-proof',
            'unit': '元',
            'scope': '合并',
            'industry_version': '2012',
            'as_of': '2024-12-31',
            'kind': 'eastmoney',
            'fields': ['ar', 'revenue', 'assets', 'profit', custom_field],
        }
        parsed = parse_and_validate_csv(csv_blob, meta)
        assert parsed['rows'][0]['yuan_amounts'][custom_field] == Decimal('250.00')

        db = tmp_path / 'ext_field.duckdb'
        init_db(db)
        snap = import_snapshot(db, csv_blob, meta, sample_key='ext_field')
        assert snap['row_count'] == 1
    finally:
        FIELD_REGISTRY.pop(custom_field, None)


def test_extensibility_add_one_metric_via_dictionary_only():
    """Proof 2: adding a derived metric requires only adding its entry to dictionary.py."""
    custom_metric = 'test_ap_to_assets_pct'
    assert custom_metric not in INDICATOR_DICTIONARY
    INDICATOR_DICTIONARY[custom_metric] = {
        'metric_id': custom_metric,
        'version': DICT_VERSION,
        'zh_name': '应付占总资产比',
        'aliases': ['应付占总资产比'],
        'category': '偿债能力',
        'formula': '100 * ap[t] / assets[t]',
        'depends_on': ['ap', 'assets'],
        'unit': '%',
        'window_years': 1,
        'window_offsets': [0],
        'role': 'both',
        'scope_rule': '应付账款除以总资产',
        'anomaly_rule': 'assets <= 0 时排除',
        'available_in_v1': False,
        'alternatives': [],
        'test_cases': [],
        'kind': 'derived',
        'expr_spec': {
            'required': [('ap', [0]), ('assets', [0])],
            'guards': [{'op': 'gt0', 'field': 'assets', 'offset': 0, 'reason': '总资产非正'}],
            'missing_reason': '缺应付账款或总资产',
            'ast': ('div', ('mul', ('const', 100), ('field', 'ap', 0)), ('field', 'assets', 0)),
        },
    }
    try:
        ymap = {2023: {'ap': Fraction(150), 'assets': Fraction(600)}}
        val_engine, err_engine = evaluate_metric(custom_metric, ymap, 2023)
        val_query, err_query = compute_metric(custom_metric, ymap, 2023)
        assert err_engine is None and err_query is None
        assert val_engine == val_query == Fraction(25, 1)
    finally:
        INDICATOR_DICTIONARY.pop(custom_metric, None)


class CountAbovePlugin(TaskPlugin):
    """Minimal third task plugin supporting end-to-end validation, execution, claims, report, and replay."""

    task_id = 'count_above'
    task_version = '0.1'
    tool_name = 'group_compare'
    allowed_plan_keys = frozenset({'task', 'sample', 'year', 'industry', 'group_by'})

    def validate_plan_fields(self, plan, context, *, available_fields, available_years):
        _gb, err = validate_group_by_clause(plan, available_fields, available_years)
        return err

    def execute(self, plan, *, selected, dataset_sha256, exclude_set, excluded, compute_metric, rule_version):
        yr = int(plan['year'])
        gb = plan['group_by']
        op_fn = OPS_MAP[gb['op']]
        thr = Fraction(str(gb['threshold_pp']))
        records = []
        for code, name, ymap in selected:
            if code in exclude_set:
                excluded[code] = '已按指定条件移除'
                continue
            v, err = compute_metric(gb['metric'], ymap, yr)
            if err is not None or v is None:
                excluded[code] = err or '缺少必要字段'
                continue
            hit = op_fn(v, thr)
            records.append({'code': code, 'name': name, 'value': float(v), 'observed': hit, 'matched': hit})
        hit_n = sum(1 for r in records if r['observed'])
        groups = [{'n': hit_n, 'matched': hit_n, 'rate': hit_n / len(records) if records else None}]
        out = {
            'version': rule_version,
            'dataset': dataset_sha256,
            'params': deepcopy(plan),
            'records': records,
            'excluded': excluded,
            'groups': groups,
        }
        out['id'] = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]
        return out

    def compute_exact_stats(self, result, canon_plan):
        recs = result.get('records') or []
        obs = [r for r in recs if r.get('observed')]
        ctrl = [r for r in recs if not r.get('observed')]
        return {
            'task': self.task_id,
            'summary_kind': 'list',
            'event': 'decrease',
            'observed': {
                'n': len(obs),
                'count': len(obs),
                'rate': Fraction(len(obs), len(recs)) if recs else None,
                'mean_change': None,
                'records': obs,
            },
            'control': {
                'n': len(ctrl),
                'count': 0,
                'rate': Fraction(0),
                'mean_change': None,
                'records': ctrl,
            },
            'exact_diff_pp': None,
            'diff_pp': None,
        }

    def build_auto_claims(self, study_id, primary, make_scoped_claim_id):
        obs_n = int(primary['recomp']['observed']['n'])
        total_n = len(primary['summary'].get('records') or [])
        return [
            {
                'claim_id': make_scoped_claim_id(study_id, 'K01'),
                'kind': 'task_claim',
                'result_id': primary['result_id'],
                'matched_count': obs_n,
                'total_count': total_n,
                '_auto_generated': True,
            }
        ]

    def verify_task_claim(self, claim, *, stats, result):
        records = result.get('records') or []
        obs_n = int(stats['observed']['n'])
        total_n = len(records)
        c_matched = claim.get('matched_count')
        c_total = claim.get('total_count')
        if c_matched != obs_n or c_total != total_n:
            return {
                'ok': False,
                'failed_fields': ['matched_count', 'total_count'],
                'expected': {'matched_count': obs_n, 'total_count': total_n},
                'actual': {'matched_count': c_matched, 'total_count': c_total},
                'reason': f'达标计数 {c_matched}/{c_total} 与重算 {obs_n}/{total_n} 不一致',
                'rendered_text': None,
                'recomputed': None,
            }
        rate = float(obs_n / total_n) if total_n else 0.0
        text = f'达标计数 {obs_n}/{total_n} 家（{rate:.1%}）'
        return {
            'ok': True,
            'failed_fields': [],
            'reason': None,
            'rendered_text': text,
            'recomputed': {'matched_count': obs_n, 'total_count': total_n, 'rate': rate},
        }

    def build_exact_groups(self, recomp, summary_groups):
        obs_n = int(recomp['observed']['n'])
        rate = recomp['observed']['rate']
        return [
            {
                'group': 'observed',
                'n': obs_n,
                'matched': obs_n,
                'rate_fraction': f'{rate.numerator}/{rate.denominator}' if rate is not None else None,
                'rate': float(rate) if rate is not None else None,
            }
        ]

    def format_condition(self, plan, *, metric_labels, op_symbols, exclude_codes=None):
        gb = plan['group_by']
        return f"达标计数：{gb['metric']} {op_symbols.get(gb['op'], gb['op'])} {gb['threshold_pp']}"

    def format_group_summary(self, recomp, summary_groups, group_key):
        return f"达标 {int(recomp[group_key]['n'])} 家"

    def format_diff(self, recomp):
        return '不适用（计数）'

    def render_primary_lines(self, primary, summary, recomp):
        recs = summary.get('records') or []
        hit_recs = [r for r in recs if r.get('observed')]
        names = '、'.join(f"{r['name']}({r['code']})" for r in hit_recs) or '无'
        return [f"- **达标计数**：`{len(hit_recs)}/{len(recs)}` 家（{names}）"]


def test_extensibility_add_one_task_plugin_with_single_register(tmp_path):
    """Proof 3: adding a new task plugin works across intent, query, replay, report, and tools via 1 register call."""
    register_task(CountAbovePlugin())
    try:
        assert 'count_above' in allowed_task_ids()
        assert 'count_above' in get_tool_schemas()['group_compare']['supported_tasks']

        blob, _, _meta = load_sample('demo')
        ctx = {
            'sample': 'demo',
            'years': [2022, 2023, 2024],
            'adjacent_years': [2023],
            'industries_by_year': {'2023': ['制造业']},
            'available_fields': ['ar', 'revenue', 'assets', 'profit'],
        }
        plan = {
            'task': 'count_above',
            'sample': 'demo',
            'year': 2023,
            'industry': '制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
        }
        val = validate_plan(plan, ctx)
        assert val['ok'] is True

        intent_res = {'status': 'executable', 'validation': {'ok': True}, 'plan': val['plan']}
        ex = execute_confirmed_plan(intent_res, confirmed=True, context=ctx, blob=blob)
        recomp = _recompute_from_csv_and_plan(blob, plan)
        assert ex['result'] == recomp

        stats = _exact_stats_from_result(ex['result'])
        assert stats['task'] == 'count_above'
        assert _build_exact_groups_info(stats, ex['result']['groups'], 'count_above')[0]['matched'] == stats['observed']['n']
        assert _format_plan_condition_zh(plan).startswith('达标计数：')
        assert '达标' in _format_group_summary_cell({**stats, 'canon_plan': plan}, ex['result']['groups'], 'observed')
        assert _format_diff_cell({**stats, 'canon_plan': plan}) == '不适用（计数）'
    finally:
        unregister_task('count_above')
        assert not has_task('count_above')


def test_count_above_end_to_end_report_zip_replay_and_tamper(tmp_path):
    """P0-1: non-2-group third task works through evidence, claims, report, ZIP replay, and catches tampering."""
    register_task(CountAbovePlugin())
    try:
        blob, _, meta = load_sample('demo')
        db = tmp_path / 'count_e2e.duckdb'
        snap = import_snapshot(db, blob, meta, sample_key='demo', owner_session='sess_cnt')
        sid = snap['snapshot_id']
        ctx = get_snapshot_coverage(db, sid, session_id='sess_cnt')
        study = create_study(db, session_id='sess_cnt', snapshot_id=sid, question='统计达标企业数')

        plan = {
            'task': 'count_above',
            'sample': 'demo',
            'year': 2023,
            'industry': '制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
        }
        val = validate_plan(plan, ctx)
        assert val['ok'] is True
        ex = execute_confirmed_plan(
            {'status': 'executable', 'validation': val, 'plan': plan},
            confirmed=True,
            context=ctx,
            db_path=db,
            snapshot_id=sid,
            session_id='sess_cnt',
        )
        register_execution(db, study_id=study, session_id='sess_cnt', execution=ex, is_primary=True, round_no=1)

        out_dir = tmp_path / 'bundle'
        rep = generate_study_report(db, study_id=study, session_id='sess_cnt', output_dir=out_dir)
        assert '达标计数' in rep['report_md']
        assert len(rep['claims']['verified_claims']) == 1
        assert rep['claims']['verified_claims'][0]['kind'] == 'task_claim'

        zip_path = tmp_path / 'count_bundle.zip'
        zip_path.write_bytes(build_report_bundle_zip(rep))
        assert verify_bundle(zip_path)['ok'] is True

        # Tamper group count in results.json AND update manifest sha256 -> replay must still catch it
        res_file = out_dir / 'results.json'
        res_obj = json.loads(res_file.read_text(encoding='utf-8'))
        res_obj['results'][0]['result']['groups'][0]['n'] = 99
        res_bytes = json.dumps(res_obj, ensure_ascii=False, indent=2).encode('utf-8')
        res_file.write_bytes(res_bytes)
        mf_file = out_dir / 'manifest.json'
        mf_obj = json.loads(mf_file.read_text(encoding='utf-8'))
        mf_obj['files_sha256']['results.json'] = hashlib.sha256(res_bytes).hexdigest()
        mf_file.write_text(json.dumps(mf_obj, ensure_ascii=False, indent=2), encoding='utf-8')

        verdict = verify_bundle(out_dir)
        assert verdict['ok'] is False
        assert verdict['first_mismatch']['file'] == 'results.json'
    finally:
        unregister_task('count_above')


@pytest.mark.parametrize('tamper_kind', ['flip_observed', 'flip_matched', 'del_metric_value', 'null_metric_value'])
def test_screen_member_tampering_all_fields_rejected(tmp_path, tamper_kind):
    """P0-2: tampering observed, matched, or metric_value (deleted or nulled) in screen results must be caught."""
    blob, _, meta = load_sample('demo')
    db = tmp_path / 'scr.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='s_scr')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s_scr')
    study = create_study(db, session_id='s_scr', snapshot_id=sid, question='screen tamper')
    plan = {
        'task': 'screen',
        'sample': 'demo',
        'year': 2023,
        'industry': '制造业',
        'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
    }
    ex = execute_confirmed_plan(
        {'status': 'executable', 'validation': validate_plan(plan, ctx), 'plan': plan},
        confirmed=True,
        context=ctx,
        db_path=db,
        snapshot_id=sid,
        session_id='s_scr',
    )
    register_execution(db, study_id=study, session_id='s_scr', execution=ex, is_primary=True, round_no=1)
    out_dir = tmp_path / 'scr_bundle'
    generate_study_report(db, study_id=study, session_id='s_scr', output_dir=out_dir)
    assert verify_bundle(out_dir)['ok'] is True

    res_file = out_dir / 'results.json'
    res_obj = json.loads(res_file.read_text(encoding='utf-8'))
    rec0 = res_obj['results'][0]['result']['records'][0]
    if tamper_kind == 'flip_observed':
        rec0['observed'] = not rec0['observed']
    elif tamper_kind == 'flip_matched':
        rec0['matched'] = not rec0['matched']
    elif tamper_kind == 'del_metric_value':
        del rec0['metric_value']
    else:
        rec0['metric_value'] = None
    res_bytes = json.dumps(res_obj, ensure_ascii=False, indent=2).encode('utf-8')
    res_file.write_bytes(res_bytes)

    mf_file = out_dir / 'manifest.json'
    mf_obj = json.loads(mf_file.read_text(encoding='utf-8'))
    mf_obj['files_sha256']['results.json'] = hashlib.sha256(res_bytes).hexdigest()
    mf_file.write_text(json.dumps(mf_obj, ensure_ascii=False, indent=2), encoding='utf-8')

    verdict = verify_bundle(out_dir)
    assert verdict['ok'] is False
    assert verdict['first_mismatch']['file'] == 'results.json'


def test_groupless_task_canonicalization_and_changes_schema():
    """P1-1: group-less tasks preserve task & custom fields in _canonical_params_view and _validate_changes_schema."""

    class SingleLookupProbe(TaskPlugin):
        task_id = 'probe_company_lookup'
        task_version = '0.1'
        allowed_plan_keys = frozenset({'task', 'sample', 'year', 'industry', 'company_code'})

        def validate_plan_fields(self, plan, context, *, available_fields, available_years):
            if plan.get('company_code') not in ('001', '002'):
                return {'ok': False, 'status': 'invalid_plan', 'error': '未知 company_code'}
            return None

        def validate_change_fields(self, changes):
            if 'company_code' in changes and not isinstance(changes['company_code'], str):
                return 'company_code 必须为字符串'
            return super().validate_change_fields(changes)

    register_task(SingleLookupProbe())
    try:
        p1 = {'task': 'probe_company_lookup', 'sample': 'demo', 'year': 2023, 'industry': '制造业', 'company_code': '001'}
        p2 = {**p1, 'company_code': '002'}
        ctx = {'sample': 'demo', 'years': [2023], 'industries_by_year': {'2023': ['制造业']}, 'available_fields': ['ar']}
        assert validate_plan(p1, ctx)['ok'] is True
        c1, c2 = _canonical_params_view(p1), _canonical_params_view(p2)
        assert c1['task'] == 'probe_company_lookup' and c1 != c2

        assert _validate_changes_schema({'company_code': '002'}, parent_plan=p1) is None
        assert _validate_changes_schema({'unknown_param': 1}, parent_plan=p1) is not None
    finally:
        unregister_task('probe_company_lookup')


def test_task_version_replay_and_unknown_version_rejection(tmp_path):
    """P1-2: bundle exports task_version, replays older exported version after upgrade, and rejects unknown versions."""

    class CountV1(CountAbovePlugin):
        task_version = '0.1.0'

    class CountV2(CountAbovePlugin):
        task_version = '0.2.0'

        def execute(self, plan, **kwargs):
            # Intentionally changed threshold rule (>= instead of >) so version dispatch is observable
            adjusted = deepcopy(plan)
            adjusted['group_by'] = {**plan['group_by'], 'op': 'ge', 'threshold_pp': 999999}
            out = super().execute(adjusted, **kwargs)
            out['params'] = deepcopy(plan)
            out['id'] = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]
            return out

    register_task(CountV1())
    try:
        blob, _, meta = load_sample('demo')
        db = tmp_path / 'ver.duckdb'
        sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='s_ver')['snapshot_id']
        ctx = get_snapshot_coverage(db, sid, session_id='s_ver')
        study = create_study(db, session_id='s_ver', snapshot_id=sid, question='version replay')
        plan = {
            'task': 'count_above',
            'sample': 'demo',
            'year': 2023,
            'industry': '制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
        }
        ex = execute_confirmed_plan(
            {'status': 'executable', 'validation': validate_plan(plan, ctx), 'plan': plan},
            confirmed=True,
            context=ctx,
            db_path=db,
            snapshot_id=sid,
            session_id='s_ver',
        )
        register_execution(db, study_id=study, session_id='s_ver', execution=ex, is_primary=True, round_no=1)
        out_dir = tmp_path / 'v1_bundle'
        rep = generate_study_report(db, study_id=study, session_id='s_ver', output_dir=out_dir)
        zip_v1 = tmp_path / 'v1.zip'
        zip_v1.write_bytes(build_report_bundle_zip(rep))
        assert rep['manifest']['task_versions']['count_above'] == '0.1.0'

        # Upgrade active plugin to v0.2.0 -> old 0.1.0 ZIP must still replay against 0.1.0 implementation
        register_task(CountV2(), replace=True)
        assert verify_bundle(zip_v1)['ok'] is True

        # Unknown task_version inside bundle must be explicitly rejected, not silently replayed
        bad_dir = tmp_path / 'unknown_ver_bundle'
        bad_dir.mkdir()
        for rel, b_bytes in rep['files'].items():
            p = bad_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b_bytes)
        res_obj = json.loads((bad_dir / 'results.json').read_text(encoding='utf-8'))
        res_obj['results'][0]['task_version'] = '9.9.9'
        res_bytes = json.dumps(res_obj, ensure_ascii=False, indent=2).encode('utf-8')
        (bad_dir / 'results.json').write_bytes(res_bytes)
        mf_obj = json.loads((bad_dir / 'manifest.json').read_text(encoding='utf-8'))
        mf_obj['files_sha256']['results.json'] = hashlib.sha256(res_bytes).hexdigest()
        (bad_dir / 'manifest.json').write_text(json.dumps(mf_obj, ensure_ascii=False, indent=2), encoding='utf-8')

        unknown_verdict = verify_bundle(bad_dir)
        assert unknown_verdict['ok'] is False
        assert unknown_verdict['first_mismatch']['field'] == 'task_version'
    finally:
        unregister_task('count_above')


def test_compute_exact_stats_dispatch_and_reexport_preserve_version(tmp_path):
    """Verify replay dispatches compute_exact_stats by recorded task_version and re-export keeps historical version."""

    class CountV1(CountAbovePlugin):
        task_version = '0.1.0'

    v2_stats_calls: list[str] = []

    class CountV2(CountAbovePlugin):
        task_version = '0.2.0'

        def compute_exact_stats(self, result, canon_plan):
            v2_stats_calls.append(self.task_version)
            stats = super().compute_exact_stats(result, canon_plan)
            stats['observed'] = {**stats['observed'], 'n': 999}
            return stats

    register_task(CountV1())
    try:
        blob, _, meta = load_sample('demo')
        db = tmp_path / 'reexport.duckdb'
        sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='s_rx')['snapshot_id']
        ctx = get_snapshot_coverage(db, sid, session_id='s_rx')
        study = create_study(db, session_id='s_rx', snapshot_id=sid, question='reexport version')
        plan = {
            'task': 'count_above',
            'sample': 'demo',
            'year': 2023,
            'industry': '制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
        }
        ex = execute_confirmed_plan(
            {'status': 'executable', 'validation': validate_plan(plan, ctx), 'plan': plan},
            confirmed=True,
            context=ctx,
            db_path=db,
            snapshot_id=sid,
            session_id='s_rx',
        )
        register_execution(db, study_id=study, session_id='s_rx', execution=ex, is_primary=True, round_no=1)
        rep1 = generate_study_report(db, study_id=study, session_id='s_rx', output_dir=tmp_path / 'b1')
        zip1 = tmp_path / 'b1.zip'
        zip1.write_bytes(build_report_bundle_zip(rep1))

        # Upgrade active plugin to v2 whose compute_exact_stats diverges
        register_task(CountV2(), replace=True)

        assert verify_bundle(zip1)['ok'] is True
        assert v2_stats_calls == []

        # Re-export historical study after upgrade -> must keep recorded 0.1.0 across all bundle files
        out2 = tmp_path / 'b2'
        rep2 = generate_study_report(db, study_id=study, session_id='s_rx', output_dir=out2)
        assert rep2['manifest']['task_versions']['count_above'] == '0.1.0'
        assert json.loads((out2 / 'plans.json').read_text(encoding='utf-8'))['plans'][0]['task_version'] == '0.1.0'
        assert json.loads((out2 / 'plans.json').read_text(encoding='utf-8'))['plans'][0]['assumptions']['task_version'] == '0.1.0'
        assert json.loads((out2 / 'results.json').read_text(encoding='utf-8'))['results'][0]['task_version'] == '0.1.0'
        call_rows = [json.loads(line) for line in (out2 / 'calls.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
        assert call_rows[0]['task_version'] == '0.1.0'
        assert verify_bundle(out2)['ok'] is True
        assert v2_stats_calls == []
    finally:
        unregister_task('count_above')


@pytest.mark.parametrize('conflict_target', ['manifest', 'calls', 'plan_assumptions'])
def test_cross_file_task_version_conflicts_rejected(tmp_path, conflict_target):
    """Detect task_version conflicts across manifest.json, calls.jsonl, and plans.json assumptions."""

    class CountV1(CountAbovePlugin):
        task_version = '0.1.0'

    register_task(CountV1())
    try:
        blob, _, meta = load_sample('demo')
        db = tmp_path / 'conflict.duckdb'
        sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='s_cf')['snapshot_id']
        ctx = get_snapshot_coverage(db, sid, session_id='s_cf')
        study = create_study(db, session_id='s_cf', snapshot_id=sid, question='conflict check')
        plan = {
            'task': 'count_above',
            'sample': 'demo',
            'year': 2023,
            'industry': '制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
        }
        ex = execute_confirmed_plan(
            {'status': 'executable', 'validation': validate_plan(plan, ctx), 'plan': plan},
            confirmed=True,
            context=ctx,
            db_path=db,
            snapshot_id=sid,
            session_id='s_cf',
        )
        register_execution(db, study_id=study, session_id='s_cf', execution=ex, is_primary=True, round_no=1)
        bdir = tmp_path / 'bundle'
        generate_study_report(db, study_id=study, session_id='s_cf', output_dir=bdir)

        mf_path = bdir / 'manifest.json'
        mf_obj = json.loads(mf_path.read_text(encoding='utf-8'))

        if conflict_target == 'manifest':
            mf_obj['task_versions']['count_above'] = '9.9.9'
            expected_file = 'manifest.json'
        elif conflict_target == 'calls':
            calls_path = bdir / 'calls.jsonl'
            rows = [json.loads(ln) for ln in calls_path.read_text(encoding='utf-8').splitlines() if ln.strip()]
            rows[0]['task_version'] = '9.9.9'
            calls_bytes = ('\n'.join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + '\n').encode('utf-8')
            calls_path.write_bytes(calls_bytes)
            mf_obj['files_sha256']['calls.jsonl'] = hashlib.sha256(calls_bytes).hexdigest()
            expected_file = 'calls.jsonl'
        else:
            plans_path = bdir / 'plans.json'
            plans_obj = json.loads(plans_path.read_text(encoding='utf-8'))
            plans_obj['plans'][0]['assumptions']['task_version'] = '9.9.9'
            plans_bytes = json.dumps(plans_obj, ensure_ascii=False, indent=2).encode('utf-8')
            plans_path.write_bytes(plans_bytes)
            mf_obj['files_sha256']['plans.json'] = hashlib.sha256(plans_bytes).hexdigest()
            expected_file = 'plans.json'

        mf_path.write_text(json.dumps(mf_obj, ensure_ascii=False, indent=2), encoding='utf-8')

        verdict = verify_bundle(bdir)
        assert verdict['ok'] is False
        assert verdict['first_mismatch']['file'] == expected_file
        assert verdict['first_mismatch']['field'] == 'task_version'
    finally:
        unregister_task('count_above')
