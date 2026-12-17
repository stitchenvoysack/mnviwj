"""B7-4：日本 EDINET API v2 读取：书类一览（按日）、书类下载（type=5 CSV）。

- 密钥 ``Subscription-Key`` 只在发请求时加入网址；缓存、元数据与错误信息不含密钥。
- EDINET 只保留约 10 年，最早一年按月过期，所以取到即缓存，之后离线复现。
- 书类一览按日缓存；当天及之前 7 天的一览不缓存为最终结果（可能还有补充提交）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from ...core import ROOT
from ..base import SourceError
from ..credentials import api_key, redact_text
from ..sample_files import atomic_write

BASE = 'https://api.edinet-fsa.go.jp/api/v2/'
CACHE_DIR = ROOT / 'data/cache/edinet'


BAD_KEY = 'EDINET 拒绝了这个密钥，请检查是否填写正确或已失效。'


def _key_rejected(body: bytes) -> bool:
    """密钥无效时 EDINET 也可能以 HTTP 200 返回一段 JSON，状态码写在正文里。"""
    if len(body) > 2000 or not body.lstrip().startswith(b'{'):
        return False
    try:
        data = {str(k).lower(): v for k, v in json.loads(body).items()}
    except ValueError:
        return False
    return str(data.get('statuscode')) in ('401', '403')


class EdinetClient:
    def __init__(self, cache_dir: Path | None = None, *, offline: bool | None = None, min_interval_s: float = 0.4,
                 opener=None):
        self.cache_dir = Path(cache_dir or CACHE_DIR)
        self.offline = (os.getenv('FINANCE_LAB_JP_OFFLINE') == '1') if offline is None else offline
        self.min_interval_s = min_interval_s
        self._opener = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self._last = 0.0
        self.stats = {'network': 0, 'cache': 0}

    def _get(self, path: str, params: dict[str, str]) -> tuple[bytes, str]:
        if self.offline:
            raise SourceError('offline_cache_miss', f'离线模式下缓存中没有 {path} {params}')
        key = api_key('edinet_api')
        url = BASE + path + '?' + urlencode({**params, 'Subscription-Key': key})
        with self._lock:
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                for attempt in range(4):
                    try:
                        with self._opener(url, timeout=120) as resp:
                            body, ctype = resp.read(), resp.headers.get('Content-Type', '')
                        if _key_rejected(body):
                            raise SourceError('bad_key', BAD_KEY)
                        return body, ctype
                    except urllib.error.HTTPError as exc:
                        if exc.code in (401, 403):
                            raise SourceError('bad_key', BAD_KEY) from None
                        if exc.code == 404:
                            raise SourceError('not_found', f'EDINET {path} 不存在（可能已超出 10 年保存期）') from None
                        if attempt == 3:
                            raise SourceError('network_error', redact_text(f'EDINET {path} 失败：HTTP {exc.code}', [key])) from None
                    except (urllib.error.URLError, TimeoutError) as exc:
                        if attempt == 3:
                            raise SourceError('network_error', redact_text(f'EDINET {path} 失败：{exc}', [key])) from None
                    time.sleep(3 * (attempt + 1))
            finally:
                self._last = time.monotonic()
                self.stats['network'] += 1
        raise AssertionError('unreachable')

    def documents(self, day: str) -> list[dict[str, Any]]:
        """某日提交的全部书类（type=2，含元数据）。"""
        p = self.cache_dir / 'documents' / f'{day}.json'
        if p.is_file():
            self.stats['cache'] += 1
            return json.loads(p.read_bytes())['results']
        body, _ = self._get('documents.json', {'date': day, 'type': '2'})
        data = json.loads(body)
        status = str((data.get('metadata') or {}).get('status'))
        if status == '404':
            raise SourceError('not_found', f'EDINET {day} 的书类一览不存在（超出保存期）')
        if status != '200':
            raise SourceError('source_error', f'EDINET 书类一览 {day} 返回 {status}：{(data.get("metadata") or {}).get("message")}')
        results = data.get('results') or []
        if date.fromisoformat(day) < date.today() - timedelta(days=7):
            meta = {'source': 'edinet_api', 'endpoint': 'documents.json', 'date': day,
                    'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'sha256': hashlib.sha256(body).hexdigest(), 'count': len(results)}
            atomic_write(p, json.dumps({'meta': meta, 'results': results}, ensure_ascii=False).encode('utf-8'))
        return results

    def csv_files(self, doc_id: str) -> tuple[dict[str, str], dict[str, Any]]:
        """书类 type=5（XBRL 转 CSV，UTF-16 制表符分隔）。返回 {文件名: 文本}, 元数据。"""
        p = self.cache_dir / 'csv' / f'{doc_id}.zip'
        if p.is_file():
            self.stats['cache'] += 1
            raw = p.read_bytes()
            meta = json.loads(p.with_suffix('.meta.json').read_text(encoding='utf-8'))
        else:
            raw, ctype = self._get(f'documents/{doc_id}', {'type': '5'})
            if not raw.startswith(b'PK'):
                raise SourceError('format_changed', f'EDINET 书类 {doc_id} 没有返回 ZIP（{ctype}）')
            meta = {'source': 'edinet_api', 'doc_id': doc_id, 'type': 5,
                    'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'sha256': hashlib.sha256(raw).hexdigest()}
            atomic_write(p.with_suffix('.meta.json'), json.dumps(meta).encode('utf-8'))
            atomic_write(p, raw)
        out = {}
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for n in z.namelist():
                if n.endswith('.csv'):
                    out[n] = z.read(n).decode('utf-16')
        return out, meta


JQ_BASE = 'https://api.jquants.com/v2/'
JQ_CACHE = ROOT / 'data/cache/jquants'


class JQuantsClient:
    """J-Quants v2（免费计划：每分钟 5 次、数据延迟 12 周、约 2 年历史）。密钥放请求头 x-api-key。"""

    def __init__(self, cache_dir: Path | None = None, *, offline: bool | None = None, min_interval_s: float = 13.0,
                 opener=None):
        self.cache_dir = Path(cache_dir or JQ_CACHE)
        self.offline = (os.getenv('FINANCE_LAB_JP_OFFLINE') == '1') if offline is None else offline
        self.min_interval_s = min_interval_s
        self._opener = opener or urllib.request.urlopen
        self._last = 0.0
        self.stats = {'network': 0, 'cache': 0}

    def summary(self, code: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """决算短信摘要（fins/summary）。code 为 5 位证券代码。"""
        p = self.cache_dir / 'fins_summary' / f'{code}.json'
        if p.is_file():
            self.stats['cache'] += 1
            body = json.loads(p.read_bytes())
            return body['data'], body['meta']
        if self.offline:
            raise SourceError('offline_cache_miss', f'离线模式下缓存中没有 J-Quants {code}')
        key = api_key('jquants_api')
        rows: list[dict] = []
        params = {'code': code}
        while True:
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            req = urllib.request.Request(JQ_BASE + 'fins/summary?' + urlencode(params), headers={'x-api-key': key})
            try:
                with self._opener(req, timeout=60) as resp:
                    raw = resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    self._last = time.monotonic() + 60
                    continue
                raise SourceError('rate_limited' if exc.code == 429 else 'source_error',
                                  redact_text(f'J-Quants fins/summary {code} 失败：HTTP {exc.code}', [key])) from None
            finally:
                self._last = time.monotonic()
                self.stats['network'] += 1
            data = json.loads(raw)
            rows += data.get('data') or []
            if not data.get('pagination_key'):
                break
            params['pagination_key'] = data['pagination_key']
        meta = {'source': 'jquants_api', 'endpoint': 'fins/summary', 'code': code,
                'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'sha256': hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                'rows': len(rows)}
        atomic_write(p, json.dumps({'meta': meta, 'data': rows}, ensure_ascii=False).encode('utf-8'))
        return rows, meta
