"""G3R-2：占用空间、删除与清理覆盖日本、韩国样本。全部在临时目录进行。"""
from __future__ import annotations

import json

import pytest

from finance_lab import samples as S
from finance_lab.sources import storage_info as st
from finance_lab.sources.base import SourceError
from finance_lab.sources.kr.client import DartClient

META = {'title': 't', 'market': 'jp', 'members': []}


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name, sub in (('EDGAR_ROOT', 'edgar'), ('CN_ROOT', 'cn'), ('KR_ROOT', 'kr'), ('JP_ROOT', 'jp'), ('XM_ROOT', 'xm')):
        monkeypatch.setattr(S, name, tmp_path / 'samples' / sub)
    monkeypatch.setattr(st, 'PERIOD_ROOT', tmp_path / 'samples/periods')
    monkeypatch.setattr(st, 'ROOT', tmp_path)
    for name, sub in (('EDGAR_CACHE', 'edgar'), ('CN_CACHE', 'cn'), ('JP_CACHE', 'edinet'), ('KR_CACHE', 'opendart'), ('JQ_CACHE', 'jquants')):
        monkeypatch.setattr(st, name, tmp_path / 'cache' / sub)

    def sample(market, key, fetches):
        d = tmp_path / 'samples' / market / key
        d.mkdir(parents=True)
        (d / 'panel.csv').write_text('code,name,industry\n1,a,b\n')
        (d / 'panel.json').write_text(json.dumps(META))
        (d / 'provenance.json').write_text(json.dumps({'fetches': fetches}))

    def doc(i):
        for p, n in ((st.JP_CACHE / f'csv/{i}.zip', 100), (st.JP_CACHE / f'csv/{i}.meta.json', 10)):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'x' * n)

    def periods(key, fetches):
        d = tmp_path / 'samples/periods' / key / 'versions/v-1'
        d.mkdir(parents=True)
        (d / 'manifest.json').write_text(json.dumps({'fetches': fetches}))
        (d.parent.parent / 'current.json').write_text('{}')
    return sample, doc, periods


def item(key):
    return next(i for i in st.storage_report()['items'] if i['key'] == key)


def test_jp_delete_keeps_shared_period_and_list_cache(world):
    sample, doc, periods = world
    for i in ('own', 'both', 'quarter', 'orphan'):
        doc(i)
    daily = st.JP_CACHE / 'documents/2026-01-01.json'
    daily.parent.mkdir(parents=True)
    daily.write_bytes(b'x' * 1000)
    sample('jp', 'jp_a', [{'doc_id': 'own'}, {'doc_id': 'both'}, {'doc_id': 'quarter'}])
    sample('jp', 'jp_b', [{'doc_id': 'both'}])
    periods('jp_a', [{'doc_id': 'quarter'}])
    rep = st.storage_report()
    a = item('jp_a')
    assert (a['cache_bytes'], a['exclusive_cache_bytes'], a['has_periods'], a['deletable']) == (330, 110, True, True)
    assert rep['total_cache_bytes']['jp'] == 440 and rep['shared_bytes']['jp'] == 1000 and rep['unreferenced_cache_bytes'] == 110
    assert st.delete_sample('jp_a')['freed_cache_bytes'] == 110
    left = {p.stem for p in (st.JP_CACHE / 'csv').glob('*.zip')}
    assert left == {'both', 'quarter', 'orphan'} and daily.is_file()
    assert st.cleanup_orphan_cache() == {'freed_bytes': 110, 'files_removed': 2}
    assert {p.stem for p in (st.JP_CACHE / 'csv').glob('*.zip')} == {'both', 'quarter'} and daily.is_file()


def test_kr_cache_location_matches_the_client(world, tmp_path):
    sample, _, _ = world
    params = {'corp_code': '1', 'bsns_year': '2020', 'reprt_code': '11011', 'fs_div': 'CFS'}
    body = DartClient(st.KR_CACHE, offline=True)._path('fnlttSinglAcntAll.json', params)
    body.parent.mkdir(parents=True)
    body.write_bytes(b'x' * 50)
    body.with_suffix('.meta.json').write_bytes(b'x' * 5)
    info = st.KR_CACHE / 'company/a.json'
    info.parent.mkdir(parents=True)
    info.write_bytes(b'x')
    sample('kr', 'kr_a', [{'endpoint': 'fnlttSinglAcntAll.json', 'params': params}])
    assert item('kr_a')['exclusive_cache_bytes'] == 55
    st.delete_sample('kr_a')
    assert not body.exists() and info.is_file()


def test_bundled_and_composed_samples_cannot_be_deleted(world):
    sample, _, _ = world
    sample('cn', 'cn_csrc_c39_semis', [])
    sample('cn', 'cn_csrc_c27_pharma', [])
    sample('xm', 'xm_vehicles', [])
    for key in ('cn_csrc_c39_semis', 'xm_vehicles'):
        assert item(key)['deletable'] is False and item(key)['delete_note']
        with pytest.raises(SourceError) as e:
            st.delete_sample(key)
        assert e.value.code == 'forbidden' and key in S.SAMPLES
    st.delete_sample('cn_csrc_c27_pharma')
    assert 'cn_csrc_c27_pharma' not in S.SAMPLES


def test_delete_and_cleanup_are_refused_while_building(tmp_path, monkeypatch):
    import threading

    from fastapi.testclient import TestClient

    from finance_lab.api import create_app
    from finance_lab.sources import industries
    go = threading.Event()
    monkeypatch.setattr(industries, 'preflight', lambda m: {'ready': True, 'problems': [], 'notes': []})
    monkeypatch.setattr(industries, 'build', lambda *a, **k: go.wait(5) and {'sample': 'x', 'members': 1, 'excluded': {}})
    monkeypatch.setattr('finance_lab.api.cleanup_orphan_cache', lambda: pytest.fail('不应清理'))
    monkeypatch.setattr('finance_lab.api.delete_sample', lambda *a, **k: pytest.fail('不应删除'))
    c = TestClient(create_app(tmp_path / 'a.duckdb'))
    try:
        assert c.post('/api/v1/industries/build', json={'market': 'jp', 'key': 'jp_tse33_air'}).status_code == 200
        assert c.post('/api/v1/datasets/cache/cleanup').status_code == 409
        assert c.delete('/api/v1/datasets/us_sic2080').status_code == 409
    finally:
        go.set()


def test_low_coverage_lists_only_weak_core_fields(tmp_path):
    from finance_lab.sources.industries import CORE_FIELDS, low_coverage
    p = tmp_path / 'panel.csv'
    head = ['code', *CORE_FIELDS]
    p.write_text('\n'.join([','.join(head), *(','.join('' if f == 'inventory' and i else '1' for f in head) for i in range(4))]))
    assert low_coverage(p) == [{'field': 'inventory', 'zh': '存货', 'pct': 25}]
