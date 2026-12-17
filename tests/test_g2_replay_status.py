"""G2-05：复算分层报告；零结果记录不再返回“复算通过”。"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from finance_lab.ops import Panel
from finance_lab.research import ResearchEngine
from finance_lab.research_store import build_research_bundle, verify_research_bundle
from finance_lab.samples import load_sample


def test_unexecuted_record_reports_no_results() -> None:
    blob, _, meta = load_sample('c15')
    eng = ResearchEngine(Panel.from_blob(blob), template='general', currency='CNY', client=None)
    rec = eng.new_record('贵州茅台2024年毛利率', 'c15', 'confirm', None)
    v = verify_research_bundle(build_research_bundle(rec, blob, meta))
    assert v['ok'] is False and v['files_ok'] is True
    assert v['replay_status'] == 'no_results' and v['results_checked'] == 0
    assert '暂无可复算结果' in v['summary_zh']
    # 声称已完成却没有结果：报错
    rec['status'] = 'done'
    v2 = verify_research_bundle(build_research_bundle(rec, blob, meta))
    assert v2['replay_status'] == 'missing_results' and any(m['field'] == 'results' for m in v2['mismatches'])


def test_done_record_layers_and_cli(tmp_path: Path) -> None:
    from finance_lab.api import create_app

    c = TestClient(create_app(Path(tempfile.mkdtemp()) / 'rs.duckdb'))
    rec = c.post('/api/v1/research/start', json={'sample': 'c15', 'question': '筛选2024年毛利率高于99%的公司',
                                                   'engine': 'rule', 'mode': 'auto'}).json()
    assert rec['status'] == 'done'
    # 筛选结果为零家公司，但筛选过程仍是可复算的结果
    assert rec['results'][-1]['output']['matched_n'] == 0
    z = c.get(f"/api/v1/research/{rec['run_id']}/export.zip").content
    v = verify_research_bundle(z)
    assert v['ok'] and v['replay_status'] == 'replayed' and v['results_checked'] == len(rec['results']) >= 1
    assert v['semantic_status'] == 'verified' and v['files_ok']
    p = tmp_path / 'r.zip'
    p.write_bytes(z)
    out = subprocess.run([sys.executable, '-m', 'finance_lab.replay', str(p)], capture_output=True, text=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert out.returncode == 0 and '全部一致' in out.stdout
    # 零结果包通过命令行：非零退出并提示暂无可复算结果
    blob, _, meta = load_sample('c15')
    eng = ResearchEngine(Panel.from_blob(blob), template='general', currency='CNY', client=None)
    empty = tmp_path / 'e.zip'
    empty.write_bytes(build_research_bundle(eng.new_record('q', 'c15', 'confirm', None), blob, meta))
    out2 = subprocess.run([sys.executable, '-m', 'finance_lab.replay', str(empty)], capture_output=True, text=True,
                          cwd=Path(__file__).resolve().parents[1])
    assert out2.returncode != 0 and '暂无可复算结果' in out2.stdout
