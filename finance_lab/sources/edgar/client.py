# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Rate-limited, caching HTTP client for SEC EDGAR.

SEC asks automated clients to identify themselves in the User-Agent and to stay
under 10 requests per second. The contact string comes from the in-app settings
panel (see ``contact.py``), falling back to ``SEC_USER_AGENT`` in the environment
or the project ``.env``. It is never written to caches, logs or exported bundles.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ..base import SourceError

DEFAULT_CACHE_DIR = ROOT / 'data/cache/edgar'
MIN_INTERVAL_S = 0.13  # ≈ 7.7 requests/s, below SEC's 10/s limit
MAX_RETRIES = 3

# transport(url, headers, timeout) -> (status, body bytes)
Transport = Callable[[str, dict[str, str], float], tuple[int, bytes]]


def resolve_user_agent() -> str | None:
    from .contact import resolve_user_agent as _resolve

    return _resolve()


def _default_transport(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed SEC hosts only
            body = resp.read()
            if resp.headers.get('Content-Encoding') == 'gzip':
                body = gzip.decompress(body)
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, b''


_ALLOWED_HOSTS = ('https://www.sec.gov/', 'https://data.sec.gov/')


class EdgarClient:
    def __init__(
        self,
        *,
        cache_dir: Path | str | None = None,
        user_agent: str | None = None,
        offline: bool | None = None,
        transport: Transport | None = None,
        timeout_s: float = 30.0,
        min_interval_s: float = MIN_INTERVAL_S,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
        self.user_agent = user_agent if user_agent is not None else resolve_user_agent()
        if offline is None:
            offline = os.getenv('FINANCE_LAB_EDGAR_OFFLINE', '').strip() in ('1', 'true', 'yes')
        self.offline = offline
        self._transport = transport or _default_transport
        self.timeout_s = timeout_s
        self.min_interval_s = min_interval_s
        self._lock = threading.Lock()
        self._last_request = 0.0
        self.stats = {'network': 0, 'cache': 0}

    # ---------- cache ----------
    def _cache_paths(self, url: str) -> tuple[Path, Path]:
        h = hashlib.sha256(url.encode('utf-8')).hexdigest()[:32]
        return self.cache_dir / f'{h}.body', self.cache_dir / f'{h}.meta.json'

    def cached_meta(self, url: str) -> dict[str, Any] | None:
        _, meta_p = self._cache_paths(url)
        if meta_p.is_file():
            return json.loads(meta_p.read_text(encoding='utf-8'))
        return None

    # ---------- fetch ----------
    def get_bytes(self, url: str, *, refresh: bool = False) -> tuple[bytes, dict[str, Any]]:
        """Return the response body and a provenance record {url, fetched_at, sha256, from_cache}."""
        if not url.startswith(_ALLOWED_HOSTS):
            raise SourceError('bad_url', f'只允许访问 SEC 官方地址：{url}')
        body_p, meta_p = self._cache_paths(url)
        if meta_p.is_file() and not refresh:
            cached = json.loads(meta_p.read_text(encoding='utf-8'))
            if cached.get('status') == 404:  # 缓存的“不存在”结果，离线时同样可判定
                self.stats['cache'] += 1
                raise SourceError('not_found', 'SEC 上没有该资源', {'url': url})
        if body_p.is_file() and meta_p.is_file() and not refresh:
            self.stats['cache'] += 1
            meta = json.loads(meta_p.read_text(encoding='utf-8'))
            return body_p.read_bytes(), {**meta, 'from_cache': True}
        if self.offline:
            raise SourceError('offline_cache_miss', '离线模式下本地缓存中没有该数据', {'url': url})
        if not self.user_agent:
            raise SourceError(
                'missing_user_agent',
                'SEC 要求访问时提供联系方式：请在「数据集管理 → SEC 联系方式」中填写名称和邮箱',
            )
        headers = {'User-Agent': self.user_agent, 'Accept-Encoding': 'gzip'}
        status, body = 0, b''
        for attempt in range(MAX_RETRIES + 1):
            with self._lock:
                wait = self.min_interval_s - (time.monotonic() - self._last_request)
                if wait > 0:
                    time.sleep(wait)
                self._last_request = time.monotonic()
            try:
                status, body = self._transport(url, headers, self.timeout_s)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt == MAX_RETRIES:
                    raise SourceError('network_error', f'无法连接 SEC：{exc}', {'url': url}) from exc
                time.sleep(1.5 * (attempt + 1))
                continue
            if status in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES:
                time.sleep(2.0 * (attempt + 1))
                continue
            break
        self.stats['network'] += 1
        if status == 404:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            meta_p.write_text(
                json.dumps({'url': url, 'status': 404, 'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}),
                encoding='utf-8',
            )
            raise SourceError('not_found', 'SEC 上没有该资源', {'url': url})
        if status == 403:
            raise SourceError('forbidden', 'SEC 拒绝访问（检查 SEC 联系方式是否填写正确，或稍后再试）', {'url': url})
        if status == 429:
            raise SourceError('rate_limited', 'SEC 限流，请稍后重试', {'url': url})
        if status != 200:
            raise SourceError('http_error', f'SEC 返回 HTTP {status}', {'url': url, 'status': status})
        meta = {
            'url': url,
            'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'sha256': hashlib.sha256(body).hexdigest(),
            'bytes': len(body),
        }
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = body_p.with_suffix('.tmp')
        tmp.write_bytes(body)
        tmp.replace(body_p)
        meta_p.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
        return body, {**meta, 'from_cache': False}

    def get_json(self, url: str, *, refresh: bool = False) -> tuple[Any, dict[str, Any]]:
        body, meta = self.get_bytes(url, refresh=refresh)
        try:
            return json.loads(body.decode('utf-8')), meta
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SourceError('bad_response', 'SEC 返回的不是合法 JSON', {'url': url}) from exc

    # ---------- endpoints ----------
    def tickers(self) -> tuple[dict, dict]:
        return self.get_json('https://www.sec.gov/files/company_tickers.json')

    def submissions(self, cik: int) -> tuple[dict, dict]:
        return self.get_json(f'https://data.sec.gov/submissions/CIK{cik:010d}.json')

    def company_facts(self, cik: int) -> tuple[dict, dict]:
        return self.get_json(f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json')

    def frame(self, concept: str, period: str, unit: str = 'USD', taxonomy: str = 'us-gaap') -> tuple[dict, dict]:
        return self.get_json(f'https://data.sec.gov/api/xbrl/frames/{taxonomy}/{concept}/{unit}/{period}.json')

    def sic_listing_page(self, sic: str, start: int = 0) -> tuple[bytes, dict]:
        url = (
            'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany'
            f'&SIC={sic}&type=10-K&dateb=&owner=include&count=100&output=atom&start={start}'
        )
        return self.get_bytes(url)
