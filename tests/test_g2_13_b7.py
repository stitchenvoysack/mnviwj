"""B7-0：多币种、财年标签、旧集退役、密钥脱敏与海外来源登记。"""
from __future__ import annotations

from fractions import Fraction

import pytest

from finance_lab import currency as ccy
from finance_lab.sources.base import fiscal_year_label
from finance_lab.sources.credentials import MissingKey, api_key, configured, redact_text, redact_url
from finance_lab.sources.registry import SOURCES, public_view


# ---------------------------------------------------------------- 币种

@pytest.mark.parametrize('raw,code', [('USD', 'USD'), ('美元', 'USD'), ('jpy', 'JPY'), ('円', 'JPY'), ('韩元', 'KRW'),
                                      ('원', 'KRW'), ('£', 'GBP'), ('英镑', 'GBP'), ('元', 'CNY'), ('', 'CNY'), (None, 'CNY')])
def test_currency_normalize(raw, code):
    assert ccy.normalize(raw) == code


def test_money_display_uses_yi_wan_and_currency_word():
    assert ccy.format_money(4.5e13, 'JPY') == '450,000.00 亿日元'
    assert ccy.format_money(3_200_000_000, 'KRW') == '32.00 亿韩元'
    assert ccy.format_money(56_000, 'GBP') == '5.60 万英镑'
    assert ccy.format_money(980, 'USD') == '980 美元'
    assert ccy.format_money(1.2e9, 'CNY') == '12.00 亿元'


def test_money_threshold_units_per_currency():
    jp = ccy.money_units('JPY')
    assert jp['亿日元'] == 10**8 and jp['円'] == 1 and jp['百万日元'] == 10**6
    assert '亿美元' not in jp and '元' not in jp
    assert ccy.money_units('CNY')['亿元'] == 10**8


def test_fact_check_reads_foreign_currency_words():
    from finance_lab.conclusion import _unit_ok, extract_numbers
    nums = extract_numbers('丰田营业收入为 450,953.31 亿日元，现代汽车为 1,752.31 亿韩元')
    assert [n['currency'] for n in nums] == ['日元', '韩元']
    assert nums[0]['value'] == Fraction('45095331') * 10**6
    entry = {'unit': '元', 'currency': 'JPY', 'value': Fraction(45095331 * 10**6)}
    assert _unit_ok(nums[0], entry)
    assert not _unit_ok(nums[1], entry)  # 韩元的数字不能支撑日元金额
    assert not _unit_ok(extract_numbers('450,953.31 亿美元')[0], entry)


def test_display_in_catalog_follows_dataset_currency():
    from finance_lab.conclusion import _disp
    from finance_lab.research import _fmt
    assert _disp(Fraction(2 * 10**12), '元', 'JPY') == '20,000.00 亿日元'
    assert _fmt({'value': 3e8}, '元', 'GBP') == '3.00 亿英镑'


def test_threshold_parsing_in_yen():
    from finance_lab.intent import _DATASET_CURRENCY, _format_threshold_zh, _money_units
    assert _money_units('JPY')['亿日元'] == 10**8
    token = _DATASET_CURRENCY.set('JPY')
    try:
        assert _format_threshold_zh(5 * 10**10, '元') == '500 亿日元（50,000,000,000 日元）'
    finally:
        _DATASET_CURRENCY.reset(token)


# ---------------------------------------------------------------- 财年标签

@pytest.mark.parametrize('end,label', [('2024-12-31', 2024), ('2025-03-31', 2024), ('2025-06-30', 2025),
                                       ('2022-02-28', 2021), ('2024-05-31', 2023), ('2023-09-30', 2023)])
def test_fiscal_year_label_shared_by_all_markets(end, label):
    assert fiscal_year_label(end) == label


def test_edgar_uses_shared_rule():
    from finance_lab.sources.edgar import extract
    assert extract.fiscal_year_label is fiscal_year_label


# ---------------------------------------------------------------- 旧集退役与默认样本

def test_retired_samples_hidden_from_pickers_but_still_readable():
    from fastapi.testclient import TestClient
    from finance_lab.api import app
    from finance_lab.samples import RETIRED_SAMPLES, SAMPLES, active_samples, load_sample
    from finance_lab.scope_advice import search

    c = TestClient(app)
    body = c.get('/api/v1/samples').json()
    by_key = {s['key']: s for s in body['samples']}
    for k in ('demo', 'annual'):
        assert by_key[k]['retired'] and by_key[k]['replaced_by'] == 'c15'
        assert k in SAMPLES and load_sample(k)[0]  # 旧研究仍可读取
        assert k not in active_samples()
    assert not by_key['c15'].get('retired')
    assert body['default_sample'] in active_samples() and body['default_sample'] not in RETIRED_SAMPLES
    hits = {h['sample'] for h in search('茅台')['companies']}
    assert 'c15' in hits and not hits & {'annual', 'demo'}


def test_deleted_us_samples_are_gone():
    from finance_lab.samples import SAMPLES
    for k in ('us_sic2834', 'us_sic6331', 'us_sic7374'):
        assert k not in SAMPLES


def test_c15_stays_annual_and_quarter_entry_is_separate():
    """C15 不挂季度数据：本机季度原文授权未核实，挂上会让纯年度研究的导出包也只剩定位。"""
    from finance_lab import period_store
    from finance_lab.samples import RETIRED_SAMPLES, load_sample
    b, _, m = load_sample('c15')
    assert period_store.attach('c15', b, m) == m
    assert 'c15_periods' not in RETIRED_SAMPLES


# ---------------------------------------------------------------- 密钥与脱敏

SECRET = 'abcDEF1234567890secret'


def test_redact_url_masks_key_params_only():
    url = f'https://api.edinet-fsa.go.jp/api/v2/documents.json?date=2025-06-27&type=2&Subscription-Key={SECRET}'
    out = redact_url(url)
    assert SECRET not in out and 'Subscription-Key=***' in out and 'date=2025-06-27' in out
    dart = f'https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json?crtfc_key={SECRET}&corp_code=00126380&bsns_year=2024'
    assert SECRET not in redact_url(dart) and 'corp_code=00126380' in redact_url(dart)
    assert redact_url('https://data.sec.gov/api/xbrl/companyfacts/CIK0000037996.json').endswith('.json')


def test_redact_text_covers_urls_and_raw_values():
    msg = f'请求失败 https://x.test/a?key={SECRET} ；header x-api-key: {SECRET}'
    out = redact_text(msg, [SECRET])
    assert SECRET not in out and out.count('***') == 2


def test_api_key_reads_env_and_never_echoes_value():
    env = {'OPENDART_API_KEY': SECRET}
    assert api_key('opendart_api', env=env) == SECRET
    with pytest.raises(MissingKey) as e:
        api_key('edinet_api', env=env)
    assert 'EDINET_API_KEY' in str(e.value) and SECRET not in str(e.value)
    assert configured(env) == {'edinet_api': False, 'opendart_api': True, 'companies_house_api': False, 'jquants_api': False}


# ---------------------------------------------------------------- 来源登记

@pytest.mark.parametrize('sid,market', [('edinet_api', 'jp'), ('jquants_api', 'jp'), ('opendart_api', 'kr'),
                                        ('companies_house_api', 'uk'), ('fca_nsm', 'uk'),
                                        ('xbrl_filings_index', 'uk')])
def test_overseas_sources_registered_as_candidates(sid, market):
    """B7-3/B7-4 起日本、韩国来源已接入（active），英国暂停仍为候选；转发授权都未核实。"""
    s = SOURCES[sid]
    assert s['markets'] == [market] and s['redistribution'] == 'unknown'
    assert s['status'] == ('candidate' if market == 'uk' else 'active')
    view = public_view(sid)
    assert view['redistribution_zh'] == '授权未评估'
    assert SECRET not in str(view)


def test_edinet_and_jquants_are_separate_publication_chains():
    from finance_lab.sources.registry import independent
    assert independent(['edinet_api', 'jquants_api']) == 2
    assert independent(['em_report', 'em_quarterly']) == 1
