# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B7-2/3/4/6：A 股行业样本、韩国 OpenDART、日本 EDINET + J-Quants、跨币种保护。

全部用手写的小样例（不是来源原文），不联网；密钥用假值，检查它不会出现在网址缓存、元数据或错误里。
"""
from __future__ import annotations

import io
import json
from decimal import Decimal
from fractions import Fraction

import pytest

from finance_lab.quarters import single_quarter
from finance_lab.sources.base import SourceError

FAKE_KEY = 'fake-key-0123456789abcdef'
CUM = [100, 230, 390, 600]  # 累计 → 单季 100、130、160、210


# ---------------------------------------------------------------- 韩国

def _kr_rows(ytd, three=None, *, fy=False, prefix='ifrs-full_'):
    rows = [{'sj_div': 'IS', 'account_id': prefix + 'Revenue', 'account_nm': '매출액', 'rcept_no': '20250514000123',
             'thstrm_amount': str(ytd if fy else (three or ytd)), 'thstrm_add_amount': '' if fy else str(ytd),
             'currency': 'KRW'},
            {'sj_div': 'IS', 'account_id': prefix + 'ProfitLoss', 'account_nm': '당기순이익', 'rcept_no': '20250514000123',
             'thstrm_amount': str((ytd if fy else (three or ytd)) // 10), 'thstrm_add_amount': '' if fy else str(ytd // 10),
             'currency': 'KRW'},
            {'sj_div': 'IS', 'account_id': '-표준계정코드 미사용-', 'account_nm': '지배기업소유주지분',
             'rcept_no': '20250514000123', 'thstrm_amount': str((ytd if fy else (three or ytd)) // 20),
             'thstrm_add_amount': '' if fy else str(ytd // 20), 'currency': 'KRW'},
            {'sj_div': 'BS', 'account_id': prefix + 'Assets', 'account_nm': '자산총계', 'rcept_no': '20250514000123',
             'thstrm_amount': '1000', 'currency': 'KRW'},
            {'sj_div': 'CF', 'account_id': prefix + 'PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities',
             'account_nm': '유형자산의 취득', 'rcept_no': '20250514000123', 'thstrm_amount': '-50', 'currency': 'KRW'}]
    return rows


def test_kr_pick_normalizes_prefixes_names_and_outflows():
    from finance_lab.sources.kr.build import pick
    for prefix in ('ifrs_', 'ifrs-full_'):
        rows = _kr_rows(600, fy=True, prefix=prefix)
        assert pick(rows, 'revenue')[0] == 600
        assert pick(rows, 'assets')[0] == 1000
    v, src = pick(_kr_rows(600, fy=True), 'parent_profit')
    assert v == 30 and src['matched_by'] == 'account_nm'  # 归母净利润按名称兜底，且必须在净利润之后
    v, src = pick(_kr_rows(600, fy=True), 'cash_for_long_term_assets')
    assert v == 50 and '正数' in src['note']


def test_kr_parent_profit_name_fallback_ignores_equity_rows_before_profit():
    from finance_lab.sources.kr.build import pick
    rows = [{'sj_div': 'IS', 'account_id': '-표준계정코드 미사용-', 'account_nm': '지배기업소유주지분', 'thstrm_amount': '999'},
            {'sj_div': 'IS', 'account_id': 'ifrs-full_ProfitLoss', 'account_nm': '당기순이익', 'thstrm_amount': '10'}]
    assert pick(rows, 'parent_profit') == (None, None)


def test_kr_quarters_hand_calculation_and_three_month_reconciliation():
    from finance_lab.sources.kr.quarters import report_disclosures
    from finance_lab.sources.reconcile import reconcile_company
    singles = [100, 130, 160, 210]
    reports = {(2024, q): _kr_rows(CUM[q - 1], singles[q - 1], fy=(q == 4)) for q in range(1, 5)}
    facts, gaps, three = report_disclosures('00164742', reports, [2024])
    rev = {f.period.fiscal_quarter or 4: f for f in facts if f.field == 'revenue'}
    assert [f.period.period_type for _, f in sorted(rev.items())] == ['YTD', 'YTD', 'YTD', 'FY']
    got = [single_quarter(rev[1]).value] + [single_quarter(rev[q], rev[q - 1]).value for q in (2, 3, 4)]
    assert got == [Fraction(x) for x in singles]
    assert three[('revenue', 2024, 2)] == {'value': Decimal(130)}
    rc = reconcile_company('005380', facts, three, {2024: {'revenue': Fraction(600)}}, ('opendart_api',), unit='韩元',
                           labels=('OpenDART 累计', 'OpenDART 当期三个月', '年度样本'))
    assert rc['blocked'] == {} and rc['summary'] == {'match': 4 + 3 * 2}  # 营收、净利润、归母净利润的 Q1–Q3 与年度
    bad = {**three, ('revenue', 2024, 3): {'value': Decimal(161)}}
    rc = reconcile_company('005380', facts, bad, {}, ('opendart_api',), unit='韩元')
    assert '韩元' in rc['blocked']['2024Q3:revenue']
    assert {f.filed_at for f in facts} == {'2025-05-14'} and all(f.currency == 'KRW' for f in facts)


def test_reconcile_tolerance_follows_rounding_unit_when_rounded():
    """日本按百万日元列报：差分与当季数差 1 个百万属于取整；按 1 分的容差会误判为冲突。"""
    from finance_lab.sources.base import CompanyPeriod, Disclosure
    from finance_lab.sources.reconcile import reconcile_company
    M = 1_000_000

    def d(q, v):
        per = CompanyPeriod('EDINET:E1', 2024, q, 'YTD', '2024-04-01', ('2024-06-30', '2024-09-30')[q - 1])
        return Disclosure(per, 'revenue', 'flow', Decimal(v), 'edinet_api', f'S{q}', '2024-11-01', f'edinet@S{q}',
                          'JPY', 'JPY', 'x', 'reported', '四半期報告書')
    facts = [d(1, 100 * M), d(2, 231 * M)]
    three = {('revenue', 2024, 2): {'value': Decimal(130 * M)}}
    assert reconcile_company('1', facts, three, {}, unit='日元', rounded=True)['blocked'] == {}
    assert reconcile_company('1', facts, three, {}, unit='日元')['blocked']
    # 年报按千日元、对照值按百万截尾：差额小于 1 个百万属于取整
    annual = {2024: {'revenue': Fraction(4842395000)}}
    fy = Disclosure(CompanyPeriod('EDINET:E1', 2024, None, 'FY', '2024-04-01', '2025-03-31'), 'revenue', 'flow',
                    Decimal(4842000000), 'jquants_api', 'J1', '2025-05-01', 'jq@J1', 'JPY', 'JPY', 'x', 'reported', 'FY')
    rc = reconcile_company('1', [fy], {}, annual, unit='日元', rounded=True)
    assert rc['summary'] == {'rounding': 1} and rc['blocked'] == {}


def test_kr_quarters_record_missing_reports_and_foreign_currency():
    from finance_lab.sources.kr.quarters import report_disclosures
    usd = [dict(r, currency='USD') for r in _kr_rows(100)]
    facts, gaps, _ = report_disclosures('00164742', {(2024, 1): usd, (2024, 2): [], (2024, 3): None}, [2024])
    states = {(g['quarter'], g['state']) for g in gaps if g['field'] == 'revenue'}
    assert {(1, 'currency_mismatch'), (2, 'report_missing'), (3, 'not_fetched')} <= states
    assert not [f for f in facts if f.field == 'revenue']


class _Resp(io.BytesIO):
    headers = {'Content-Type': 'application/json'}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _dart(tmp_path, monkeypatch, bodies):
    from finance_lab.sources.kr.client import DartClient
    monkeypatch.setenv('OPENDART_API_KEY', FAKE_KEY)
    seen = []

    def opener(url, timeout=None):
        seen.append(url)
        return _Resp(bodies.pop(0))
    return DartClient(tmp_path, offline=False, min_interval_s=0, opener=opener), seen


def test_dart_client_caches_without_key_and_handles_status(tmp_path, monkeypatch):
    ok = json.dumps({'status': '000', 'message': '정상', 'list': [{'account_id': 'x'}]}).encode()
    nodata = json.dumps({'status': '013', 'message': '조회된 데이타가 없습니다.'}).encode()
    c, seen = _dart(tmp_path, monkeypatch, [b'{"status": "000", "li', ok, nodata])
    data, meta = c.statements('00126380', 2024, '11011')  # 第一次返回不完整，重取
    assert data['list'] and len(seen) == 2 and FAKE_KEY in seen[0]
    data2, meta2 = c.statements('00126380', 2014, '11011')
    assert meta2['status'] == '013'
    for p in tmp_path.rglob('*'):
        if p.is_file():
            assert FAKE_KEY not in p.read_text(encoding='utf-8', errors='ignore') and FAKE_KEY not in p.name
    c.offline = True
    assert c.statements('00126380', 2024, '11011')[0] == data  # 离线读缓存


def test_dart_client_rate_limit_and_bad_key_errors_hide_key(tmp_path, monkeypatch):
    c, _ = _dart(tmp_path, monkeypatch, [json.dumps({'status': '020', 'message': '사용한도 초과'}).encode(),
                                         json.dumps({'status': '010', 'message': '등록되지 않은 키'}).encode()])
    with pytest.raises(SourceError) as e:
        c.statements('00126380', 2024, '11011')
    assert e.value.code == 'rate_limited'
    with pytest.raises(SourceError) as e:
        c.statements('00126380', 2023, '11011')
    assert e.value.code == 'bad_key' and FAKE_KEY not in str(e.value)
    assert not list(tmp_path.rglob('*.json'))  # 出错的返回不缓存


# ---------------------------------------------------------------- 日本

def _jp_csv(pairs):
    head = ['要素ID', '項目名', 'コンテキストID', '相対年度', '連結・個別', '期間・時点', 'ユニットID', '単位', '値']
    lines = ['\t'.join(f'"{h}"' for h in head)]
    for el, ctx, v in pairs:
        lines.append('\t'.join(f'"{x}"' for x in (el, el.split(':')[-1], ctx, '', '', '', '', '', v)))
    return '\n'.join(lines)


def test_jp_facts_use_consolidated_current_context_and_standard_first():
    from finance_lab.sources.jp.build import facts_of, parse_csv, pick
    text = _jp_csv([('jpdei_cor:AccountingStandardsDEI', 'FilingDateInstant', 'IFRS'),
                    ('jpigp_cor:RevenueIFRS', 'CurrentYearDuration', '600'),
                    ('jpigp_cor:RevenueIFRS', 'Prior1YearDuration', '500'),
                    ('jpigp_cor:RevenueIFRS', 'CurrentYearDuration_NonConsolidatedMember', '300'),
                    ('jpcrp030000-asr_E00001-000:TotalNetRevenuesIFRS', 'CurrentYearDuration', '600'),
                    ('jpigp_cor:AssetsIFRS', 'CurrentYearInstant', '1000'),
                    ('jpigp_cor:DividendsPaidToOwnersOfParentFinCFIFRS', 'CurrentYearDuration', '-40'),
                    ('jpigp_cor:CostOfSalesIFRS', 'CurrentYearDuration', '－')])
    facts, std = facts_of(parse_csv(text))
    assert std == 'IFRS'
    v, src = pick(facts, 'revenue')
    assert v == 600 and src['matched_by'] == 'standard'
    assert pick(facts, 'assets')[0] == 1000 and pick(facts, 'dividends_paid')[0] == 40
    assert pick(facts, 'cost_of_revenue') == (None, None)  # “－”不是数值


def test_jp_company_extension_and_summary_fallbacks():
    from finance_lab.sources.jp.build import facts_of, parse_csv, pick
    facts, _ = facts_of(parse_csv(_jp_csv([
        ('jpcrp030000-asr_E02144-000:TotalNetRevenuesIFRS', 'CurrentYearDuration', '48036704000000'),
        ('jpcrp_cor:TotalAssetsUSGAAPSummaryOfBusinessResults', 'CurrentYearInstant', '5')])))
    assert pick(facts, 'revenue')[1]['matched_by'] == 'company_extension'
    assert pick(facts, 'assets')[1]['matched_by'] == 'summary'


def test_jp_pick_prefers_report_standard_in_transition_year():
    """首次采用 IFRS 的年报，摘要里同时有日本准则与 IFRS 的当期数，按报告准则取 IFRS。"""
    from finance_lab.sources.jp.build import facts_of, parse_csv, pick
    facts, std = facts_of(parse_csv(_jp_csv([
        ('jpdei_cor:AccountingStandardsDEI', 'FilingDateInstant', 'IFRS'),
        ('jpcrp_cor:NetSalesSummaryOfBusinessResults', 'CurrentYearDuration', '1890'),
        ('jpcrp_cor:RevenueIFRSSummaryOfBusinessResults', 'CurrentYearDuration', '1706')])))
    assert pick(facts, 'revenue', std)[0] == 1706
    assert pick(facts, 'revenue', 'Japan GAAP')[0] == 1890


@pytest.mark.parametrize('end,fy_m,q,fy_end', [('2016-06-30', 3, 1, '2017-03-31'), ('2016-09-30', 3, 2, '2017-03-31'),
                                                ('2016-12-31', 3, 3, '2017-03-31'), ('2019-03-31', 12, 1, '2019-12-31'),
                                                ('2019-09-30', 12, 3, '2019-12-31')])
def test_jp_quarter_numbering_follows_fiscal_year_end(end, fy_m, q, fy_end):
    from finance_lab.sources.jp.quarters import _fy_end, _fy_start, _quarter_of
    from finance_lab.sources.base import fiscal_year_label
    assert _quarter_of(end, fy_m) == q and _fy_end(end, fy_m) == fy_end
    assert _fy_start('2017-03-31') == '2016-04-01' and _fy_start('2019-12-31') == '2019-01-01'
    assert fiscal_year_label('2017-03-31') == 2016  # 3 月期末记为上一年（与日本「年度」一致）


def test_jp_company_extension_tag_is_stable_across_report_types():
    from finance_lab.sources.jp.quarters import stable_tag
    assert stable_tag('jpcrp040300-q1r_E02144-000:TotalNetRevenuesIFRS') == stable_tag(
        'jpcrp030000-asr_E02144-000:TotalNetRevenuesIFRS') == 'company_ext:TotalNetRevenuesIFRS'
    assert stable_tag('jpigp_cor:RevenueIFRS') == 'jpigp_cor:RevenueIFRS'


def test_jp_half_year_end_from_fiscal_start():
    """半期報告書的 periodEnd 是财年末，半年末要按财年起点推算。"""
    from finance_lab.sources.jp.quarters import _half_end
    assert _half_end('2024-04-01') == '2024-09-30' and _half_end('2024-01-01') == '2024-06-30'
    assert _half_end('2024-10-01') == '2025-03-31'


def _jq_row(q, cum, disc, doc='FinancialStatements_Consolidated_IFRS', disc_no='1'):
    ends = {1: '2024-06-30', 2: '2024-09-30', 3: '2024-12-31', 4: '2025-03-31'}
    return {'CurPerType': {1: '1Q', 2: '2Q', 3: '3Q', 4: 'FY'}[q], 'CurFYSt': '2024-04-01', 'CurFYEn': '2025-03-31',
            'CurPerSt': '2024-04-01', 'CurPerEn': ends[q], 'DiscDate': disc, 'DiscNo': disc_no,
            'DocType': f'{q}Q{doc}' if q < 4 else f'FY{doc}', 'Sales': str(cum), 'NP': '', 'TA': '900', 'CFO': ''}


def test_jquants_hand_calculation_earliest_original_and_gaps():
    from finance_lab.sources.jp.quarters import jquants_disclosures
    rows = [_jq_row(q, CUM[q - 1], d) for q, d in zip(range(1, 5), ('2024-08-01', '2024-11-01', '2025-02-01', '2025-05-01'))]
    rows.append(_jq_row(3, 999, '2025-03-01', disc_no='2'))  # 后来的订正不采用
    rows.append({**_jq_row(4, 0, '2025-01-01'), 'DocType': 'EarnForecastRevision', 'CurPerType': 'FY'})
    out = jquants_disclosures({'edinet_code': 'E00001'}, rows, [2024])[2024]
    rev = {q: out[('revenue', q)] for q in range(1, 5)}
    assert rev[3].value == 390 and rev[3].source == 'jquants_api' and rev[3].filed_at == '2025-02-01'
    got = [single_quarter(rev[1]).value] + [single_quarter(rev[q], rev[q - 1]).value for q in (2, 3, 4)]
    assert got == [100, 130, 160, 210]
    assert out[('total_liabilities', 1)] == 'not_in_jquants' and out[('profit', 2)] == 'not_in_jquants'
    assert out[('assets', 2)].period.period_type == 'Q' and out[('assets', 4)].period.period_type == 'FY'


def test_edinet_client_keeps_key_out_of_cache(tmp_path, monkeypatch):
    from finance_lab.sources.jp.client import EdinetClient
    monkeypatch.setenv('EDINET_API_KEY', FAKE_KEY)
    body = json.dumps({'metadata': {'status': '200'}, 'results': [{'docID': 'S1'}]}).encode()
    seen = []
    c = EdinetClient(tmp_path, offline=False, min_interval_s=0, opener=lambda url, timeout=None: seen.append(url) or _Resp(body))
    assert c.documents('2017-06-20') == [{'docID': 'S1'}]
    assert FAKE_KEY in seen[0]
    for p in tmp_path.rglob('*'):
        if p.is_file():
            assert FAKE_KEY not in p.read_text(encoding='utf-8')
    c.offline = True
    assert c.documents('2017-06-20') == [{'docID': 'S1'}]
    with pytest.raises(SourceError) as e:
        c.documents('2017-06-21')
    assert e.value.code == 'offline_cache_miss'


# ---------------------------------------------------------------- A 股行业样本

def test_cn_builder_drops_non_cny_years_and_keeps_unbalanced_members(tmp_path):
    from finance_lab.sources.cn.build import build_cn_sample

    class Fake:
        def sheet(self, sheet, sym):
            rows = []
            for y in (2016, 2017, 2018, 2019, 2020):
                cur = 'USD' if (sym == 'SH688981' and y == 2016) else 'CNY'
                rows.append({'REPORT_DATE': f'{y}-12-31T00:00:00', 'CURRENCY': cur, 'ORG_TYPE': '通用',
                             'SECURITY_NAME_ABBR': sym, 'OPERATE_INCOME': 100.0 + y, 'TOTAL_ASSETS': 1000.0,
                             'NOTICE_DATE': f'{y + 1}-03-30'})
            if sym == 'SH600001':
                rows = rows[3:]  # 只有 2 年
            return rows, {'source': 'fake', 'symbol': sym}
    r = build_cn_sample('测试', ['688981', '600584', '600001'], years=tuple(range(2016, 2021)), client=Fake(),
                        out_root=tmp_path, min_years=4, selection={'key': 'cn_t', 'csrc_code': 'C39'})
    meta = json.loads((tmp_path / 'cn_t' / 'panel.json').read_text())
    assert r['members'] == 2 and meta['non_cny_years_dropped'] == {'688981': [2016]}
    assert meta['coverage_by_year']['2016'] == {'reports': 1} and meta['panel_mode'] == 'unbalanced'
    assert meta['csrc_code'] == 'C39' and 'key' not in meta
    assert [e['code'] for e in meta['exclusions_summary']['excluded']] == ['600001']


def test_csrc_selection_funnel_reconciles():
    from finance_lab.sources.selection import selection_funnel
    meta = {'csrc_code': 'C36', 'industry_version': '2025-12-31', 'panel_mode': 'unbalanced',
            'exclusions_summary': {'listed_count': 25, 'member_count': 22,
                                   'by_reason': {'b_share': 2, 'listed_too_late': 1}}}
    f = selection_funnel('cn_csrc_c36_vehicles', meta)
    assert f['reconciled'] and [s['code'] for s in f['stages']] == ['b_share', 'listed_too_late']
    assert '东方财富' in f['initial_zh'] and any('幸存者偏差' in n for n in f['notes'])


# ---------------------------------------------------------------- B7-6 跨币种保护

def _mixed_panel():
    from finance_lab.ops import Panel
    head = 'code,name,industry,year,sub_industry,revenue,operating_profit,profit,parent_profit,assets,total_liabilities,total_equity,parent_equity'
    rows = [head]
    for code, name, k in (('F', '福特', 1), ('GM', '通用', 2), ('005380.KR', '现代汽车', 1000), ('7203.JP', '丰田汽车', 100)):
        for y in (2023, 2024):
            rev = 100 * k * (y - 2020)
            rows.append(f'{code},{name},汽车整车（跨市场）,{y},,{rev},{rev // 10},{rev // 20},{rev // 25},{rev * 2},{rev},{rev},{rev}')
    meta = {'company_currency': {'F': 'USD', 'GM': 'USD', '005380.KR': 'KRW', '7203.JP': 'JPY'}}
    return Panel.from_blob(('\n'.join(rows) + '\n').encode(), meta)


def test_cross_currency_amount_comparison_is_rejected_but_ratios_pass():
    from finance_lab.ops import run_program, validate_program
    p = _mixed_panel()
    amount = {'steps': [{'id': 'R1', 'op': 'company_compare',
                         'args': {'companies': ['F', '005380.KR', '7203.JP'], 'metrics': ['revenue'], 'years': [2024]}}]}
    errs = validate_program(amount, p)
    assert [e['code'] for e in errs] == ['mixed_currency'] and '比率' in errs[0]['message']
    assert sorted(errs[0]['currencies']) == ['JPY', 'KRW', 'USD']
    cs = {'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'revenue', 'year': 2024}}]}
    assert [e['code'] for e in validate_program(cs, p)] == ['mixed_currency']
    ratio = {'steps': [{'id': 'R1', 'op': 'company_compare',
                        'args': {'companies': ['F', '005380.KR', '7203.JP'], 'metrics': ['operating_margin_pct'], 'years': [2024]}}]}
    assert validate_program(ratio, p) == []
    rec = run_program(ratio, p)
    assert rec['results'][0]['currency'] == 'MIXED'
    same = {'steps': [{'id': 'R1', 'op': 'company_compare', 'args': {'companies': ['F', 'GM'], 'metrics': ['revenue'],
                                                                      'years': [2024]}}]}
    assert validate_program(same, p) == []
    assert run_program(same, p)['results'][0]['currency'] == 'USD'


def test_single_company_amounts_show_own_currency():
    from finance_lab.conclusion import build_catalog
    from finance_lab.ops import run_program
    from finance_lab.research import summarize_result
    p = _mixed_panel()
    rec = run_program({'steps': [{'id': 'R1', 'op': 'series', 'args': {'company': '005380.KR', 'metrics': ['revenue'],
                                                                        'years': [2023, 2024]}}]}, p)
    r = rec['results'][0]
    assert r['currency'] == 'KRW'
    assert any('韩元' in line for line in summarize_result(r, 'MIXED'))
    assert all(e['currency'] == 'KRW' for e in build_catalog([r], 'MIXED').values())


def test_single_currency_panels_are_untouched():
    from finance_lab.ops import Panel, run_program
    blob = 'code,name,industry,year,sub_industry,revenue,assets\nA,甲,x,2024,,10,20\nB,乙,x,2024,,30,40\n'.encode()
    rec = run_program({'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'revenue', 'year': 2024}}]},
                      Panel.from_blob(blob, None))
    assert 'currency' not in rec['results'][0]


def test_annual_exports_check_source_licences():
    from finance_lab.research_store import period_permissions
    assert period_permissions({'source_ids': ['opendart_api', 'krx_kind_list']}) == ['krx_kind_list', 'opendart_api']
    assert period_permissions({'source_ids': []}) == [] and period_permissions({}) == []


# ---------------------------------------------------------------- 追问：再加上公司

def test_followup_add_company_keeps_previous_companies():
    """“再加上特斯拉”在上一轮的福特、通用之上追加，而不是只算特斯拉（B7-6 联验第 3 轮发现）。"""
    from tests.test_g1_research import _client, _confirm, _start
    c = _client()
    r1 = _confirm(c, _start(c, '福特和通用汽车 2020–2024 年的营业利润率', sample='us_sic3711', engine='rule'))
    r2 = _confirm(c, _start(c, '再加上特斯拉', sample='us_sic3711', engine='rule', parent_run_id=r1['run_id']))
    assert r2['steps'][0]['op'] == 'company_compare'
    assert r2['steps'][0]['args']['companies'] == ['F', 'GM', 'TSLA']
    r3 = _confirm(c, _start(c, '换成特斯拉', sample='us_sic3711', engine='rule', parent_run_id=r2['run_id']))
    assert r3['steps'][0]['args'].get('company') == 'TSLA'


def test_followup_since_year_and_as_of_date():
    """“只看 2020 年以后”取到上一轮的终止年；“截至 2023 年 6 月 30 日”按截止日取数，不是只看 2023 年。"""
    from tests.test_g1_research import _client, _confirm, _start
    c = _client()
    r1 = _confirm(c, _start(c, '福特和通用汽车 2016–2025 年的净利率', sample='us_sic3711', engine='rule'))
    r2 = _confirm(c, _start(c, '只看 2020 年以后', sample='us_sic3711', engine='rule', parent_run_id=r1['run_id']))
    assert r2['steps'][0]['args']['years'] == [2020, 2021, 2022, 2023, 2024, 2025]
    r3 = _confirm(c, _start(c, '截至 2023 年 6 月 30 日，当时能看到哪些数据？', sample='us_sic3711', engine='rule',
                            parent_run_id=r2['run_id']))
    assert r3['steps'][0]['op'] == 'peer_set' and r3['steps'][0]['args'] == {'codes': ['F', 'GM'], 'year': 2022}
    a = r3['steps'][1]['args']
    assert r3['steps'][1]['op'] == 'cross_section' and a['as_of'] == '2023-06-30' and a['year'] == 2022
    assert a['peers'] == {'ref': 'R1'} and r3['status'] == 'done'


from tests.test_g2_13_b7_review import xm_sample  # noqa: F401  复用离线跨市场样本


def test_cross_currency_question_is_rejected_with_reason(xm_sample):
    """跨市场数据集里直接比较不同币种公司的营收：研究记为拒绝并说明可改问比率或增速，而不是报错。"""
    from tests.test_g1_research import _client, _start
    c = _client()
    r = _start(c, '丰田汽车和通用汽车 2024 年的营业收入对比', sample=xm_sample, engine='rule')
    assert r['status'] == 'rejected' and '币种不同' in r['understanding']['reason'] and '增速' in r['understanding']['reason']
    ok = _start(c, '丰田汽车和通用汽车 2024 年的净利率对比', sample=xm_sample, engine='rule')
    assert ok['status'] == 'awaiting_confirmation'


def test_restricted_annual_sample_exports_missing_inputs_package(xm_sample):
    """韩国、日本、跨市场年报来源的转发授权未评估：导出包只含缺输入说明，不含数据，也不报错。"""
    import io
    import zipfile
    from tests.test_g1_research import _client, _confirm, _start
    c = _client()
    r = _confirm(c, _start(c, '丰田汽车和通用汽车 2022–2024 年的净利率对比', sample=xm_sample, engine='rule'))
    assert [x['currency'] for x in r['results']] == ['MIXED']
    z = c.get(f"/api/v1/research/{r['run_id']}/export.zip")
    assert z.status_code == 200
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        names = set(zf.namelist())
        man = json.loads(zf.read('manifest.json'))
        need = json.loads(zf.read('missing_inputs.json'))
    assert names == {'manifest.json', 'missing_inputs.json'} and man['replay_status'] == 'missing_inputs'
    assert {'edinet_api', 'opendart_api'} <= set(need['sources'])
