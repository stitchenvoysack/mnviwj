# free signals: https://194-242-56-10.sslip.io/m/gh
"""Local sample catalogue used by the UI and the replay command.

Built-in A-share samples are fixed; EDGAR industry samples built under
``samples/edgar/<key>/`` are discovered on access, so samples built while the
server runs are immediately usable by reports and offline replay.
"""
from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path

from .core import DEMO, ROOT
from .import_csv import load_pair

ANNUAL = ROOT / 'samples/annual_reports/panel.csv'
C15_OFFICIAL = ROOT / 'samples/c15_2021_2024/panel.csv'
EDGAR_ROOT = ROOT / 'samples/edgar'
CN_ROOT = ROOT / 'samples/cn'
KR_ROOT = ROOT / 'samples/kr'
JP_ROOT = ROOT / 'samples/jp'
XM_ROOT = ROOT / 'samples/xm'  # B7-6 跨市场组合


def built_roots() -> tuple[Path, ...]:
    """各市场已建样本的目录；每次读取模块变量，测试可单独替换某个目录。"""
    return (EDGAR_ROOT, CN_ROOT, KR_ROOT, JP_ROOT, XM_ROOT)

BUILTIN_SAMPLES: dict[str, tuple[str, Path, str]] = {
    'demo': ('模拟样本（六家公司）', DEMO, '制造业'),
    'annual': ('公开年报（两家白酒企业）', ANNUAL, '白酒样本'),
    'c15': ('C15 官方实测面板（36家酒饮企业，2021–2024）', C15_OFFICIAL, '酒、饮料和精制茶制造业'),
}


# 读取计数（D-03 性能验收用）：只在索引失效时才读取文件
READ_COUNTS = {'panel_json': 0, 'panel_csv': 0}
_INDEX: dict[str, object] = {'sig': None, 'items': {}}
_META_CACHE: dict[Path, tuple[tuple[int, int], dict]] = {}


def _stat_sig(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _scan_signature() -> tuple:
    """只做目录遍历和 stat，不读文件内容；任何导入、删除或文件修改都会改变签名。"""
    sig = []
    for root in built_roots():
        if not root.is_dir():
            continue
        for d in sorted(root.iterdir()):
            if d.name.startswith('.'):  # 导入时的暂存目录
                continue
            mp, cp = d / 'panel.json', d / 'panel.csv'
            sig.append((str(d), _stat_sig(mp), _stat_sig(cp)))
    return tuple(sig)


def _read_meta(meta_p: Path) -> dict | None:
    sig = _stat_sig(meta_p)
    hit = _META_CACHE.get(meta_p)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        READ_COUNTS['panel_json'] += 1
        meta = json.loads(meta_p.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None
    _META_CACHE[meta_p] = (sig, meta)
    return meta


def _edgar_samples() -> dict[str, tuple[str, Path, str]]:
    """按需构建的样本索引（美股行业与 A 股自选组合）。目录签名不变时直接复用，不重读文件。"""
    sig = _scan_signature()
    if _INDEX['sig'] == sig:
        return _INDEX['items']  # type: ignore[return-value]
    out: dict[str, tuple[str, Path, str]] = {}
    for d, msig, csig in sig:
        if msig is None or csig is None:
            continue
        meta_p = Path(d) / 'panel.json'
        csv_p = Path(d) / 'panel.csv'
        meta = _read_meta(meta_p)
        if meta is None:
            continue
        industry = ''
        try:
            READ_COUNTS['panel_csv'] += 1
            with csv_p.open(encoding='utf-8') as fh:  # 只读表头和第一行
                fh.readline()
                industry = fh.readline().split(',')[2]
        except (OSError, IndexError):
            pass
        out[Path(d).name] = (str(meta.get('title') or Path(d).name), csv_p, industry)
    # 直接按 key 读取时只检查对应文件，避免遍历 N 个样本时做 N 次全目录扫描。
    versions = {Path(d).name: (msig, csig) for d, msig, csig in sig}
    _INDEX.update(sig=sig, items=out, versions=versions)
    return out


class _SampleRegistry(Mapping):
    """key -> (title, csv path, default industry); re-scans EDGAR samples on access."""

    def _all(self) -> dict[str, tuple[str, Path, str]]:
        items = {**BUILTIN_SAMPLES, **_edgar_samples()}
        if (ROOT/'samples/periods/c15_periods/current.json').is_file():
            items['c15_periods'] = ('C15 酒饮企业（年报 36 家，季度部分覆盖）', C15_OFFICIAL, BUILTIN_SAMPLES['c15'][2])
        return items

    def __getitem__(self, key: str) -> tuple[str, Path, str]:
        if key == 'c15_periods':
            return self._all()[key]
        if key in BUILTIN_SAMPLES:
            return BUILTIN_SAMPLES[key]
        item = _INDEX['items'].get(key)
        if item is not None:
            csv_p = item[1]
            if csv_p.parent.parent in built_roots():
                current = (_stat_sig(csv_p.with_suffix('.json')), _stat_sig(csv_p))
                if current == _INDEX.get('versions', {}).get(key):
                    return item
        return _edgar_samples()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._all())

    def __len__(self) -> int:
        return len(self._all())

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        try:
            self[key]
        except KeyError:
            return False
        return True


SAMPLES = _SampleRegistry()

# B7-0：退役的开发数据集 -> 替代入口。退役样本仍可按 key 读取（旧研究打开、追问、导出、复算），
# 但不出现在选择列表、公司搜索和越界建议里。
# c15_periods 不退役：它的季度原文授权未核实，导出只给定位；并入 c15 会让纯年度研究也无法分享数值。
RETIRED_SAMPLES: dict[str, str] = {'demo': 'c15', 'annual': 'c15'}

# G3R：随仓库提供和内置的样本，不在「已导入」列表与数据集下拉框显示；文件保留，旧研究、公司搜索和 A 股行业页照常可用。
HIDDEN_SAMPLES = frozenset({'cn_csrc_c36_vehicles', 'cn_csrc_c39_semis', 'cn_csrc_c15_beverages', 'c15_periods'})


def active_samples() -> list[str]:
    """可供选择的样本 key（不含退役样本）。"""
    return [k for k in SAMPLES if k not in RETIRED_SAMPLES]


def load_sample(key):
    _, path, industry = SAMPLES[key]
    blob, metadata = load_pair(path, path.with_suffix('.json'))
    if metadata is not None:
        metadata = {**metadata, 'input_normalization': 'exact-amount-v1'}
    return blob, industry, metadata


def sample_metadata(key: str) -> dict:
    _, path, _ = SAMPLES[key]
    meta = _read_meta(path.with_suffix('.json'))
    if meta is None:
        raise KeyError(f'样本元数据无法读取：{key}')
    return json.loads(json.dumps(meta))  # 副本，调用方修改不影响缓存
