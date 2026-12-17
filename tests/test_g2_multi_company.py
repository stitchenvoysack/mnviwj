# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-12 阶段 2：多家公司对比（company_lookup 带 company_codes）。

覆盖：公司识别区分“提到多家”与“一个名称对应多家”、规则解析、追问增删公司、
执行与精确复算、必做核对、导出后离线复核（含操作程序记录）与篡改检出。
"""
from __future__ import annotations

import io
import json
import zipfile

from finance_lab.company_resolver import resolve_company_mentions
from finance_lab.intent import RuleIntentBackend, interpret_question
from finance_lab.replay import verify_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StudyService
from tests.bundle_tools import rehash_manifest


def _c15(tmp_path):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'multi.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s1')['snapshot_id']
    return db, sid, get_snapshot_coverage(db, sid, session_id='s1')


def test_resolver_separates_several_companies_from_ambiguous_name(tmp_path):
    _, _, ctx = _c15(tmp_path)
    comps = ctx['companies']
    r = resolve_company_mentions('茅台和五粮液谁的毛利率高', comps)
    assert r['multiple'] is True and [c['code'] for c in r['companies']] == ['600519', '000858']
    one = resolve_company_mentions('茅台 2023 年 ROA', comps)
    assert one['status'] == 'resolved' and one['multiple'] is False and [c['code'] for c in one['companies']] == ['600519']
    assert resolve_company_mentions('ROE 最高的是谁', comps)['companies'] == []


def test_rule_parser_builds_comparison_and_asks_only_for_dimension(tmp_path):
    _, _, ctx = _c15(tmp_path)
    p = interpret_question('茅台和五粮液谁的毛利率高', ctx, backend=RuleIntentBackend())
    assert p['status'].startswith('executable')
    plan = p['plan']
    assert plan['task'] == 'company_lookup' and plan['company_codes'] == ['600519', '000858']
    assert plan['company_code'] == '600519' and plan['metrics'] == ['gross_margin_pct']
    assert len(plan['years']) == 3  # 未指定年份时默认近三年

    q = interpret_question('茅台和五粮液哪个厉害', ctx, backend=RuleIntentBackend())
    assert q['status'] == 'clarify' and q['clarification']['kind'] == 'compare_dimension'
    assert any('盈利能力' in o for o in q['clarification']['options'])


def test_multi_company_execute_export_replay_and_tamper(tmp_path):
    db, sid, ctx = _c15(tmp_path)
    svc = StudyService(DuckDBStudyStore(db))
    p1 = svc.parse_question('s1', snapshot_id=sid, dataset_key='c15', context=ctx,
                            question='茅台、五粮液和泸州老窖 2022 到 2024 年的净利率', mode='rule')
    assert p1['candidate']['plan']['company_codes'] == ['600519', '000858', '000568']
    c1 = svc.confirm_and_execute('s1', snapshot_id=sid, dataset_key='c15', context=ctx,
                                 candidate_digest=p1['candidate_digest'], operation_id=p1['operation_id'],
                                 expected_revision=p1['expected_revision'])
    res = c1['execution']['result']
    assert [r['code'] for r in res['records']] == ['600519', '000858', '000568']
    assert res['groups'][0]['company_codes'] == ['600519', '000858', '000568']

    # 追问：只看一家 → 回到单公司方案
    p2 = svc.parse_question('s1', snapshot_id=sid, dataset_key='c15', context=ctx, question='只看茅台', mode='rule',
                            study_id=c1['study_id'])
    assert 'company_codes' not in p2['candidate']['plan'] and p2['candidate']['plan']['company_code'] == '600519'

    run = svc.run_mandatory_checks('s1', study_id=c1['study_id'], snapshot_id=sid, dataset_key='c15', context=ctx,
                                   target_result_id=c1['execution']['e1']['result_id'])
    checks = {c['check_id']: c for c in run['checks']} if 'checks' in run else {
        c['check_id']: c for r in run.get('runs', []) for c in r.get('checks', [])}
    comp = checks['company_lookup_completeness']
    assert comp['status'] == 'completed' and comp['details']['company_codes'] == ['600519', '000858', '000568']
    assert comp['details']['total_cells'] == 9
    prov = checks['company_lookup_provenance_audit']
    assert prov['status'] == 'completed' and set(prov['details']['per_company']) == {'600519', '000858', '000568'}

    exp = svc.export_study('s1', study_id=c1['study_id'])
    assert '多家公司' in exp['report_md'] and '泸州老窖' in exp['report_md']
    zpath = tmp_path / 'multi.zip'
    zpath.write_bytes(exp['zip_bytes'])
    v = verify_bundle(zpath)
    assert v['ok'] is True, v.get('first_mismatch')

    bdir = tmp_path / 'tamper'
    with zipfile.ZipFile(io.BytesIO(exp['zip_bytes'])) as zf:
        zf.extractall(bdir)
        names = zf.namelist()
    assert 'ops.json' in names
    ops_txt = (bdir / 'ops.json').read_text(encoding='utf-8')
    assert '"replayable"' in ops_txt and '"not_compiled"' not in ops_txt
    rj = json.loads((bdir / 'results.json').read_text(encoding='utf-8'))
    rec2 = rj['results'][0]['result']['records'][1]
    pt = rec2['metrics']['net_margin']['series'][-1]
    pt['value'] = float(pt['value']) + 1.0
    rehash_manifest(bdir, 'results.json', json.dumps(rj, ensure_ascii=False, indent=2).encode('utf-8'))
    vt = verify_bundle(bdir)
    assert vt['ok'] is False


def test_b18_two_digit_years_and_duplicate_aliases(tmp_path):
    blob, _, meta = load_sample('us_sic3711')
    db = tmp_path / 'us.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='us_sic3711', owner_session='s1')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s1')
    r = interpret_question('21年到25年福特和特斯拉哪个好', ctx, backend=RuleIntentBackend())
    assert r['status'] == 'clarify' and r['clarification']['kind'] == 'compare_dimension'
    r2 = interpret_question('21年到25年福特和特斯拉哪个好 比盈利能力', ctx, backend=RuleIntentBackend())
    assert r2['plan']['company_codes'] == ['F', 'TSLA'] and r2['plan']['years'] == [2021, 2022, 2023, 2024, 2025]
    r3 = interpret_question('福特、福特汽车和特斯拉的毛利率', ctx, backend=RuleIntentBackend())
    assert r3['plan']['company_codes'] == ['F', 'TSLA']
