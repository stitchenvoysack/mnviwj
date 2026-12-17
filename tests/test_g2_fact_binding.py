# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G2-01：每条声明里的每个数字必须对应同一个财务事实（主体、期间、指标、单位、符号）。"""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import zipfile
from pathlib import Path

import pytest

from finance_lab.conclusion import build_catalog, reverify_conclusion, verify_fact, verify_interpretation
from finance_lab.ops import Panel, run_program
from finance_lab.research import company_names, record_digest
from finance_lab.samples import load_sample


@pytest.fixture(scope='module')
def fen():
    panel = Panel.from_blob(load_sample('c15')[0])
    fen = next(c for c in panel.codes if '汾酒' in panel.name(c))
    mao = next(c for c in panel.codes if '茅台' in panel.name(c))
    prog = {'steps': [
        {'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'debt_to_assets', 'year': 2024, 'target': fen}},
        {'id': 'R2', 'op': 'series', 'args': {'company': fen, 'metrics': ['debt_to_assets', 'gross_margin_pct'], 'years': [2023, 2024]}},
        {'id': 'R3', 'op': 'series', 'args': {'company': mao, 'metrics': ['debt_to_assets'], 'years': [2023, 2024]}},
        {'id': 'R4', 'op': 'trend', 'args': {'company': fen, 'metric': 'debt_to_assets', 'start_year': 2023, 'end_year': 2024}},
    ]}
    res = run_program(prog, panel)['results']
    return {'res': res, 'cat': build_catalog(res), 'names': company_names(panel)}


def _ok(fen, text, refs, compare=None):
    f = {'text': text, 'refs': refs, **({'compare': compare} if compare else {})}
    return verify_fact(f, fen['cat'], fen['res'], fen['names'])['ok']


def d(fen, ref):
    return fen['cat'][ref]['display']


def test_review_table(fen) -> None:
    v = d(fen, 'R1:target.value')
    assert v == '34.19%'
    ref = ['R1:target.value']
    assert _ok(fen, f'2024 年山西汾酒资产负债率为 {v}', ref)
    for bad in (f'2021 年山西汾酒资产负债率为 {v}', f'山西汾酒毛利率为 {v}', '山西汾酒资产负债率为 -34.19%',
                '山西汾酒资产负债率为 3419%', '山西汾酒资产负债率为 34.19 天'):
        assert not _ok(fen, bad, ref), bad


def test_swaps_and_units(fen) -> None:
    f23, f24 = d(fen, 'R2:metrics[0].points[0].value'), d(fen, 'R2:metrics[0].points[1].value')
    m24 = d(fen, 'R3:metrics[0].points[1].value')
    refs = ['R2:metrics[0].points[1].value', 'R3:metrics[0].points[1].value']
    # 两家公司交换数值
    assert _ok(fen, f'2024 年山西汾酒资产负债率 {f24}，贵州茅台 {m24}。', refs)
    assert not _ok(fen, f'2024 年山西汾酒资产负债率 {m24}，贵州茅台 {f24}。', refs)
    # 两期颠倒
    two = ['R2:metrics[0].points[0].value', 'R2:metrics[0].points[1].value']
    assert _ok(fen, f'山西汾酒资产负债率 2023 年为 {f23}，2024 年为 {f24}。', two)
    assert not _ok(fen, f'山西汾酒资产负债率 2023 年为 {f24}，2024 年为 {f23}。', two)
    # 百分比与百分点混用
    ch = d(fen, 'R4:change')
    assert ch.endswith('个百分点')
    assert not _ok(fen, f'山西汾酒资产负债率 2023→2024 年变化 {ch.replace(" 个百分点", "%")}。', ['R4:change'])
    # 合法舍入
    assert _ok(fen, '山西汾酒 2024 年资产负债率约为 34.2%。', ['R1:target.value'])
    assert not _ok(fen, '山西汾酒 2024 年资产负债率约为 34.3%。', ['R1:target.value'])


def test_magnitude_of_decline(fen) -> None:
    cat = fen['cat']
    ch = cat['R4:change']['value']
    assert ch < 0  # 汾酒 2023→2024 负债率下降
    mag = d(fen, 'R4:change').lstrip('-')
    assert _ok(fen, f'山西汾酒资产负债率 2023→2024 年下降 {mag}。', ['R4:change'])
    assert not _ok(fen, f'山西汾酒资产负债率 2023→2024 年变化 {mag}。', ['R4:change'])  # 没有下降语境，符号不对
    assert not _ok(fen, f'山西汾酒资产负债率 2023→2024 年上升 {mag}。', ['R4:change'])


def test_interpretation_uses_same_binding(fen) -> None:
    facts = {'F1': {'id': 'F1', 'refs': ['R1:target.value', 'R1:stats.median']}}
    v = d(fen, 'R1:target.value')
    assert verify_interpretation({'text': f'山西汾酒负债率 {v}，处于同业偏低水平。', 'based_on': ['F1']}, facts, fen['cat'], fen['names'])['ok']
    assert not verify_interpretation({'text': f'山西汾酒毛利率 {v}，处于同业偏低水平。', 'based_on': ['F1']}, facts, fen['cat'], fen['names'])['ok']
    assert not verify_interpretation({'text': f'贵州茅台负债率 {v}。', 'based_on': ['F1']}, facts, fen['cat'], fen['names'])['ok']


def test_online_and_offline_judgment_match_and_tamper_located(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app
    from finance_lab.research_store import verify_research_bundle

    c = TestClient(create_app(Path(tempfile.mkdtemp()) / 'g2.duckdb'))
    rec = c.post('/api/v1/research/start', json={'sample': 'c15', 'question': '2024年山西汾酒的资产负债率在同业中排第几',
                                                   'engine': 'rule', 'mode': 'auto'}).json()
    assert rec['status'] == 'done' and rec['conclusion']['facts']
    z = c.get(f"/api/v1/research/{rec['run_id']}/export.zip").content
    assert verify_research_bundle(z)['ok']
    # 篡改一条事实：把年份改错，并重新计算清单哈希和记录摘要（伪装成合法包）
    files = {}
    with zipfile.ZipFile(io.BytesIO(z)) as zin:
        for n in zin.namelist():
            files[n] = zin.read(n)
    obj = json.loads(files['research.json'])
    target = obj['conclusion']['facts'][0]
    target['text'] = target['text'].replace('2024', '2021', 1)
    files['research.json'] = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True).encode()
    man = json.loads(files['manifest.json'])
    man['record_digest'] = record_digest(obj)
    man['files_sha256'] = {k: hashlib.sha256(v).hexdigest() for k, v in files.items() if k != 'manifest.json'}
    files['manifest.json'] = json.dumps(man, ensure_ascii=False).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zout:
        for n, v in files.items():
            zout.writestr(n, v)
    rep = verify_research_bundle(buf.getvalue())
    assert rep['ok'] is False
    hits = [m for m in rep['mismatches'] if m.get('field') == 'conclusion']
    assert hits and hits[0]['claim_id'] == target['id'] and '2021' in hits[0]['message']
    # 在线与离线判定一致：原结论在离线复核中全部通过
    assert reverify_conclusion(rec['conclusion'], rec, company_names(Panel.from_blob(load_sample('c15')[0]))) == []
