# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path

import pytest

from finance_lab.ops import Panel, replay_program, run_program
from finance_lab.periods import annual_disclosures, select_disclosures
from finance_lab.quarters import single_quarter, trailing_flow, trailing_margin
from finance_lab.sources.base import CompanyPeriod, Disclosure
from finance_lab.sources.edgar.quarters import quarterly_disclosures
from finance_lab.storage import save_period_snapshot, load_period_snapshot


def amount(i, value, field='revenue'):
    end = ['2024-03-31','2024-06-30','2024-09-30','2024-12-31'][i-1]
    p = CompanyPeriod('SEC:1', 2024, i if i < 4 else None, 'YTD' if i < 4 else 'FY', '2024-01-01', end)
    return Disclosure(p, field, 'flow', Decimal(value), 'SEC', f'acc{i}', end, f'acc{i}',
                      'USD', 'USD', field, 'reported', '10-Q' if i < 4 else '10-K')


def test_snapshot_versions_and_unknown_dates(tmp_path):
    a = amount(1, 100)
    b = replace(a, basis='amendment', value=Decimal(105), filed_at='2024-06-21', revision_id='amended')
    c = replace(a, basis='comparative', value=Decimal(110), filed_at='2025-06-21', revision_id='later')
    d = replace(amount(2, 250), filed_at=None)
    db = tmp_path/'test.duckdb'
    key = save_period_snapshot(db, [a,b,c,d])
    assert key == save_period_snapshot(db, [b,c,a,d])
    assert len(load_period_snapshot(db, key)) == 4
    assert load_period_snapshot(db,key,as_of='2024-06-20') == [a]
    assert load_period_snapshot(db,key,as_of='2024-06-21') == [b]
    assert load_period_snapshot(db,key,as_of='2025-06-21',policy='original') == [a]
    assert load_period_snapshot(db,key,as_of='2025-06-21') == [c]
    assert select_disclosures([c],as_of='2025-06-20') == []
    with pytest.raises(ValueError, match='冲突'):
        select_disclosures([a,replace(a,value=Decimal(1))],as_of='2024-05-01')


def test_old_panel_double_read_and_source_mismatch():
    root = Path(__file__).resolve().parents[1]/'samples/edgar/us_sic3711'
    p = Panel.from_blob((root/'panel.csv').read_bytes(), json.loads((root/'panel.json').read_text()))
    prov = json.loads((root/'provenance.json').read_text())
    values = list(annual_disclosures(p,prov))
    assert len(values) == sum(p.raw(c,k,y) is not None for c in p.codes for y in p.year_map(c) for k in p.fields)
    prov['values']['TSLA.US']['2024']['revenue']['value']='0'
    with pytest.raises(ValueError, match='不符'):
        list(annual_disclosures(p,prov))


def test_cohorts_missing_and_zero():
    rows = {'A':{2023:('A','X',{'revenue':Fraction(0)}),2024:('A','X',{'revenue':Fraction(10)})},
            'B':{2024:('B','X',{'revenue':Fraction(2)})},
            'C':{2023:('C','X',{'revenue':Fraction(3)}),2024:('C','X',{'revenue':None})}}
    p = Panel('sha',rows,['revenue'])
    for mode, expected in [('dynamic',[2,2]),('fixed',[3,3]),('balanced',[1,1])]:
        cohort = p.cohort([2023,2024],'revenue',mode=mode,industry='X')
        assert [len(x['roster']) for x in cohort['periods']] == expected
        assert [len(x['effective']) for x in cohort['periods']] == ([1,1] if mode=='balanced' else [2,2])
        assert 'A' in cohort['periods'][0]['effective']
    assert p.cohort([2024],'revenue',mode='dynamic')['periods'][0]['effective']==['A','B']


def test_coverage_replay_and_field_cutoff():
    root = Path(__file__).resolve().parents[1]/'samples/edgar/us_sic3711'
    blob = (root/'panel.csv').read_bytes()
    meta = json.loads((root/'panel.json').read_text())
    meta['periods']['TSLA']['2024']['field_filed'] = {'revenue':'2026-02-01'}
    p = Panel.from_blob(blob,meta)
    for mode in ('dynamic','fixed','balanced'):
        rec = run_program({'steps':[{'id':'R1','op':'coverage','args':{
            'metric':'gross_margin_pct','start_year':2021,'end_year':2024,'sample_mode':mode}}]},p)
        assert rec['results'][0]['output']['cohort']['mode'] == mode
        assert replay_program(rec,blob,meta)['ok']
    rec = run_program({'steps':[{'id':'R1','op':'cross_section','args':{
        'metric':'gross_margin_pct','year':2024,'as_of':'2025-12-31'}}]},p)
    assert 'TSLA' in rec['results'][0]['output']['periods']['excluded_by_period']


def test_quarter_flow_and_ratio():
    def split(values,field):
        a=[amount(i,v,field) for i,v in enumerate(values,1)]
        return [single_quarter(x,a[j-1] if j else None) for j,x in enumerate(a)]
    sales=split([100,230,390,600],'revenue')
    profit=split([5,30,50,60],'profit')
    assert [p.value for p in sales]==[100,130,160,210]
    assert trailing_flow(sales)==600 and trailing_margin(profit,sales)==10
    assert sales[-1].available_on=='2024-12-31'
    with pytest.raises(ValueError,match='零'):
        trailing_margin(profit,split([0,0,0,0],'revenue'))
    with pytest.raises(ValueError):
        trailing_flow(sales[:3])
    with pytest.raises(ValueError):
        trailing_flow([sales[0],sales[0],*sales[2:]])


def test_refuse_conflicts_and_stock_differencing():
    a,b=amount(1,100),amount(2,230)
    direct=replace(b,period=replace(b.period,period_type='Q',period_start='2024-04-01'),value=Decimal(130))
    assert single_quarter(b,a,direct=direct).method=='reported'
    with pytest.raises(ValueError,match='冲突'):
        single_quarter(b,a,direct=replace(direct,value=Decimal(131)))
    for bad in (replace(a,basis='amendment'),replace(a,unit='万元'),replace(a,scope='parent')):
        with pytest.raises(ValueError):
            single_quarter(b,bad)
    stock=replace(b,period=replace(b.period,period_start=None,period_type='Q'),kind='instant',field='assets')
    assert single_quarter(stock).value==230
    with pytest.raises(ValueError):
        single_quarter(stock,a)


def test_cross_calendar_53week_and_comparatives():
    row = dict(form='10-Q',fp='Q1',accn='a',start='2023-01-29',end='2023-04-29',filed='2023-05-20',val=0)
    facts={'cik':1,'facts':{'us-gaap':{'Revenues':{'units':{'USD':[
        row,dict(row,accn='b',filed='2024-05-20',val=200),dict(row,form='10-Q/A',val=5)]}}}}}
    obs=list(quarterly_disclosures(facts,cik=1,year=2023,start='2023-01-29',end='2024-02-03'))
    assert len(obs)==1 and obs[0].value==0 and obs[0].period.fiscal_year==2023


def test_partial_history_keeps_companies(tmp_path):
    from tests.test_g1_edgar import _fake_transport
    from finance_lab.sources.edgar.client import EdgarClient
    from finance_lab.sources.edgar.build import build_industry_sample

    client = EdgarClient(cache_dir=tmp_path/'cache', user_agent='test-suite contact@example.invalid',
                         offline=False, transport=_fake_transport([]), min_interval_s=0)
    out = tmp_path/'panel'
    result = build_industry_sample('2834', years=tuple(range(2016, 2026)), client=client, out_dir=out)
    meta = json.loads((out/'panel.json').read_text())
    assert result['members'] == 2
    assert meta['coverage_by_year']['2016']['reports'] == 0
    assert meta['coverage_by_year']['2025']['reports'] == 2


def test_different_accessions_and_short_fiscal_year():
    a, b = amount(1, 100), amount(2, 230)
    direct = replace(b, period=replace(b.period, period_type='Q', period_start='2024-04-01'),
                     value=Decimal(130), accession='other')
    with pytest.raises(ValueError, match='版本'):
        single_quarter(b, a, direct=direct)
    short = [replace(x, period=replace(x.period, period_start='2024-03-01')) for x in (a,b)]
    with pytest.raises(ValueError, match='跨度'):
        single_quarter(short[1], short[0])


def test_cross_year_windows_and_evidence():
    from finance_lab.quarters import quarter_change, ttm

    amounts = [amount(i, v) for i, v in enumerate((0, 230, 390, 600), 1)]
    quarters = [single_quarter(a, amounts[j-1] if j else None) for j, a in enumerate(amounts)]
    next_q = single_quarter(replace(amounts[0], period=CompanyPeriod(
        'SEC:1', 2025, 1, 'YTD', '2025-01-01', '2025-03-31'),
        filed_at='2025-04-30', value=Decimal(155)))
    assert quarter_change(next_q, quarters[0], mode='yoy').value == 155
    assert quarter_change(next_q, quarters[-1], mode='qoq').value == -55
    with pytest.raises(ValueError):
        quarter_change(next_q, quarters[1], mode='yoy')
    window = ttm(quarters[1:] + [next_q])
    assert window.value == 755 and window.available_on == '2025-04-30'
    assert window.points[-1].inputs == next_q.inputs


def test_rounding_difference_uses_direct_value_and_keeps_both():
    """各值都取整到百万时，差分与直接披露差一个百万属于取整（GM 2025 年第二季度营收即为此例）。"""
    m = 10**6
    a, b = amount(1, 44020 * m), amount(2, 91141 * m)
    direct = replace(b, period=replace(b.period, period_type='Q', period_start='2024-04-01'), value=Decimal(47122 * m))
    q = single_quarter(b, a, direct=direct)
    assert q.value == 47122 * m and q.method == 'reported'
    assert q.rounding['calculated'] == 47121 * m and q.rounding['difference'] == m and q.rounding['unit'] == m
    assert [f.accession for f in q.rounding['inputs']] == ['acc2', 'acc1']
    for off in (2 * m, 1_500_000):  # 超过一个取整单位，都仍是冲突
        with pytest.raises(ValueError, match='冲突'):
            single_quarter(b, a, direct=replace(direct, value=Decimal(47121 * m + off)))
