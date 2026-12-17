# free signals: https://194-242-56-10.sslip.io/m/gh
"""G7-3：研究进行中进程意外结束，重启后提问不能丢，未完成的原因要说清，也不能显示仍在处理。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finance_lab import task_store
from finance_lab.api import create_app
from finance_lab.research_store import ResearchStore

ROOT = Path(__file__).resolve().parents[1]
SESSION = 'sess-restart-0001'
QUESTION = '五粮液2021到2024年净现比和资产负债率'


def _open(db: Path, session: str = SESSION) -> TestClient:
    client = TestClient(create_app(db))
    client.cookies.set('fl_session_id', session)
    return client


def _start(client: TestClient, token: str, **extra) -> dict:
    body = {'sample': 'c15', 'question': QUESTION, 'engine': 'rule', 'mode': 'confirm', 'token': token, **extra}
    return client.post('/api/v1/research/start', json=body).json()


def _confirm(client: TestClient, rec: dict, token: str):
    return client.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision'], 'token': token})


def _crash(stage: str, db: Path) -> None:
    """在子进程里执行到指定阶段后立刻退出，不经过任何收尾代码。"""
    import finance_lab.api as api
    from finance_lab.research import ResearchEngine

    def die(*_a, **_k):
        os._exit(9)

    client = _open(db)
    if stage == 'plan':
        ResearchEngine.plan = die
        _start(client, 'tok-crash-plan')
    rec = _start(client, 'tok-crash-first')
    if stage == 'confirm':
        ResearchEngine.confirm = die
        _confirm(client, rec, 'tok-crash-confirm')
    rec = _confirm(client, rec, 'tok-first-confirm').json()
    api.plan_branch = die
    _start(client, 'tok-crash-follow', parent_run_id=rec['run_id'], question='改成2020到2023年')


def _after_crash(stage: str, tmp_path: Path) -> tuple[Path, TestClient]:
    db = tmp_path / 'crash.duckdb'
    code = f"from pathlib import Path; from tests.test_g7_3_restart import _crash; _crash({stage!r}, Path({str(db)!r}))"
    p = subprocess.run([sys.executable, '-W', 'ignore', '-c', code], cwd=ROOT, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 9, p.stderr[-800:]
    return db, _open(db)


def _projects(client: TestClient) -> list[dict]:
    return client.get('/api/v1/research-projects').json()['items']


def test_question_survives_a_crash_while_planning(tmp_path) -> None:
    db, client = _after_crash('plan', tmp_path)
    found = client.get('/api/v1/research/progress/tok-crash-plan').json()
    rec = client.get(f"/api/v1/research/{found['run_id']}").json()
    assert found['status'] == rec['status'] == 'failed'
    assert rec['question'] == QUESTION and '服务中断' in rec['understanding']['reason']
    assert 'index_target' not in rec and rec['results'] == []
    assert [p['project_id'] for p in _projects(client)] == [rec['project_id']]
    assert _start(client, 'tok-crash-plan')['run_id'] == rec['run_id']  # 原编号不会悄悄重跑
    assert _projects(_open(db, 'sess-other-0002')) == []
    again = _open(db)  # 再次重启不重复处理
    assert again.get(f"/api/v1/research/{rec['run_id']}").json()['revision'] == rec['revision'] and len(_projects(again)) == 1


def test_plan_can_be_confirmed_again_after_a_crash(tmp_path) -> None:
    _, client = _after_crash('confirm', tmp_path)
    run_id = client.get('/api/v1/research').json()['runs'][0]['run_id']
    rec = client.get(f'/api/v1/research/{run_id}').json()
    assert rec['status'] == 'awaiting_confirmation' and rec['interrupted'] is True and 'running' not in rec
    done = _confirm(client, rec, 'tok-retry-confirm').json()
    assert done['status'] == 'done' and done['results'] and 'interrupted' not in done
    assert 'interrupted' not in client.get(f'/api/v1/research/{run_id}').json()


def test_followup_lost_in_a_crash_stays_with_its_research(tmp_path) -> None:
    _, client = _after_crash('follow', tmp_path)
    lost = client.get('/api/v1/research/progress/tok-crash-follow').json()
    rec = client.get(f"/api/v1/research/{lost['run_id']}").json()
    parent = client.get(f"/api/v1/research/{rec['parent_run_id']}").json()
    assert rec['status'] == 'failed' and rec['question'] == '改成2020到2023年'
    assert parent['status'] == 'done' and parent['results'] and rec['project_id'] == parent['project_id']
    assert len(_projects(client)) == 1
    detail = client.get(f"/api/v1/research-projects/{rec['project_id']}").json()
    assert detail['project']['head_entry_id'] == parent['entry_id']  # 打开研究仍是上次完成的结果


@pytest.mark.parametrize('state, closed', [('interrupted', True), (None, False), ('failed', False)])
def test_only_interrupted_records_from_older_versions_are_closed(tmp_path, state, closed) -> None:
    """旧版本留下的记录没有归属信息：确认是中断的才处理，已报过错的不再冒出来。"""
    db = tmp_path / 'old.duckdb'
    client = _open(db)
    rec = _start(client, 'tok-old-record')
    store = ResearchStore(db)
    old = {**store.load(SESSION, rec['run_id']), 'run_id': 'RR_old000000001', 'request_id': 'tok-old-lost', 'status': 'new',
           'understanding': None, 'pending': None}
    store.save(SESSION, old)
    if state:
        task_store.begin(db, 'research', old['run_id'])
        if state == 'failed':
            task_store.finish(db, old['run_id'], 'failed')
    after = _open(db).get('/api/v1/research/RR_old000000001').json()
    assert after['status'] == ('failed' if closed else 'new') and bool(after.get('project_id')) is closed
