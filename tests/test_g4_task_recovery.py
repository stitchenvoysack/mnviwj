# free signals: https://194-242-56-10.sslip.io/m/gh
"""G4-1：任务持久化与重启恢复的回归用例。

覆盖：导入任务全链路、取消两阶段、重启识别遗留任务（interrupted 与 failed 分开）、
研究任务登记与终态、创建即持久化、begin 幂等、/api/v1/tasks 清单。
"""
from __future__ import annotations

import threading
import time

import pytest

from finance_lab import diagnostics as diag, task_store
from finance_lab.sources.jobs import BuildManager
from finance_lab.sources.base import BuildCancelled, SourceError
from tests.g3_baseline import environment, research_chain


def _launch_build(m: BuildManager, build):
    return m._launch({'sample': 'test_sample', 'label': '测试导入', 'sic': '0000'}, build)


def _wait_terminal(m: BuildManager, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = m.status()
        if s and s['state'] in ('done', 'cancelled', 'failed'):
            return s
        time.sleep(0.02)
    raise AssertionError('任务未进入终态')


def test_import_task_full_lifecycle(tmp_path):
    db = tmp_path / 't.duckdb'
    m = BuildManager(db)

    def build(report):
        report('download', 1, 3, '下载中')
        report('validate', 2, 3, '校验中')
        report('done', 3, 3, '完成')
        return {'members': 3, 'sample': 'test_sample'}

    job = _launch_build(m, build)
    assert _wait_terminal(m)['state'] == 'done'
    tasks = task_store.list_tasks(db)
    assert len(tasks) == 1
    t = tasks[0]
    assert t['task_id'] == job['id'] and t['kind'] == 'import'
    assert t['state'] == 'done' and t['ref_id'] == 'test_sample'
    assert t['input_version'] == '0000'
    assert t['stage'] == 'done' and t['done'] == 3 and t['total'] == 3  # 最近完成步骤保留
    assert t['finished_at']


def test_import_cancel_two_phase(tmp_path):
    db = tmp_path / 't.duckdb'
    m = BuildManager(db)
    seen = threading.Event()

    def build(report):
        report('download', 1, 5)
        seen.set()
        time.sleep(0.2)
        report('download', 2, 5)  # 取消在两次请求之间生效
        return {'members': 0}

    _launch_build(m, build)
    assert seen.wait(5)
    cancelling = m.cancel()
    assert cancelling['cancelling'] is True  # 先标取消中
    assert _wait_terminal(m)['state'] == 'cancelled'  # 工作线程确认后才已取消
    (t,) = task_store.list_tasks(db)
    assert t['state'] == 'cancelled' and t['stage'] == 'download' and t['done'] == 1


def test_import_terminal_waits_for_db_finish(tmp_path, monkeypatch):
    """落库未完成前内存仍为 running 且拒绝并发导入；落库后内存与任务表均为终态。"""
    db = tmp_path / 't.duckdb'
    m = BuildManager(db)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    real_finish = task_store.finish

    def slow_finish(*args, **kwargs):
        entered.set()
        try:
            release.wait(5)
            return real_finish(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(task_store, 'finish', slow_finish)

    def build(report):
        report('download', 1, 1)
        return {'members': 1, 'sample': 'test_sample'}

    try:
        job = _launch_build(m, build)
        assert entered.wait(5), '未进入 task_store.finish'
        # 落库期间：内存和任务表仍为 running，拒绝并发导入，取消请求仍可安全应答
        assert m.status()['state'] == 'running'
        (row,) = task_store.list_tasks(db)
        assert row['state'] == 'running'
        with pytest.raises(SourceError) as exc_info:
            _launch_build(m, lambda _report: {'members': 0})
        assert exc_info.value.code == 'build_busy'
        cancelling = m.cancel()
        assert cancelling['state'] == 'running' and cancelling['cancelling'] is True
    finally:
        release.set()
        if entered.is_set():
            finished.wait(5)

    final = _wait_terminal(m)
    assert final['id'] == job['id'] and final['state'] == 'done'
    assert final['cancelling'] is False
    assert final['finished_at'] is not None
    (t,) = task_store.list_tasks(db)
    assert t['task_id'] == job['id'] and t['state'] == 'done' and t['finished_at']


def test_import_finish_error_still_reaches_terminal_and_unblocks_next(tmp_path, monkeypatch):
    """task_store.finish 失败时仍记录诊断并进入终态，后续导入不被永久阻塞。"""
    db = tmp_path / 't.duckdb'
    m = BuildManager(db)
    entered = threading.Event()
    allow_fail = threading.Event()
    failed_done = threading.Event()
    events: list[tuple[str, dict]] = []
    real_finish = task_store.finish
    real_event = diag.event
    failed_once = False

    def failing_finish(*args, **kwargs):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            entered.set()
            try:
                allow_fail.wait(5)
                raise RuntimeError('模拟数据库写入失败')
            finally:
                failed_done.set()
        return real_finish(*args, **kwargs)

    def record_event(name, **fields):
        if name == 'task_checkpoint_failed':
            events.append((name, fields))
        return real_event(name, **fields)

    monkeypatch.setattr(task_store, 'finish', failing_finish)
    monkeypatch.setattr(diag, 'event', record_event)

    try:
        first = _launch_build(m, lambda _report: {'members': 2, 'sample': 'test_sample'})
        assert entered.wait(5), '未进入 task_store.finish'
        assert m.status()['state'] == 'running'
    finally:
        allow_fail.set()
        if entered.is_set():
            failed_done.wait(5)

    final = _wait_terminal(m)
    assert final['id'] == first['id'] and final['state'] == 'done'
    assert final['cancelling'] is False
    assert final['finished_at'] is not None
    assert ('task_checkpoint_failed', {'error_type': 'finish'}) in events

    # 后续导入仍可正常启动并完成
    second = _launch_build(m, lambda _report: {'members': 1, 'sample': 'test_sample'})
    assert second['id'] != first['id']
    second_final = _wait_terminal(m)
    assert second_final['id'] == second['id'] and second_final['state'] == 'done'
    by_id = {t['task_id']: t for t in task_store.list_tasks(db)}
    assert by_id[second['id']]['state'] == 'done' and by_id[second['id']]['finished_at']


def test_restart_marks_interrupted_and_keeps_failure_distinct(tmp_path):
    db = tmp_path / 't.duckdb'
    task_store.begin(db, 'import', 'job-running', ref_id='s1')
    task_store.begin(db, 'import', 'job-cancelling', ref_id='s2')
    task_store.begin(db, 'import', 'job-failed', ref_id='s3')
    task_store.finish(db, 'job-failed', 'failed', error='网络错误')
    task_store.begin(db, 'research', 'RR_done', ref_id='RR_done')
    task_store.finish(db, 'RR_done', 'done')
    # 模拟进程重启
    interrupted = task_store.recover(db)
    assert {t['task_id'] for t in interrupted} == {'job-running', 'job-cancelling'}
    states = {t['task_id']: t['state'] for t in task_store.list_tasks(db)}
    assert states == {'job-running': 'interrupted', 'job-cancelling': 'interrupted',
                      'job-failed': 'failed', 'RR_done': 'done'}
    # 重复执行 recover 幂等：没有新的 interrupted
    assert task_store.recover(db) == []


def test_begin_is_idempotent_for_same_task(tmp_path):
    db = tmp_path / 't.duckdb'
    task_store.begin(db, 'research', 'RR_x', ref_id='RR_x')
    task_store.begin(db, 'research', 'RR_x', ref_id='RR_x')
    task_store.heartbeat(db, 'RR_x', stage='step1', done=1, total=2)
    task_store.begin(db, 'research', 'RR_x', ref_id='RR_x')  # 逐步确认再次进入执行
    tasks = task_store.list_tasks(db)
    assert len(tasks) == 1 and tasks[0]['state'] == 'running'
    task_store.finish(db, 'RR_x', 'done')
    assert task_store.list_tasks(db)[0]['state'] == 'done'


def test_research_task_recorded_and_finished():
    with environment() as env:
        out = research_chain(env, 'c15', ['五粮液2021到2024年净现比和资产负债率'], engine='rule', export=False)
        db = env.tmp / 'g3.duckdb'
        tasks = [t for t in task_store.list_tasks(db) if t['kind'] == 'research']
        assert len(tasks) == 1 and tasks[0]['state'] == 'done'
        assert tasks[0]['ref_id'].startswith('RR_')
        assert tasks[0]['input_version']  # 快照编号作为输入版本
        r = env.client.get('/api/v1/tasks')
        assert r.status_code == 200 and len(r.json()['tasks']) == 1


def test_research_record_persisted_at_creation():
    """研究创建即入库：即使规划中断，也有可查看的记录。"""
    from tests.test_g1_research import FakeModel, _plan, _SERIES_ONE_YEAR
    with environment(FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])) as env:
        rec = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'confirm'}).json()
        got = env.client.get(f"/api/v1/research/{rec['run_id']}")
        assert got.status_code == 200
        assert got.json()['run_id'] == rec['run_id']


def test_interrupted_research_visible_in_tasks_api(tmp_path):
    """重启后：interrupted 的研究任务出现在 /api/v1/tasks，原研究记录仍可查看。"""
    with environment() as env:
        out = research_chain(env, 'c15', ['五粮液2021到2024年净现比和资产负债率'], engine='rule', export=False)
        db = env.tmp / 'g3.duckdb'
        run_id = env.client.get('/api/v1/research').json()['runs'][0]['run_id']
        # 模拟一次未完成的任务：直接登记 running，然后重启
        task_store.begin(db, 'research', 'RR_lost', ref_id='RR_lost', input_version='snap1')
        recovered = task_store.recover(db)
        assert [t['task_id'] for t in recovered] == ['RR_lost']
        tasks = env.client.get('/api/v1/tasks').json()['tasks']
        assert any(t['task_id'] == 'RR_lost' and t['state'] == 'interrupted' for t in tasks)
        got = env.client.get(f'/api/v1/research/{run_id}')
        assert got.status_code == 200  # 已完成研究不受恢复标记影响
