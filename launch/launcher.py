# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Line Item 启动器：打开浏览器，网页全部关闭后自动退出服务。

Mac 双击 ``Line Item.app``，Windows 双击 ``Line Item.bat``（首次之后可用带图标的快捷方式），都运行本文件。

- 默认模式：检查依赖和网页文件，缺少时打开终端窗口安装；服务已在运行时只打开网页。
- ``--setup``：在终端窗口里安装依赖、构建网页，再启动。

顶层只用标准库：首次安装前也要能运行。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIN = sys.platform == 'win32'
MAC = sys.platform == 'darwin'
VENV = ROOT / '.isolated'
VENV_PY = VENV / ('Scripts/python.exe' if WIN else 'bin/python')
LOCK = ROOT / 'requirements.lock.txt'
WEB = ROOT / 'frontend'
STATE = ROOT / 'data/launcher.json'
LOG = ROOT / 'data/logs/launcher.log'
PORT = 8000
PRESENCE = '/api/v1/presence'
MIN_PYTHON = (3, 12)


# ---------------------------------------------------------------- 网页是否还开着

class Presence:
    """网页打开期间保持一条连接；关标签页、退出浏览器或浏览器崩溃时连接都会断开。"""

    GRACE = 8  # 刷新页面时旧连接先断、新连接后到，留出间隔
    FIRST = 180  # 启动后一直没有网页连上
    LONG_HIDDEN = 30 * 60  # 在后台放了这么久才断开，多半是浏览器为省内存休眠了标签页
    SLEEPING = 30 * 60  # 上述情况多等一会儿，用户切回来仍能用

    def __init__(self, now: float):
        self._lock = threading.Lock()
        self._open: dict[str, int] = {}
        self._hidden: dict[str, float] = {}
        self._last_tick = now
        self._exit_at = now + self.FIRST
        self.force_exit = False  # G4-1：显式停止入口（/api/v1/presence/quit），即使有任务在跑也退出

    def force(self) -> None:
        with self._lock:
            self.force_exit = True

    def connect(self, page: str) -> None:
        with self._lock:
            self._open[page] = self._open.get(page, 0) + 1

    def visibility(self, page: str, hidden: bool, now: float) -> None:
        with self._lock:
            if hidden:
                self._hidden.setdefault(page, now)
            else:
                self._hidden.pop(page, None)

    def disconnect(self, page: str, now: float) -> None:
        with self._lock:
            self._open[page] -= 1
            if not self._open[page]:
                del self._open[page]
                slept = now - self._hidden.pop(page, now) >= self.LONG_HIDDEN
                self._exit_at = now + (self.SLEEPING if slept else self.GRACE)

    def should_exit(self, now: float) -> bool:
        with self._lock:
            if now - self._last_tick > 30:  # 电脑刚从睡眠恢复：重新计时，等网页连上
                self._exit_at = max(self._exit_at, now + self.GRACE)
            self._last_tick = now
            return not self._open and now > self._exit_at


# ---------------------------------------------------------------- 服务

SPLASH = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Line Item · 正在启动</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<style>body{margin:0;height:100vh;display:grid;place-content:center;justify-items:center;gap:20px;
font:16px system-ui,sans-serif;background:#F7F5F0;color:#222}img{width:88px}
@media(prefers-color-scheme:dark){body{background:#101011;color:#ddd}}</style>
<img src="/favicon.svg" alt=""><div id="m" role="status">正在启动，通常需要几秒……</div>
<script>fetch('/api/v1/presence/stream?page=splash').catch(()=>{});
async function t(){try{const r=await(await fetch('/api/v1/presence',{method:'POST'})).json();
if(r.error){document.getElementById('m').textContent='启动失败，详情见 data/logs/launcher.log';return}
if(r.ready){location.reload();return}}catch(e){}setTimeout(t,500)}t()</script></html>"""


class Shell:
    """先应答启动页，同时在后台载入正式应用；载入完成后把请求交给它。"""

    def __init__(self, presence: Presence):
        self.presence = presence
        self.app = None
        self.error = False

    def busy(self) -> bool:
        """G4-1：是否有已确认且正在运行的导入或研究。等待用户确认的研究不算。"""
        app = self.app
        if app is None:
            return False
        try:
            bm = getattr(app.state, 'build_manager', None)
            job = bm.status() if bm is not None else None
            if job and job.get('state') == 'running':
                return True
            pr = getattr(app.state, 'progress', None)
            if pr is not None:
                with pr.lock:
                    return bool(pr.running)
        except Exception:  # noqa: BLE001 - 查询失败按不忙碌，不阻断退出
            pass
        return False

    def load(self) -> None:
        try:
            from finance_lab.api import app

            async def warm():  # 应用的启动步骤只做样本预热，没有需要在退出时执行的收尾
                async with app.router.lifespan_context(app):
                    pass
            asyncio.run(warm())
            self.app = app
        except BaseException:  # noqa: BLE001 - 记录原因并告诉用户
            self.error = True
            traceback.print_exc()
            alert('启动失败，详情见 data/logs/launcher.log')

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return
        path = scope['path']
        if path.startswith(PRESENCE):
            q = urllib.parse.parse_qs(scope['query_string'].decode('latin-1'))
            page = (q.get('page') or [''])[0][:80]
        if path == f'{PRESENCE}/stream' and scope['method'] == 'GET':
            self.presence.connect(page)
            try:
                await send({'type': 'http.response.start', 'status': 200,
                            'headers': [(b'content-type', b'text/plain'), (b'cache-control', b'no-store')]})
                await send({'type': 'http.response.body', 'body': b'ok', 'more_body': True})
                while (await receive())['type'] != 'http.disconnect':
                    pass
            finally:
                self.presence.disconnect(page, time.monotonic())
        elif path == f'{PRESENCE}/quit' and scope['method'] == 'POST':
            # 显式停止：即使还有任务在跑也退出（任务检查点已持久化，重启可识别）
            self.presence.force()
            await reply(send, b'{"quitting": true}', 'application/json')
        elif path == PRESENCE and scope['method'] == 'POST':
            if 'hidden' in q:
                self.presence.visibility(page, q['hidden'][0] == '1', time.monotonic())
            body = {'managed': True, 'ready': self.app is not None, 'error': self.error, 'busy': self.busy()}
            await reply(send, json.dumps(body).encode(), 'application/json')
        elif self.app is not None:
            await self.app(scope, receive, send)
        elif path == '/favicon.svg':
            await reply(send, (WEB / 'public/favicon.svg').read_bytes(), 'image/svg+xml')
        elif path.startswith('/api/'):
            await reply(send, '{"detail":{"code":"starting","message":"服务正在启动，请稍候"}}'.encode(), 'application/json', 503)
        else:
            await reply(send, SPLASH.encode(), 'text/html; charset=utf-8')


async def reply(send, body: bytes, kind: str, status: int = 200) -> None:
    await send({'type': 'http.response.start', 'status': status,
                'headers': [(b'content-type', kind.encode()), (b'cache-control', b'no-store')]})
    await send({'type': 'http.response.body', 'body': body})


def is_ours(port: int) -> bool:
    """该端口上是否已有 Line Item（包括用 make api 启动的）。"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 系统代理不参与本机访问
        with opener.open(f'http://127.0.0.1:{port}/', timeout=20) as r:
            return '<title>Line Item' in r.read(4000).decode('utf-8', 'replace')
    except (OSError, ValueError):
        return False


def saved_port() -> int | None:
    try:
        return int(json.loads(STATE.read_text(encoding='utf-8'))['port'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def bind(port: int) -> socket.socket | None:
    with socket.socket() as probe:  # Mac 上别的程序监听所有地址时，本机地址仍能绑定成功，先试连
        probe.settimeout(1)
        if port and probe.connect_ex(('127.0.0.1', port)) == 0:
            return None
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE if WIN else socket.SO_REUSEADDR, 1)
    try:
        s.bind(('127.0.0.1', port))
        s.listen(128)
        return s
    except OSError:
        s.close()
        return None


def open_browser(port: int) -> None:
    url = f'http://127.0.0.1:{port}/'
    if os.getenv('LINE_ITEM_NO_BROWSER'):
        return
    if MAC:
        subprocess.run(['open', url], check=False)
    else:
        webbrowser.open(url)


def serve() -> None:
    deadline = time.monotonic() + 6
    while STATE.exists() and time.monotonic() < deadline:  # 上一个服务正在退出，等它放开数据库
        time.sleep(0.2)
    sock = bind(PORT)
    if sock is None and is_ours(PORT):  # 连续双击：另一个启动器刚占用端口
        open_browser(PORT)
        return
    sock = sock or bind(0)
    if sock is None:
        raise RuntimeError('没有可用的本机端口')
    port = sock.getsockname()[1]
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({'port': port, 'pid': os.getpid()}), encoding='utf-8')
    try:
        import uvicorn

        presence = Presence(time.monotonic())
        shell = Shell(presence)
        server = uvicorn.Server(uvicorn.Config(shell, lifespan='off', log_level='warning', access_log=False,
                                               timeout_graceful_shutdown=3))

        def watch() -> None:
            # G4-1：网页全部关闭后，已确认且正在运行的任务继续到完成或预算上限再退出；
            # 等待用户确认的研究不算忙碌（状态已保存）。显式停止入口优先。
            while True:
                if presence.force_exit:
                    break
                if presence.should_exit(time.monotonic()) and not shell.busy():
                    break
                time.sleep(1)
            server.should_exit = True

        threading.Thread(target=shell.load, daemon=True).start()
        threading.Thread(target=watch, daemon=True).start()
        threading.Timer(0.3, open_browser, [port]).start()
        server.run(sockets=[sock])
    finally:
        STATE.unlink(missing_ok=True)
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(0)  # 后台计算线程已在 watch 里等到安全停止点；样本和研究记录都是整体写入，不会留下半份


# ---------------------------------------------------------------- 检查与安装

def wrong_packages() -> list[str]:
    out = []
    for line in LOCK.read_text(encoding='utf-8').split():
        name, _, version = line.partition('==')
        try:
            ok = metadata.version(name) == version
        except metadata.PackageNotFoundError:
            ok = False
        if not ok:
            out.append(line)
    return out


def web_is_stale(web: Path = WEB) -> bool:
    built = web / 'dist/index.html'
    if not built.is_file():
        return True
    sources = [web / 'index.html', web / 'package-lock.json', web / 'vite.config.ts']
    for d in ('src', 'public'):
        sources += [p for p in (web / d).rglob('*') if p.is_file() and not p.name.startswith('.')]
    return max(p.stat().st_mtime for p in sources if p.exists()) > built.stat().st_mtime


def extend_path() -> None:
    """从访达启动时 PATH 只有系统目录，补上常见的安装位置。"""
    if MAC:
        os.environ['PATH'] = os.pathsep.join([os.environ.get('PATH', ''), '/opt/homebrew/bin', '/usr/local/bin'])


def run(*cmd, cwd: Path = ROOT) -> None:
    subprocess.run([str(c) for c in cmd], cwd=cwd, check=True)


def setup() -> None:
    print('\nLine Item 正在准备运行环境。首次安装需要联网，可能要几分钟。\n', flush=True)
    if sys.version_info < MIN_PYTHON:
        raise RuntimeError(f'需要 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 或更新版本，当前是 {sys.version.split()[0]}。下载：https://www.python.org/downloads/')
    works = VENV_PY.exists() and subprocess.run([str(VENV_PY), '-m', 'pip', '--version'], capture_output=True).returncode == 0
    if not works:
        run(sys.executable, '-m', 'venv', VENV)
    print('· 检查 Python 依赖', flush=True)
    run(VENV_PY, '-m', 'pip', 'install', '-q', '--disable-pip-version-check', '-i', 'https://pypi.org/simple', '-r', LOCK)
    if web_is_stale():
        npm = shutil.which('npm')
        if npm:
            installed = WEB / 'node_modules/.package-lock.json'
            if not installed.is_file() or installed.stat().st_mtime < (WEB / 'package-lock.json').stat().st_mtime:
                print('· 安装网页依赖', flush=True)
                run(npm, 'ci', cwd=WEB)
            print('· 构建网页', flush=True)
            run(npm, 'run', 'build', cwd=WEB)
        elif (WEB / 'dist/index.html').is_file():
            print('· 没有找到 Node.js，先使用已有的网页文件（可能不是最新）', flush=True)
        else:
            raise RuntimeError('需要 Node.js 22 或更新版本来构建网页。下载：https://nodejs.org/')
    if WIN:
        make_shortcut()
    spawn('--skip-check')
    print('\n准备完成，浏览器即将打开。这个窗口可以关闭。', flush=True)


def make_shortcut() -> None:
    """批处理文件不能换图标，在项目目录生成一个带图标的快捷方式。"""
    env = {**os.environ, 'LI_LINK': str(ROOT / 'Line Item.lnk'), 'LI_EXE': str(VENV / 'Scripts/pythonw.exe'),
           'LI_ARGS': f'-X utf8 "{ROOT / "launch" / "launcher.py"}"', 'LI_DIR': str(ROOT),
           'LI_ICON': str(ROOT / 'launch/line-item.ico')}
    script = ('$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LI_LINK);$s.TargetPath=$env:LI_EXE;'
              '$s.Arguments=$env:LI_ARGS;$s.WorkingDirectory=$env:LI_DIR;$s.IconLocation=$env:LI_ICON;$s.Save()')
    if subprocess.run(['powershell', '-NoProfile', '-Command', script], env=env, check=False).returncode:
        print('· 没能生成带图标的快捷方式，仍可双击 Line Item.bat 启动', flush=True)


def spawn(*args: str) -> None:
    """在后台启动服务，不依附当前窗口。"""
    py = VENV / 'Scripts/pythonw.exe' if WIN else VENV_PY
    extra = {'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if WIN else {'start_new_session': True}
    subprocess.Popen([str(py), '-X', 'utf8', str(Path(__file__).resolve()), *args], cwd=ROOT, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)


def open_setup_window() -> None:
    if WIN:
        subprocess.Popen(['cmd', '/c', str(ROOT / 'Line Item.bat'), '--setup'], cwd=ROOT,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        subprocess.run(['open', '-a', 'Terminal', str(ROOT / 'launch/setup.command')], check=True)


def alert(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
    if os.getenv('LINE_ITEM_NO_BROWSER'):
        return
    if WIN:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, 'Line Item', 0x10)
    elif MAC:
        subprocess.run(['osascript', '-e', 'on run argv', '-e', 'display alert "Line Item" message (item 1 of argv)',
                        '-e', 'end run', message], check=False, capture_output=True)


def redirect_output() -> None:
    """后台运行没有终端，输出写入日志；每次启动重写，不会越积越大。"""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout = sys.stderr = open(LOG, 'w', encoding='utf-8', buffering=1)  # noqa: SIM115


def main(argv: list[str]) -> int:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    extend_path()
    if '--setup' in argv:
        try:
            setup()
            return 0
        except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
            print(f'\n没有完成：{exc}', file=sys.stderr, flush=True)
            return 1
    try:
        for port in dict.fromkeys(p for p in (saved_port(), PORT) if p):
            if is_ours(port):  # 已在运行：不碰它的日志，只打开网页
                open_browser(port)
                return 0
        redirect_output()
        if '--skip-check' not in argv and (wrong_packages() or web_is_stale()):
            open_setup_window()
            return 0
        serve()
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        alert(f'启动失败：{exc}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
