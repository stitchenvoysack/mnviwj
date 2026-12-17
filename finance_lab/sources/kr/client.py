# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B7-3：韩国 OpenDART 读取：限速、按请求缓存、离线只读缓存。

密钥 ``crtfc_key`` 只在发请求时加入网址；缓存文件名、缓存元数据、来源记录与错误信息都不含密钥。
OpenDART 的业务状态在返回体的 ``status`` 字段：000 正常，013 无数据，020 超出调用次数，其余为错误。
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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from xml.etree import ElementTree

from ...core import ROOT
from ..base import SourceError
from ..credentials import api_key, redact_text
from ..sample_files import atomic_write

BASE = 'https://opendart.fss.or.kr/api/'
CACHE_DIR = ROOT / 'data/cache/opendart'
NO_DATA = '013'


def cache_name(endpoint: str, params: dict[str, str]) -> str:
    """缓存文件的相对路径；占用空间统计与删除也按它推算归属。"""
    tag = endpoint + '?' + urlencode(sorted(params.items()))
    return f"{endpoint.split('.')[0]}/{hashlib.sha256(tag.encode()).hexdigest()[:24]}.json"


class DartClient:
    def __init__(self, cache_dir: Path | None = None, *, offline: bool | None = None, min_interval_s: float = 0.12,
                 opener=None):
        self.cache_dir = Path(cache_dir or CACHE_DIR)
        self.offline = (os.getenv('FINANCE_LAB_KR_OFFLINE') == '1') if offline is None else offline
        self.min_interval_s = min_interval_s
        self._opener = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self._last = 0.0
        self.stats = {'network': 0, 'cache': 0}

    # ---------- 缓存 ----------
    def _path(self, endpoint: str, params: dict[str, str]) -> Path:
        return self.cache_dir / cache_name(endpoint, params)

    def _raw(self, endpoint: str, params: dict[str, str]) -> bytes:
        if self.offline:
            raise SourceError('offline_cache_miss', f'离线模式下缓存中没有 {endpoint} {params}')
        key = api_key('opendart_api')
        url = BASE + endpoint + '?' + urlencode({'crtfc_key': key, **params})
        with self._lock:
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                for attempt in range(3):
                    try:
                        with self._opener(url, timeout=60) as resp:
                            body = resp.read()
                        break
                    except (urllib.error.URLError, TimeoutError) as exc:
                        if attempt == 2:
                            raise SourceError('network_error', redact_text(f'{endpoint} 读取失败：{exc}', [key])) from None
                        time.sleep(2 * (attempt + 1))
            finally:
                self._last = time.monotonic()
        self.stats['network'] += 1
        return body

    def get(self, endpoint: str, **params: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """JSON 接口。返回 (返回体, 元数据)；013 无数据也缓存，便于离线复现。"""
        params = {k: str(v) for k, v in params.items()}
        p = self._path(endpoint, params)
        if p.is_file():
            self.stats['cache'] += 1
            body = p.read_bytes()
            return json.loads(body), json.loads(p.with_suffix('.meta.json').read_text(encoding='utf-8'))
        for attempt in range(3):  # 偶发返回体不完整：重取，不缓存坏数据
            body = self._raw(endpoint, params)
            try:
                data = json.loads(body)
                break
            except json.JSONDecodeError:
                if attempt == 2:
                    raise SourceError('format_changed', f'OpenDART {endpoint} 返回内容不完整（已重试 3 次）') from None
                time.sleep(2 * (attempt + 1))
        status = str(data.get('status'))
        if status in ('010', '011', '012', '901'):
            raise SourceError('bad_key', 'OpenDART 拒绝了这个密钥，请检查是否填写正确、已启用或已过期。', {'status': status})
        if status not in ('000', NO_DATA):
            raise SourceError('rate_limited' if status == '020' else 'source_error',
                              f'OpenDART {endpoint} 返回 {status}：{data.get("message")}', {'status': status})
        meta = {'source': 'opendart_api', 'endpoint': endpoint, 'params': params, 'status': status,
                'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'sha256': hashlib.sha256(body).hexdigest(), 'cache_file': f'{p.parent.name}/{p.name}'}
        atomic_write(p.with_suffix('.meta.json'), json.dumps(meta, ensure_ascii=False).encode('utf-8'))
        atomic_write(p, body)  # 正文最后写：正文存在即表示元数据已写好
        return data, meta

    def corp_codes(self) -> list[dict[str, str]]:
        """公司代码表（corpCode.xml，ZIP）。只保留有股票代码的公司。"""
        p = self.cache_dir / 'corpCode.json'
        if p.is_file():
            return json.loads(p.read_text(encoding='utf-8'))
        raw = self._raw('corpCode.xml', {})
        if not raw.startswith(b'PK'):  # 出错时返回 XML 说明而不是压缩包
            bad = any(f'<status>{s}</status>'.encode() in raw for s in ('010', '011', '012', '901'))
            raise SourceError('bad_key' if bad else 'format_changed',
                              'OpenDART 拒绝了这个密钥，请检查是否填写正确、已启用或已过期。' if bad else
                              'OpenDART 公司代码表没有返回压缩包，请稍后重试')
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            root = ElementTree.fromstring(z.read(z.namelist()[0]))
        rows = []
        for el in root.iter('list'):
            r = {c.tag: (c.text or '').strip() for c in el}
            if r.get('stock_code'):
                rows.append(r)
        atomic_write(p, json.dumps(rows, ensure_ascii=False).encode('utf-8'))
        return rows

    def company(self, corp_code: str) -> dict[str, Any]:
        data, _ = self.get('company.json', corp_code=corp_code)
        return data

    def statements(self, corp_code: str, year: int, reprt_code: str, fs_div: str = 'CFS'):
        return self.get('fnlttSinglAcntAll.json', corp_code=corp_code, bsns_year=str(year),
                        reprt_code=reprt_code, fs_div=fs_div)
