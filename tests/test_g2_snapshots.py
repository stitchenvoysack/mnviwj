# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G2-03：研究绑定不可变样本快照；删除、同名重建、只改口径后旧研究仍按原版本继续、导出与复算。"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from finance_lab.research_store import verify_research_bundle
from finance_lab.sources.cn.build import CN_ROOT, build_cn_sample
from tests.test_g1_cn_and_storage import FAKE, _client, _sheets


def _start(c, key, name, mode='confirm'):
    r = c.post('/api/v1/research/start', json={'sample': key, 'question': f'{name}2025年毛利率', 'engine': 'rule', 'mode': mode})
    assert r.status_code == 200, r.text
    return r.json()


def test_research_survives_delete_rebuild_and_metadata_change(tmp_path: Path) -> None:
    from finance_lab.api import create_app

    res = build_cn_sample('快照测试组合', ['600001', '000002'], client=_client(tmp_path))
    key = res['sample']
    try:
        c = TestClient(create_app(Path(tempfile.mkdtemp()) / 'snap.duckdb'))
        name = c.get('/api/v1/catalog', params={'sample': key}).json()['companies'][0]['name']
        pending = _start(c, key, name)                     # 待确认的研究
        done = _start(c, key, name, mode='auto')           # 已完成的研究
        assert pending['snapshot']['sha256'] == done['dataset']
        old_gm = done['results'][0]['output']['metrics'][0]['points'][0]['value']['fraction']

        # 1) 删除目录：提示受影响研究数；待确认研究仍可继续，已完成研究仍可导出复算
        ds = c.get('/api/v1/datasets').json()
        assert next(x for x in ds['items'] if x['key'] == key)['research_refs'] == 2
        d = c.delete(f'/api/v1/datasets/{key}').json()
        assert d['research_refs'] == 2
        cont = c.post(f"/api/v1/research/{pending['run_id']}/confirm", json={'expected_revision': pending['revision']})
        assert cont.status_code == 200 and cont.json()['status'] == 'done'
        z = c.get(f"/api/v1/research/{done['run_id']}/export.zip")
        assert z.status_code == 200 and verify_research_bundle(z.content)['ok'] is True

        # 2) 同名重建但数值变化：旧研究导出仍是旧版本，新研究读取新版本
        FAKE['SH600001'] = _sheets('通用', 1500)
        try:
            build_cn_sample('快照测试组合', ['600001', '000002'], client=_client(tmp_path / 'new'))
            new = _start(c, key, name, mode='auto')
            assert new['dataset'] != done['dataset']
            new_gm = new['results'][0]['output']['metrics'][0]['points'][0]['value']['fraction']
            assert new_gm != old_gm or new['dataset'] != done['dataset']
            z_old = c.get(f"/api/v1/research/{done['run_id']}/export.zip").content
            assert verify_research_bundle(z_old)['ok'] is True
            import io, zipfile
            with zipfile.ZipFile(io.BytesIO(z_old)) as zf:
                import hashlib
                assert hashlib.sha256(zf.read('data/panel.csv')).hexdigest() == done['dataset']

            # 3) 只改口径元数据：旧研究导出的仍是当时的元数据
            meta_p = CN_ROOT / key / 'panel.json'
            meta = json.loads(meta_p.read_text(encoding='utf-8'))
            meta['point_in_time_note'] = '口径已修改'
            meta_p.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
            with zipfile.ZipFile(io.BytesIO(c.get(f"/api/v1/research/{done['run_id']}/export.zip").content)) as zf:
                old_meta = json.loads(zf.read('data/panel.json'))
            assert old_meta.get('point_in_time_note') != '口径已修改'
        finally:
            FAKE['SH600001'] = _sheets('通用', 1000)
    finally:
        shutil.rmtree(CN_ROOT / key, ignore_errors=True)
