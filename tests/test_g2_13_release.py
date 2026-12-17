# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B5-4 / B6-3 / B6-4, no network or API key."""
import io
import json
import zipfile

import pytest

from finance_lab import period_store as store
from finance_lab.ops.panel import Panel
from finance_lab.period_values import QuarterBook
from finance_lab.research_store import verify_research_bundle, period_permissions
from finance_lab.samples import load_sample
from finance_lab.sources.cn.originals import build, extract, ROOT
from scripts.period_release_drill import SAMPLE, PERIOD, drill
from tests.test_g1_research import FakeModel, LLMServiceError, _client, _confirm, _start

QUESTION = '比亚迪2024年第二季度营收'


def test_release(tmp_path):
    result = drill(tmp_path)
    assert result['old'] == result['rolled_back_to'] != result['new']
    assert result['rankings']['002594'][0] == 1
    f = tmp_path/SAMPLE/'versions'/result['new']/'reconciliation.json'
    f.write_text('{}')
    with pytest.raises(ValueError, match='对账证据'):
        store.switch(SAMPLE, result['new'], root=tmp_path)
    assert store.current_version(SAMPLE, tmp_path).name == result['old']


def test_offline_cn():
    c = _client()
    def run(q, parent=None):
        r = _start(c, q, sample=SAMPLE, engine='rule', parent_run_id=parent)
        return _confirm(c,r) if r['status']=='awaiting_confirmation' else r
    r = run('比亚迪2025年上半年累计收入和第二季度收入分别是多少')
    assert [x['output']['metrics'][0]['points'][0]['value']['value'] for x in r['results']] == [371280948000,200920500000]
    assert run('切回年报后排名变了吗',r['run_id'])['status']=='needs_clarification'
    a = run(QUESTION)
    rank = run('切回年报后排名变了吗', a['run_id'])
    assert [s['op'] for s in rank['steps']] == ['cross_section']*2
    assert rank['steps'][1]['args']['year']==2024
    assert run('经营现金流跟得上利润吗', a['run_id'])['steps'][0]['args']['metrics']==['operating_cash_flow','profit']
    assert run('截至2024年10月31日',a['run_id'])['steps'][0]['args']['period']['as_of']=='2024-10-31'
    for variant in ('share','audit'):
        payload = c.get(f"/api/v1/research/{r['run_id']}/export.zip?variant={variant}").content
        assert verify_research_bundle(payload)['ok']


def test_cn_planner_and_outage():
    step = dict(op='series', args=dict(company='002594', metrics=['revenue'],period=PERIOD),
                reason='二季度营收', sub_question='Q1')
    plan = dict(status='plan',intent='季度',sub_questions=[dict(id='Q1',text=QUESTION)],steps=[step])
    fake = FakeModel([plan])
    c = _client(fake)
    r = _start(c,QUESTION,sample=SAMPLE)
    assert r['understanding']['source']=='model' and _confirm(c,r)['status']=='done'
    assert '002594' in fake.payloads[0][1]['quarters']['companies']
    c = _client(FakeModel([LLMServiceError('timeout','模型服务超时')]))
    r = _start(c,QUESTION,sample=SAMPLE)
    assert r['status']=='failed' and not r['pending'] and r['understanding']['source']=='model'


def test_unregistered_row_cannot_be_whitelisted():
    b,_,m = load_sample(SAMPLE)
    q = store.verify(SAMPLE,b,m)
    q['companies']['002594']['2024'][0]['source']='unverified'
    q['manifest']['sources'].append(dict(id='unverified',redistribution='allowed'))
    assert period_permissions({'quarter_v2':q}) == ['unregistered']


def test_report_table():
    text = """=== PAGE 3 ===
    分季度主要财务数据 单位：元 第一季度 第二季度 第三季度 第四季度
    营业收入 1,000 2,000 3,000 4,000
    归属于上市公司股东的净利润 1,100 -1,200 1,300 1,400
    扣除非经常性损益 1,000 2,000 3,000 4,000
    经营活动产生的现金流量净额 1,000 2,000 3,000 4,000"""
    page, table = extract(text)
    assert page==3 and table['parent_profit'][1]==-1200
    with pytest.raises(ValueError):
        extract(text.replace('单位：元','单位：万元'))


@pytest.mark.skipif(not (ROOT/'data/raw/d2_annual_reports/600519_2024.pdf').exists(),reason='本地授权原文未安装')
def test_c15_cutoff_and_export(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'PERIOD_ROOT',tmp_path)
    vid,totals,gaps = build(root=tmp_path,activate=True)
    assert totals['single_computable']==180 and totals['ttm_computable']==102 and len(gaps)==3
    b,_,m=load_sample('c15')
    panel=Panel.from_blob(b,store.attach('c15_periods',b,m,root=tmp_path))
    assert QuarterBook(panel,'600519','2025-04-02').window('revenue',2024,2,'single').value is None
    from fractions import Fraction
    assert QuarterBook(panel,'600519','2025-04-03').window('revenue',2024,2,'ytd').value==Fraction('81930977667.75')
    import finance_lab.samples as samples
    monkeypatch.setitem(samples.BUILTIN_SAMPLES,'c15_periods',samples.BUILTIN_SAMPLES['c15'])
    monkeypatch.setattr(samples,'ROOT',tmp_path)
    c=_client()
    r=_confirm(c,_start(c,'贵州茅台2024年各季度营收',sample='c15_periods',engine='rule'))
    assert r['snapshot']['export_limited']
    for variant in ('share','audit'):
        z=c.get(f"/api/v1/research/{r['run_id']}/export.zip?variant={variant}").content
        assert verify_research_bundle(z)['replay_status']=='missing_inputs'
        with zipfile.ZipFile(io.BytesIO(z)) as f:
            assert set(f.namelist())=={'manifest.json','missing_inputs.json'}
            assert len(json.loads(f.read('missing_inputs.json'))['locators'])==16


def test_old_url_and_zip_survive_switch(tmp_path, monkeypatch):
    import shutil
    old = store.current_version(SAMPLE)
    shutil.copytree(old.parent.parent, tmp_path/SAMPLE)
    monkeypatch.setattr(store, 'PERIOD_ROOT', tmp_path)
    c = _client()
    def research():
        return _confirm(c, _start(c, QUESTION, sample=SAMPLE, engine='rule'))
    first = research()
    url = '/api/v1/research/' + first['run_id']
    bundle = c.get(url+'/export.zip').content
    info = drill(tmp_path)
    store.switch(SAMPLE,info['new'])
    second = research()
    assert first['results'] != second['results']
    assert c.get(url).json()['results'] == first['results']
    assert c.get(url+'/export.zip').content == bundle
    new = c.get('/api/v1/research/'+second['run_id']+'/export.zip').content
    store.switch(SAMPLE,old.name)
    assert verify_research_bundle(bundle)['ok'] and verify_research_bundle(new)['ok']
    assert c.get('/api/v1/research/'+second['run_id']).json()['results']==second['results']
