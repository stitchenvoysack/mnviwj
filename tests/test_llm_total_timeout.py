# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B-31：服务商断续发送数据时，模型请求须受总时限约束，用户停止研究须立即生效（本机假服务，不联网）。"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from finance_lab import llm_client
from finance_lab.llm_client import LLMClient, LLMConfig, LLMServiceError
from finance_lab.model_gateway import ModelGateway
from finance_lab.research_progress import Cancelled, ProgressRegistry


def _sse(delta: dict) -> bytes:
    return b'data: ' + json.dumps({'choices': [{'delta': delta}]}).encode() + b'\n\n'


DRIP = {'ping': b': keep-alive\n\n', 'think': _sse({'reasoning_content': 'x'}), 'space': b' '}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a) -> None:
        pass

    def _chunk(self, b: bytes) -> None:
        self.wfile.write(b'%x\r\n%s\r\n' % (len(b), b))
        self.wfile.flush()

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers['Content-Length']))
        mode = self.path.split('/')[1]
        self.server.hits.append(mode)
        self.send_response(200)
        self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        try:
            if mode == 'ok':
                for d in ({'reasoning_content': '想'}, {'content': '{"ok": '}, {'content': 'true}'}):
                    self._chunk(_sse(d))
                    time.sleep(.05)
                self._chunk(b'data: [DONE]\n\n')
                self._chunk(b'')
                return
            if mode == 'quiet':  # 发一个字节后不再说话
                self._chunk(b':')
                self.server.stop.wait(20)
                return
            while not self.server.stop.wait(.05):
                self._chunk(DRIP[mode])
        except OSError:
            self.server.dropped.set()  # 客户端断开了连接


@pytest.fixture()
def server():
    s = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    s.daemon_threads = True
    s.hits, s.stop, s.dropped = [], threading.Event(), threading.Event()
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.stop.set()
    s.shutdown()
    s.server_close()


def _client(server, mode: str) -> LLMClient:
    return LLMClient(LLMConfig(provider='custom', base_url=f'http://127.0.0.1:{server.server_port}/{mode}',
                               api_key='fake', model='m', timeout_s=0.5))


def _threads() -> int:
    return sum(t.name == 'llm-request' for t in threading.enumerate())


@pytest.mark.parametrize('mode', ['ping', 'think'])
def test_dripping_stream_hits_total_limit_and_disconnects(server, monkeypatch, mode: str) -> None:
    monkeypatch.setattr(llm_client, 'TOTAL_TIMEOUT_S', 1.0)
    t = time.monotonic()
    with ProgressRegistry().track('s', 't') as p, pytest.raises(LLMServiceError) as ei:
        _client(server, mode).complete_json('sys', {}, prompt_version='v')
    assert ei.value.code == 'total_timeout' and 0.9 <= time.monotonic() - t < 3
    assert not p.model_active
    assert server.dropped.wait(3)  # 连接已真正断开，而不只是界面不再等
    assert server.hits == [mode]  # 超过总时限后不自动重发


def test_dripping_plain_response_hits_total_limit(server, monkeypatch) -> None:
    monkeypatch.setattr(llm_client, 'TOTAL_TIMEOUT_S', 1.0)
    t = time.monotonic()
    with pytest.raises(LLMServiceError) as ei:
        _client(server, 'space').complete_json('sys', {}, prompt_version='v')
    assert ei.value.code == 'total_timeout' and time.monotonic() - t < 3 and server.hits == ['space']


@pytest.mark.parametrize('mode', ['ping', 'quiet'])
def test_stop_interrupts_waiting_model_call(server, mode: str) -> None:
    end = time.monotonic() + 5
    while _threads() and time.monotonic() < end:  # 上一个用例的线程可能还在退出
        time.sleep(.05)
    client, before = _client(server, mode), _threads()
    assert before == 0
    client.config = LLMConfig(**{**client.config.__dict__, 'timeout_s': 15.0})
    record: dict = {'budget': {'model_calls': 3}}
    gw = ModelGateway(client, record)
    with ProgressRegistry().track('s', 't') as p:
        timer = threading.Timer(.5, p.cancel.set)
        timer.start()
        t = time.monotonic()
        with pytest.raises(Cancelled):
            gw.call('planner', 'sys', {}, 'v')
        assert time.monotonic() - t < 2
    end = time.monotonic() + 3
    while _threads() > before and time.monotonic() < end:
        time.sleep(.05)
    assert _threads() == before  # 工作线程随连接一起结束，服务商不说话时也一样
    assert server.hits == [mode]
    u = record['usage']
    assert (u['model_calls'], u['successes'], u['failures'], u['tokens_known']) == (1, 0, 1, False)
    assert record['model_calls'][0]['error'].startswith('cancelled')


def test_normal_stream_still_works(server) -> None:
    reg = ProgressRegistry()
    with reg.track('s', 't'):
        out = _client(server, 'ok').complete_json('sys', {}, prompt_version='v')
        assert reg.read('s', 't')['thinking'] == '想'
    assert out['parsed'] == {'ok': True}


def test_total_limit_never_undercuts_a_longer_configured_timeout(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(llm_client, '_run_bounded', lambda work, limit: seen.append(limit) or {})
    c = _client(type('S', (), {'server_port': 1}), 'ok')
    c._default_transport('u', {}, {}, 30.0)
    c._default_transport('u', {}, {}, 900.0)
    assert seen == [300.0, 900.0]


def test_api_stop_saves_a_cancelled_record(server, monkeypatch, tmp_path) -> None:
    """按“停止”后研究及时保存为已停止，而不是一直显示“正在停止”。"""
    from fastapi.testclient import TestClient
    from finance_lab.api import create_app

    for k, v in {'LLM_PROVIDER': 'custom', 'LLM_BASE_URL': f'http://127.0.0.1:{server.server_port}/ping',
                 'LLM_API_KEY': 'fake', 'LLM_MODEL': 'm', 'LLM_TIMEOUT_SECONDS': '5'}.items():
        monkeypatch.setenv(k, v)
    app = create_app(tmp_path / 'stop.duckdb')

    def client() -> TestClient:
        c = TestClient(app, base_url='http://127.0.0.1:8000')
        c.cookies.set('fl_session_id', 'stop-test')
        return c

    token, out = 'stop-test-token-0001', {}
    th = threading.Thread(target=lambda: out.update(r=client().post('/api/v1/research/start', json={
        'token': token, 'sample': 'us_sic3711', 'mode': 'auto', 'engine': 'auto',
        'question': '福特汽车的现金转换周期为什么变长'})), daemon=True)
    th.start()
    end = time.monotonic() + 15
    while not server.hits and time.monotonic() < end:
        time.sleep(.05)
    assert server.hits == ['ping'], out
    t = time.monotonic()
    assert client().post(f'/api/v1/research/progress/{token}/cancel').json()['cancelling'] is True
    th.join(5)
    assert not th.is_alive() and time.monotonic() - t < 5
    assert out['r'].status_code == 200 and out['r'].json()['status'] == 'cancelled'
    assert out['r'].json()['usage']['model_calls'] == 1
