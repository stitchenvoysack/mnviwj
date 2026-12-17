# free signals: https://194-242-56-10.sslip.io/m/gh
"""已导入数据集的占用空间与删除。

每个按需构建的样本由两部分组成：
- 样本文件：``samples/<市场>/<key>/``（panel.csv、panel.json、provenance.json）；
- 原始响应缓存：``data/cache/`` 下的 edgar（按 URL 哈希）、cn（按报表与股票）、edinet/csv（按书类编号）、
  opendart/fnlttSinglAcntAll（按请求参数）。归属从样本自带的来源记录推算。
缓存可能被多个样本共用，季度数据（samples/periods）也会用到同一批文件；删除样本时只清理该样本独占的缓存。
名单、公司代码表和 EDINET 书类一览由各行业共用，单独统计，删除与清理都不动（最早的书类一览逐月过期，删后取不回）。
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from .. import samples as _samples
from ..core import ROOT
from ..period_store import PERIOD_ROOT
from ..samples import BUILTIN_SAMPLES, SAMPLES
from .base import SourceError
from .cn.industry import BUNDLED
from .kr.client import cache_name as dart_cache_name

EDGAR_CACHE = ROOT / 'data/cache/edgar'
CN_CACHE = ROOT / 'data/cache/cn'
JP_CACHE = ROOT / 'data/cache/edinet'
KR_CACHE = ROOT / 'data/cache/opendart'
JQ_CACHE = ROOT / 'data/cache/jquants'


def _sample_caches() -> dict[str, Path]:
    """可按样本归属清理的缓存目录。"""
    return {'edgar': EDGAR_CACHE, 'cn': CN_CACHE, 'jp': JP_CACHE / 'csv', 'kr': KR_CACHE / 'fnlttSinglAcntAll'}


def _shared_dirs() -> dict[str, list[Path]]:
    """各行业共用的数据，不随样本删除。"""
    raw = ROOT / 'data/raw'
    return {'jp': [JP_CACHE / 'documents', JQ_CACHE, raw / 'b7_jp'], 'kr': [KR_CACHE / 'company', raw / 'b7_kr'],
            'cn': [raw / 'b7_cn']}


def _dir_bytes(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob('*') if f.is_file()) if p.is_dir() else 0


_PROV_CACHE: dict[Path, tuple[tuple[int, int], list[Path]]] = {}


def _tracked_files(prov_p: Path) -> list[Path]:
    """来源记录引用的缓存文件（按文件签名缓存解析结果）。"""
    if not prov_p.is_file():
        return []
    st = prov_p.stat()
    sig = (st.st_mtime_ns, st.st_size)
    hit = _PROV_CACHE.get(prov_p)
    if hit and hit[0] == sig:
        return [p for p in hit[1] if p.is_file()]
    files = _cache_files_uncached(prov_p)
    _PROV_CACHE[prov_p] = (sig, files)
    return [p for p in files if p.is_file()]


def _cache_files(sample_dir: Path) -> list[Path]:
    return _tracked_files(sample_dir / 'provenance.json')


def _with_meta(body: Path) -> list[Path]:
    return [body, body.with_suffix('.meta.json')]


def _fetch_files(f: dict[str, Any]) -> list[Path]:
    if f.get('url'):
        h = hashlib.sha256(f['url'].encode('utf-8')).hexdigest()[:32]
        return _with_meta(EDGAR_CACHE / f'{h}.body')
    if f.get('cache_file'):
        return _with_meta(CN_CACHE / f['cache_file'])
    if f.get('doc_id'):
        return _with_meta(JP_CACHE / 'csv' / f"{f['doc_id']}.zip")
    if f.get('endpoint') and f.get('params'):
        return _with_meta(KR_CACHE / dart_cache_name(f['endpoint'], f['params']))
    return []


def _cache_files_uncached(prov_p: Path) -> list[Path]:
    try:
        fetches = json.loads(prov_p.read_text(encoding='utf-8')).get('fetches') or []
    except (OSError, json.JSONDecodeError):
        return []
    return list(dict.fromkeys(p for f in fetches if isinstance(f, dict) for p in _fetch_files(f)))


def _period_refs() -> set[Path]:
    """季度数据（所有版本）引用的缓存：年度样本删除后，季度版本仍要能离线核对。"""
    out: set[Path] = set()
    if PERIOD_ROOT.is_dir():
        for p in PERIOD_ROOT.glob('*/versions/*/manifest.json'):
            out.update(_tracked_files(p))
    return out


def _built_keys() -> list[str]:
    return [k for k in SAMPLES if k not in BUILTIN_SAMPLES]


def _delete_block(key: str, sample_dir: Path) -> str | None:
    """不能删除的原因；可以删除时返回 None。"""
    if key in BUILTIN_SAMPLES or key == 'c15_periods':
        return '内置样本不能删除'
    if key in BUNDLED:
        return '随仓库提供的样本，不能删除，可以重新导入'
    roots = {r.resolve() for r in _samples.built_roots() if r != _samples.XM_ROOT}
    if sample_dir.parent.resolve() not in roots:
        return '由脚本组合生成的样本，不能在页面删除'
    return None


def storage_report() -> dict[str, Any]:
    """每个已导入样本的样本文件大小、相关缓存大小与独占缓存大小（字节）。"""
    keys = _built_keys()
    cache_of = {k: set(_cache_files(SAMPLES[k][1].parent)) for k in keys}
    users: dict[Path, int] = {}
    for files in (*cache_of.values(), _period_refs()):
        for p in files:
            users[p] = users.get(p, 0) + 1
    items = []
    for k in keys:
        d = SAMPLES[k][1].parent
        size = {p: p.stat().st_size for p in cache_of[k]}
        blocked = _delete_block(k, d)
        items.append({
            'key': k,
            'sample_bytes': _dir_bytes(d),
            'cache_bytes': sum(size.values()),
            'exclusive_cache_bytes': sum(n for p, n in size.items() if users[p] == 1),
            'has_periods': (PERIOD_ROOT / k / 'current.json').is_file(),
            'deletable': blocked is None,
            'delete_note': blocked,
        })
    caches = _sample_caches()
    unref = sum(f.stat().st_size for root in caches.values() if root.is_dir()
                for f in root.iterdir() if f.is_file() and f not in users)
    shared = {m: sum(_dir_bytes(d) for d in dirs) for m, dirs in _shared_dirs().items()}
    return {
        'items': items,
        'unreferenced_cache_bytes': unref,
        'total_cache_bytes': {m: _dir_bytes(root) for m, root in caches.items()},
        'shared_bytes': shared,
        'note': '缓存为原始响应，用于离线重建与复算；删除样本时只清理该样本独占的缓存。',
    }


def delete_sample(key: str, *, purge_cache: bool = True) -> dict[str, Any]:
    if key in BUILTIN_SAMPLES:
        raise SourceError('builtin_sample', '内置样本不能删除')
    if key not in SAMPLES:
        raise SourceError('not_found', f'数据集不存在：{key}')
    d = SAMPLES[key][1].parent
    blocked = _delete_block(key, d)
    if blocked:
        raise SourceError('forbidden', blocked)
    drop: set[Path] = set()
    if purge_cache:
        others = _period_refs()
        for k in _built_keys():
            if k != key:
                others |= set(_cache_files(SAMPLES[k][1].parent))
        drop = set(_cache_files(d)) - others
    freed_sample = _dir_bytes(d)
    shutil.rmtree(d)  # 先删样本再删缓存：中断时留下的是可清理的缓存，而不是缺缓存的样本
    freed_cache = 0
    for p in drop:
        freed_cache += p.stat().st_size
        p.unlink()
    return {'key': key, 'freed_sample_bytes': freed_sample, 'freed_cache_bytes': freed_cache}


def cleanup_orphan_cache() -> dict[str, Any]:
    """删除不被任何已导入样本或季度数据引用的缓存文件（例如构建时被排除公司的原始响应）。"""
    referenced = _period_refs()
    for k in _built_keys():
        referenced |= set(_cache_files(SAMPLES[k][1].parent))
    freed, n = 0, 0
    for root in _sample_caches().values():
        if not root.is_dir():
            continue
        for f in root.iterdir():
            if f.is_file() and f not in referenced:
                freed += f.stat().st_size
                n += 1
                f.unlink()
    return {'freed_bytes': freed, 'files_removed': n}
