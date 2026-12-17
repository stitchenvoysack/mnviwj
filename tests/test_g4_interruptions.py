# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G4-1 任务 1.2：中断复现与恢复预期。

先固定预期再改实现。覆盖：取消慢研究、取消与完成同时发生、重复取消、
页面连接状态机（关闭/刷新/睡眠）、进程重启后导入任务丢失的当前行为。
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.g3_baseline import environment
from tests.test_g1_research import FakeModel, _plan, _SERIES_ONE_YEAR


class SlowModel(FakeModel):
    """规划阶段人为放慢，留出取消窗口。"""

    def __init__(self, delay_s: float, **kw):
        super().__init__(**kw)
        self.delay_s = delay_s

    def __call__(self, url, headers, payload, timeout):
        time.sleep(self.delay_s)
        return super().__call__(url, headers, payload, timeout)


def _start_with_cancel(env, token: str, cancel_delay: float):
    """在独立线程里发起研究，主线程按延迟取消；返回最终研究记录与取消响应。"""
    c = env.client
    result: dict = {}

    def start():
        result['start'] = c.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto', 'token': token})

    t = threading.Thread(target=start)
    t.start()
    time.sleep(cancel_delay)
    cancel = c.post(f'/api/v1/research/progress/{token}/cancel')
    t.join(timeout=30)
    return result.get('start'), cancel


@contextmanager
def _warmed_env(fake):
    """先跑一次规则研究完成样本导入，之后的模型研究才有稳定的取消窗口。"""
    from tests.g3_baseline import research_chain
    with environment(fake) as env:
        research_chain(env, 'c15', ['五粮液2021到2024年净现比和资产负债率'], engine='rule', export=False)
        yield env


def test_cancel_running_research_keeps_partial_results():
    fake = SlowModel(0.6, planner=[_plan(_SERIES_ONE_YEAR)])
    with _warmed_env(fake) as env:
        start, cancel = _start_with_cancel(env, 'tok-cancel-1', 0.2)
        assert cancel.status_code == 200
        body = cancel.json()
        assert body['cancelling'] is True  # 取消请求先标记，工作线程确认后才进入终态
        assert start is not None and start.status_code == 200, start and start.text
        rec = start.json()
        assert rec['status'] == 'cancelled'
        assert rec['conclusion'] is None  # 未完成的研究不提供完整结论
        assert any(a['action'] == 'cancel' for a in rec['actions'])
        # 记录已持久化，刷新后可恢复查看
        got = env.client.get(f"/api/v1/research/{rec['run_id']}")
        assert got.status_code == 200 and got.json()['status'] == 'cancelled'


def test_cancel_after_finish_reports_no_running_job():
    """取消与完成同时发生：已完成的研究保持 done，取消请求得到明确提示，终态唯一。"""
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)])
    with environment(fake) as env:
        rec = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto', 'token': 'tok-done-0001'}).json()
        assert rec['status'] in ('done', 'budget_exhausted')
        cancel = env.client.post('/api/v1/research/progress/tok-done-0001/cancel')
        assert cancel.status_code == 404  # 当前行为：没有正在运行的对应研究（KeyError → not_found）
        again = env.client.get(f"/api/v1/research/{rec['run_id']}").json()
        assert again['status'] == rec['status']  # 取消请求没有改变终态


def test_duplicate_start_same_token_returns_existing():
    """同一 token 与参数重复提交：返回既有研究，不产生第二条记录。"""
    fake = SlowModel(0.5, planner=[_plan(_SERIES_ONE_YEAR)])
    with _warmed_env(fake) as env:
        first: dict = {}
        before = {r['run_id'] for r in env.client.get('/api/v1/research').json()['runs']}

        def start():
            first['r'] = env.client.post('/api/v1/research/start', json={
                'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto', 'token': 'tok-dup-00001'})

        t = threading.Thread(target=start)
        t.start()
        time.sleep(0.15)
        dup = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的股东回报到底怎么样', 'mode': 'auto', 'token': 'tok-dup-00001'})
        t.join(timeout=30)
        assert dup.status_code == 200
        assert first['r'].status_code == 200
        assert dup.json()['run_id'] == first['r'].json()['run_id']
        after = {r['run_id'] for r in env.client.get('/api/v1/research').json()['runs']}
        assert after - before == {first['r'].json()['run_id']}


def test_cancelled_research_can_continue_with_followup():
    """取消后可追问：已取消状态属于可继续集合，沿用原快照。"""
    fake = SlowModel(0.6, planner=[_plan(_SERIES_ONE_YEAR)])
    with _warmed_env(fake) as env:
        start, _ = _start_with_cancel(env, 'tok-cancel-2', 0.2)
        rec = start.json()
        follow = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '茅台的现金流怎么样', 'mode': 'auto',
            'engine': 'rule', 'parent_run_id': rec['run_id']})
        assert follow.status_code == 200, follow.text
        assert follow.json()['snapshot']['id'] == rec['snapshot']['id']


# ---------------------------------------------------------------- 启动器 Presence 状态机

def _presence():
    from launch.launcher import Presence
    return Presence(now=1000.0)


def test_presence_close_all_pages_schedules_exit():
    p = _presence()
    p.connect('a')
    p.connect('b')
    assert not p.should_exit(1001.0)
    p.disconnect('a', 1002.0)
    assert not p.should_exit(1003.0)  # 还有 b
    p.disconnect('b', 1004.0)
    assert not p.should_exit(1005.0)  # 宽限 8 秒（刷新场景）
    assert p.should_exit(1004.0 + 8 + 0.1)


def test_presence_refresh_within_grace_survives():
    p = _presence()
    p.connect('a')
    p.disconnect('a', 1000.0)
    p.connect('a')  # 3 秒后新连接（刷新）
    assert not p.should_exit(1009.0)


def test_presence_sleep_wake_restarts_grace():
    p = _presence()
    p.connect('a')
    p.disconnect('a', 1000.0)
    # 电脑睡眠 1 小时：>30 秒无 tick 视为刚唤醒，重新给 8 秒宽限
    assert not p.should_exit(1000.0 + 3600)
    assert p.should_exit(1000.0 + 3600 + 9)  # 宽限过后、下一次 tick 未超过 30 秒前退出


def test_presence_never_connected_exits_after_first_window():
    p = _presence()
    # 每 10 秒一次 tick（模拟启动器正常循环），180 秒仍无网页连上则退出
    for t in range(1000, 1000 + 180 + 1, 10):
        assert not p.should_exit(float(t))
    assert p.should_exit(1000.0 + 180 + 11)


# ---------------------------------------------------------------- 进程重启后的任务状态（当前行为）

def test_build_manager_state_lost_on_restart():
    """复现：导入任务只在进程内存。重启后新 BuildManager 没有遗留任务记录。

    这是 G4-1 要修复的现状：任务编号、输入版本、最近完成步骤需要持久化，
    重启后应能识别遗留任务并显示可恢复步骤。本用例固定当前行为作为对照。
    """
    from finance_lab.sources.jobs import BuildManager
    m = BuildManager()
    assert m.status() is None  # 新进程：没有正在运行的任务，也查不到中断前状态


def test_build_cancel_requires_running_job():
    from finance_lab.sources.jobs import BuildManager
    from finance_lab.sources.base import SourceError
    m = BuildManager()
    with pytest.raises(SourceError):
        m.cancel()  # 没有运行中的导入时取消，明确报错而非静默成功


# ---------------------------------------------------------------- 关页后任务继续（G4-1 恢复实现）

class _FakeApp:
    def __init__(self, *, job_state=None, research_running=False):
        from types import SimpleNamespace
        bm = SimpleNamespace(status=lambda: {'state': job_state} if job_state else None)
        pr = SimpleNamespace(lock=threading.Lock(), running={('s', 't'): object()} if research_running else {})
        self.state = SimpleNamespace(build_manager=bm, progress=pr)


def _shell(app):
    from launch.launcher import Shell
    s = Shell(_presence())
    s.app = app
    return s


def test_busy_with_running_import_or_research():
    assert _shell(_FakeApp(job_state='running')).busy()
    assert _shell(_FakeApp(research_running=True)).busy()
    assert not _shell(_FakeApp(job_state='done')).busy()
    assert not _shell(_FakeApp()).busy()
    assert not _shell(None).busy()  # 应用尚未载入时不算忙碌


def test_awaiting_confirmation_is_not_busy():
    """等待用户确认的研究（progress 无运行项）不阻止退出。"""
    assert not _shell(_FakeApp(research_running=False)).busy()


def test_force_quit_overrides_busy():
    """显式停止入口：即使任务在跑也退出。"""
    from launch.launcher import Presence
    p = Presence(now=1000.0)
    assert not p.force_exit
    p.force()
    assert p.force_exit


def test_presence_quit_endpoint():
    """/api/v1/presence/quit 触发 force_exit；presence 应答带 busy 字段。"""
    import asyncio
    from launch.launcher import Shell

    shell = _shell(_FakeApp(job_state='running'))
    sent = []

    async def send(msg):
        sent.append(msg)

    async def receive():
        return {'type': 'http.disconnect'}

    async def call(path, method='POST'):
        await shell({'type': 'http', 'path': path, 'method': method,
                     'query_string': b'page=p1'}, receive, send)

    asyncio.run(call('/api/v1/presence'))
    body = [m for m in sent if m['type'] == 'http.response.body'][-1]['body']
    import json
    assert json.loads(body)['busy'] is True
    asyncio.run(call('/api/v1/presence/quit'))
    assert shell.presence.force_exit is True
