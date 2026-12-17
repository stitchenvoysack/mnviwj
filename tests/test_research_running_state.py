# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B-26：研究执行期间重新打开页面，要能看出它正在运行；重复确认不得再执行一遍。"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.research import ResearchEngine


@pytest.fixture
def held(tmp_path, monkeypatch):
    """确认后停在执行中，直到 release；calls 记录引擎实际执行了几次。"""
    app = create_app(tmp_path / 'running.duckdb')
    client = TestClient(app)
    rec = client.post('/api/v1/research/start', json={
        'sample': 'c15', 'question': '五粮液2021到2024年净现比和资产负债率', 'engine': 'rule',
        'mode': 'confirm', 'token': 'tok-b26-start'}).json()
    assert rec['status'] == 'awaiting_confirmation' and 'running' not in rec
    entered, release, calls = threading.Event(), threading.Event(), []
    original = ResearchEngine.confirm

    def slow(self, record):
        calls.append(record['run_id'])
        entered.set()
        assert release.wait(20)
        if getattr(slow, 'fail', False):
            raise RuntimeError('模拟执行失败')
        return original(self, record)

    monkeypatch.setattr(ResearchEngine, 'confirm', slow)
    out: dict = {}
    url = f"/api/v1/research/{rec['run_id']}"

    def confirm():
        try:
            out['r'] = client.post(url + '/confirm', json={'expected_revision': rec['revision'], 'token': 'tok-b26-confirm'})
        except RuntimeError as exc:
            out['error'] = exc

    worker = threading.Thread(target=confirm)
    worker.start()
    assert entered.wait(20)
    try:
        yield {'app': app, 'client': client, 'rec': rec, 'url': url, 'calls': calls, 'out': out, 'slow': slow,
               'entered': entered, 'release': release,
               'finish': lambda: (release.set(), worker.join(30))}
    finally:
        release.set()
        worker.join(30)


def directory_state(held):
    project_id = held['rec']['project_id']
    listed = held['client'].get('/api/v1/research-projects').json()
    item = next(p for p in listed['items'] if p['project_id'] == project_id)
    detail = held['client'].get(f'/api/v1/research-projects/{project_id}').json()['project']
    return item, detail


def test_reopened_research_reports_the_running_job(held):
    got = held['client'].get(held['url']).json()
    assert got['running']['token'] == 'tok-b26-confirm' and got['running']['elapsed'] >= 0
    assert held['client'].get('/api/v1/research/progress/tok-b26-confirm').status_code == 200  # 可接上进度与停止
    listed, detail = directory_state(held)
    assert listed['running'] is True and detail['running'] is True
    held['finish']()
    assert held['out']['r'].status_code == 200
    after = held['client'].get(held['url']).json()
    assert after['status'] == 'done' and 'running' not in after
    listed, detail = directory_state(held)
    assert 'running' not in listed and 'running' not in detail


@pytest.mark.parametrize('action', ['confirm', 'decline'])
def test_second_action_is_refused_before_any_execution(held, action):
    second = held['client'].post(f"{held['url']}/{action}", json={
        'expected_revision': held['rec']['revision'], 'token': 'tok-b26-second'})
    assert second.status_code == 409
    assert second.json()['detail']['code'] == 'research_running'
    held['finish']()
    assert held['out']['r'].json()['status'] == 'done'
    assert len(held['calls']) == 1


def test_failed_run_can_be_confirmed_again(held):
    held['slow'].fail = True
    held['finish']()
    held['slow'].fail = False
    got = held['client'].get(held['url']).json()
    assert got['status'] == 'awaiting_confirmation' and 'running' not in got
    listed, detail = directory_state(held)
    assert 'running' not in listed and 'running' not in detail
    again = held['client'].post(held['url'] + '/confirm', json={'expected_revision': got['revision'], 'token': 'tok-b26-again'})
    assert again.status_code == 200 and again.json()['status'] == 'done'


def test_other_session_cannot_see_the_running_job(held):
    other = TestClient(held['app'])
    listed = other.get('/api/v1/research-projects').json()
    assert listed['items'] == [] and 'running' not in listed
    r = other.get(held['url'])
    assert r.status_code in (403, 404) and 'tok-b26-confirm' not in r.text
    detail = other.get(f"/api/v1/research-projects/{held['rec']['project_id']}")
    assert detail.status_code in (403, 404) and 'running' not in detail.text


def test_followup_marks_project_with_a_head_as_running(held):
    held['finish']()
    assert held['out']['r'].status_code == 200
    listed, _ = directory_state(held)
    assert listed['head_entry_id'] and 'running' not in listed

    held['entered'].clear()
    held['release'].clear()
    followup = held['client'].post('/api/v1/research/start', json={
        'sample': 'c15', 'question': '五粮液2021到2024年净现比和资产负债率', 'engine': 'rule', 'mode': 'confirm',
        'parent_run_id': held['rec']['run_id'], 'project_id': held['rec']['project_id'], 'token': 'tok-b26-followup-start'}).json()
    assert followup['status'] == 'awaiting_confirmation'
    out = {}

    def confirm():
        out['r'] = held['client'].post(f"/api/v1/research/{followup['run_id']}/confirm", json={
            'expected_revision': followup['revision'], 'token': 'tok-b26-followup-confirm'})

    worker = threading.Thread(target=confirm)
    worker.start()
    try:
        assert held['entered'].wait(20)
        listed, detail = directory_state(held)
        assert listed['head_entry_id'] and listed['running'] is True
        assert detail['head_entry_id'] and detail['running'] is True
    finally:
        held['release'].set()
        worker.join(30)
    assert not worker.is_alive() and out['r'].status_code == 200
    listed, detail = directory_state(held)
    assert 'running' not in listed and 'running' not in detail
