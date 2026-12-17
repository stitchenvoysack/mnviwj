# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from copy import deepcopy

from finance_lab.research_store import verify_research_bundle
from finance_lab.samples import load_sample
from tests.legacy_quarter import attach_pilot
from finance_lab.ops import Panel, run_program, replay_program
from tests.test_g1_research import _client, _start, _confirm

SAMPLE = 'us_sic3711'


def _arg(rec):
    return rec['pending']['steps'][0]


def test_quarter_branch_and_zip():
    """未配置模型时，季度追问由规则生成带 period 的通用操作（B4-R4），不再生成 quarter_series。"""
    c = _client()
    coverage = c.get('/api/v1/catalog',params={'sample':SAMPLE}).json()['coverage']
    assert coverage['quarter_years'] == [2022,2023,2024,2025]
    root = _confirm(c, _start(c, '特斯拉2025年营业收入', engine='rule', sample=SAMPLE))
    assert root['status']=='done'
    for text, rng, transform, count in [
            ('按季度看', {'type': 'span', 'start': '2025Q1', 'end': '2025Q4'}, None, 4),
            ('最近一季', {'type': 'latest', 'count': 1}, None, 1),
            ('同比呢', {'type': 'latest', 'count': 1}, {'type': 'growth_rate', 'comparison': 'yoy'}, 1),
            ('环比呢', {'type': 'latest', 'count': 1}, {'type': 'growth_rate', 'comparison': 'previous'}, 1)]:
        r = _start(c, text, sample=SAMPLE, engine='rule', parent_run_id=root['run_id'])
        assert r['status']=='awaiting_confirmation' and not r['results'], r.get('understanding')
        step = _arg(r)
        assert step['op'] == 'series' and step['args']['period']['range'] == rng, text
        assert step['args'].get('transform') == transform, text
        root = _confirm(c,r)
        m = root['results'][0]['output']['metrics'][0]
        assert m['available_n']==count, text
        assert root['conclusion']['facts'], root['conclusion'].get('dropped')
        z = c.get(f"/api/v1/research/{r['run_id']}/export.zip")
        assert verify_research_bundle(z.content)['ok']
    r = _confirm(c, _start(c, 'TTM净利率', sample=SAMPLE, engine='rule', parent_run_id=root['run_id']))
    o = r['results'][0]['output']
    assert o['period']['basis'] == 'ttm' and o['metrics'][0]['metric_id'] == 'net_margin'
    assert o['metrics'][0]['points'][0]['start'] and o['metrics'][0]['points'][0]['filed'] == '2026-01-29'


def test_no_quarter_fallback_or_invented_value():
    c = _client()
    for question,sample in [('贵州茅台2024年各季度营收','c15'), ('特斯拉2021年各季度营收',SAMPLE), ('福特TTM资产',SAMPLE)]:
        r = _start(c,question,sample=sample,engine='rule')
        assert r['status']=='needs_clarification' and not r['pending'], question
    # “各季度营业收入增速”现在是营收加同比增速变换，可以计算
    r = _start(c,'特斯拉2025年各季度营业收入增速',sample=SAMPLE,engine='rule')
    assert _arg(r)['args']['metrics'] == ['revenue'] and _arg(r)['args']['transform']['type'] == 'growth_rate'
    # GM 2025 Q2：直接披露 47,122 百万美元，累计差分 47,121 百万美元，差额在取整范围内，取直接披露值并保留差分
    r = _confirm(c,_start(c,'通用汽车2025年第二季度营收',sample=SAMPLE,engine='rule'))
    point = r['results'][0]['output']['metrics'][0]['points'][0]
    assert point['key'] == '2025Q2' and point['value']['value'] == 47122000000
    rounding = point['evidence'][0]['rounding']
    assert rounding['calculated']['value'] == 47121000000 and rounding['difference']['value'] == 1000000
    report = c.get(f"/api/v1/research/{r['run_id']}/report.md").text
    assert '在披露取整（1,000,000 美元）范围内，取直接披露值' in report


def test_quarter_followup_wordings():
    c = _client()
    root = _confirm(c, _start(c, '特斯拉2025年各季度营收', engine='rule', sample=SAMPLE))
    facts = root['conclusion']['facts']
    assert len(facts) == 1 and len(facts[0]['refs']) == 4  # 一句逐季列出
    span = {'type': 'span', 'start': '2025Q1', 'end': '2025Q4'}
    for text, rng, basis, transform in [
            ('和上一季比呢', span, 'single', {'type': 'growth_rate', 'comparison': 'previous'}),
            ('比上年同季呢', span, 'single', {'type': 'growth_rate', 'comparison': 'yoy'}),
            ('滚动四季营收', span, 'ttm', None),
            ('第一季度呢', {'type': 'list', 'periods': ['2025Q1']}, 'single', None),
            ('最近一季', {'type': 'latest', 'count': 1}, 'single', None)]:
        r = _start(c, text, sample=SAMPLE, engine='rule', parent_run_id=root['run_id'])
        args = _arg(r)['args']
        assert (args['period']['range'], args['period']['basis'], args.get('transform')) == (rng, basis, transform), text
    for text, hint in [('总结刚才的发现', '总结'), ('去掉2023年', '不能去掉年份')]:
        r = _start(c, text, sample=SAMPLE, engine='rule', parent_run_id=root['run_id'])
        assert r['status'] == 'needs_clarification' and hint in r['understanding']['reason'], text


def test_quarter_input_replay():
    b,_,m = load_sample(SAMPLE)
    m = attach_pilot(SAMPLE,b,m)
    a = dict(company='TSLA',metric='revenue',year=2025,quarter='4',mode='level')
    rec = run_program({'steps':[dict(id='R1',op='quarter_series',args=a)]},Panel.from_blob(b,m),version='g1c-ops-v5')
    point = rec['results'][0]['output']['metrics'][0]['points'][0]
    assert point['value']['value']==24901000000
    assert replay_program(rec,b,m)['ok']
    alt = deepcopy(m)
    fy = next(f for f in alt['quarter_v1']['TSLA']['2025'] if f['field']=='revenue' and f['form']=='10-K')
    fy['value']='1'
    assert not replay_program(rec,b,alt)['ok']


def test_original_cache_resume_and_failures(tmp_path):
    from finance_lab.sources.edgar.client import EdgarClient
    from scripts.cache_filings import GM_REPORTS, sync

    calls = []
    def request(url, headers, timeout):
        calls.append(url)
        return (200, b'<html>original</html>') if url==GM_REPORTS[0] else (404, b'')
    client = EdgarClient(cache_dir=tmp_path/'cache', user_agent='test test@example.invalid',
                         transport=request, min_interval_s=0)
    root = tmp_path/'docs'
    assert [r['status'] for r in sync(client, root, GM_REPORTS)] == ['cached','failed']
    assert sync(client,root,GM_REPORTS[:1])[0]['status']=='cached'
    assert len(calls)==2


def test_quarter_claim_is_bound_to_its_period():
    from finance_lab.conclusion import build_catalog, verify_fact
    b,_,m = load_sample(SAMPLE)
    p = Panel.from_blob(b,attach_pilot(SAMPLE,b,m))
    args = dict(company='TSLA',metric='revenue',year=2025,quarter='4',mode='level')
    results = run_program({'steps':[dict(id='R1',op='quarter_series',args=args)]},p,version='g1c-ops-v5')['results']
    catalog = build_catalog(results,'USD')
    ref, entry = next(iter(catalog.items()))
    fact = dict(text=entry['label']+'为 '+entry['display']+'。',refs=[ref])
    assert verify_fact(fact,catalog,results,[])['ok']
    fact['text']=fact['text'].replace('第四季度','第一季度')
    assert not verify_fact(fact,catalog,results,[])['ok']
