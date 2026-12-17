"""G3R：样本文件的整体替换。

三个文件先写到同级临时目录并校验，再整体换入。写入中断时原样本不变，不会出现新旧混杂的样本。
目录名以 ``.`` 开头的暂存目录不会被样本索引读取。
"""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from ..import_csv import load_pair

_FILES = ('panel.csv', 'panel.json', 'provenance.json')
_STAGING, _OLD = '.staging-', '.old-'


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.tmp{os.getpid()}-{uuid.uuid4().hex[:6]}')
    tmp.write_bytes(data)
    os.replace(tmp, path)


def recover(root: Path, *, min_age_s: float = 60) -> None:
    """清理上次中断留下的目录：原样本已移开但新样本没有换入时，把原样本放回。"""
    if not root.is_dir():
        return
    for d in sorted(root.glob('.*')):
        if not d.is_dir() or not d.name.startswith((_STAGING, _OLD)):
            continue
        try:
            if time.time() - d.stat().st_ctime < min_age_s:
                continue  # 可能是另一个进程正在写
            key = d.name.removeprefix(_OLD).rsplit('-', 1)[0]
            if d.name.startswith(_OLD) and not (root / key).exists():
                d.rename(root / key)
            else:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            continue


def write_sample(out: Path, csv_bytes: bytes, meta: dict[str, Any], provenance: dict[str, Any]) -> None:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    recover(out.parent)
    tag = uuid.uuid4().hex[:8]
    staging = out.with_name(f'{_STAGING}{out.name}-{tag}')
    old = out.with_name(f'{_OLD}{out.name}-{tag}')
    staging.mkdir()
    try:
        (staging / 'panel.csv').write_bytes(csv_bytes)
        (staging / 'panel.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
        (staging / 'provenance.json').write_text(json.dumps(provenance, ensure_ascii=False), encoding='utf-8')
        load_pair(staging / 'panel.csv', staging / 'panel.json')
        if out.exists():
            for p in out.iterdir():  # 目录里的其他文件（如对比记录）原样保留
                if p.name not in _FILES:
                    (shutil.copytree if p.is_dir() else shutil.copy2)(p, staging / p.name)
            out.rename(old)
            try:
                staging.rename(out)
            except OSError:
                old.rename(out)
                raise
            shutil.rmtree(old, ignore_errors=True)
        else:
            staging.rename(out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
