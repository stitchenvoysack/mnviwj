# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""A 股自选组合适配器（假数据源，不联网）与数据集占用空间、删除接口。"""
from __future__ import annotations

import shutil
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from finance_lab.sources.base import SourceError
from finance_lab.sources.cn.build import CN_ROOT, build_cn_sample, parse_codes
from finance_lab.sources.cn.client import AkClient, em_symbol

YEARS = (2021, 2022, 2023, 2024, 2025)


def _sheets(org: str, scale: int, years=YEARS):
    """按东方财富年报列名生成假三大表。"""
    def rows(fn):
        return [{'REPORT_DATE': f'{y}-12-31 00:00:00', 'REPORT_TYPE': '年报', 'ORG_TYPE': org,
                 'SECURITY_NAME_ABBR': f'测试{org}{scale}', 'NOTICE_DATE': f'{y + 1}-03-30 00:00:00', **fn(y)} for y in years]
    k = scale
    if org == '银行':
        profit = rows(lambda y: {'OPERATE_INCOME': 100 * k, 'INTEREST_NI': 70 * k, 'NETPROFIT': 30 * k, 'PARENT_NETPROFIT': 29 * k,
                                 'TOTAL_PROFIT': 36 * k, 'INCOME_TAX': 6 * k, 'BUSINESS_MANAGE_EXPENSE': 30 * k, 'CREDIT_IMPAIRMENT_LOSS': 10 * k})
        balance = rows(lambda y: {'TOTAL_ASSETS': 3000 * k, 'TOTAL_LIABILITIES': 2700 * k, 'TOTAL_EQUITY': 300 * k,
                                  'TOTAL_PARENT_EQUITY': 290 * k, 'ACCEPT_DEPOSIT': 2200 * k, 'LOAN_ADVANCE': 1600 * k})
        cash = rows(lambda y: {'NETCASH_OPERATE': 50 * k})
    else:
        profit = rows(lambda y: {'OPERATE_INCOME': (100 + y - 2021) * k, 'OPERATE_COST': 60 * k, 'SALE_EXPENSE': 8 * k, 'MANAGE_EXPENSE': 5 * k,
                                 'RESEARCH_EXPENSE': 3 * k, 'FINANCE_EXPENSE': 1 * k, 'OPERATE_PROFIT': 20 * k, 'TOTAL_PROFIT': 20 * k,
                                 'INCOME_TAX': 5 * k, 'NETPROFIT': 15 * k, 'PARENT_NETPROFIT': 14 * k})
        balance = rows(lambda y: {'MONETARYFUNDS': 30 * k, 'ACCOUNTS_RECE': 10 * k, 'INVENTORY': 12 * k, 'TOTAL_CURRENT_ASSETS': 60 * k,
                                  'FIXED_ASSET': 40 * k, 'TOTAL_ASSETS': 200 * k, 'ACCOUNTS_PAYABLE': 15 * k, 'TOTAL_CURRENT_LIAB': 50 * k,
                                  'TOTAL_LIABILITIES': 90 * k, 'TOTAL_EQUITY': 110 * k, 'TOTAL_PARENT_EQUITY': 100 * k,
                                  'SHORT_LOAN': 8 * k, 'NONCURRENT_LIAB_1YEAR': 2 * k, 'LONG_LOAN': 20 * k, 'BOND_PAYABLE': 5 * k,
                                  'GOODWILL': 3 * k, 'INTANGIBLE_ASSET': 4 * k, 'UNASSIGN_RPOFIT': 60 * k})
        cash = rows(lambda y: {'NETCASH_OPERATE': 18 * k, 'CONSTRUCT_LONG_ASSET': 6 * k, 'FA_IR_DEPR': 4 * k, 'IA_AMORTIZE': 1 * k,
                               'LPE_AMORTIZE': 1 * k, 'ASSIGN_DIVIDEND_PORFIT': 7 * k})
    return {'profit': profit, 'balance': balance, 'cashflow': cash}


FAKE = {
    'SH600001': _sheets('通用', 1000),
    'SZ000002': _sheets('通用', 2000),
    'SH601003': _sheets('银行', 5000),
    'SH601004': _sheets('银行', 6000),
    'SZ000005': _sheets('通用', 3000, years=(2023, 2024, 2025)),
}


def _client(tmp: Path) -> AkClient:
    def fetch(sheet, symbol):
        if symbol not in FAKE:
            raise SourceError('network_error', f'no {symbol}')
        return FAKE[symbol][sheet]
    return AkClient(cache_dir=tmp / 'cache', fetcher=fetch, offline=False)


def test_symbols_and_codes() -> None:
    assert em_symbol('600519') == 'SH600519' and em_symbol('000858') == 'SZ000858'
    assert em_symbol('300750') == 'SZ300750' and em_symbol('830799') == 'BJ830799'
    with pytest.raises(SourceError):
        em_symbol('12345')
    assert parse_codes('600519, 000858\n600519 abc 1234567') == ['600519', '000858']
    with pytest.raises(SourceError):
        parse_codes('没有代码')


def test_build_general_sample_maps_fields_and_excludes(tmp_path: Path) -> None:
    res = build_cn_sample('测试组合', ['600001', '000002', '601003', '000005', '999999'], client=_client(tmp_path), out_root=tmp_path / 'out')
    assert res['template'] == 'general' and res['members'] == 2
    reasons = {e['code']: e['reason'] for e in res['excluded']}
    assert reasons == {'601003': 'template_mismatch', '000005': 'incomplete_years', '999999': 'fetch_failed'}
    import csv
    import json

    d = Path(res['dir'])
    rows = list(csv.DictReader((d / 'panel.csv').open(encoding='utf-8')))
    r = next(x for x in rows if x['code'] == '600001' and x['year'] == '2024')
    assert Decimal(r['revenue']) == 103000 and Decimal(r['sga_expense']) == 13000
    assert Decimal(r['short_term_debt']) == 10000 and Decimal(r['long_term_debt']) == 25000
    assert Decimal(r['depreciation_amortization']) == 6000 and Decimal(r['dividends_paid']) == 7000
    assert r['share_repurchase'] == '' and r['deposits'] == ''
    meta = json.loads((d / 'panel.json').read_text(encoding='utf-8'))
    assert meta['kind'] == 'akshare_em' and meta['currency'] == 'CNY' and meta['market'] == 'cn'
    assert meta['value_states']['600001|2024|share_repurchase'] == 'not_separately_reported'
    prov = json.loads((d / 'provenance.json').read_text(encoding='utf-8'))
    p = prov['values']['600001']['2024']
    assert p['short_term_debt']['columns'] == ['SHORT_LOAN', 'NONCURRENT_LIAB_1YEAR'] and '一年内到期' in p['short_term_debt']['note']
    assert '偿付利息' in p['dividends_paid']['note']
    # 缓存：第二次构建不再调用数据源
    calls = []
    cli = AkClient(cache_dir=tmp_path / 'cache', fetcher=lambda *a: calls.append(a) or [], offline=False)
    build_cn_sample('测试组合', ['600001', '000002'], client=cli, out_root=tmp_path / 'out2')
    assert calls == []
    offline = AkClient(cache_dir=tmp_path / 'empty', offline=True)
    with pytest.raises(SourceError):
        build_cn_sample('x', ['600001'], client=offline, out_root=tmp_path / 'out3')


def test_build_bank_sample(tmp_path: Path) -> None:
    res = build_cn_sample('银行', ['601003', '601004'], client=_client(tmp_path), out_root=tmp_path / 'out')
    assert res['template'] == 'bank' and res['members'] == 2
    import csv

    rows = list(csv.DictReader((Path(res['dir']) / 'panel.csv').open(encoding='utf-8')))
    r = next(x for x in rows if x['code'] == '601003' and x['year'] == '2025')
    assert Decimal(r['net_interest_income']) == 350000 and Decimal(r['noninterest_income']) == 150000
    assert Decimal(r['deposits']) == 11000000 and Decimal(r['credit_loss_provision']) == 50000


def test_cn_sample_in_app_and_delete(tmp_path: Path) -> None:
    from finance_lab.api import create_app

    res = build_cn_sample('临时测试组合', ['600001', '000002'], client=_client(tmp_path))
    key = res['sample']
    try:
        c = TestClient(create_app(Path(tempfile.mkdtemp()) / 'cn.duckdb'))
        s = c.get('/api/v1/samples').json()['samples']
        entry = next(x for x in s if x['key'] == key)
        assert entry['market'] == 'cn' and entry['custom'] is True
        cat = c.get('/api/v1/catalog', params={'sample': key}).json()
        assert cat['coverage']['unit'] == '元' and len(cat['companies']) == 2
        rec = c.post('/api/v1/research/start', json={'sample': key, 'question': f'{cat["companies"][0]["name"]}2025年毛利率',
                                                       'engine': 'rule', 'mode': 'auto'}).json()
        assert rec['status'] == 'done' and rec['conclusion']['facts']
        ds = c.get('/api/v1/datasets').json()
        item = next(x for x in ds['items'] if x['key'] == key)
        assert item['sample_bytes'] > 0 and 'unreferenced_cache_bytes' in ds
        assert c.delete('/api/v1/datasets/c15').status_code == 400
        assert c.delete('/api/v1/datasets/cn_nope').status_code == 404
        r = c.delete(f'/api/v1/datasets/{key}')
        assert r.status_code == 200 and r.json()['freed_sample_bytes'] > 0
        assert not (CN_ROOT / key).exists()
        assert all(x['key'] != key for x in c.get('/api/v1/samples').json()['samples'])
    finally:
        shutil.rmtree(CN_ROOT / key, ignore_errors=True)
