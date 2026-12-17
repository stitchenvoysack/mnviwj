# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""B7-0：海外来源的 API 密钥读取与脱敏。

密钥来自界面填写（保存在本机 ``data/settings/source_keys.json``，不进 git，文件权限 600）、环境变量或 ``.env``，
界面填写的优先。不写入缓存、日志、来源定位、导出包或错误信息。
EDINET 与 OpenDART 把密钥放在网址查询参数里，所以凡是要记录网址的地方都先过 ``redact_url``；
任何要落盘或返回给页面的文字都先过 ``redact_text``。
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core import ROOT
from ..llm_client import _read_dotenv

# 来源编号 -> 环境变量名
KEY_ENV = {
    'edinet_api': 'EDINET_API_KEY',
    'opendart_api': 'OPENDART_API_KEY',
    'companies_house_api': 'COMPANIES_HOUSE_API_KEY',
    'jquants_api': 'JQUANTS_API_KEY',  # 请求头 x-api-key，不进网址
}
# 可在网页填写的来源：市场 -> 来源编号
PANEL_SOURCES = {'jp': 'edinet_api', 'kr': 'opendart_api'}
_KEY_SHAPE = re.compile(r'^[A-Za-z0-9_\-]{16,128}$')
_PANEL_LOCK = threading.Lock()
# 各接口放密钥的查询参数名（小写比较）
SECRET_PARAMS = frozenset({'subscription-key', 'crtfc_key', 'api_key', 'apikey', 'key', 'token', 'access_token'})
MASK = '***'


class MissingKey(RuntimeError):
    def __init__(self, source: str):
        super().__init__(f'未配置 {KEY_ENV.get(source, source)}，该市场暂不可取数')
        self.source = source


def panel_path() -> Path:
    raw = os.getenv('FINANCE_LAB_SOURCE_KEYS_PATH', '').strip()
    return Path(raw) if raw else ROOT / 'data/settings/source_keys.json'


def _panel_keys() -> dict[str, str]:
    try:
        data = json.loads(panel_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in KEY_ENV and isinstance(v, str) and _KEY_SHAPE.match(v)}


def _write_panel(keys: dict[str, str]) -> None:
    p = panel_path()
    if not keys:
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(keys, f)
    os.replace(tmp, p)


def save_panel_key(market: str, key: str) -> None:
    """保存界面填写的密钥。校验失败的提示不含输入内容。"""
    key = str(key or '').strip()
    if not _KEY_SHAPE.match(key):
        raise ValueError('密钥格式不对：应为 16–128 位英文字母、数字、连字符或下划线，请检查是否复制完整')
    with _PANEL_LOCK:
        _write_panel({**_panel_keys(), PANEL_SOURCES[market]: key})


def clear_panel_key(market: str) -> None:
    with _PANEL_LOCK:
        _write_panel({k: v for k, v in _panel_keys().items() if k != PANEL_SOURCES[market]})


def panel_status(market: str) -> dict[str, Any]:
    """供界面显示的状态，只说明是否配置和来自哪里，不返回密钥的任何部分。"""
    source = PANEL_SOURCES[market]
    where = 'panel' if source in _panel_keys() else 'env' if configured()[source] else None
    return {'market': market, 'configured': where is not None, 'source': where, 'env_name': KEY_ENV[source]}


def api_key(source: str, *, env: dict[str, str] | None = None) -> str:
    """读取密钥；缺失时抛 ``MissingKey``（只含变量名，不含值）。"""
    name = KEY_ENV[source]
    val = (env or {}).get(name) if env is not None else (_panel_keys().get(source) or os.getenv(name) or _read_dotenv(ROOT / '.env').get(name))
    val = (val or '').strip()
    if not val:
        raise MissingKey(source)
    return val


def configured(env: dict[str, str] | None = None) -> dict[str, bool]:
    """各来源是否已配置密钥（只返回是否，不返回值）。"""
    out = {}
    for sid in KEY_ENV:
        try:
            api_key(sid, env=env)
            out[sid] = True
        except MissingKey:
            out[sid] = False
    return out


def redact_url(url: str) -> str:
    """去掉网址查询参数里的密钥值（参数名保留，便于排查）。"""
    parts = urlsplit(url)
    if not parts.query:
        return url
    q = [(k, MASK if k.lower() in SECRET_PARAMS else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit(parts._replace(query=urlencode(q, safe='*')))


_URL_RE = re.compile(r'https?://[^\s"\'<>]+')


def redact_text(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """文字里的网址先脱敏，再把已知密钥原文替换掉（防止密钥出现在异常信息等非网址位置）。"""
    out = _URL_RE.sub(lambda m: redact_url(m.group(0)), str(text))
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, MASK)
    return out
