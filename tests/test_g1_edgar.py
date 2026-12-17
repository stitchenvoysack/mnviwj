"""G1-A EDGAR data layer: extraction rules, names, offline build and end-to-end replay.

Uses trimmed real companyfacts/submissions for Eli Lilly and Tesla in tests/fixtures/edgar;
no network access.
"""
from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finance_lab.company_resolver import resolve_company_mentions
from finance_lab.replay import verify_bundle
from finance_lab.sources.base import SourceError
from finance_lab.sources.edgar.build import build_industry_sample
from finance_lab.sources.edgar.client import EdgarClient
from finance_lab.sources.edgar.extract import (
    annual_filings,
    annual_filings_from_facts,
    extract_company_years,
    fiscal_year_label,
    merge_filings,
)
from finance_lab.sources.edgar.names import aliases_for, clean_english_name, display_name

FIX = Path(__file__).parent / 'fixtures/edgar'
LLY, TSLA = 59478, 1318605


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding='utf-8'))


# ---------------- extraction rules ----------------

def test_fiscal_year_label_and_original_10k_only() -> None:
    assert fiscal_year_label('2025-12-31') == 2025
    assert fiscal_year_label('2025-06-30') == 2025
    assert fiscal_year_label('2025-01-31') == 2024  # 1 月结束的财年记为上一年
    sub = _load('lly_submissions.json')
    r = sub['filings']['recent']
    # 追加一份更晚的 10-K/A：不得替代原始 10-K
    r['accessionNumber'].append('0000000000-26-999999')
    r['filingDate'].append('2026-06-01')
    r['reportDate'].append('2025-12-31')
    r['form'].append('10-K/A')
    filings = annual_filings(sub)
    fy2025 = next(f for f in filings if f['fiscal_year'] == 2025)
    assert fy2025['accn'] == '0000059478-26-000013' and fy2025['form'] == '10-K'


def test_older_10k_recovered_from_companyfacts() -> None:
    """Large filers' submissions list may stop after a year; companyfacts still records each 10-K."""
    facts, sub = _load('lly_facts.json'), _load('lly_submissions.json')
    sub['filings']['recent'] = {k: v[:1] for k, v in sub['filings']['recent'].items()}  # 只剩最近一份
    from_sub = annual_filings(sub)
    from_facts = annual_filings_from_facts(facts)
    merged = merge_filings(from_sub, from_facts)
    assert {f['fiscal_year'] for f in merged} >= {2021, 2022, 2023, 2024, 2025}
    by_year = {f['fiscal_year']: f for f in merged}
    assert by_year[2023]['accn'] == '0000059478-24-000065' and by_year[2023]['period_end'] == '2023-12-31'
    # 两种来源都有的年份，以 submissions 为准
    for f in from_sub:
        assert by_year[f['fiscal_year']] is f


def test_lilly_values_and_provenance() -> None:
    facts, sub = _load('lly_facts.json'), _load('lly_submissions.json')
    rows, missing = extract_company_years(facts, annual_filings(sub), range(2021, 2026), code='LLY.US', name='礼来')
    assert missing == []
    y = {r.year: r.fields for r in rows}
    # 直接科目，取原始 10-K
    assert y[2025]['revenue'].value == Decimal('65179000000')
    assert y[2025]['revenue'].concept == 'us-gaap:Revenues'
    assert y[2025]['revenue'].accn == '0000059478-26-000013'
    # 推导科目：负债合计 = 负债和权益合计 − 权益，并注明
    tl = y[2025]['total_liabilities']
    assert tl.concept.startswith('derived:') and '推算' in tl.note
    assert tl.value == y[2025]['assets'].value - y[2025]['total_equity'].value
    # 合并净利润：2021 年有少数股东权益，用“持续经营含少数股东”推导，而不是直接等同归母
    assert 'IncomeLossFromContinuingOperations' in y[2021]['profit'].concept
    # 美国准则没有的科目不硬凑
    assert y[2025]['sales_expense'].value is None
    assert y[2025]['sales_expense'].state == 'not_separately_reported'
    assert 'SG&A' in y[2025]['sales_expense'].note
    assert '利息费用' in y[2025]['finance_expense'].note
    # 资本开支科目随公司披露而定，并注明
    assert y[2025]['cash_for_long_term_assets'].value == Decimal('7841000000')


def test_names_and_resolver() -> None:
    assert clean_english_name('FORD MOTOR CO') == 'Ford Motor'
    assert clean_english_name('Rivian Automotive, Inc. / DE') == 'Rivian Automotive'
    assert display_name('TSLA', 'Tesla, Inc.') == '特斯拉（Tesla）'
    assert 'Federal' not in aliases_for('FSS', 'FEDERAL SIGNAL CORP /DE/')
    comps = [
        {'code': 'F', 'name': display_name('F', 'FORD MOTOR CO')},
        {'code': 'TSLA', 'name': display_name('TSLA', 'Tesla, Inc.')},
        {'code': 'C', 'name': display_name('C', 'CITIGROUP INC')},
    ]
    assert resolve_company_mentions('特斯拉2024年毛利率', comps)['company']['code'] == 'TSLA'
    assert resolve_company_mentions('Ford的负债率', comps)['company']['code'] == 'F'
    assert resolve_company_mentions('F 2023年', comps)['company']['code'] == 'F'
    # 单字母代码只按大写独立出现识别，不能被 ROE、roa 等词误触发
    assert resolve_company_mentions('ROE 最高的是谁', comps)['status'] == 'none'
    assert resolve_company_mentions('看看 cash ratio', comps)['status'] == 'none'
    # 不在当前样本中的知名公司：明确提示，不悄悄换成别的公司
    r = resolve_company_mentions('礼来的研发费用', comps)
    assert r['status'] == 'not_in_snapshot' and r['target_code'] == 'LLY'


# ---------------- offline build + end to end ----------------

def _atom(entries: list[tuple[int, str]]) -> bytes:
    items = ''.join(
        f'<entry><content type="text/xml"><company-info><cik>{cik:010d}</cik><name>{name}</name><sic>2834</sic>'
        '</company-info></content></entry>'
        for cik, name in entries
    )
    return f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">{items}</feed>'.encode()


def _fake_transport(calls: list[str]):
    tickers = {
        '0': {'cik_str': TSLA, 'ticker': 'TSLA', 'title': 'Tesla, Inc.'},
        '1': {'cik_str': LLY, 'ticker': 'LLY', 'title': 'ELI LILLY & Co'},
    }
    frame = {'data': [{'cik': TSLA, 'val': 94827000000}, {'cik': LLY, 'val': 65179000000}, {'cik': 7, 'val': 5}]}

    def transport(url: str, headers: dict, timeout: float):
        calls.append(url)
        assert headers['User-Agent'] == 'test-suite contact@example.invalid'
        if 'browse-edgar' in url:
            return 200, _atom([(LLY, 'ELI LILLY &amp; Co'), (TSLA, 'Tesla, Inc.'), (7, 'No Ticker Pharma')])
        if url.endswith('company_tickers.json'):
            return 200, json.dumps(tickers).encode()
        if '/frames/us-gaap/Revenues/USD/' in url:
            return 200, json.dumps(frame).encode()
        if '/frames/' in url:
            return 404, b''
        for cik, stem in ((LLY, 'lly'), (TSLA, 'tsla')):
            if f'submissions/CIK{cik:010d}' in url:
                return 200, (FIX / f'{stem}_submissions.json').read_bytes()
            if f'companyfacts/CIK{cik:010d}' in url:
                return 200, (FIX / f'{stem}_facts.json').read_bytes()
        return 404, b''

    return transport


@pytest.fixture()
def edgar_sample(tmp_path: Path, monkeypatch) -> dict:
    samples_root = tmp_path / 'samples_edgar'
    monkeypatch.setattr('finance_lab.samples.EDGAR_ROOT', samples_root)
    calls: list[str] = []
    client = EdgarClient(
        cache_dir=tmp_path / 'cache',
        user_agent='test-suite contact@example.invalid',
        offline=False,
        transport=_fake_transport(calls),
        min_interval_s=0,
    )
    res = build_industry_sample('2834', client=client, out_dir=samples_root / 'us_sic2834')
    return {'res': res, 'dir': samples_root / 'us_sic2834', 'calls': calls, 'tmp': tmp_path}


def test_build_writes_standard_sample(edgar_sample: dict) -> None:
    res, d = edgar_sample['res'], edgar_sample['dir']
    assert res['members'] == 2 and res['rows'] == 10
    assert res['excluded'] == {'no_ticker': 1}
    meta = json.loads((d / 'panel.json').read_text(encoding='utf-8'))
    assert meta['unit'] == 'USD' and meta['kind'] == 'edgar'
    assert any('10-K' in r for r in meta['selection_rules'])
    rows = list(csv.DictReader((d / 'panel.csv').open(encoding='utf-8')))
    lly25 = next(r for r in rows if r['code'] == 'LLY.US' and r['year'] == '2025')
    assert lly25['revenue'] == '65179000000' and lly25['name'] == '礼来（Eli Lilly）'
    prov = json.loads((d / 'provenance.json').read_text(encoding='utf-8'))
    assert prov['values']['LLY.US']['2025']['revenue']['accn'] == '0000059478-26-000013'
    # 联系方式只用于请求头，不写入缓存元数据或样本文件
    blob = (d / 'panel.json').read_text() + (d / 'provenance.json').read_text()
    blob += ''.join(p.read_text() for p in (edgar_sample['tmp'] / 'cache').glob('*.meta.json'))
    assert 'example.invalid' not in blob


def test_offline_mode_uses_cache_only(edgar_sample: dict) -> None:
    tmp = edgar_sample['tmp']
    off = EdgarClient(cache_dir=tmp / 'cache', user_agent='x', offline=True, transport=lambda *a: (500, b''))
    data, meta = off.company_facts(LLY)
    assert meta['from_cache'] and data['entityName']
    with pytest.raises(SourceError) as err:
        off.company_facts(12345)
    assert err.value.code == 'offline_cache_miss'
    # 在线时得到的“不存在”也被缓存，离线重建时能区分“没有该数据”与“没缓存”
    with pytest.raises(SourceError) as err404:
        off.frame('SalesRevenueNet', 'CY2025')
    assert err404.value.code == 'not_found'
    no_ua = EdgarClient(cache_dir=tmp / 'empty', user_agent='', offline=False, transport=lambda *a: (200, b'{}'))
    with pytest.raises(SourceError) as err2:
        no_ua.tickers()
    assert err2.value.code == 'missing_user_agent'


def test_edgar_sample_end_to_end_with_replay(edgar_sample: dict, tmp_path: Path) -> None:
    from finance_lab.api import create_app

    client = TestClient(create_app(tmp_path / 'g1.duckdb'))
    samples = client.get('/api/v1/samples').json()
    assert samples['default_sample'] == 'us_sic2834'
    cat = client.get('/api/v1/catalog', params={'sample': 'us_sic2834'}).json()
    assert cat['market'] == 'us' and cat['coverage']['unit'] == 'USD'
    assert {c['code'] for c in cat['companies']} == {'LLY', 'TSLA'}

    # 每个生成的示例问题都能被规则解析为对应任务
    for ex in cat['examples']:
        client.post('/api/v1/workspace/reset', json={'sample': 'us_sic2834'})
        cand = client.post('/api/v1/parse', json={'sample': 'us_sic2834', 'question': ex['question'], 'mode': 'rule'}).json()['candidate']
        assert cand['status'].startswith('executable'), (ex, cand)
        assert cand['plan']['task'] == ex['task']

    def ask(q: str, sid: str | None = None) -> dict:
        body = {'sample': 'us_sic2834', 'question': q, 'mode': 'rule'}
        if sid:
            body['study_id'] = sid
        p = client.post('/api/v1/parse', json=body).json()
        assert p['candidate']['status'].startswith('executable'), (q, p['candidate'])
        return client.post(
            '/api/v1/confirm',
            json={'sample': 'us_sic2834', 'study_id': p['study_id'], 'candidate_digest': p['candidate_digest'],
                  'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']},
        ).json()

    client.post('/api/v1/workspace/reset', json={'sample': 'us_sic2834'})
    first = ask('特斯拉2021到2025年归母净利润')
    rec = first['execution']['result']['records'][0]
    assert rec['metrics']['parent_profit']['series'][-1]['value'] is not None
    follow = ask('换成礼来', first['study_id'])
    cmp = follow['execution'].get('step_comparison')
    assert cmp and '亿美元' in cmp['summary_zh'] and '亿元' not in cmp['summary_zh'].replace('亿美元', '')

    exp = client.post('/api/v1/export', json={'sample': 'us_sic2834', 'study_id': follow['study_id']}).json()
    zp = tmp_path / 'g1_edgar.zip'
    zp.write_bytes(client.get(exp['download_zip_url']).content)
    v = verify_bundle(zp)
    assert v['ok'] is True, v.get('semantic_mismatches')


def test_refresh_legacy_sic_snapshot_preserves_history(edgar_sample):
    import duckdb
    from finance_lab.api import create_app
    from finance_lab.storage import import_snapshot, get_snapshot_coverage

    db = edgar_sample['tmp'] / 'refresh.duckdb'
    d = edgar_sample['dir']
    blob = (d / 'panel.csv').read_bytes()
    meta = json.loads((d / 'panel.json').read_text())
    assert meta['industry_version'] == 'sec-sic-v1'
    old = dict(meta, selection_as_of='2026-12-15', industry_version='2026-12-15')
    first = import_snapshot(db, blob, old, sample_key='us_sic2834')
    before = get_snapshot_coverage(db, first['snapshot_id'])
    refreshed = dict(meta, selection_as_of='2026-12-16', industry_version='2026-12-16')
    second = import_snapshot(db, blob, refreshed, sample_key='us_sic2834')
    assert second['snapshot_id'] != first['snapshot_id']
    with TestClient(create_app(db)) as client:
        for sample in ('us_sic2834', 'demo', 'us_sic2834'):
            response = client.get('/api/v1/catalog', params={'sample':sample})
            assert response.status_code == 200, response.text
    assert get_snapshot_coverage(db, first['snapshot_id']) == before
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM industry_history WHERE company_id='US:LLY'").fetchone() == (5,)
        versions = con.execute("SELECT DISTINCT industry_version FROM financial_periods WHERE company_id='US:LLY'").fetchall()
        assert {v for v, in versions} == {'2026-12-15', '2026-12-16', 'sec-sic-v1'}
    with pytest.raises(ValueError, match='重叠冲突'):
        import_snapshot(db, blob, dict(meta, industry_version='sec-sic-v2'))
    industry = next(csv.DictReader(blob.decode().splitlines()))['industry']
    with pytest.raises(ValueError, match='重叠冲突'):
        import_snapshot(db, blob.replace(industry.encode(), '其他行业'.encode()), refreshed)
