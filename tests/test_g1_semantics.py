# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G1-B 语义指标层：方向、维度、模板适用性、口语说法，以及它们在解析中的效果。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance_lab import semantics as S
from finance_lab.company_resolver import extract_mentioned_metrics
from finance_lab.dictionary import INDICATOR_DICTIONARY
from finance_lab.intent import interpret_question
from finance_lab.intent_model import ModelIntentBackend
from finance_lab.sources.edgar.extract import annual_filings, extract_company_years

FIX = Path(__file__).parent / 'fixtures/edgar'

_BANK_FIELDS = [
    'cash', 'assets', 'total_liabilities', 'total_equity', 'parent_equity', 'revenue',
    'profit', 'parent_profit', 'operating_cash_flow', 'cash_for_long_term_assets',
    # 故意放入流动资产/负债：即使有数，银行也不适用流动比率
    'current_assets', 'current_liabilities',
]


def _ctx(template: str = 'general', fields: list[str] | None = None) -> dict:
    return {
        'sample': 'us_test',
        'years': [2022, 2023, 2024],
        'adjacent_years': [2023],
        'industries_by_year': {y: ['美股·测试行业'] for y in (2022, 2023, 2024)},
        'available_fields': fields or sorted(f for f, s in INDICATOR_DICTIONARY.items() if s.get('kind') == 'raw'),
        'companies': [
            {'code': 'JPM', 'name': '摩根大通（JPMorgan Chase）', 'industry': '美股·测试行业', 'years': [2022, 2023, 2024]},
            {'code': 'BAC', 'name': '美国银行（Bank of America）', 'industry': '美股·测试行业', 'years': [2022, 2023, 2024]},
        ],
        'statement_template': template,
    }


# ---------------- 元数据完整性 ----------------

def test_every_metric_has_semantics() -> None:
    assert set(S.SEMANTICS) == set(INDICATOR_DICTIONARY)
    for mid, sem in S.SEMANTICS.items():
        assert sem['direction'] in (S.HIGHER, S.LOWER, S.NEUTRAL), mid
        assert sem['dimension'] in S.DIMENSIONS, mid
        assert sem['templates'], mid
        if 'general' not in sem['templates']:
            assert sem['templates'] == ['bank'], mid  # 只有银行专用指标不适用一般企业
        for tmpl in S.TEMPLATES:
            if tmpl not in sem['templates']:
                assert sem['not_applicable'].get(tmpl), (mid, tmpl)
    for dim in S.DIMENSIONS.values():
        assert all(m in S.SEMANTICS for m in dim['primary'])
    for phrase, mid in S.COLLOQUIAL_METRIC_PHRASES.items():
        assert mid in INDICATOR_DICTIONARY, phrase


def test_directions() -> None:
    assert S.direction_of('debt_to_assets') == S.LOWER
    assert S.direction_of('ar_turnover_days') == S.LOWER
    assert S.direction_of('inventory_turnover_days') == S.LOWER
    assert S.direction_of('roa') == S.HIGHER
    assert S.direction_of('gross_margin_pct') == S.HIGHER
    assert S.direction_of('rd_expense_ratio_pct') == S.NEUTRAL
    assert S.direction_of('revenue') == S.NEUTRAL
    assert S.default_rank_order('debt_to_assets') == 'asc'
    assert S.default_rank_order('roa') == 'desc'
    assert S.default_rank_order('revenue') == 'desc'  # 中性指标保持原默认
    assert S.default_rank_order('debt_to_asset_pct') == 'asc'  # 旧 ID 也能识别


def test_applicability_by_template() -> None:
    for mid in ('gross_margin_pct', 'current_ratio', 'quick_ratio', 'inventory_turnover_days',
                'ar_turnover_days', 'period_expense_ratio_pct', 'cost_of_revenue'):
        assert S.applicability(mid, 'general')['ok']
        chk = S.applicability(mid, 'bank')
        assert not chk['ok'] and chk['reason'], mid
        assert not S.applicability(mid, 'insurance')['ok'], mid
    for mid in ('roa', 'roe', 'net_margin', 'debt_to_assets', 'revenue_growth_pct', 'dupont_roe'):
        assert S.applicability(mid, 'bank')['ok'], mid
    gm = S.applicability('gross_margin_pct', 'bank')
    assert '营业成本' in gm['reason']
    assert gm['alternatives'] == ['net_margin', 'roa', 'roe']
    assert S.applicability('current_ratio', 'bank')['alternatives'] == ['debt_to_assets']
    assert S.applicability('gross_margin_pct', None)['ok']  # 未知模板按一般企业


# ---------------- 同义词与口语说法 ----------------

@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('特斯拉回款快不快', ['ar_turnover_days']),
        ('通用汽车负债高不高', ['debt_to_assets']),
        ('负债水平怎么样', ['debt_to_assets']),
        ('利润含金量', ['ocf_to_profit']),
        ('研发投入大不大', ['rd_expense_ratio_pct']),
        ('存货积压严重吗', ['inventory_turnover_days']),
        ('短期偿债有没有压力', ['current_ratio']),
        ('税负高不高', ['effective_tax_rate_pct']),
        ('利息压力大吗', ['interest_coverage']),
        ('摩根大通的息差', ['net_interest_margin_pct']),
        ('存贷比', ['loan_to_deposit_pct']),
        ('销售及管理费用率', ['sga_ratio_pct']),
        ('SG&A费用率', ['sga_ratio_pct']),
        ('销售及管理费用', ['sga_expense']),
        # 正式名称仍优先，口语说法不抢占
        ('应收账款周转天数和资产负债率', ['ar_turnover_days', 'debt_to_assets']),
        ('盈利能力', ['roa']),
        ('毛利率和净利率', ['gross_margin_pct', 'net_margin']),
    ],
)
def test_colloquial_and_synonym_mapping(text: str, expected: list[str]) -> None:
    assert extract_mentioned_metrics(text, include_raw=True) == expected


def test_dimension_phrases() -> None:
    d = S.resolve_dimension('特斯拉赚钱能力怎么样')
    assert d['dimension'] == 'profitability' and d['metrics'][0] == 'roa'
    assert 'gross_margin_pct' in d['metrics']
    bank = S.resolve_dimension('摩根大通赚钱能力怎么样', 'bank')
    assert 'gross_margin_pct' not in bank['metrics']  # 银行不适用毛利率，不出现在代表指标里
    assert S.resolve_dimension('礼来偿债能力')['metrics'][0] == 'debt_to_assets'
    assert S.resolve_dimension('成长性如何')['dimension'] == 'growth'
    assert S.resolve_dimension('营运能力', 'bank')['metrics'] == ['asset_turnover']
    assert S.resolve_dimension('今天天气') is None
    assert S.resolve_dimension('股东回报怎么样')['metrics'][:2] == ['dividend_payout_pct', 'shareholder_return_pct']
    bank_profit = S.resolve_dimension('赚钱能力', 'bank')['metrics']
    assert 'net_interest_margin_pct' in bank_profit and 'gross_margin_pct' not in bank_profit
    assert 'net_interest_margin_pct' not in S.resolve_dimension('赚钱能力', 'general')['metrics']


# ---------------- 解析效果 ----------------

def test_lookup_dimension_fallback() -> None:
    res = interpret_question('摩根大通2024年赚钱能力怎么样', _ctx('bank', _BANK_FIELDS))
    assert res['status'] == 'executable_with_defaults'
    assert res['plan']['metrics'] == ['roa', 'net_margin', 'roe']
    assert any('赚钱能力' in d for d in res['explanation']['defaults_used'])


def test_peer_rank_default_follows_direction() -> None:
    res = interpret_question('摩根大通2024年资产负债率在同行业排第几', _ctx())
    assert res['plan']['order'] == 'asc'
    assert res['status'] == 'executable_with_defaults'
    assert any('越低越好' in d for d in res['explanation']['defaults_used'])
    assert res['explanation']['field_sources']['order'] == 'task_default'

    explicit = interpret_question('摩根大通2024年资产负债率从高到低在同行业排第几', _ctx())
    assert explicit['plan']['order'] == 'desc'
    assert explicit['explanation']['field_sources']['order'] == 'explicit'

    roa = interpret_question('摩根大通2024年ROA在同行业排第几', _ctx())
    assert roa['plan']['order'] == 'desc' and roa['status'] == 'executable'


def test_peer_followup_metric_switch_recomputes_default_order() -> None:
    ctx = _ctx()
    first = interpret_question('摩根大通2024年ROA在同行业排第几', ctx)
    follow = interpret_question('换成资产负债率', ctx, parent_plan=first['plan'], parent_plan_id='P1')
    assert follow['plan']['metric'] == 'debt_to_assets'
    assert follow['plan']['order'] == 'asc'
    # 父计划明确指定了方向时，换指标不改方向
    first_desc = interpret_question('摩根大通2024年ROA从低到高在同行业排第几', ctx)
    follow2 = interpret_question('换成资产负债率', ctx, parent_plan=first_desc['plan'], parent_plan_id='P2')
    assert follow2['plan']['order'] == 'asc'


@pytest.mark.parametrize(
    ('question', 'metric'),
    [
        ('摩根大通2024年毛利率', 'gross_margin_pct'),
        ('摩根大通2024年毛利率在同行业排第几', 'gross_margin_pct'),
        ('摩根大通2024年流动比率', 'current_ratio'),
        ('摩根大通2024年回款快不快', 'ar_turnover_days'),
    ],
)
def test_bank_not_applicable_explained(question: str, metric: str) -> None:
    res = interpret_question(question, _ctx('bank', _BANK_FIELDS))
    assert res['status'] == 'missing_data'
    miss = res['missing']
    assert miss['kind'] == 'not_applicable' and miss['metric_id'] == metric
    assert '不适用于银行' in res['summary_zh']
    assert miss['alternatives'], miss
    assert '可改看' in res['summary_zh']
    assert res['plan'] is None


def test_general_template_unchanged_for_gross_margin() -> None:
    res = interpret_question('摩根大通2024年毛利率', _ctx())
    assert res['status'].startswith('executable')
    assert res['plan']['metrics'] == ['gross_margin_pct']


def test_model_payload_carries_semantics() -> None:
    backend = ModelIntentBackend(client=None)  # 只构造请求体，不调用模型
    payload = backend._build_payload('摩根大通毛利率', _ctx('bank', _BANK_FIELDS), None, None)
    assert payload['context_summary']['statement_template'] == 'bank'
    by_id = {e['metric_id']: e for e in payload['dictionary_summary']}
    assert by_id['gross_margin_pct']['applicable'] is False
    assert '营业成本' in by_id['gross_margin_pct']['not_applicable_reason']
    assert by_id['debt_to_assets']['direction'] == S.LOWER
    assert '负债高不高' in by_id['debt_to_assets']['colloquial']
    json.dumps(payload, ensure_ascii=False)  # 可序列化


def test_catalog_marks_inapplicable_metrics() -> None:
    from finance_lab.api import _metric_catalog

    fields = set(_BANK_FIELDS) | {'cost_of_revenue'}
    cat = {m['metric_id']: m for m in _metric_catalog(fields, 'bank')}
    assert cat['gross_margin_pct']['applicable'] is False
    assert cat['gross_margin_pct']['available'] is False
    assert cat['roa']['applicable'] is True and cat['roa']['direction'] == S.HIGHER
    gen = {m['metric_id']: m for m in _metric_catalog(fields, 'general')}
    assert gen['gross_margin_pct']['available'] is True


# ---------------- SG&A 字段（G1-L2） ----------------

def test_edgar_sga_field() -> None:
    facts = json.loads((FIX / 'lly_facts.json').read_text(encoding='utf-8'))
    sub = json.loads((FIX / 'lly_submissions.json').read_text(encoding='utf-8'))
    rows, _ = extract_company_years(facts, annual_filings(sub), range(2021, 2026), code='LLY.US', name='礼来')
    y = {r.year: r.fields for r in rows}
    sga = y[2025]['sga_expense']
    assert sga.state == 'reported' and sga.value and sga.value > 0
    assert sga.concept == 'us-gaap:SellingGeneralAndAdministrativeExpense'
    # 销售、管理费用仍记为未单独披露，不拆分
    assert y[2025]['sales_expense'].state == 'not_separately_reported'
    alt = S.SEMANTICS['period_expense_ratio_pct']
    assert INDICATOR_DICTIONARY['period_expense_ratio_pct']['alternatives'][0] == 'sga_ratio_pct'
    assert alt['direction'] == S.LOWER


def test_built_edgar_examples_respect_template() -> None:
    """已构建的美股样本：示例问题不引用该行业不适用的指标（无样本时跳过）。"""
    from finance_lab.samples import SAMPLES, sample_metadata
    from finance_lab.sources.edgar import web

    keys = [k for k in SAMPLES if k.startswith('us_')]
    if not keys:
        pytest.skip('未构建美股样本')
    for key in keys:
        template = sample_metadata(key).get('statement_template')
        for ex in web.examples_for(key):
            for mid in extract_mentioned_metrics(ex['question'], include_raw=True):
                assert S.applicability(mid, template)['ok'], (key, ex['question'], mid)
            if template != 'general':
                assert '应收' not in ex['question'] and '毛利率' not in ex['question'], (key, ex)


def test_bank_only_metrics_not_applicable_to_general() -> None:
    chk = S.applicability('net_interest_margin_pct', 'general')
    assert not chk['ok'] and '银行专用' in chk['reason']
    assert S.applicability('net_interest_margin_pct', 'bank')['ok']
    assert not S.applicability('interest_coverage', 'bank')['ok']
    assert not S.applicability('interest_bearing_debt_ratio_pct', 'bank')['ok']
    assert S.default_rank_order('cost_income_ratio_pct') == 'asc'
    res = interpret_question('摩根大通2024年净息差', _ctx('general'))
    assert res['status'] == 'missing_data' and res['missing']['kind'] == 'not_applicable'
