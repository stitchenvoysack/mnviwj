# free signals: https://194-242-56-10.sslip.io/m/gh
"""Shared LLM client with explicit configuration, timeouts, and call logging."""
from __future__ import annotations

import base64
import ipaddress
import json
import math
import os
import re
import socket
import threading
import time
from contextvars import copy_context
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import requests

DEFAULT_DOTENV = Path(__file__).resolve().parents[1] / '.env'

# 一次模型请求（含传输层重发）的总时限。requests 的 timeout 只限制两次收到数据的间隔，
# 服务商断续发送保活行或思考片段时永远不会触发（B-31）。
TOTAL_TIMEOUT_S = 300.0
_POLL_S = 0.1


def _read_dotenv(dotenv_path: Path | str) -> dict[str, str]:
    """Parse KEY=VALUE pairs from a local .env file without mutating os.environ."""
    path = Path(dotenv_path)
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[7:].strip()
        if '=' not in line:
            continue
        key, val = line.split('=', 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


class LLMServiceError(RuntimeError):
    """Explicit error raised when the model service is misconfigured, unavailable, or invalid."""

    def __init__(self, code: str, message: str, detail: str | None = None):
        super().__init__(message)
        self.code = code
        # 服务商返回的原始错误说明（已打码），用于判断是否可以去掉某个参数重试
        self.detail = detail


_SECRETISH = re.compile(r'(sk-|AIza|key-)[A-Za-z0-9_\-]{4,}')


def _hide_key(text: str, api_key: str) -> str:
    """去掉当前密钥本身及其 URL 编码、Base64 形式；太短的密钥不替换，避免误伤普通文字。"""
    if len(api_key) >= 8:
        raw = api_key.encode()
        for form in (api_key, quote(api_key, safe=''), base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()):
            text = text.replace(form, '***')
    return text


def _provider_message(resp: Any, api_key: str = '') -> str:
    """从服务商的错误响应中取出说明文字（兼容 OpenAI、Gemini 数组、Anthropic 等格式），密钥打码后再截短。"""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, list) and body:
        body = body[0]
    msg = ''
    if isinstance(body, dict):
        err = body.get('error', body)
        if isinstance(err, dict):
            msg = str(err.get('message') or err.get('msg') or '')
        elif isinstance(err, str):
            msg = err
        if not msg:
            msg = str(body.get('message') or (body.get('base_resp') or {}).get('status_msg') or '')
    if not msg:
        msg = _hide_key(getattr(resp, 'text', '') or '', api_key)[:200]
    msg = _hide_key(' '.join(msg.split()), api_key)
    return _SECRETISH.sub(lambda m: m.group(1) + '***', msg)[:240]


def request_profile(base_url: str, model: str = '') -> dict[str, bool]:
    """按服务商决定是否发送 temperature 与 response_format（OpenAI 兼容接口在这两项上差别最大）。

    - OpenAI：GPT-5 系列与 o 系列只接受默认温度，传 0 会返回 400；
    - Kimi（Moonshot）：新模型温度固定，传其它值返回 400；
    - MiniMax：温度取值范围不含 0；
    - Anthropic 兼容层：response_format 只接受 json_schema，json_object 返回 400。
    其余服务商（DeepSeek、通义、智谱、硅基流动、OpenRouter、Gemini 等）两项都发送；
    若仍因这两项被拒，调用时会去掉该参数重试一次。
    """
    host = (urlsplit(base_url).hostname or '').lower()
    prof = {'temperature': True, 'response_format': True}
    if host.endswith('api.openai.com') or host.startswith('api.moonshot') or 'minimax' in host:
        prof['temperature'] = False
    if host.endswith('anthropic.com'):
        prof['response_format'] = False
    return prof


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    base_url: str
    api_key: str = field(repr=False)
    model: str
    timeout_s: float = 30.0
    temperature: float = 0.0

    @classmethod
    def from_env(cls, dotenv_path: Path | str | None = DEFAULT_DOTENV) -> 'LLMConfig':
        dotenv_vals = _read_dotenv(dotenv_path) if dotenv_path is not None else {}

        def _get(name: str, default: str = '') -> str:
            env_val = os.getenv(name, '').strip()
            if env_val:
                return env_val
            return dotenv_vals.get(name, default).strip()

        base_url = _get('LLM_BASE_URL')
        api_key = _get('LLM_API_KEY')
        model = _get('LLM_MODEL')
        provider = _get('LLM_PROVIDER', 'openai_compatible') or 'openai_compatible'
        timeout_raw = _get('LLM_TIMEOUT_SECONDS', '30') or '30'

        missing = [
            name
            for name, val in (('LLM_BASE_URL', base_url), ('LLM_API_KEY', api_key), ('LLM_MODEL', model))
            if not val
        ]
        if missing:
            raise LLMServiceError(
                'missing_config',
                f"缺少真实模型环境变量: {', '.join(missing)}。请配置后重试，或选择手动编辑/规则预填。",
            )
        try:
            timeout_s = float(timeout_raw)
        except ValueError as exc:
            raise LLMServiceError('missing_config', f'LLM_TIMEOUT_SECONDS 非法: {timeout_raw!r}') from exc
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise LLMServiceError('missing_config', 'LLM_TIMEOUT_SECONDS 必须为有限正数')

        return cls(
            provider=provider,
            base_url=base_url.rstrip('/'),
            api_key=api_key,
            model=model,
            timeout_s=timeout_s,
        )


def normalize_llm_base_url(raw_url: str) -> str:
    """Normalize an OpenAI-compatible base URL by stripping trailing slashes and /chat/completions."""
    cleaned = str(raw_url or '').strip()
    while cleaned.endswith('/'):
        cleaned = cleaned[:-1]
    while cleaned.lower().endswith('/chat/completions'):
        cleaned = cleaned[: -len('/chat/completions')]
        while cleaned.endswith('/'):
            cleaned = cleaned[:-1]
    return cleaned


def validate_custom_base_url(
    raw_url: str,
    *,
    allow_local_hosts: set[str] | None = None,
) -> str:
    """Validate and normalize a custom LLM base URL, blocking credentials, queries, and non-public targets."""
    normalized = normalize_llm_base_url(raw_url)
    if not normalized:
        raise LLMServiceError('invalid_url', '请输入模型服务 API 基础地址')
    parts = urlsplit(normalized)
    scheme = (parts.scheme or '').lower()
    host = (parts.hostname or '').strip().lower()
    if not scheme or not host:
        raise LLMServiceError('invalid_url', 'API 基础地址格式不完整，需包含协议与域名')
    if parts.username or parts.password:
        raise LLMServiceError('invalid_url', 'API 基础地址不得包含账号或密码')
    if parts.query or parts.fragment:
        raise LLMServiceError('invalid_url', 'API 基础地址不得包含查询参数或锚点')

    if allow_local_hosts is None:
        raw_allow = os.getenv('FINANCE_LAB_ALLOW_LOCAL_LLM_HOSTS', '')
        allow_hosts = {h.strip().lower() for h in raw_allow.split(',') if h.strip()}
    else:
        allow_hosts = {h.strip().lower() for h in allow_local_hosts if h.strip()}

    is_allowed_local = host in allow_hosts
    if not is_allowed_local:
        if scheme != 'https':
            raise LLMServiceError('invalid_url', '自定义远程模型服务必须使用 HTTPS 协议')
        try:
            addr_infos = socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise LLMServiceError('invalid_url', f'无法解析自定义模型服务域名：{host}') from exc
        if not addr_infos:
            raise LLMServiceError('invalid_url', f'无法解析自定义模型服务域名：{host}')
        _FAKE_IP_NET = ipaddress.ip_network('198.18.0.0/15')
        try:
            ipaddress.ip_address(host)
            host_is_ip_literal = True
        except ValueError:
            host_is_ip_literal = False

        for info in addr_infos:
            ip_str = str(info[4][0]).split('%')[0]
            try:
                ip_obj = ipaddress.ip_address(ip_str)
            except ValueError as exc:
                raise LLMServiceError('invalid_url', f'域名解析到无效地址：{ip_str}') from exc
            if not host_is_ip_literal and ip_obj.version == 4 and ip_obj in _FAKE_IP_NET:
                # Allow macOS TUN/Fake-IP proxy resolutions (198.18.0.0/15) for public domain names.
                continue
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                raise LLMServiceError('invalid_url', '出于安全限制，禁止将自定义模型地址指向本机、内网或保留 IP')
    elif scheme not in ('http', 'https'):
        raise LLMServiceError('invalid_url', 'API 基础地址仅支持 HTTP/HTTPS 协议')

    return normalized


def mask_base_url(base_url: str) -> str:
    """Return a clean scheme://host:port/path preview without credentials or query strings."""
    norm = normalize_llm_base_url(base_url)
    if not norm:
        return ''
    parts = urlsplit(norm)
    if not parts.scheme or not parts.netloc:
        return norm
    return f'{parts.scheme.lower()}://{parts.netloc}{parts.path}'


def _strip_json_fence(text: str) -> str:
    stripped = text.strip()
    fence = re.match(r'^```(?:json)?\s*(.*?)\s*```$', stripped, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return stripped


def _backoff_s(attempt: int) -> float:
    """G4-3：暂时性连接错误的限次退避，指数增长并加抖动，避免并发重发叠加。"""
    import random
    return min(0.2 * (2 ** attempt), 2.0) * (0.5 + random.random() * 0.5)


def _retry_after_s(resp, attempt: int) -> float:
    """G4-3：429 尊重 Retry-After（秒数或 HTTP 日期），缺失时退避；封顶 10 秒防长时间阻塞。"""
    from email.utils import parsedate_to_datetime
    raw = (resp.headers.get('Retry-After') or '').strip()
    if raw:
        try:
            return min(float(int(raw)), 10.0)
        except ValueError:
            try:
                delay = parsedate_to_datetime(raw).timestamp() - time.time()
                return min(max(delay, 0.0), 10.0)
            except (TypeError, ValueError):
                pass
    return min(_backoff_s(attempt), 10.0)


class _Abort:
    """一次请求的中止标记：主线程放弃等待后，工作线程不再重发，并断开已建立的流式连接。"""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._resp: Any = None

    def is_set(self) -> bool:
        return self._event.is_set()

    def attach(self, resp: Any) -> None:
        with self._lock:
            self._resp = resp
            late = self._event.is_set()
        if late:
            self._disconnect(resp)

    def set(self) -> None:
        with self._lock:
            self._event.set()
            resp = self._resp
        if resp is not None:
            self._disconnect(resp)

    @staticmethod
    def _disconnect(resp: Any) -> None:
        try:
            resp.raw.shutdown()  # 从另一线程打断正在进行的读取；连接由工作线程关闭
        except Exception:  # noqa: BLE001 - 连接可能已读完或已关闭
            pass


def _run_bounded(work: Callable[[_Abort], dict[str, Any]], limit_s: float) -> dict[str, Any]:
    """在工作线程里执行请求；超过总时限或用户停止研究时立即返回，不等服务商。"""
    from . import research_progress as _rp

    progress = _rp.current.get()
    abort, done = _Abort(), threading.Event()
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box['value'] = work(abort)
        except BaseException as exc:  # noqa: BLE001 - 原样交回调用线程抛出
            box['error'] = exc
        finally:
            done.set()

    deadline = time.monotonic() + limit_s
    threading.Thread(target=copy_context().run, args=(run,), name='llm-request', daemon=True).start()
    while not done.wait(max(0.0, min(_POLL_S, deadline - time.monotonic()))):
        if progress is not None and progress.cancel.is_set():
            abort.set()
            raise _rp.Cancelled()
        if time.monotonic() >= deadline:
            abort.set()
            raise LLMServiceError('total_timeout', f'模型服务超过 {limit_s:.0f} 秒仍未完成回答，已断开。可以重试，或在输入框旁的模型菜单里改用「内置规则」。')
    if 'error' in box:
        raise box['error']
    return box['value']


class LLMClient:
    """OpenAI-compatible JSON completion client with pluggable transport for testing."""

    def __init__(
        self,
        config: LLMConfig,
        transport: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
    ):
        self.config = config
        self._transport = transport
        self.call_logs: list[dict[str, Any]] = []
        # 网络超时/断连时的自动重试次数；研究网关会把它设为 0，由网关统一重试并计入额度
        self.transport_retries = 1

    def _default_transport(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout_s: float,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        return _run_bounded(lambda abort: self._send(url, headers, payload, timeout_s, on_reasoning, abort),
                            max(TOTAL_TIMEOUT_S, timeout_s))

    def _send(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout_s: float,
        on_reasoning: Callable[[str], None] | None,
        abort: _Abort,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        resp = None
        attempts = 1 + max(0, int(self.transport_retries))
        stream = on_reasoning is not None
        if stream:  # 流式接收，边收边把思考内容交给等待界面；最终仍拼成与非流式相同的响应结构
            payload = {**payload, 'stream': True, 'stream_options': {'include_usage': True}}
        for attempt in range(attempts):
            if abort.is_set():  # 已放弃等待：不再重发，避免多计一次费用
                raise LLMServiceError('aborted', '模型请求已中止')
            try:
                # 非流式请求保持原有调用形式，不带 stream 参数
                resp = requests.post(url, headers=headers, json=payload, timeout=timeout_s, allow_redirects=False,
                                     **({'stream': True} if stream else {}))
                if resp.status_code == 429 and attempt < attempts - 1:
                    # G4-3：限流按 Retry-After 等待后重发（计入同一请求的传输层重试，不新增模型调用）
                    time.sleep(_retry_after_s(resp, attempt))
                    continue
                break
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                if attempt < attempts - 1:
                    time.sleep(_backoff_s(attempt))
                    continue
                if isinstance(exc, requests.Timeout):
                    raise LLMServiceError(
                        'timeout',
                        f'模型服务超时（>{timeout_s}s）。网络不稳定，可以重试，或在输入框旁的模型菜单里改用「内置规则」。',
                    ) from exc
                raise LLMServiceError(
                    'http_error',
                    f'模型服务连接失败: {type(exc).__name__}。网络不稳定，可以重试，或在输入框旁的模型菜单里改用「内置规则」。',
                ) from exc
            except requests.RequestException as exc:
                raise LLMServiceError(
                    'http_error',
                    f'模型服务请求异常: {type(exc).__name__}。可以重试，或在输入框旁的模型菜单里改用「内置规则」。',
                ) from exc

        assert resp is not None
        if 300 <= resp.status_code < 400:
            raise LLMServiceError('redirect_blocked', f'模型服务返回重定向（HTTP {resp.status_code}），为保护密钥安全已拒绝跟随')
        if resp.status_code >= 400:
            detail = _provider_message(resp, self.config.api_key)
            said = f'。服务商说明：{detail}' if detail else ''
            low = detail.lower()
            if resp.status_code in (401, 403) or (resp.status_code == 400 and ('api key' in low or 'api_key' in low)):
                raise LLMServiceError('auth_error', f'认证失败（HTTP {resp.status_code}），请检查 API Key 是否正确或有效{said}', detail)
            if resp.status_code == 402:
                raise LLMServiceError('payment_required', f'账户余额不足或未开通付费（HTTP 402）{said}', detail)
            if resp.status_code == 404:
                raise LLMServiceError('bad_endpoint_or_model', f'接口地址或模型不存在（HTTP 404），请核对基础地址与模型名称{said}', detail)
            if resp.status_code in (400, 422):
                raise LLMServiceError('bad_endpoint_or_model', f'请求被拒绝（HTTP {resp.status_code}），常见原因是模型名称有误或参数不受支持{said}', detail)
            if resp.status_code == 429:
                raise LLMServiceError('rate_limited', f'模型服务触发限流或额度用尽（HTTP 429），请稍后再试{said}', detail)
            raise LLMServiceError('http_error', f'模型服务返回异常状态码 {resp.status_code}{said}', detail)
        if stream:
            abort.attach(resp)
            return _read_stream(resp, on_reasoning, abort)
        try:
            return resp.json()
        except ValueError as exc:
            raise LLMServiceError('invalid_json', '模型服务响应不是合法 JSON') from exc

    def complete_json(
        self,
        system_prompt: str,
        user_payload: dict[str, Any],
        *,
        prompt_version: str,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Call the model for a structured JSON object and record call metadata."""
        url = f"{self.config.base_url.rstrip('/')}/chat/completions"
        headers = {
            'Authorization': f'Bearer {self.config.api_key}',
            'Content-Type': 'application/json',
        }
        prof = request_profile(self.config.base_url, self.config.model)
        payload: dict[str, Any] = {
            'model': self.config.model,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': json.dumps(user_payload, ensure_ascii=False)},
            ],
        }
        if prof['temperature']:
            payload['temperature'] = self.config.temperature
        if prof['response_format']:
            payload['response_format'] = {'type': 'json_object'}
        live_call = self._transport is None
        started = time.perf_counter()
        raw_text: str | None = None
        usage: dict[str, Any] | None = None
        error_info: str | None = None
        dropped: list[str] = []

        from . import research_progress as _rp

        # 研究进行中（有等待界面在轮询进度）且使用真实服务时，流式接收以便实时展示思考内容
        live_progress = _rp.model_started()
        if live_progress and self._transport is None:
            def transport(u, h, p, w):
                return self._default_transport(u, h, p, w, on_reasoning=_rp.think)
        else:
            transport = self._transport or self._default_transport
        try:
            wait = max(self.config.timeout_s, timeout_s or 0)
            try:
                response = transport(url, headers, payload, wait)
            except LLMServiceError as exc:
                # 服务商明确拒绝 temperature / response_format 时，去掉该参数重试一次（输出仍按 JSON 解析）
                low = (exc.detail or '').lower()
                drop = [k for k in ('temperature', 'response_format') if k in payload and k in low]
                if exc.code != 'bad_endpoint_or_model' or not drop:
                    raise
                for k in drop:
                    payload.pop(k)
                dropped = drop
                response = transport(url, headers, payload, wait)
            usage = response.get('usage')
            choices = response.get('choices') or []
            if not choices or not isinstance(choices[0], dict):
                raise LLMServiceError('invalid_json', '模型响应缺少 choices[0]')
            message = choices[0].get('message') or {}
            content = message.get('content')
            if not isinstance(content, str) or not content.strip():
                raise LLMServiceError('invalid_json', '模型响应 content 为空')
            raw_text = content
            cleaned = _strip_json_fence(content)
            parsed = json.loads(cleaned)
            if not isinstance(parsed, dict):
                raise LLMServiceError('invalid_json', '模型输出 JSON 必须为对象')
        except LLMServiceError as exc:
            error_info = f'{exc.code}: {exc}'
            raise
        except json.JSONDecodeError as exc:
            error_info = f'invalid_json: {exc}'
            raise LLMServiceError('invalid_json', '模型返回文本无法解析为 JSON 对象') from exc
        finally:
            if live_progress:
                _rp.model_finished()
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            self.call_logs.append(
                {
                    'model': self.config.model,
                    'provider': self.config.provider,
                    'prompt_version': prompt_version,
                    'latency_ms': latency_ms,
                    'live_call': live_call,
                    'raw_text': raw_text,
                    'usage': usage,
                    'error': error_info,
                    'dropped_params': dropped,
                }
            )

        return {
            'parsed': parsed,
            'meta': dict(self.call_logs[-1]),
        }


def _read_stream(resp: Any, on_reasoning: Callable[[str], None], abort: _Abort) -> dict[str, Any]:
    """读取 OpenAI 兼容的流式响应（SSE），拼成非流式响应的结构；reasoning_content 片段实时交给 on_reasoning。"""
    content: list[str] = []
    reasoning: list[str] = []
    usage = None
    try:
        for line in resp.iter_lines(decode_unicode=False):
            if abort.is_set():
                raise LLMServiceError('aborted', '模型请求已中止')
            if not line or not line.startswith(b'data:'):
                continue
            data = line[5:].strip()
            if data == b'[DONE]':
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get('usage'):
                usage = chunk['usage']
            for ch in chunk.get('choices') or []:
                delta = ch.get('delta') or {}
                if delta.get('reasoning_content'):
                    reasoning.append(delta['reasoning_content'])
                    try:
                        on_reasoning(delta['reasoning_content'])
                    except Exception:  # 展示失败不影响请求本身
                        pass
                if delta.get('content'):
                    content.append(delta['content'])
    except requests.RequestException as exc:
        if isinstance(exc, (requests.Timeout, requests.exceptions.ReadTimeout)):
            raise LLMServiceError('timeout', '模型服务超时。网络不稳定，可以重试，或在输入框旁的模型菜单里改用「内置规则」。') from exc
        raise LLMServiceError('http_error', f'模型服务连接中断: {type(exc).__name__}。可点击重试。') from exc
    finally:
        resp.close()
    return {'choices': [{'message': {'content': ''.join(content), 'reasoning_content': ''.join(reasoning)}}], 'usage': usage}


def test_llm_connection(
    config: LLMConfig,
    *,
    transport: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run a minimal fixed JSON completion test against the configured model endpoint."""
    client = LLMClient(config, transport=transport)
    res = client.complete_json(
        '你是连接测试助手，只输出合法 JSON 对象：{"ok": true}',
        {'ping': 'ok'},
        prompt_version='f1m-conn-test-v1',
    )
    parsed = res.get('parsed')
    if not isinstance(parsed, dict) or parsed.get('ok') is not True:
        raise LLMServiceError(
            'unexpected_format',
            '模型已响应，但测试回答格式不符合预期（应返回 {"ok": true}）',
        )
    return {
        'ok': True,
        'model': config.model,
        'final_url': f"{config.base_url.rstrip('/')}/chat/completions",
        'latency_ms': res['meta']['latency_ms'],
    }
