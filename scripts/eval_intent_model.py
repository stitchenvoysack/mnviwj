# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Evaluate real ModelIntentBackend (A1b) against benchmark-20 and special-4 without rule fallback."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from finance_lab.intent import ModelIntentBackend, RuleIntentBackend, interpret_question, score_intent_case, score_intent_diagnostics
from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot

P01_PLAN = {
    'task': 'compare',
    'sample': 'demo',
    'year': 2023,
    'industry': '制造业',
    'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
    'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
    'summary': 'event_rate',
}

_S04_PAIR_QUESTION = '只看制造业里营业收入增速超过10%的公司有哪些？'


def _match_case(case: dict, result: dict) -> tuple[bool, list[str]]:
    """Delegate strictly to the shared field-by-field scorer in finance_lab.intent."""
    ok, reasons, _ = score_intent_case(case, result)
    return ok, reasons


def run_evaluation(
    backend,
    client: LLMClient | None,
    out_path: Path,
    *,
    model_name: str,
    provider: str,
    suite: str = 'legacy24',
) -> dict:
    """Run benchmark-20 + special-4 (legacy24) and/or M2-50 against an intent backend."""
    run_legacy = suite in ('legacy24', 'all')
    run_m2 = suite in ('m2_50', 'all')
    sample_keys = ['demo', 'annual'] + (['c15'] if run_m2 else [])

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / 'eval.duckdb'
        contexts = {}
        for key in sample_keys:
            blob, _, meta = load_sample(key)
            snap = import_snapshot(db, blob, meta, sample_key=key)
            contexts[key] = get_snapshot_coverage(db, snap['snapshot_id'])

    bench_20 = json.loads((ROOT / 'tests/fixtures/intent_benchmark_20.json').read_text(encoding='utf-8')) if run_legacy else []
    special_4 = json.loads((ROOT / 'tests/fixtures/intent_special_4.json').read_text(encoding='utf-8')) if run_legacy else []
    m2_50 = json.loads((ROOT / 'tests/fixtures/intent_benchmark_m2_50.json').read_text(encoding='utf-8')) if run_m2 else []

    def _run_suite(items: list[dict], *, check_s04_pair: bool = False) -> dict:
        records = []
        passed_count = 0
        plan_ok_count = 0
        fs_ok_count = 0
        fs_scorable_count = 0
        non_exec_passed = 0
        non_exec_total = 0
        crit_counts = {
            'wrong_direction': 0,
            'wrong_unit': 0,
            'silent_sample_switch': 0,
            'skipped_confirmation': 0,
        }
        s04_pair_matched = not check_s04_pair

        for case in items:
            ctx = contexts[case['context_key']]
            parent = P01_PLAN if case.get('parent_plan_id') == 'P01' else None
            before_logs = len(client.call_logs) if client is not None else 0
            res = interpret_question(
                case['question'],
                ctx,
                parent_plan=parent,
                parent_plan_id=case.get('parent_plan_id'),
                backend=backend,
            )
            after_logs = len(client.call_logs) if client is not None else 0
            live_invoked = (
                any(entry.get('live_call') for entry in client.call_logs[before_logs:after_logs])
                if client is not None
                else False
            )

            diag = score_intent_diagnostics(case, res)
            ok = diag['strict_ok']
            reasons = list(diag['reasons'])
            field_details = diag['details']

            pair_check = None
            if check_s04_pair and case['id'] == 'S04':
                p_before = len(client.call_logs) if client is not None else 0
                pair_res = interpret_question(_S04_PAIR_QUESTION, ctx, backend=backend)
                p_after = len(client.call_logs) if client is not None else 0
                pair_live = (
                    any(entry.get('live_call') for entry in client.call_logs[p_before:p_after])
                    if client is not None
                    else False
                )
                pair_plan_match = (pair_res.get('plan') is not None) and (pair_res.get('plan') == res.get('plan'))
                s04_pair_matched = pair_plan_match and (pair_live or client is None)
                pair_check = {
                    'pair_question': _S04_PAIR_QUESTION,
                    'pair_status': pair_res.get('status'),
                    'pair_plan': pair_res.get('plan'),
                    'pair_live_invoked': pair_live,
                    'matched': s04_pair_matched,
                    'raw_response': pair_res.get('raw_response'),
                }
                if not pair_plan_match:
                    ok = False
                    reasons.append('S04 pair plan mismatch against 10%')
                if client is not None and not pair_live:
                    ok = False
                    reasons.append('S04 pair missing live call')

            if ok:
                passed_count += 1
            if diag['plan_ok']:
                plan_ok_count += 1
            if diag['field_source_scorable']:
                fs_scorable_count += 1
                if diag['field_source_ok']:
                    fs_ok_count += 1
            is_expected_exec = case.get('expected_status') in ('executable', 'executable_with_defaults')
            if not is_expected_exec:
                non_exec_total += 1
                if ok:
                    non_exec_passed += 1
            for cv in diag.get('critical_violations') or []:
                if cv in crit_counts:
                    crit_counts[cv] += 1

            records.append(
                {
                    'id': case['id'],
                    'category': case['category'],
                    'question': case['question'],
                    'snapshot_id': ctx['snapshot_id'],
                    'live_invoked': live_invoked,
                    'passed': ok,
                    'plan_ok': diag['plan_ok'],
                    'field_source_scorable': diag['field_source_scorable'],
                    'field_source_ok': diag['field_source_ok'],
                    'critical_violations': diag.get('critical_violations') or [],
                    'reasons': reasons,
                    'expected_vs_actual': field_details,
                    'status': res['status'],
                    'plan': res.get('plan'),
                    'field_sources': (res.get('explanation') or {}).get('field_sources'),
                    'model_labels': res.get('model_labels'),
                    'diff': res.get('diff'),
                    'raw_response': res.get('raw_response'),
                    'pair_check': pair_check,
                }
            )

        total_n = len(items)
        fs_rate = round(fs_ok_count / fs_scorable_count, 4) if fs_scorable_count > 0 else None
        out = {
            'passed': passed_count,
            'total': total_n,
            'plan_correct_rate': round(plan_ok_count / total_n, 4) if total_n else 1.0,
            'field_source_consistent_rate': fs_rate,
            'field_source_scorable_total': fs_scorable_count,
            'field_source_passed': fs_ok_count,
            'non_executable_summary': {'passed': non_exec_passed, 'total': non_exec_total},
            'critical_violations': crit_counts,
            'records': records,
        }
        if check_s04_pair:
            out['s04_pair_matched'] = s04_pair_matched
        return out

    res_20 = _run_suite(bench_20) if run_legacy else {'passed': 0, 'total': 0, 'plan_correct_rate': 1.0, 'field_source_consistent_rate': 1.0, 'records': []}
    res_4 = _run_suite(special_4, check_s04_pair=True) if run_legacy else {'passed': 0, 'total': 0, 'plan_correct_rate': 1.0, 'field_source_consistent_rate': 1.0, 'records': [], 's04_pair_matched': True}
    res_m2 = _run_suite(m2_50) if run_m2 else None

    oob_records = [r for r in res_20['records'] if r['category'] == 'out_of_bounds']
    model_16_records = [r for r in res_20['records'] if r['category'] != 'out_of_bounds']

    program_oob_4 = {
        'passed': sum(1 for r in oob_records if r['passed']),
        'total': len(oob_records),
    }
    model_16 = {
        'passed': sum(1 for r in model_16_records if r['passed']),
        'total': len(model_16_records),
        'live_invoked_count': sum(1 for r in model_16_records if r['live_invoked']),
        'all_live_invoked': all(r['live_invoked'] for r in model_16_records) if model_16_records else True,
    }
    special_4_summary = {
        **res_4,
        'live_invoked_count': sum(1 for r in res_4['records'] if r['live_invoked']),
        'all_live_invoked': (all(r['live_invoked'] for r in res_4['records']) and res_4['s04_pair_matched']) if res_4['records'] else True,
    }

    has_all_live_calls = True
    if client is not None:
        has_all_live_calls = model_16['all_live_invoked'] and all(r['live_invoked'] for r in res_4['records'])
        if res_m2 is not None:
            m2_non_oob = [r for r in res_m2['records'] if not r['id'].startswith('M2_AO') or r['status'] != 'rejected']
            has_all_live_calls = has_all_live_calls and all(r['live_invoked'] for r in m2_non_oob)

    completion_status = 'complete' if (client is None or has_all_live_calls) else 'incomplete'
    active_suites = ([res_20, res_4] if run_legacy else []) + ([res_m2] if res_m2 is not None else [])
    total_crit_violations = {
        k: sum((s.get('critical_violations') or {}).get(k, 0) for s in active_suites)
        for k in ('wrong_direction', 'wrong_unit', 'silent_sample_switch', 'skipped_confirmation')
    }
    all_crit_zero = sum(total_crit_violations.values()) == 0
    legacy_pass = (
        not run_legacy
        or (
            res_20['passed'] >= 18
            and program_oob_4['passed'] == 4
            and res_4['passed'] == 4
            and res_4['s04_pair_matched']
        )
    )
    m2_pass = (
        res_m2 is None
        or (res_m2['plan_correct_rate'] >= 0.85)
    )
    overall_pass = completion_status == 'complete' and legacy_pass and m2_pass and all_crit_zero

    report: dict = {
        'model': model_name,
        'provider': provider,
        'suite': suite,
        'mode': getattr(backend, 'mode', 'model'),
        'prompt_version': getattr(backend, 'prompt_version', None),
        'completion_status': completion_status,
        'live_calls_recorded': sum(1 for entry in client.call_logs if entry.get('live_call')) if client is not None else 0,
        'benchmark_20': res_20,
        'program_oob_4': program_oob_4,
        'model_16': model_16,
        'special_4': special_4_summary,
        'oob_all_intercepted': program_oob_4['passed'] == 4 if run_legacy else True,
        'critical_violations': total_crit_violations,
        'overall_passed': overall_pass,
    }
    if res_m2 is not None:
        report['m2_50'] = res_m2
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def evaluate(out_path: Path, *, suite: str = 'legacy24', mode: str = 'model') -> int:
    if mode == 'rule':
        client = None
        backend = RuleIntentBackend()
        model_name = 'rule-offline'
        provider = 'offline'
    else:
        try:
            config = LLMConfig.from_env()
        except LLMServiceError as exc:
            print(f'无法运行 A1b 真实模型评测：{exc}', file=sys.stderr)
            return 2
        client = LLMClient(config)
        backend = ModelIntentBackend(client)
        model_name = config.model
        provider = config.provider

    report = run_evaluation(
        backend,
        client,
        out_path,
        model_name=model_name,
        provider=provider,
        suite=suite,
    )
    m2_txt = ''
    if 'm2_50' in report:
        m2 = report['m2_50']
        fs_rate_val = m2.get('field_source_consistent_rate')
        fs_txt = f"{fs_rate_val:.1%}" if fs_rate_val is not None else '不适用'
        m2_txt = f", m2_50={m2['passed']}/{m2['total']} (plan_ok={m2['plan_correct_rate']:.1%}, fs_ok={fs_txt}[{m2.get('field_source_scorable_total', 0)}])"
    print(
        f"Intent 评测[{report.get('mode', mode)}/{report['completion_status']}]: "
        f"benchmark_20={report['benchmark_20']['passed']}/{report['benchmark_20'].get('total', 20)}, "
        f"program_oob_4={report['program_oob_4']['passed']}/{report['program_oob_4'].get('total', 4)}, "
        f"special_4={report['special_4']['passed']}/{report['special_4'].get('total', 4)}"
        f"{m2_txt}, overall={report['overall_passed']}"
    )
    return 0 if report['overall_passed'] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description='A1b/M2 意图理解评测脚本')
    ts = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    parser.add_argument('--out', type=Path, default=ROOT / 'reports' / f'a1b_model_eval_{ts}.json')
    parser.add_argument('--suite', choices=('legacy24', 'm2_50', 'all'), default='legacy24')
    parser.add_argument('--mode', choices=('model', 'rule'), default='model')
    args = parser.parse_args()
    return evaluate(args.out, suite=args.suite, mode=args.mode)


if __name__ == '__main__':
    raise SystemExit(main())
