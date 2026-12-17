# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G3R-1：日本、韩国、A 股按行业导入的后端。全部使用假来源，不联网。"""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import zipfile
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from finance_lab.sources import industries, sample_files
from finance_lab.sources.base import BuildCancelled, SourceError
from finance_lab.sources.cn import industry as cn
from finance_lab.sources.jobs import BuildManager, safe_error
from finance_lab.sources.jp import industry as jp
from finance_lab.sources.kr import industry as kr

FAKE_KEY = 'fake-secret-key-0123456789'


def _wait(m: BuildManager, timeout: float = 5) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        job = m.status()
        if job and job['state'] != 'running':
            return job
        time.sleep(0.01)
    raise AssertionError('任务没有结束')


@pytest.fixture
def ready(monkeypatch):
    for mod in (cn, jp, kr):
        monkeypatch.setattr(mod, 'preflight', lambda: {'problems': [], 'notes': []})


# ---------------------------------------------------------------- 目录

def test_catalogue_is_consistent():
    seen = set()
    for market, mod in industries.MARKETS.items():
        for key, spec in mod.INDUSTRIES.items():
            assert key.startswith(f'{market}_') and key not in seen and spec['label'] and spec['about'] > 0
            seen.add(key)
    ja = [s['industry_ja'] for s in jp.INDUSTRIES.values()]
    assert len(ja) == len(set(ja)) == 29
    assert not {'銀行業', '保険業', '証券、商品先物取引業', 'その他金融業'} & set(ja)
    ko = [s['industry_ko'] for s in kr.INDUSTRIES.values()]
    assert len(ko) == len(set(ko)) and len(cn.INDUSTRIES) == 10
    big = {o['key']: o['estimate'] for o in industries.options('jp', set(), {})}
    assert big['jp_tse33_services']['confirm'] and not big['jp_tse33_foods']['confirm']


# ---------------------------------------------------------------- 后台任务

def test_system_exit_ends_the_job_and_next_build_can_start(monkeypatch, ready):
    def boom(*a, **k):
        raise SystemExit('离线模式下没有名单')
    monkeypatch.setattr(industries, 'build', boom)
    m = BuildManager()
    m.start_industry('kr', 'kr_ksic_vehicles')
    assert _wait(m)['state'] == 'failed'
    monkeypatch.setattr(industries, 'build', lambda *a, **k: {'sample': 'kr_ksic_semis', 'members': 3, 'excluded': {'konex': 2}})
    m.start_industry('kr', 'kr_ksic_semis')
    job = _wait(m)
    assert job['state'] == 'done' and '3 家公司' in job['message'] and '排除 2 家' in job['message']


def test_unknown_errors_never_show_the_key(monkeypatch, ready):
    monkeypatch.setenv('EDINET_API_KEY', FAKE_KEY)
    url = f'https://api.edinet-fsa.go.jp/api/v2/documents.json?date=2020-01-01&Subscription-Key={FAKE_KEY}'

    def boom(*a, **k):
        raise RuntimeError(f'bad response {url} / {FAKE_KEY}')
    monkeypatch.setattr(industries, 'build', boom)
    m = BuildManager()
    m.start_industry('jp', 'jp_tse33_air')
    assert FAKE_KEY not in json.dumps(_wait(m), ensure_ascii=False)
    err = safe_error(SourceError('network_error', url, {'url': url, 'list': [FAKE_KEY]}))
    assert FAKE_KEY not in json.dumps(err) and err['code'] == 'network_error'


def test_one_build_at_a_time_and_cancel(monkeypatch, ready):
    started, go = threading.Event(), threading.Event()

    def slow(market, key, *, progress, **k):
        progress('companies', 1, 9, '读取第一家')
        started.set()
        go.wait(5)
        progress('companies', 2, 9, '读取第二家')
        raise AssertionError('取消后不应继续')
    monkeypatch.setattr(industries, 'build', slow)
    m = BuildManager()
    with pytest.raises(SourceError) as e:
        m.cancel()
    assert e.value.code == 'no_running_job'
    m.start_industry('jp', 'jp_tse33_air')
    assert started.wait(5) and m.status()['done'] == 1
    with pytest.raises(SourceError) as e:
        m.start('3711')
    assert e.value.code == 'build_busy' and '空运' in str(e.value)
    assert m.cancel()['cancelling'] is True
    go.set()
    job = _wait(m)
    assert job['state'] == 'cancelled' and job['error'] is None and not job['cancelling']


def test_preflight_blocks_start_and_names_the_source(monkeypatch):
    for name in ('EDINET_API_KEY', 'OPENDART_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr('finance_lab.sources.credentials._read_dotenv', lambda p: {})
    m = BuildManager()
    for market, key, name in (('jp', 'jp_tse33_air', 'EDINET'), ('kr', 'kr_ksic_semis', 'OpenDART')):
        with pytest.raises(SourceError) as e:
            m.start_industry(market, key)
        assert e.value.code == 'missing_key' and name in str(e.value)
    monkeypatch.setattr(cn.importlib.util, 'find_spec', lambda n: None)
    for start in (lambda: m.start_industry('cn', 'cn_csrc_c36_vehicles'), lambda: m.start_cn('组合', ['600519'])):
        with pytest.raises(SourceError) as e:
            start()
        assert e.value.code == 'missing_dependency'
    assert m.status() is None


# ---------------------------------------------------------------- 整体替换写入

META = {'schema_version': 2, 'source': 't', 'unit': 'JPY', 'scope': '合并', 'industry_version': 'v', 'as_of': '2025-12-31',
        'kind': 'edinet', 'fields': ['revenue'], 'columns': {'revenue': 'x'}}


def test_write_is_all_or_nothing(tmp_path, monkeypatch):
    out = tmp_path / 'jp_t'
    sample_files.write_sample(out, b'old', META, {'fetches': []})
    (out / 'comparison.json').write_text('{}')
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    with pytest.raises(ValueError):  # 元数据不合格：校验失败
        sample_files.write_sample(out, b'new', {**META, 'unit': '??'}, {})
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before
    real = sample_files.Path.rename

    def fail(self, target):
        if self.name.startswith('.staging-'):
            raise OSError('disk')
        return real(self, target)
    monkeypatch.setattr(sample_files.Path, 'rename', fail)
    with pytest.raises(OSError):
        sample_files.write_sample(out, b'new', META, {})
    monkeypatch.undo()
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before
    sample_files.write_sample(out, b'new', META, {})
    assert (out / 'panel.csv').read_bytes() == b'new' and (out / 'comparison.json').exists()
    assert [p.name for p in tmp_path.iterdir()] == ['jp_t']


def test_recover_restores_original_after_crash(tmp_path):
    old = tmp_path / '.old-jp_tse33_foods-ab12cd34'
    old.mkdir()
    (old / 'panel.csv').write_text('x')
    (tmp_path / '.staging-jp_tse33_foods-ab12cd34').mkdir()
    sample_files.recover(tmp_path)  # 刚写下的目录可能属于另一个进程，不动
    assert old.is_dir()
    sample_files.recover(tmp_path, min_age_s=-1)
    assert [p.name for p in tmp_path.iterdir()] == ['jp_tse33_foods']


def test_staging_folder_is_not_listed_as_sample(tmp_path, monkeypatch):
    from finance_lab import samples as S
    for name in ('EDGAR_ROOT', 'CN_ROOT', 'KR_ROOT', 'JP_ROOT', 'XM_ROOT'):
        monkeypatch.setattr(S, name, tmp_path / name)
    d = tmp_path / 'JP_ROOT' / '.staging-jp_x-1'
    d.mkdir(parents=True)
    (d / 'panel.csv').write_text('code,name,industry\n1,a,b\n')
    (d / 'panel.json').write_text(json.dumps(META))
    assert not [k for k in S._edgar_samples() if 'jp_x' in k]


# ---------------------------------------------------------------- A 股

def _em_rows(sym):
    return [{'REPORT_DATE': f'{y}-12-31', 'ORG_TYPE': '通用', 'SECURITY_NAME_ABBR': sym, 'OPERATE_INCOME': 100.0 + y,
             'TOTAL_ASSETS': 1000.0, 'NOTICE_DATE': f'{y + 1}-03-30'} for y in range(2016, 2026)]


class FakeAk:
    def __init__(self, broken=()):
        self.broken, self.asked = set(broken), []

    def sheet(self, sheet, sym):
        self.asked.append(sym)
        if sym[2:] in self.broken:
            raise SourceError('network_error', f'读取 {sym} 失败')
        return _em_rows(sym), {'source': 'fake', 'symbol': sym}


@pytest.fixture
def cn_lists(monkeypatch):
    codes = ['600001', '600002', '600003', '600004', '600005']
    yj = [{'股票代码': c, '股票简称': f'公司{c[-1]}', '所处行业': '乘用车'} for c in codes]
    yj += [{'股票代码': '830001', '股票简称': '北交', '所处行业': '乘用车'}, {'股票代码': '600009', '股票简称': '*ST九', '所处行业': '乘用车'},
           {'股票代码': '600010', '股票简称': '别的', '所处行业': '白酒Ⅱ'}]
    listed = {c: '2010-01-01' for c in [*codes, '600009']}
    monkeypatch.setattr(cn, 'universe', lambda offline=False: (yj, listed))
    monkeypatch.setattr(cn, 'csrc_as_of', lambda code, offline=False: {'行业编码': 'C36', '变更日期': '2020-01-01'})


def test_cn_industry_build_merges_exclusions(tmp_path, cn_lists):
    stages = []
    r = cn.build('cn_csrc_c36_vehicles', client=FakeAk(['600003']), out_root=tmp_path, progress=lambda *a: stages.append(a[0]))
    ex = json.loads((tmp_path / r['sample'] / 'panel.json').read_text())['exclusions_summary']
    assert r['members'] == 4 and ex['listed_count'] == 7 and ex['excluded_count'] == 3
    assert ex['by_reason'] == {'st': 1, 'beijing_exchange': 1, 'fetch_failed': 1}
    assert {'listing', 'confirming', 'companies', 'writing'} <= set(stages)


def test_cn_blocked_source_keeps_the_existing_sample(tmp_path, cn_lists):
    key = 'cn_csrc_c36_vehicles'
    cn.build(key, client=FakeAk(), out_root=tmp_path)
    before = (tmp_path / key / 'panel.json').read_bytes()
    with pytest.raises(SourceError) as e:  # 原样本里的公司这次读不到
        cn.build(key, client=FakeAk(['600004']), out_root=tmp_path)
    assert e.value.code == 'source_error' and (tmp_path / key / 'panel.json').read_bytes() == before
    fake = FakeAk(['600001', '600002', '600003', '600004', '600005'])
    with pytest.raises(SourceError) as e:  # 第一次导入时来源被拦：连续三家失败就停
        cn.build(key, client=fake, out_root=tmp_path / 'new')
    assert e.value.code == 'source_blocked' and len(fake.asked) == 3
    assert not (tmp_path / 'new' / key).exists()


# ---------------------------------------------------------------- 日本

class _Resp(io.BytesIO):
    headers = {'Content-Type': 'application/json'}


def test_jp_scan_fills_only_missing_days_and_skips_expired(tmp_path, monkeypatch):
    from finance_lab.sources.jp.client import EdinetClient
    monkeypatch.setenv('EDINET_API_KEY', FAKE_KEY)
    asked = []

    def opener(url, timeout=None):
        asked.append(url.split('date=')[1][:10])
        return _Resp(json.dumps({'metadata': {'status': '200'}, 'results': []}).encode())
    first = date.today() - timedelta(days=3652)
    monkeypatch.setattr(jp, 'FIRST_DAY', first)
    monkeypatch.setattr(jp, '_last_day', lambda: date.today() - timedelta(days=3648))
    c = EdinetClient(tmp_path, offline=False, min_interval_s=0, opener=opener)
    days = jp.scan(c)
    assert days == asked == [(date.today() - timedelta(days=n)).isoformat() for n in (3650, 3649, 3648)]
    assert jp.scan(c) == days and len(asked) == 3  # 第二次全部来自缓存


def test_jp_network_failure_is_not_recorded_as_missing_report(tmp_path):
    from finance_lab.sources.jp.build import build_jp_sample

    class Down:
        stats = {'network': 0, 'cache': 0}

        def csv_files(self, doc_id):
            raise SourceError('network_error', '断网')
    cand = [{'edinet_code': 'E1', 'sec_code': '10000', 'name': 'A', 'name_en': 'A', 'fy_end': '3月31日', 'industry': '空運業'}]
    docs = {'E1': [{'docID': 'S1', 'periodEnd': '2024-03-31', 'submitDateTime': '2024-06-20 10:00', 'csvFlag': '1'}]}
    with pytest.raises(SourceError) as e:
        build_jp_sample('jp_t', {'label': 'x', 'as_of': '2026-01-01'}, cand, [], docs, years=(2023,), client=Down(),
                        listed_count=1, selection_rules=[], out_root=tmp_path)
    assert e.value.code == 'network_error' and not (tmp_path / 'jp_t').exists()


def test_jp_code_list_downloads_once_and_rejects_bad_content(tmp_path, monkeypatch):
    monkeypatch.setattr(jp, 'RAW', tmp_path)
    head = 'ダウンロード実行日,2026年12月17日現在,件数,1件\n列\n'
    row = ','.join(['E1', '内国法人・組合', '上場', '有', '1', '3月31日', 'Ａ社', 'A', '', '', '空運業', '10000', ''])

    def serve(body):
        calls = []
        monkeypatch.setattr(jp.urllib.request, 'urlopen', lambda url, timeout=None: calls.append(url) or _Resp(body))
        return calls
    serve(b'<html>maintenance</html>')
    with pytest.raises(SourceError) as e:
        jp.code_list()
    assert e.value.code == 'format_changed' and not (tmp_path / 'codelist').exists()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr(jp.CODELIST_CSV, (head + row + '\n').encode('cp932'))
    calls = serve(buf.getvalue())
    rows, as_of = jp.code_list()
    assert as_of == '2026-12-17' and jp.code_list()[0] == rows and calls == [jp.CODELIST_URL]
    pool, cands, _ = jp.select(jp.INDUSTRIES['jp_tse33_air'], rows)
    assert len(pool) == 1 and cands[0]['sec_code'] == '10000'


# ---------------------------------------------------------------- 韩国

def test_kr_list_errors_are_reported_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(kr, 'RAW', tmp_path)
    with pytest.raises(SourceError) as e:
        kr.kind_list(offline=True)
    assert e.value.code == 'offline_cache_miss'
    monkeypatch.setattr(kr.urllib.request, 'urlopen', lambda *a, **k: _Resp(b'<html>error</html>'))
    with pytest.raises(SourceError) as e:
        kr.kind_list()
    assert e.value.code == 'format_changed' and not list(tmp_path.iterdir())

    def down(*a, **k):
        raise urllib.error.URLError('down')
    monkeypatch.setattr(kr.urllib.request, 'urlopen', down)
    with pytest.raises(SourceError) as e:
        kr.kind_list()
    assert e.value.code == 'network_error'


def test_kr_selection_rules():
    base = {'industry': '반도체 제조업', 'list_date': '2010-01-01', 'fy_end': '12월', 'market': '유가', 'products': ''}
    listing = [{**base, 'name': n, 'stock_code': c, **x} for n, c, x in (
        ('ok', '1', {}), ('konex', '2', {'market': '코넥스'}), ('late', '3', {'list_date': '2021-01-04'}),
        ('march', '4', {'fy_end': '03월'}), ('nocode', '5', {}), ('other', '6', {}), ('elsewhere', '7', {'industry': 'x'}))]

    class Fake:
        def corp_codes(self):
            return [{'stock_code': c, 'corp_code': f'C{c}', 'corp_eng_name': c} for c in '12346']

        def company(self, corp):
            return {'induty_code': '999' if corp == 'C6' else '2611'}
    pool, cands, ex = kr.select(kr.INDUSTRIES['kr_ksic_semis'], listing, Fake())
    assert len(pool) == 6 and [c['name'] for c in cands] == ['ok'] and cands[0]['market'] == 'KOSPI'
    assert [e['reason'] for e in ex] == ['konex', 'listed_too_late', 'non_december_fy', 'no_corp_code', 'ksic_mismatch']


# ---------------------------------------------------------------- 接口

def test_api_lists_starts_and_cancels(tmp_path, monkeypatch, ready):
    from finance_lab.api import create_app
    go = threading.Event()

    def slow(market, key, *, progress, **k):
        while not go.wait(0.01):
            progress('companies', 1, 2, 'x')
        raise BuildCancelled
    monkeypatch.setattr(industries, 'build', slow)
    c = TestClient(create_app(tmp_path / 'a.duckdb'))
    us = c.get('/api/v1/industries').json()
    assert set(us) == {'industries', 'job'} and us['job'] is None  # 不带参数时与原来一致
    for market in ('cn', 'jp', 'kr'):
        r = c.get('/api/v1/industries', params={'market': market}).json()
        assert r['preflight']['ready'] and len(r['industries']) == len(industries.MARKETS[market].INDUSTRIES)
    assert c.get('/api/v1/industries', params={'market': 'uk'}).status_code == 422
    post = lambda **b: c.post('/api/v1/industries/build', json=b)  # noqa: E731
    for bad in ({}, {'sic': '37'}, {'market': 'jp'}, {'key': 'jp_tse33_air'}, {'sic': '3711', 'market': 'jp', 'key': 'jp_tse33_air'}):
        assert post(**bad).status_code == 422, bad
    assert post(market='jp', key='jp_tse33_banks').status_code == 404
    assert c.post('/api/v1/industries/cancel').status_code == 409
    assert post(market='jp', key='jp_tse33_air').json()['job']['state'] == 'running'
    assert post(sic='3711').status_code == 409
    assert c.post('/api/v1/industries/cancel').json()['job']['cancelling'] is True
    for _ in range(300):
        job = c.get('/api/v1/industries/job').json()['job']
        if job['state'] != 'running':
            break
        time.sleep(0.01)
    assert job['state'] == 'cancelled'


def test_api_missing_key_is_a_readable_400(tmp_path, monkeypatch):
    from finance_lab.api import create_app
    monkeypatch.setattr(jp, 'preflight', lambda: {'problems': [{'code': 'missing_key', 'message': '未配置 EDINET 密钥'}], 'notes': []})
    c = TestClient(create_app(tmp_path / 'a.duckdb'))
    r = c.post('/api/v1/industries/build', json={'market': 'jp', 'key': 'jp_tse33_air'})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'missing_key'
