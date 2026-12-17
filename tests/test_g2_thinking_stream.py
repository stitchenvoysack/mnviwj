"""研究进行中流式接收模型思考内容，实时写入进度（只供等待界面展示，不保存、不作为证据）。"""
from __future__ import annotations

import json

import pytest

from finance_lab import llm_client
from finance_lab.llm_client import LLMClient, LLMConfig
from finance_lab.research_progress import ProgressRegistry, THINKING_MAX, think


class FakeStream:
    status_code = 200

    def __init__(self, chunks):
        self.lines = [b'data: ' + json.dumps(c, ensure_ascii=False).encode() for c in chunks] + [b'data: [DONE]']
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        for line in self.lines:
            yield line
            yield b''

    def close(self):
        self.closed = True


class FakeJson:
    status_code = 200

    def json(self):
        return {'choices': [{'message': {'content': '{"ok": true}'}}], 'usage': {'prompt_tokens': 1}}


CHUNKS = [
    {'choices': [{'delta': {'role': 'assistant', 'reasoning_content': '先看'}}]},
    {'choices': [{'delta': {'reasoning_content': '两家的 ROE。'}}]},
    {'choices': [{'delta': {'content': '{"ok": '}}]},
    {'choices': [{'delta': {'content': 'true}'}}]},
    {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 5}},
]


def _client():
    return LLMClient(LLMConfig(provider='openai_compatible', base_url='https://api.example.com/v1', api_key='k', model='m'))


def test_streams_reasoning_into_progress_and_returns_same_shape(monkeypatch) -> None:
    sent = {}
    resp = FakeStream(CHUNKS)

    def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=None, stream=False):
        sent.update(json=json, stream=stream)
        return resp

    monkeypatch.setattr(llm_client.requests, 'post', fake_post)
    reg = ProgressRegistry()
    with reg.track('s', 't') as p:
        out = _client().complete_json('sys', {'q': 1}, prompt_version='v')
        snap = reg.read('s', 't')
    assert sent['stream'] is True and sent['json']['stream'] is True
    assert out['parsed'] == {'ok': True} and out['meta']['usage'] == {'prompt_tokens': 12, 'completion_tokens': 5}
    assert snap['thinking'] == '先看两家的 ROE。' and snap['model_calls'] == 1 and snap['model_active'] is False
    assert resp.closed
    # 思考内容不进入调用记录的原文（原文只记模型的 JSON 输出）
    assert out['meta']['raw_text'] == '{"ok": true}'


def test_without_research_progress_uses_plain_request(monkeypatch) -> None:
    sent = {}

    def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=None, stream=False):
        sent.update(json=json, stream=stream)
        return FakeJson()

    monkeypatch.setattr(llm_client.requests, 'post', fake_post)
    out = _client().complete_json('sys', {'q': 1}, prompt_version='v')
    assert out['parsed'] == {'ok': True} and sent['stream'] is False and 'stream' not in sent['json']

    # 只接受旧调用形式（没有 stream 参数）的替身也能用
    def old_post(url, headers=None, json=None, timeout=None, allow_redirects=None):
        return FakeJson()

    monkeypatch.setattr(llm_client.requests, 'post', old_post)
    assert _client().complete_json('sys', {'q': 1}, prompt_version='v')['parsed'] == {'ok': True}


def test_thinking_keeps_only_the_latest_part() -> None:
    reg = ProgressRegistry()
    with reg.track('s', 't'):
        think('甲' * (THINKING_MAX + 100))
        think('乙')
        snap = reg.read('s', 't')
    assert len(snap['thinking']) == THINKING_MAX and snap['thinking'].endswith('乙')
    with pytest.raises(KeyError):
        reg.read('s', 't')  # 研究结束后思考内容随进度一起清除
