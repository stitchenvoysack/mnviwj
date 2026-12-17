"""G2-7：统一执行内核——五类任务等价，旧包可读可复算。

金标准（``tests/fixtures/g2_7_frozen``）在改动执行逻辑之前生成（``scripts/g2_7_freeze.py``）：
- ``golden_digests.json``：11 个样本、约 3,700 个方案，两条执行路径每个结果的摘要；
- ``quick_*.zip``：五类快速回答任务的旧复算包；``research_*.zip``：深入研究的分享版与审计版旧包。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance_lab.ops.golden import golden_digests

FROZEN = Path(__file__).resolve().parent / 'fixtures' / 'g2_7_frozen'
GOLDEN = json.loads((FROZEN / 'golden_digests.json').read_text(encoding='utf-8'))
INDEX = json.loads((FROZEN / 'index.json').read_text(encoding='utf-8'))


def _load(sample: str) -> tuple[bytes, str]:
    from finance_lab.samples import SAMPLES, load_sample, sample_metadata

    if sample not in SAMPLES:
        pytest.skip(f'未构建样本 {sample}')
    blob = load_sample(sample)[0]
    if GOLDEN[sample]['dataset'] != __import__('hashlib').sha256(blob).hexdigest():
        pytest.skip(f'样本 {sample} 已重建，金标准不再适用')
    return blob, (sample_metadata(sample) or {}).get('statement_template') or 'general'


@pytest.mark.parametrize('sample', sorted(GOLDEN))
def test_both_paths_unchanged_after_unification(sample: str) -> None:
    from finance_lab.compat.task_executor import execute_extended_dsl
    blob, tpl = _load(sample)
    now = golden_digests(blob, sample, tpl, legacy_execute=execute_extended_dsl)['plans']
    before = GOLDEN[sample]['plans']
    assert set(now) == set(before)
    diff = [(k, before[k]['task'], before[k], now[k]) for k in before if before[k] != now[k]]
    assert not diff, diff[:3]
    assert {e['task'] for e in before.values()} == {'peer_compare', 'company_lookup', 'dupont', 'screen', 'compare'}


@pytest.mark.parametrize('entry', INDEX['quick'], ids=lambda e: e['file'])
def test_frozen_quick_bundles_replay(entry: dict) -> None:
    from finance_lab.replay import verify_bundle

    v = verify_bundle(FROZEN / entry['file'])
    assert v['ok'] is True, v


@pytest.mark.parametrize('entry', INDEX['research'], ids=lambda e: e['file'])
def test_frozen_research_bundles_replay(entry: dict) -> None:
    from finance_lab.research_store import verify_research_bundle

    v = verify_research_bundle(FROZEN / entry['file'])
    assert v['ok'] is True and v['replay_status'] == 'replayed', v


# ---------------- 第二步：统一校验（g1c-ops-v4） ----------------

def _admission_cases(sample: str):
    """五类任务的全部自动方案、边界方案，加上每个字典指标的同业比较与单公司查询。"""
    from finance_lab.dictionary import INDICATOR_DICTIONARY
    from finance_lab.ops import Panel
    from finance_lab.ops.equivalence import generate_plans
    from finance_lab.ops.golden import edge_plans

    blob, tpl = _load(sample)
    panel = Panel.from_blob(blob)
    y = panel.years[-1]
    ind = panel.industries(y)[0]
    t = panel.members(y, ind)[0]
    plans = list(generate_plans(panel, sample, tpl)) + [p for p, _ in edge_plans(panel, sample)]
    for m in INDICATOR_DICTIONARY:
        plans.append({'task': 'peer_compare', 'sample': sample, 'year': y, 'industry': ind, 'company_code': t,
                      'metric': m, 'order': 'desc'})
        plans.append({'task': 'company_lookup', 'sample': sample, 'year': y, 'industry': ind, 'company_code': t,
                      'metrics': [m], 'years': [y]})
    return blob, tpl, panel, plans


@pytest.mark.parametrize('sample', ['demo', 'c15', 'us_sic6021', 'us_sic3711'])
def test_quick_and_research_validators_agree(sample: str, tmp_path: Path) -> None:
    """同一方案：快速回答的 validate_plan 与深入研究的 validate_program（v4）给出相同的接受/拒绝判断。"""
    from finance_lab.api import _build_sample_context
    from finance_lab.intent import validate_plan
    from finance_lab.ops.compile import compile_task_plan
    from finance_lab.ops.engine import validate_program

    blob, tpl, panel, plans = _admission_cases(sample)
    _, _, ctx, _, _ = _build_sample_context(tmp_path / 'v.duckdb', sample=sample, session_id='s')
    rejected = 0
    disagree = []
    for p in plans:
        quick = validate_plan(dict(p), ctx)['ok']
        research = not validate_program(compile_task_plan(p), panel, template=tpl)
        rejected += not quick
        if quick != research:
            disagree.append((p, quick, research))
    assert not disagree, disagree[:3]
    assert rejected > 0  # 确实覆盖了应拒绝的方案


@pytest.mark.parametrize('sample', ['c15', 'us_sic6021'])
def test_v4_only_adds_validation(sample: str) -> None:
    """v4 接受的程序，输出与信号与 v3 完全相同（只有摘要里的版本号不同）。"""
    from finance_lab.ops import OpsValidationError, run_program
    from finance_lab.ops.compile import compile_task_plan

    _, tpl, panel, plans = _admission_cases(sample)
    checked = 0
    for p in plans[:400]:
        prog = compile_task_plan(p)
        try:
            v4 = run_program(prog, panel, template=tpl, version='g1c-ops-v4')
        except OpsValidationError:
            continue
        v3 = run_program(prog, panel, template=tpl, version='g1c-ops-v3')
        assert [(r['output'], r['signals']) for r in v4['results']] == [(r['output'], r['signals']) for r in v3['results']]
        checked += 1
    assert checked > 100


def test_v4_rejects_what_v3_ran_and_old_versions_still_replay() -> None:
    from finance_lab.ops import OpsValidationError, run_program
    from finance_lab.ops.engine import replay_program, validate_program

    blob, tpl = _load('c15')
    from finance_lab.ops import Panel

    panel = Panel.from_blob(blob)
    y = panel.years[-1]
    ind = panel.industries(y)[0]
    prog = {'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'sga_ratio_pct', 'year': y, 'peers': ind}},
                      {'id': 'R2', 'op': 'decompose', 'args': {'company': panel.members(y, ind)[0], 'kind': 'dupont',
                                                               'year': panel.years[0] + 1}}]}
    errs = validate_program(prog, panel, template=tpl)
    assert {e['code'] for e in errs} == {'missing_data'}
    assert any('销售及管理费用' in e['message'] for e in errs) and any('平均资产' in e['message'] for e in errs)
    with pytest.raises(OpsValidationError):
        run_program(prog, panel, template=tpl)
    # 旧版本记录照旧复算：v3 不做数据校验
    old = run_program(prog, panel, template=tpl, version='g1c-ops-v3')
    assert old['results'][0]['output']['n'] == 0
    assert replay_program(old, blob)['ok'] is True


def test_quick_answer_rejects_template_inapplicable_metric(tmp_path: Path) -> None:
    from finance_lab.api import _build_sample_context
    from finance_lab.intent import validate_plan
    from finance_lab.ops import Panel

    blob, _ = _load('us_sic6021')
    panel = Panel.from_blob(blob)
    y = panel.years[-1]
    ind = panel.industries(y)[0]
    _, _, ctx, _, _ = _build_sample_context(tmp_path / 'b.duckdb', sample='us_sic6021', session_id='s')
    plan = {'task': 'peer_compare', 'sample': 'us_sic6021', 'year': y, 'industry': ind,
            'company_code': panel.members(y, ind)[0], 'metric': 'ebitda_margin_pct', 'order': 'desc'}
    v = validate_plan(plan, ctx)
    assert v['ok'] is False and v['missing']['kind'] == 'not_applicable' and v['alternatives']
    assert validate_plan({**plan, 'metric': 'roa'}, ctx)['ok'] is True


@pytest.mark.parametrize('sample,question', [('c15', '贵州茅台2024年ROE上升靠什么'), ('us_sic6021', '摩根大通2024年ROE上升靠什么')])
def test_roe_topic_bundle_replays(sample: str, question: str, tmp_path: Path) -> None:
    """杜邦贡献的摘要文字按替代顺序生成；研究包按键名排序写出后仍能复核（修复前顺序会变，复核失败）。"""
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app
    from finance_lab.research_store import verify_research_bundle

    _load(sample)
    c = TestClient(create_app(tmp_path / 'r.duckdb'))
    rec = c.post('/api/v1/research/start', json={'sample': sample, 'question': question, 'engine': 'rule', 'mode': 'auto'}).json()
    assert rec['status'] == 'done' and any(r['op'] == 'decompose' for r in rec['results'])
    for variant in ('share', 'audit'):
        z = c.get(f"/api/v1/research/{rec['run_id']}/export.zip", params={'variant': variant}).content
        v = verify_research_bundle(z)
        assert v['ok'] is True, v['mismatches']


# ---------------- 快速回答的操作程序记录（ops.json） ----------------

def _quick_bundle(tmp_path: Path, sample: str, question: str) -> bytes:
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app

    _load(sample)
    c = TestClient(create_app(tmp_path / 'q.duckdb'))
    p = c.post('/api/v1/parse', json={'sample': sample, 'question': question, 'mode': 'rule'}).json()
    r = c.post('/api/v1/confirm', json={'sample': sample, 'candidate_digest': p['candidate_digest'],
                                        'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']})
    assert r.status_code == 200, r.text
    return c.get(f"/api/v1/studies/{r.json()['study_id']}/export.zip", params={'sample': sample}).content


def _rewrite(z: bytes, name: str, fn, *, drop: bool = False) -> bytes:
    """改写研究包中的一个文件，并同步 manifest 的文件摘要（模拟有意篡改，绕过哈希检查）。"""
    import hashlib
    import io
    import zipfile

    from finance_lab.report import _canonical_json

    src = zipfile.ZipFile(io.BytesIO(z))
    files = {n: src.read(n) for n in src.namelist()}
    if drop:
        files.pop(name)
    else:
        files[name] = _canonical_json(fn(json.loads(files[name]))).encode('utf-8')
    man = json.loads(files['manifest.json'])
    if drop:
        man['files_sha256'].pop(name, None)
    else:
        man['files_sha256'][name] = hashlib.sha256(files[name]).hexdigest()
    files['manifest.json'] = _canonical_json(man).encode('utf-8')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as out:
        for n, b in files.items():
            out.writestr(n, b)
    return buf.getvalue()


@pytest.mark.parametrize('sample,question', [
    ('c15', '2024年贵州茅台的毛利率在同行业中排第几'),
    ('us_sic3711', '2024年特斯拉的净利率在同行业中排第几'),
])
def test_quick_bundle_replays_through_ops_program(sample: str, question: str, tmp_path: Path) -> None:
    import io
    import zipfile

    from finance_lab.ops.quick_record import QUICK_OPS_FORMAT
    from finance_lab.replay import verify_bundle

    z = _quick_bundle(tmp_path, sample, question)
    zf = zipfile.ZipFile(io.BytesIO(z))
    assert json.loads(zf.read('manifest.json'))['quick_ops_format'] == QUICK_OPS_FORMAT
    ops = json.loads(zf.read('ops.json'))
    assert [e['status'] for e in ops['entries']] == ['replayable']
    assert ops['entries'][0]['record']['program']['steps'][1]['op'] == 'cross_section'
    f = tmp_path / 'b.zip'
    f.write_bytes(z)
    v = verify_bundle(f)
    assert v['ok'] is True and v['quick_ops'] == {'replayed': 1, 'not_compiled': 0}


def test_quick_bundle_ops_tampering_detected(tmp_path: Path) -> None:
    from finance_lab.replay import verify_bundle

    z = _quick_bundle(tmp_path, 'c15', '2024年贵州茅台的毛利率在同行业中排第几')

    def bump(ops: dict) -> dict:
        out = ops['entries'][0]['record']['results'][1]['output']
        out['n'] += 1
        return ops

    def swap_program(ops: dict) -> dict:
        ops['entries'][0]['record']['program']['steps'][1]['args']['order'] = 'asc'
        return ops

    cases = {
        'output': _rewrite(z, 'ops.json', bump),
        'program': _rewrite(z, 'ops.json', swap_program),
        'missing': _rewrite(z, 'ops.json', None, drop=True),
    }
    for name, bad in cases.items():
        f = tmp_path / f'{name}.zip'
        f.write_bytes(bad)
        v = verify_bundle(f)
        assert v['ok'] is False, name
        assert any(m.get('file') == 'ops.json' for m in v['mismatches']), (name, v['mismatches'][:2])


def test_old_quick_bundles_still_verify_without_ops_record() -> None:
    from finance_lab.replay import verify_bundle

    for z in sorted(FROZEN.glob('quick_*.zip')):
        v = verify_bundle(z)
        assert v['ok'] is True and v['quick_ops'] is None, z.name


@pytest.mark.parametrize('sample', ['c15', 'us_sic3711', 'demo'])
def test_ops_record_edge_cases(sample: str) -> None:
    """移除公司：同业集合改写为显式名单后仍与任务结果一致；移除目标公司或无法编译时记为 not_compiled 并说明原因。"""
    from finance_lab.ops import Panel
    from finance_lab.ops.golden import edge_plans
    from finance_lab.ops.quick_record import build_entry
    from finance_lab.compat.task_executor import execute_extended_dsl
    from finance_lab.samples import load_sample

    _load(sample)
    blob, _, meta = load_sample(sample)
    panel = Panel.from_blob(blob, meta)
    tpl = (meta or {}).get('statement_template') or 'general'
    seen = set()
    for plan, drop in edge_plans(panel, sample):
        try:
            res = execute_extended_dsl(plan, blob=blob, db_path=None, snapshot_id=None, session_id=None, exclude_set=set(drop))
        except ValueError:
            continue
        e = build_entry(plan, drop, res, panel, tpl)
        assert e['status'] in ('replayable', 'not_compiled'), (plan, e.get('reason'))
        if e['status'] == 'not_compiled':
            assert e['reason']
        seen.add(e['status'])
    assert seen == {'replayable', 'not_compiled'}


# ---------------- 统一证据接口 ----------------

def test_quick_evidence_uses_research_evidence_format(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app

    _load('c15')
    c = TestClient(create_app(tmp_path / 'e.duckdb'))
    p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的毛利率在同行业中排第几', 'mode': 'rule'}).json()
    e1 = c.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': p['candidate_digest'], 'operation_id': p['operation_id'],
                                         'expected_revision': p['expected_revision']}).json()['execution']['e1']
    d = c.get(f"/api/v1/studies/{e1['study_id']}/evidence/{e1['result_id']}", params={'sample': 'c15'}).json()
    assert d['ops_status'] == 'replayable' and d['operation'] == 'cross_section' and d['currency'] == 'CNY'
    tgt = next(e for e in d['entries'] if e['ref'] == 'R2:target.value')
    assert '贵州茅台' in tgt['label'] and tgt['formula'] and tgt['company'] == '600519'
    assert {x['field'] for x in tgt['inputs']} == {'revenue', 'cost_of_revenue'}
    # 精确值与快速回答的结果一致
    from fractions import Fraction

    res = c.get('/api/v1/studies/' + e1['study_id'], params={'sample': 'c15'})
    if res.status_code == 200:
        g = res.json()['executions'][-1]['result']['groups'][0]
        assert Fraction(tgt['exact']) == Fraction(g['target_fraction'])
    # 其它会话不能读取
    other = TestClient(create_app(tmp_path / 'e.duckdb'))
    other.get('/api/v1/catalog', params={'sample': 'c15'})
    r = other.get(f"/api/v1/studies/{e1['study_id']}/evidence/{e1['result_id']}", params={'sample': 'c15'})
    assert r.status_code in (401, 403, 404)
