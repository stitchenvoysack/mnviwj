# free signals: https://194-242-56-10.sslip.io/m/gh
"""双击启动器：网页全部关闭后退出、启动页、过期检查，以及两个平台的入口文件。"""
import asyncio
import importlib.util
import json
import os
import plistlib
import re
from pathlib import Path

from fastapi.testclient import TestClient

from finance_lab.api import create_app

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('line_item_launcher', ROOT / 'launch/launcher.py')
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)


def _run(p, start, stop):
    """按每秒一次检查，返回退出时刻；一直不退出返回 None。"""
    return next((t for t in range(start, stop) if p.should_exit(t)), None)


def test_exits_only_after_all_pages_close():
    p = L.Presence(0)
    p.connect('a')
    p.connect('b')
    p.disconnect('a', 10)
    assert _run(p, 0, 5000) is None  # 还有一页开着，多久都不退出
    p.disconnect('b', 5000)
    assert _run(p, 5000, 5100) == 5000 + p.GRACE + 1


def test_refresh_keeps_running_and_no_page_times_out():
    p = L.Presence(0)
    assert _run(p, 0, 1000) == p.FIRST + 1
    p = L.Presence(0)
    p.connect('a')
    p.disconnect('a', 20)
    assert _run(p, 0, 25) is None
    p.connect('b')  # 刷新后的新页
    assert _run(p, 25, 200) is None


def test_sleeping_tab_and_system_wakeup_get_more_time():
    p = L.Presence(0)
    p.connect('a')
    p.visibility('a', True, 0)
    p.visibility('a', True, 1500)  # 重复上报不重新计时
    p.disconnect('a', p.LONG_HIDDEN)
    p.should_exit(p.LONG_HIDDEN)
    assert _run(p, p.LONG_HIDDEN, 10000) == p.LONG_HIDDEN + p.SLEEPING + 1
    p = L.Presence(0)
    p.connect('a')
    p.disconnect('a', 1)
    p.should_exit(2)
    assert _run(p, 4000, 4100) == 4000 + p.GRACE + 1  # 睡眠恢复后先等网页重连


def _call(shell, path, method='GET', query='', receive=None):
    sent = []

    async def recv():
        return {'type': 'http.disconnect'}

    async def send(m):
        sent.append(m)
    asyncio.run(shell({'type': 'http', 'path': path, 'method': method, 'query_string': query.encode()}, recv, send))
    return sent[0]['status'], sent[1]['body']


def test_splash_until_app_is_loaded():
    p = L.Presence(0)
    sh = L.Shell(p)
    status, body = _call(sh, '/')
    assert status == 200 and '<title>Line Item' in body.decode()  # 再次双击靠这个标题认出已在运行
    assert _call(sh, '/api/v1/samples')[0] == 503
    assert json.loads(_call(sh, L.PRESENCE, 'POST')[1]) == {'managed': True, 'ready': False, 'error': False, 'busy': False}
    assert _call(sh, L.PRESENCE + '/stream', query='page=x')[0] == 200
    assert not p._open  # 连接断开后不留记录

    async def app(scope, receive, send):
        await L.reply(send, b'real', 'text/plain')
    sh.app = app
    assert _call(sh, '/')[1] == b'real'
    assert json.loads(_call(sh, L.PRESENCE, 'POST')[1])['ready']


def test_page_stops_asking_without_launcher(tmp_path):
    c = TestClient(create_app(tmp_path / 'a.duckdb'))
    assert c.post('/api/v1/presence').json() == {'managed': False}
    assert '<title>Line Item' in (ROOT / 'frontend/index.html').read_text(encoding='utf-8')


def test_web_is_stale(tmp_path):
    for f in ('index.html', 'package-lock.json', 'src/a.ts', 'public/x.svg'):
        (tmp_path / f).parent.mkdir(exist_ok=True)
        (tmp_path / f).write_text('x')
        os.utime(tmp_path / f, (100, 100))
    assert L.web_is_stale(tmp_path)
    (tmp_path / 'dist').mkdir()
    (tmp_path / 'dist/index.html').write_text('x')
    os.utime(tmp_path / 'dist/index.html', (200, 200))
    assert not L.web_is_stale(tmp_path)
    os.utime(tmp_path / 'src/a.ts', (300, 300))
    assert L.web_is_stale(tmp_path)


def test_entry_files():
    app = ROOT / 'Line Item.app/Contents'
    info = plistlib.loads((app / 'Info.plist').read_bytes())
    assert os.access(app / 'MacOS' / info['CFBundleExecutable'], os.X_OK)
    assert (app / f'Resources/{info["CFBundleIconFile"]}.icns').read_bytes()[:4] == b'icns'
    assert os.access(ROOT / 'launch/setup.command', os.X_OK)
    assert (ROOT / 'launch/line-item.ico').read_bytes()[:4] == b'\0\0\1\0'
    bat = (ROOT / 'Line Item.bat').read_bytes()
    bat.decode('ascii')  # 中文系统的命令行按本地编码读取，批处理里不放中文
    assert not re.search(rb'(?<!\r)\n', bat)
