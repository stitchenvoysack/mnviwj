# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G7-2：写到一半中断时，正式文件要么不存在，要么是完整的旧内容；重试能得到完整结果。

从日本、韩国缓存和期间数据的真实入口触发，不依赖内部函数名。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest

from finance_lab import period_store
from finance_lab.sources.jp.client import EdinetClient
from finance_lab.sources.kr.client import DartClient

SAMPLE = 'us_sic3711'


class _Resp:
    headers = {'Content-Type': 'application/octet-stream'}

    def __init__(self, body: bytes):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('a.csv', '项目\t值\n营业收入\t1\n'.encode('utf-16'))
    return buf.getvalue()


def _korea(root: Path):
    body = json.dumps({'status': '000', 'list': [{'corp_name': '现代', 'n': -1}]}, ensure_ascii=False).encode()
    return lambda: DartClient(root, offline=False, min_interval_s=0, opener=lambda *a, **k: _Resp(body)).get('company.json', corp_code='1')[0]


def _japan(root: Path):
    return lambda: EdinetClient(root, offline=False, min_interval_s=0, opener=lambda *a, **k: _Resp(_zip())).csv_files('S100TEST')[0]


class _Stop(BaseException):
    """模拟进程在写入途中被终止。"""


def _break_nth(monkeypatch, nth: int, stage: str) -> None:
    real_write, real_replace, seen = Path.write_bytes, os.replace, [0]

    def write(self, data):
        seen[0] += stage == 'write'
        if stage == 'write' and seen[0] == nth:
            real_write(self, data[:len(data) // 2])
            raise _Stop
        return real_write(self, data)

    def replace(a, b):
        seen[0] += stage == 'replace'
        if stage == 'replace' and seen[0] == nth:
            raise _Stop
        return real_replace(a, b)

    monkeypatch.setattr(Path, 'write_bytes', write)
    monkeypatch.setattr(os, 'replace', replace)


@pytest.mark.parametrize('stage', ['write', 'replace'])
@pytest.mark.parametrize('nth', [1, 2])  # 先写元数据，再写正文
@pytest.mark.parametrize('make', [_korea, _japan])
def test_interrupted_cache_write_never_leaves_a_partial_entry(tmp_path, monkeypatch, make, nth, stage):
    monkeypatch.setenv('OPENDART_API_KEY', 'k' * 40)
    monkeypatch.setenv('EDINET_API_KEY', 'k' * 32)
    expected = make(tmp_path / 'clean')()
    broken = tmp_path / 'broken'
    with monkeypatch.context() as m:
        _break_nth(m, nth, stage)
        with pytest.raises(_Stop):
            make(broken)()
    # 正文没有写成，下次不会当成已有缓存
    assert not [p for p in broken.rglob('*') if p.suffix in ('.json', '.zip') and not p.name.endswith('.meta.json')]
    assert make(broken)() == expected
    assert make(broken)() == expected  # 第二次来自缓存


@pytest.mark.parametrize('stage', ['write', 'replace'])
def test_interrupted_version_switch_keeps_the_old_version(tmp_path, monkeypatch, stage):
    shutil.copytree(period_store.PERIOD_ROOT / SAMPLE, tmp_path / SAMPLE)
    current = tmp_path / SAMPLE / 'current.json'
    before = current.read_bytes()
    other = next(v for v in period_store.versions(SAMPLE, tmp_path) if v != json.loads(before)['version'])
    with monkeypatch.context() as m:
        _break_nth(m, 1, stage)
        with pytest.raises(_Stop):
            period_store.switch(SAMPLE, other, root=tmp_path)
    assert current.read_bytes() == before
    period_store.switch(SAMPLE, other, root=tmp_path)
    assert json.loads(current.read_bytes())['version'] == other
