# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-13 A5：页面、报告与复算包读同一份已核验内容；导出不调用模型；旧包按原版本核验。"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

import pytest

from finance_lab.content_report import REPORT_VERSION, render_report
from finance_lab.conclusion import build_catalog
from finance_lab.ops import Panel
from finance_lab.ops.quick_record import answer_lead, build_entry, build_ops_file, quick_answer, verify_ops_file
from finance_lab.replay import verify_bundle
from finance_lab.research import ResearchEngine
from finance_lab.research_store import build_research_bundle, share_record, verify_research_bundle
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, StudyService


@pytest.fixture(scope='module')
def c15():
    blob, _, meta = load_sample('c15')
    return blob, meta, Panel.from_blob(blob, meta)


@pytest.fixture(scope='module')
def research(c15):
    blob, meta, panel = c15
    eng = ResearchEngine(panel, template='general', currency='CNY', client=None)
    rec = eng.new_record('2024年贵州茅台的ROE为什么比五粮液高？', 'c15', 'auto', None)
    eng.plan(rec, {})
    eng.confirm(rec)
    assert rec['status'] == 'done' and rec['conclusion']['blocks']['items']
    return rec


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for k in sorted(files):
            zf.writestr(k, files[k])
    return buf.getvalue()


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _resign(files: dict[str, bytes]) -> dict[str, bytes]:
    mf = json.loads(files['manifest.json'])
    mf['files_sha256'] = {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items()) if k != 'manifest.json'}
    return {**files, 'manifest.json': json.dumps(mf, ensure_ascii=False).encode('utf-8')}


# ---------------------------------------------------------------- 深入研究：报告与页面同源

def test_report_follows_blocks_and_uses_only_verified_content(research) -> None:
    md = render_report(research)
    c = research['conclusion']
    blocks = c['blocks']['items']
    lead = next(b for b in blocks if b['type'] == 'answer')
    assert md.index('## 回答') < md.index(lead['text']) < md.index('## 附录 A')
    # 页面展示的每段文字、每条依据都原样出现在报告中
    for b in blocks:
        if b['type'] in ('paragraph', 'notice'):
            assert b['text'] in md
        if b['type'] == 'evidence':
            for fid in b['facts']:
                assert next(f['text'] for f in c['facts'] if f['id'] == fid) in md
    # 图在报告里写成数值表，数值与页面图表同源（同一结果的可引用数值清单）
    cat = build_catalog(research['results'], 'CNY')
    figs = [b for b in blocks if b['type'] == 'figure']  # 多个子问题时每节一张图（G2-13 A6）
    assert figs
    rows = re.findall(r'^\| (.+?) \| (.+?) \|$', md, flags=re.M)
    shown = {(lab, val) for lab, val in rows if lab not in ('项目', '---')}
    from_fig = {(e['label'], e['display']) for k, e in cat.items() for f in figs if k.startswith(f['result'] + ':')}
    assert shown and shown <= {(lab.replace('\\|', '|'), val) for lab, val in from_fig} | {(l, v) for l, v in shown if '其余' in l}
    # 附录写明版本与审计信息；分享版与完整版生成同一份报告
    assert REPORT_VERSION in md and c['version'] in md and research['dataset'] in md
    assert render_report(share_record(research)) == md


def test_research_bundle_carries_report_and_content_versions(research, c15) -> None:
    blob, meta, _ = c15
    for variant in ('share', 'audit'):
        files = _unzip(build_research_bundle(research, blob, meta, variant=variant))
        mf = json.loads(files['manifest.json'])
        assert mf['report_version'] == REPORT_VERSION
        assert mf['content_versions']['conclusion'] == research['conclusion']['version']
        assert mf['content_versions']['blocks'] == research['conclusion']['blocks']['version']
        assert mf['content_versions']['dataset_sha256'] == research['dataset']
        assert files['report.md'].decode('utf-8') == render_report(json.loads(files['research.json']))
        assert verify_research_bundle(_zip(files))['ok']


def test_tampered_report_is_detected_and_old_bundles_still_verify(research, c15) -> None:
    blob, meta, _ = c15
    files = _unzip(build_research_bundle(research, blob, meta))
    lead = answer_lead({'blocks': research['conclusion']['blocks']})
    # 改报告里的回答并重签清单：按记录重新生成的报告对不上
    bad = _resign({**files, 'report.md': files['report.md'].decode('utf-8').replace(lead, lead + '，未来还会继续扩大').encode('utf-8')})
    res = verify_research_bundle(_zip(bad))
    assert not res['ok'] and any(m['field'] == 'report' for m in res['mismatches'])
    # 旧包（A5 之前）没有 report.md：按原版本核验，照常通过
    old = {k: v for k, v in files.items() if k != 'report.md'}
    mf = json.loads(old['manifest.json'])
    for k in ('report_version', 'content_versions'):
        mf.pop(k)
    old['manifest.json'] = json.dumps(mf, ensure_ascii=False).encode('utf-8')
    assert verify_research_bundle(_zip(_resign(old)))['ok']


def test_writer_versions_are_shared_without_model_text(research) -> None:
    rec = copy.deepcopy(research)
    rec['conclusion']['writer'] = {'prompt_version': 'g2-writer-v5', 'guide_version': 'g2-13-writing-guide-v1', 'calls': 1,
                                   'latency_ms': 1.0, 'prompt_tokens': 10, 'completion_tokens': 5}
    rec['conclusion']['dropped'] = [{'id': 'F9', 'text': '模型的原始草稿', 'errors': ['x'], 'layer': 'fact'}]
    shared = share_record(rec)
    assert shared['conclusion']['writer'] == rec['conclusion']['writer']
    md = render_report(shared)
    assert 'g2-writer-v5' in md and '删去的声明：1 条' in md and '模型的原始草稿' not in md
    assert render_report(rec) == md


# ---------------------------------------------------------------- 快速回答：一句话回答与导出同源

def _quick(tmp_path: Path, question: str):
    blob, _, meta = load_sample('c15')
    db = tmp_path / 'quick.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key='c15', owner_session='s1')['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s1')
    svc = StudyService(DuckDBStudyStore(db))
    p = svc.parse_question('s1', snapshot_id=sid, dataset_key='c15', context=ctx, question=question, mode='rule')
    c = svc.confirm_and_execute('s1', snapshot_id=sid, dataset_key='c15', context=ctx, candidate_digest=p['candidate_digest'],
                                operation_id=p['operation_id'], expected_revision=p['expected_revision'])
    return svc, c, blob, meta


def test_quick_answer_page_report_and_bundle_agree(tmp_path) -> None:
    svc, c, blob, meta = _quick(tmp_path, '2024年山西汾酒的销售净利率在行业里排第几？')
    ex = c['execution']
    panel = Panel.from_blob(blob, meta)
    entry = build_entry(ex['plan'], ex.get('exclude_codes'), ex['result'], panel, 'general')
    ans = quick_answer(entry, panel, 'CNY')
    lead = answer_lead(ans)
    # 直接回答“排第几”，而不是异常值等背景信息
    assert entry['status'] == 'replayable' and '排第' in lead and '山西汾酒' in lead
    assert ans['source'] == 'rule' and ans['blocks']['items'][0]['type'] == 'answer'

    exp = svc.export_study('s1', study_id=c['study_id'])
    assert lead in exp['report_md'] and exp['report_md'].index('## 回答') < exp['report_md'].index('## 1. 研究元数据')
    files = _unzip(exp['zip_bytes'])
    ops = json.loads(files['ops.json'])
    assert [answer_lead(e.get('answer')) for e in ops['entries']] == [lead]
    zpath = tmp_path / 'q.zip'
    zpath.write_bytes(exp['zip_bytes'])
    v = verify_bundle(zpath)
    assert v['ok'] is True, v.get('first_mismatch')

    # 篡改 ops.json 中的回答（重签清单）：按操作程序结果重新生成的对不上，报告里的回答也对不上
    bdir = tmp_path / 'tamper'
    with zipfile.ZipFile(io.BytesIO(exp['zip_bytes'])) as zf:
        zf.extractall(bdir)
    bad = json.loads((bdir / 'ops.json').read_text(encoding='utf-8'))
    blk = bad['entries'][0]['answer']['blocks']['items'][0]
    blk['text'] = blk['text'].replace('排第', '稳居第')
    raw = json.dumps(bad, ensure_ascii=False, indent=2).encode('utf-8')
    (bdir / 'ops.json').write_bytes(raw)
    mf = json.loads((bdir / 'manifest.json').read_text(encoding='utf-8'))
    mf['files_sha256']['ops.json'] = hashlib.sha256(raw).hexdigest()
    (bdir / 'manifest.json').write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding='utf-8')
    vt = verify_bundle(bdir)
    assert vt['ok'] is False
    assert {m.get('field') for m in vt['mismatches']} >= {'answer'}


def test_old_ops_entries_without_answer_still_verify(tmp_path) -> None:
    svc, c, blob, meta = _quick(tmp_path, '山西汾酒2024年ROA是多少？')
    plans = [{'plan_id': c['execution']['e1']['plan_id'], 'params': c['execution']['plan']}]
    results = [{'result_id': c['execution']['e1']['result_id'], 'plan_id': c['execution']['e1']['plan_id'],
                'exclude_codes': [], 'result': c['execution']['result']}]
    ops = build_ops_file(plans, results, blob, meta, 'general')
    assert ops['entries'][0]['answer']['format'] == 'g2-13-quick-answer-v1'
    assert verify_ops_file(ops, plans, results, blob, meta)[0] == []
    old = copy.deepcopy(ops)
    old['entries'][0].pop('answer')  # G2-7 时期的记录
    assert verify_ops_file(old, plans, results, blob, meta)[0] == []


def test_screen_with_top_n_states_passed_and_kept_counts_separately(c15) -> None:
    """带“取前 N 名”的筛选：满足条件的家数与保留的家数分开写（盲读 W18/W19 发现曾把保留数写成满足数）。"""
    root = Path(__file__).parent / 'fixtures/g2_13_writing/frozen'
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    ex = json.loads((root / 'W18.json').read_text('utf-8'))['quick']['execution']
    entry = build_entry(ex['plan'], ex.get('exclude_codes'), ex['result'], panel, 'general')
    ans = quick_answer(entry, panel, 'CNY')
    lead = answer_lead(ans)
    passed = ex['result']['groups'][0]['funnel'][-1]['passed_count']
    assert passed == 8 and ex['plan']['top_n'] == 3
    assert f'{passed} 家满足全部条件' in lead and '保留前 3 家' in lead
    assert '3 家满足' not in lead
    assert not ans.get('dropped')  # 新写法的数字都能在可引用数值里核对
    # 不截断的筛选仍是原写法
    ex19 = json.loads((root / 'W19.json').read_text('utf-8'))['quick']['execution']
    e19 = build_entry(ex19['plan'], ex19.get('exclude_codes'), ex19['result'], panel, 'general')
    assert '12 家满足全部条件' in answer_lead(quick_answer(e19, panel, 'CNY')) and '保留前' not in answer_lead(quick_answer(e19, panel, 'CNY'))
