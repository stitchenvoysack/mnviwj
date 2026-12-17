# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""D-03：样本目录一次扫描形成索引；热查询不重读文件；导入、删除、修改元数据后及时更新。"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from finance_lab import samples as S


def _make(root: Path, n: int) -> None:
    for i in range(n):
        d = root / f'us_sic{9000 + i}'
        d.mkdir(parents=True)
        (d / 'panel.json').write_text(json.dumps({'title': f'测试行业 {i}'}), encoding='utf-8')
        (d / 'panel.csv').write_text('code,name,industry,year\nA,甲,测试行业,2024\n' * 1, encoding='utf-8')


@pytest.mark.parametrize('n', [8, 20, 50])
def test_hot_queries_do_not_reread(tmp_path: Path, monkeypatch, n: int) -> None:
    monkeypatch.setattr(S, 'EDGAR_ROOT', tmp_path / 'edgar')
    monkeypatch.setattr(S, 'CN_ROOT', tmp_path / 'cn')
    for name in ('KR_ROOT', 'JP_ROOT', 'XM_ROOT'):  # B7 起另有韩国、日本、跨市场目录
        monkeypatch.setattr(S, name, tmp_path / name.lower())
    monkeypatch.setattr(S, '_INDEX', {'sig': None, 'items': {}})
    _make(tmp_path / 'edgar', n)
    before = dict(S.READ_COUNTS)
    keys = list(S.SAMPLES)
    cold = {k: S.READ_COUNTS[k] - before[k] for k in before}
    assert len([k for k in keys if k.startswith('us_sic9')]) == n
    assert cold == {'panel_json': n, 'panel_csv': n}
    t0 = time.perf_counter()
    for _ in range(20):  # 热查询：列表、取值、包含判断、元数据
        list(S.SAMPLES)
        for k in keys:
            assert k in S.SAMPLES
            S.SAMPLES[k]
            S.sample_metadata(k) if k.startswith('us_') else None
    hot = {k: S.READ_COUNTS[k] - before[k] - cold[k] for k in before}
    assert hot == {'panel_json': 0, 'panel_csv': 0}
    assert time.perf_counter() - t0 < 2.0
    # 修改一个样本的元数据：只重读这一个
    d0 = tmp_path / 'edgar' / 'us_sic9000'
    time.sleep(0.01)
    (d0 / 'panel.json').write_text(json.dumps({'title': '已改名'}), encoding='utf-8')
    assert S.SAMPLES['us_sic9000'][0] == '已改名'
    assert S.READ_COUNTS['panel_json'] - before['panel_json'] == n + 1
    # 删除与新增立即反映
    shutil.rmtree(tmp_path / 'edgar' / 'us_sic9001')
    assert 'us_sic9001' not in S.SAMPLES
    _make(tmp_path / 'more', 1)
    shutil.move(str(tmp_path / 'more' / 'us_sic9000'), str(tmp_path / 'edgar' / 'us_sic9999'))
    assert S.SAMPLES['us_sic9999'][0] == '测试行业 0'
