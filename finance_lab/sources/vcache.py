# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""B6-1：按来源、主体、报表分版本保存原始返回。

- 同一内容（SHA-256）只保存一次，重复获取不新增版本；内容变化时新增版本，旧版本不覆盖。
- 先写临时文件再原子替换；进程中途退出最多留下 ``.tmp`` 文件，不会出现半个版本。
- 同一键的并发刷新用文件锁串行。
- 采集日志逐项记录成功、无数据、暂时失败、权限异常、格式变化；不记录任何凭证。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .base import SourceError

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

STATUSES = ('ok', 'no_data', 'temporary_failure', 'permission_denied', 'format_changed', 'offline_cache_miss')
RETRYABLE = {'network_error', 'rate_limited', 'timeout'}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def canonical(rows: list[dict[str, Any]]) -> bytes:
    return json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    with open(tmp, 'wb') as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class VersionedCache:
    def __init__(self, root: Path | str):
        self.root = Path(root)

    def _dir(self, source: str, key: tuple[str, ...]) -> Path:
        for part in (source, *key):
            if not part or '/' in part or part.startswith('.'):
                raise ValueError(f'缓存键不合法：{part!r}')
        return self.root.joinpath(source, *key)

    @contextmanager
    def _lock(self, d: Path):
        d.mkdir(parents=True, exist_ok=True)
        with open(d / '.lock', 'w') as fh:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_EX)
            else:
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:  # 其他进程持有锁
                        time.sleep(0.05)
            try:
                yield
            finally:
                if fcntl:
                    fcntl.flock(fh, fcntl.LOCK_UN)
                else:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

    def index(self, source: str, key: tuple[str, ...]) -> list[dict[str, Any]]:
        p = self._dir(source, key) / 'index.json'
        return json.loads(p.read_text(encoding='utf-8')) if p.is_file() else []

    def put(self, source: str, key: tuple[str, ...], rows: list[dict[str, Any]], *,
            fetched_at: str | None = None) -> dict[str, Any]:
        """保存一次获取结果。返回版本信息，``new`` 表示是否新增了版本。"""
        body = canonical(rows)
        sha = hashlib.sha256(body).hexdigest()
        d = self._dir(source, key)
        when = fetched_at or _now()
        with self._lock(d):
            idx = self.index(source, key)
            hit = next((v for v in idx if v['sha256'] == sha), None)
            if hit:
                hit['last_seen'] = when
                hit['seen'] = hit.get('seen', 1) + 1
                new = False
            else:
                _atomic_write(d / f'{sha}.json', body)
                hit = {'sha256': sha, 'first_seen': when, 'last_seen': when, 'rows': len(rows), 'seen': 1,
                       'version': len(idx) + 1}
                idx.append(hit)
                new = True
            _atomic_write(d / 'index.json', json.dumps(idx, ensure_ascii=False, indent=1).encode('utf-8'))
        return {**hit, 'new': new}

    def get(self, source: str, key: tuple[str, ...], sha: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """读取指定版本（默认最新）；内容与哈希不符时报错，不返回被改动的数据。"""
        idx = self.index(source, key)
        if not idx:
            raise KeyError(f'缓存中没有 {source}/{"/".join(key)}')
        ver = idx[-1] if sha is None else next((v for v in idx if v['sha256'] == sha), None)
        if ver is None:
            raise KeyError(f'缓存中没有版本 {sha[:12]}')
        body = (self._dir(source, key) / f'{ver["sha256"]}.json').read_bytes()
        if hashlib.sha256(body).hexdigest() != ver['sha256']:
            raise ValueError(f'缓存文件与哈希不符：{source}/{"/".join(key)}')
        return json.loads(body), ver


def fetch_versioned(cache: VersionedCache, source: str, key: tuple[str, ...], fetch: Callable[[], list[dict]], *,
                    required: set[str] = frozenset(), refresh: bool = False, offline: bool = False,
                    retries: int = 3, backoff_s: float = 1.0, log: list | None = None,
                    sleep: Callable[[float], None] = time.sleep) -> tuple[list[dict] | None, dict[str, Any]]:
    """有缓存且不刷新时直接读缓存；否则获取、校验格式、入库。失败只写日志，不改动已有版本。"""
    entry: dict[str, Any] = {'source': source, 'key': '/'.join(key), 'at': _now()}

    def done(status: str, rows=None, ver=None, detail=None):
        entry.update(status=status)
        if detail:
            entry['detail'] = detail
        if ver:
            entry.update(sha256=ver['sha256'], version=ver['version'], new_version=ver.get('new', False))
        if log is not None:
            log.append(entry)
        return rows, entry

    if not refresh and cache.index(source, key):
        rows, ver = cache.get(source, key)
        entry['from_cache'] = True
        return done('ok' if rows else 'no_data', rows, ver)
    if offline:
        return done('offline_cache_miss', detail='离线模式下缓存中没有该项')
    last = None
    for attempt in range(retries):
        try:
            rows = fetch()
            break
        except SourceError as exc:
            last = exc
            if exc.code == 'permission_denied':
                return done('permission_denied', detail=str(exc))
            if exc.code not in RETRYABLE:
                return done('temporary_failure', detail=f'{exc.code}: {exc}')
            if attempt + 1 < retries:
                sleep(backoff_s * (2 ** attempt))
    else:
        entry['attempts'] = retries
        return done('temporary_failure', detail=f'{last.code}: {last}')
    if not rows:
        ver = cache.put(source, key, [])
        return done('no_data', [], ver)
    missing = sorted(c for c in required if c not in rows[0])
    if missing:
        return done('format_changed', detail='缺少列：' + '、'.join(missing))
    ver = cache.put(source, key, rows)
    return done('ok', rows, ver)
