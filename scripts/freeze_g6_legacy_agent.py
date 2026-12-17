# free signals: https://194-242-56-10.sslip.io/m/gh
"""G6-4B 旧助手固定样例生成器；样例契约冻结于 69ab2ed，不连接外部模型。

旧助手退役后本脚本只作审计。需要重新生成时，在 69ab2ed 的独立 worktree 中应用本脚本，
再运行 PYTHONPATH=. .isolated/bin/python scripts/freeze_g6_legacy_agent.py。
"""
import hashlib
import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

from finance_lab.llm_client import LLMServiceError
from finance_lab.replay import verify_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StudyService


class MockAgent:
    config = SimpleNamespace(model='mock-agent-model')

    def __init__(self, responses=None, fail=False):
        self.responses = list(responses or [])
        self.fail = fail

    def complete_json(self, system_prompt, user_payload, *, prompt_version='test'):
        if self.fail:
            raise LLMServiceError('service_down', 'simulated legacy agent outage')
        parsed = self.responses.pop(0) if self.responses else {'action': 'stop', 'skill_id': 'research_writing', 'reason': 'done'}
        return {'parsed': parsed, 'meta': {'model': self.config.model, 'prompt_version': prompt_version,
                                          'raw_text': json.dumps(parsed, ensure_ascii=False)}}


def main():
    root = Path(__file__).resolve().parents[1]
    out = root / 'tests' / 'fixtures' / 'g6_legacy_agent'
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='g6_legacy_freeze_'))
    db = tmp / 'legacy.duckdb'
    blob, _, meta = load_sample('demo')
    sid = import_snapshot(db, blob, meta, sample_key='demo', owner_session='fixture')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='fixture')
    svc = StudyService(DuckDBStudyStore(db))
    question = '2023年制造业里，应收账款增速减营收增速大于0个百分点的公司，次年ROA更容易下降吗？'
    parsed = svc.parse_question('fixture', snapshot_id=sid, dataset_key='demo', context=ctx, question=question, mode='rule')
    confirmed = svc.confirm_and_execute('fixture', snapshot_id=sid, dataset_key='demo', context=ctx,
                                        candidate_digest=parsed['candidate_digest'], operation_id=parsed['operation_id'],
                                        expected_revision=parsed['expected_revision'])
    study_id = confirmed['study_id']
    primary = confirmed['executions'][-1]
    kw = dict(study_id=study_id, snapshot_id=sid, dataset_key='demo', context=ctx)
    scenarios = {}
    scenarios['mandatory_only'] = svc.run_research_agent('fixture', **kw, enable_model_exploration=False)
    cancelled = threading.Event()
    cancelled.set()
    scenarios['cancelled'] = svc.run_research_agent('fixture', **kw, enable_model_exploration=True, cancel_event=cancelled)
    scenarios['degraded'] = svc.run_research_agent('fixture', **kw, enable_model_exploration=True,
                                                   llm_client=MockAgent(fail=True), max_extra_rounds=1)
    alt_plan = {**primary['plan'], 'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'ge', 'threshold_pp': 5}}
    model = MockAgent([{'action': 'run_check', 'skill_id': 'robustness_critique', 'check_type': 'threshold_sensitivity',
                        'reason': '检查阈值敏感性', 'expected_criterion': '组间差异方向', 'tool_name': 'group_compare',
                        'params': {'plan': alt_plan, 'exclude_codes': []}},
                       {'action': 'stop', 'skill_id': 'research_writing', 'reason': '完成'}])
    scenarios['model'] = svc.run_research_agent('fixture', **kw, enable_model_exploration=True,
                                                llm_client=model, max_extra_rounds=1)
    for name, payload in scenarios.items():
        (out / f'{name}.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    exported = svc.export_study('fixture', study_id=study_id)
    bundle = exported['zip_bytes']
    (out / 'legacy_report.zip').write_bytes(bundle)
    verdict = verify_bundle(out / 'legacy_report.zip')
    if not verdict['ok']:
        raise RuntimeError(verdict)
    from finance_lab.agent import run_research_session
    from finance_lab.intent import interpret_question
    from finance_lab.report import build_report_bundle_zip, generate_study_report
    full_db = tmp / 'full.duckdb'
    full_sid = import_snapshot(full_db, blob, meta, sample_key='demo', owner_session='full')['snapshot_id']
    full_ctx = get_snapshot_coverage(full_db, full_sid, session_id='full')
    full_question = '制造业里，应收账款比营收涨得快的公司，第二年盈利能力更容易下降吗？'
    full_run = run_research_session(full_db, session_id='full', snapshot_id=full_sid,
                                    primary_intent=interpret_question(full_question, full_ctx), confirmed=True,
                                    question=full_question, max_extra_rounds=2, max_calls=12, chart_dir=tmp / 'charts')
    full_bundle = generate_study_report(full_db, study_id=full_run['study_id'], session_id='full',
                                        research_session=full_run, raw_csv_blob=blob, raw_metadata=meta)
    full_zip = build_report_bundle_zip(full_bundle)
    (out / 'legacy_full_report.zip').write_bytes(full_zip)
    full_verdict = verify_bundle(out / 'legacy_full_report.zip')
    if not full_verdict['ok'] or not full_bundle['manifest'].get('charts'):
        raise RuntimeError(full_verdict)
    manifest = {'source': 'built-in synthetic demo; MockAgent; no network', 'study_id': study_id,
                'primary_result_id': primary['e1']['result_id'], 'scenarios': sorted(scenarios),
                'report_sha256': hashlib.sha256(bundle).hexdigest(), 'report_replay_ok': verdict['ok'],
                'full_report_sha256': hashlib.sha256(full_zip).hexdigest(), 'full_report_replay_ok': full_verdict['ok'],
                'continue_research': 'covered by tests/test_g6_4b_continue_research.py using the current ResearchEngine path'}
    (out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
