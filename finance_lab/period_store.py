# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B5-1：按样本的期间清单挂载季度数据。

目录、研究、追问和导出都通过 ``attach`` 取得季度数据：

- ``samples/periods/<样本>/current.json`` 指向当前发布版本，``versions/<版本>/`` 下是清单、披露记录和对账结果。
  回滚只改 ``current.json`` 的指向，已发布版本继续可读。
- 清单绑定年度 CSV 的哈希、期间文件的哈希、主体映射、市场、币种、字段映射版本和来源。任一不符时
  停止季度读取并说明原因，年度查询照常可用。
- 挂载结果写进样本元数据（``quarter_v2``），随快照冻结。季度文件变化会生成新快照；旧研究按旧快照复算，
  不读当前文件。
- 没有清单的样本不挂季度数据。旧快照里冻结的 ``quarter_v1``（B4 试点）仍由 Panel 按原方式读取和复算。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Any

from .core import ROOT
from .periods import decode
from .sources.sample_files import atomic_write

PERIOD_ROOT = ROOT / 'samples/periods'
MANIFEST_SCHEMA = 'period-manifest-v1'
MARKET_NOTE = {
    'us': '季度值来自冻结的 10-Q/10-K 原始披露；单季由累计值差分，第四季度＝全年−前三季累计。',
    'cn': ('季度值来自 A 股一季报、中报、三季报、年报的合并报表累计数（东方财富整理）；单季由累计值差分，'
           '第四季度＝全年−前三季累计。来源只提供当前版本，截止日后被更新过的值无法核实当时原值。'),
    'kr': ('季度值来自韩国一季报、半年报、三季报和事业报告的合并报表累计数（OpenDART，韩元原币）；单季由累计值差分，'
           '第四季度＝全年−前三季累计。损益表另有当期三个月数，用于核对差分结果。OpenDART 只返回各报告的最新更正版，'
           '披露日按更正版记。'),
    'jp': ('季度值来自 EDINET 四半期報告書、半期報告書和有価証券報告書的合并累计数（日元原币）；2024 年 4 月起取消第一、三季度报告书，'
           '有 J-Quants 决算短信的财年整年改用决算短信（与法定报告书分开标注，并与 EDINET 半年和全年值对账），'
           '超出 J-Quants 免费计划约两年窗口的第一、三季度记为缺口。财年按期末月份标注：期末在 6 月及以后记为当年，否则记为上一年。'),
}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _dump(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')


@lru_cache(maxsize=16)
def _read(path: str, mtime: float) -> bytes:
    return Path(path).read_bytes()


def _load(path: str, mtime: float) -> tuple[dict, bytes]:
    """G3-2：只缓存文件字节，每次重新解析。调用方拿到的是独立副本，改动它不会污染缓存
    （原先缓存解析后的对象，一旦有调用方改了其中的清单或披露，后续挂载都会报“版本清单哈希不符”）。"""
    raw = _read(path, mtime)
    return json.loads(raw.decode('utf-8')), raw


_load.cache_clear = _read.cache_clear  # type: ignore[attr-defined]  # 旧调用方清缓存的入口


def _version(m):
    stable = {k:v for k,v in m.items() if k not in ('version', 'built_at', 'fetches')}
    return 'v-' + _sha(_dump(stable))[:12]


def _check(sample, folder, m):
    if m.get('sample') != sample or m.get('version') != folder.name or m.get('schema') != MANIFEST_SCHEMA:
        raise ValueError('期间版本或样本名称不符')
    if m['data']['file'] != 'disclosures.json':
        raise ValueError('期间文件名称不符')
    if not (folder/'disclosures.json').is_file():
        raise ValueError('期间数据文件缺失')
    if 'evidence_sha256' in m:
        if _version(m) != folder.name:
            raise ValueError('版本清单哈希不符')
        for name, digest in m['evidence_sha256'].items():
            path = folder / name
            if Path(name).name != name or not path.is_file() or _sha(path.read_bytes()) != digest:
                raise ValueError(f'对账证据哈希不符：{name}')
    else:
        raw = (folder / 'disclosures.json').read_bytes()
        if 'v-' + _sha(raw + _dump(m.get('blocked', {})))[:12] != folder.name:
            raise ValueError('旧版本哈希不符')


def current_version(sample: str, root: Path | None = None) -> Path | None:
    d = (root or PERIOD_ROOT) / sample
    cur = d / 'current.json'
    if not cur.is_file():
        return None
    vid = json.loads(cur.read_text(encoding='utf-8'))['version']
    if not isinstance(vid, str) or not re.fullmatch('v-[0-9a-f]{12}', vid):
        raise ValueError('期间版本名称无效')
    return d / 'versions' / vid


def verify(sample: str, blob: bytes, meta: dict | None, root: Path | None = None) -> dict[str, Any]:
    """读取并校验当前版本，返回 quarter_v2 载荷；不符时抛 ValueError（说明原因）。"""
    vdir = current_version(sample, root)
    if vdir is None:
        raise FileNotFoundError(sample)
    mp = vdir / 'manifest.json'
    if not mp.is_file():
        raise ValueError('期间清单缺失')
    manifest, _ = _load(str(mp), mp.stat().st_mtime)
    _check(sample, vdir, manifest)
    if manifest.get('schema') != MANIFEST_SCHEMA:
        raise ValueError('期间清单版本不受支持')
    if manifest['annual']['panel_csv_sha256'] != _sha(blob):
        raise ValueError('期间清单绑定的年度样本与当前样本不一致')
    dp = vdir / manifest['data']['file']
    if not dp.is_file():
        raise ValueError('期间数据文件缺失')
    data, raw = _load(str(dp), dp.stat().st_mtime)
    if _sha(raw) != manifest['data']['sha256']:
        raise ValueError('期间数据文件与清单哈希不符，可能已被修改')
    members = {str(m.get('code')).split('.')[0] for m in (meta or {}).get('members') or [] if isinstance(m, dict)}
    ents = manifest['entities']
    if sample == 'c15_periods':
        from .ops.panel import Panel
        members = set(Panel.from_blob(blob, None).codes)
    if members and not set(ents) <= members:
        raise ValueError('期间清单包含年度样本以外的公司：' + '、'.join(sorted(set(ents) - members)))
    cur = manifest['currency']
    for code, years in data.items():
        if code not in ents:
            raise ValueError(f'期间数据含未登记主体 {code}')
        for y, rows in years.items():
            for r in rows:
                if r['period']['company_id'] != ents[code]['company_id'] or r['currency'] != cur or r['unit'] != cur:
                    raise ValueError(f'{code} {y} 的披露主体或币种与清单不符')
    slim = {k: manifest[k] for k in ('schema', 'version', 'market', 'currency', 'field_map_version', 'version_policy',
                                     'sources', 'coverage', 'note', 'evidence_sha256') if k in manifest}
    return {'manifest': slim, 'entities': ents, 'companies': data, 'blocked': manifest.get('blocked', {})}


def attach(sample: str, blob: bytes, meta: dict | None, root: Path | None = None) -> dict | None:
    """给样本元数据挂上季度数据。无清单时沿用旧试点；清单不符时只挂状态说明。"""
    if not meta:
        return meta
    try:
        payload = verify(sample, blob, meta, root)
    except FileNotFoundError:
        return meta
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        return {**meta, 'quarter_status': {'ok': False, 'reason': f'季度数据未挂载：{exc}'}}
    return {**meta, 'quarter_v2': payload}


def quarter_summary(meta: dict | None) -> dict[str, Any]:
    """目录用：各公司有季度数据的财年，以及市场说明。"""
    meta = meta or {}
    if meta.get('quarter_v2'):
        q = meta['quarter_v2']
        return {'companies': {c: sorted(ys) for c, ys in q['companies'].items()}, 'market': q['manifest']['market'],
                'note': q['manifest'].get('note') or MARKET_NOTE.get(q['manifest']['market'], '')}
    if meta.get('quarter_v1'):
        return {'companies': {c: sorted(ys) for c, ys in meta['quarter_v1'].items()}, 'market': 'us',
                'note': MARKET_NOTE['us']}
    return {'companies': {}, 'status': (meta.get('quarter_status') or {}).get('reason')}


# ---------------------------------------------------------------- 发布

def publish(sample: str, manifest: dict, data: dict, extra: dict[str, Any] | None = None, *,
            root: Path | None = None, keep_current: bool = False) -> str:
    """写入新版本（先写暂存目录、校验后原子改名），再原子切换 current.json。返回版本号。"""
    base = (root or PERIOD_ROOT) / sample
    data_bytes = _dump(data)
    manifest = {**manifest, 'schema': MANIFEST_SCHEMA,
                'data': {'file': 'disclosures.json', 'sha256': _sha(data_bytes)}}
    if manifest.get('sample') != sample or not data:
        raise ValueError('样本名称不符或空版本')
    if any(Path(k).name != k or k in ('manifest.json', 'disclosures.json') for k in extra or {}):
        raise ValueError('证据文件名无效')
    manifest['evidence_sha256'] = {k:_sha(_dump(v)) for k,v in (extra or {}).items()}
    vid = _version(manifest)
    manifest['version'] = vid
    final = base / 'versions' / vid
    if final.exists():
        if not keep_current:
            switch(sample, vid, root=root)
        return vid
    stage = base / 'versions' / f'.stage-{vid}-{os.getpid()}'
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    (stage / 'disclosures.json').write_bytes(data_bytes)
    for name, obj in (extra or {}).items():
        (stage / name).write_bytes(_dump(obj))
    (stage / 'manifest.json').write_bytes((json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + '\n')
                                          .encode('utf-8'))
    # 校验暂存内容能被正常解析
    for code, years in data.items():
        for rows in years.values():
            for r in rows:
                decode(json.dumps(r))
    os.replace(stage, final)
    if not keep_current:
        switch(sample, vid, root=root)
    return vid


def switch(sample: str, vid: str, *, root: Path | None = None) -> None:
    """切换默认版本（发布或回滚）。旧版本保留。"""
    base = (root or PERIOD_ROOT) / sample
    if not re.fullmatch('v-[0-9a-f]{12}', vid) or not (base / 'versions' / vid / 'manifest.json').is_file():
        raise ValueError(f'版本不存在：{vid}')
    folder = base / 'versions' / vid
    manifest = json.loads((folder / 'manifest.json').read_bytes())
    _check(sample, folder, manifest)
    if _sha((folder / 'disclosures.json').read_bytes()) != manifest['data']['sha256']:
        raise ValueError('期间数据哈希不符')
    cur = base / 'current.json'
    hist = json.loads(cur.read_text(encoding='utf-8')).get('history', []) if cur.is_file() else []
    old = json.loads(cur.read_text(encoding='utf-8'))['version'] if cur.is_file() else None
    if old and old != vid:
        hist = [*hist, old][-20:]
    atomic_write(cur, (json.dumps({'version': vid, 'history': hist}, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))


def versions(sample: str, root: Path | None = None) -> list[str]:
    d = (root or PERIOD_ROOT) / sample / 'versions'
    return sorted(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith('.')) if d.is_dir() else []
