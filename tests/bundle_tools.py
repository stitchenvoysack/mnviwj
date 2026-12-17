# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""报告包测试共用的改写工具。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def rehash_manifest(bundle: Path, name: str, new_bytes: bytes) -> None:
    """改写包内一个文件，并同步更新 manifest 里的哈希，用来模拟“改了内容也改了哈希”的篡改。"""
    (bundle / name).write_bytes(new_bytes)
    path = bundle / 'manifest.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    manifest['files_sha256'][name] = hashlib.sha256(new_bytes).hexdigest()
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
