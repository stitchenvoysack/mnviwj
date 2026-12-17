# free signals: https://194-242-56-10.sslip.io/m/gh
"""Runs only in an exported tree. All persisted history is synthetic or from C15."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
if ROOT.name not in ('before', 'candidate') or ROOT != Path.cwd() or (ROOT / '.git').exists():
    raise SystemExit('请通过 scripts/g6_freeze.py 运行')

from fastapi.testclient import TestClient
from finance_lab import api, question_log, research_store
from finance_lab.samples import BUILTIN_SAMPLES
from tests.test_g5_4_update import _csv, _meta, _record

DB = ROOT / 'data/fixture.duckdb'
STATE = ROOT / 'data/fixture.json'
PANEL = ROOT / 'samples/g65_update/panel.csv'
KEY = 'g65_update'
NEW = ROOT.name == 'candidate'
RANK = '2023年山西汾酒的资产负债率从高到低在同业中排第几'
CASES = [
    [RANK, '换成2024年，按降序'],
    ['2024年山西汾酒的毛利率是多少'],
    ['2024年贵州茅台的销售净利率是多少'],
    ['2024年五粮液的毛利率在同业中排第几'],
    ['2023年洋河股份的资产负债率是多少'],
    ['2024年泸州老窖的毛利率是多少'],
    ['2024年古井贡酒的销售净利率是多少'],
    ['2023年口子窖的毛利率是多少'],
    ['2024年迎驾贡酒的资产负债率是多少'],
    ['2023年贵州茅台的毛利率在同业中排第几'],
    ['2024年五粮液的资产负债率从高到低在同业中排第几',
     '换成2023年', '换成2022年', '换成2021年', '按升序', '换成2022年',
     '换成2023年', '换成2024年', '按降序'],
]


def post(client, endpoint, **body):
    response = client.post('/api/v1/' + endpoint, json=body)
    response.raise_for_status()
    return response.json()


def app(db):
    BUILTIN_SAMPLES[KEY] = ('公司 X 毛利率更新（模拟）', PANEL, '测试行业')
    if not any(x['key'] == KEY for x in api._SAMPLE_CATALOG):
        api._SAMPLE_CATALOG.append(dict(key=KEY, title='公司 X 毛利率更新（模拟）', description='合成数据'))
    return api.create_app(db)


def seed_update(session):
    # Keep the old result intact. The local catalogue holds the revised panel.
    PANEL.parent.mkdir()
    meta = {**_meta(), 'schema_version': '2.0', 'source': '本地更新验收', 'unit': '元', 'scope': '合并',
            'kind': 'akshare_em', 'industry_version': 'test-v1', 'as_of': '2026-12-20',
            'columns': {'revenue': 'OPERATE_INCOME', 'cost_of_revenue': 'OPERATE_COST', 'assets': 'TOTAL_ASSETS'}}
    PANEL.write_bytes(_csv(True, True))
    PANEL.with_suffix('.json').write_text(json.dumps({**meta, 'periods': _meta(True, True)['periods']}))
    original = _record(_csv(), meta)
    original.update(sample=KEY, snapshot=research_store.ensure_snapshot(_csv(), meta))
    research_store.ResearchStore(DB).save(session, original)
    rid = original['run_id']
    qid = question_log.submit(DB, session, mode='research', question=original['question'], sample=KEY, engine='rule')
    question_log.update(DB, qid, status='done', run_id=rid)
    if NEW:
        from finance_lab.research_directory import ResearchDirectory
        ResearchDirectory(DB).record(session, kind='research', question=original['question'], sample=KEY,
                                     title='公司 X · 毛利率', status='done', run_id=rid, request_id='run:' + rid)
    return rid


def result_hash(ex):
    result = dict(ex['result'])
    result.pop('view_stats', None)  # confirmation-only presentation cache
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()


def seed():
    DB.parent.mkdir(exist_ok=True)
    if DB.exists():
        raise ValueError('拒绝覆盖已有数据库')
    session = 'web_' + uuid.uuid4().hex[:16]
    state = dict(session=session, studies=[])
    hashes = []
    with TestClient(app(DB)) as c:
        c.cookies.set(api.SESSION_COOKIE_NAME, session)
        for i, questions in enumerate(CASES):
            post(c, 'workspace/reset', sample='c15')
            links = {}
            ids = []
            for q in questions:
                parsed = post(c, 'parse', sample='c15', question=q, mode='rule', **links)
                if not parsed.get('candidate_digest'):
                    raise ValueError((q, str(parsed.get('candidate'))[:250]))
                fields = {k: parsed[k] for k in ('study_id','candidate_digest','operation_id','expected_revision')}
                got = post(c, 'confirm', sample='c15', **fields)
                ex = got['execution']
                hashes.append(result_hash(ex))
                ids.append(ex['e1']['result_id'])
                links = {'study_id': got['study_id']}
                if NEW:
                    links.update(project_id=got['project_id'], parent_entry_id=got['entry_id'])
                if i == 0:
                    group = ex['result']['groups'][0]
                    assert group['n'] == 36 and group['rank'] == 13, (q, group['rank'])
            state['studies'].append(dict(**links, ids=ids))
            print(ROOT.name, i+1, q, flush=True)
        # A labelled failure belongs to the last study and must not replace its head.
        question = '换成下一年度'
        qid = question_log.submit(DB, session, mode='quick', question=question, sample='c15', engine='rule',
                                  study_id=links['study_id'])
        question_log.update(DB, qid, status='failed', detail='模拟失败：读取超时')
        if NEW:
            from finance_lab.research_directory import ResearchDirectory
            ResearchDirectory(DB).record(session, kind='quick', question=question, title='', sample='c15',
                                         status='failed', question_id=qid, request_id='question:'+qid, **links)
        state['original'] = seed_update(session)
    STATE.write_text(json.dumps(state))
    (ROOT/'scenario.json').write_text(json.dumps(dict(questions=CASES, failure=question,
        update='公司 X 毛利率', result_hashes=hashes, studies=12, ranking=[13,36], mode='rule'), ensure_ascii=False, indent=2))


def check():
    state = json.loads(STATE.read_text())
    session = state['session']
    actual = []
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp)/'check.duckdb'
        shutil.copyfile(DB, db)
        research_store.SNAPSHOT_ROOT = Path(tmp)/'snapshots'
        shutil.copytree(ROOT/'data/snapshots', research_store.SNAPSHOT_ROOT)
        with TestClient(app(db)) as c:
            c.cookies.set(api.SESSION_COOKIE_NAME, session)
            assert c.get('/').status_code == 200
            rows = question_log.list_questions(db, session)
            assert len(rows) == 22 and sum(r['status']=='failed' for r in rows)==1
            assert sum(r['status']=='done' for r in rows)==21
            assert c.get('/api/v1/research/'+state['original']).status_code == 200
            assert len(set(s['study_id'] for s in state['studies']))==11
            if NEW:
                from finance_lab.research_directory import ResearchDirectory
                directory = ResearchDirectory(db)
                assert directory.list(session)['total']==12, directory.list(session)['total']
            for s, qs in zip(state['studies'], CASES, strict=True):
                ws = c.get('/api/v1/workspace', params={'sample':'c15','study_id':s['study_id']}).json()
                assert len(s['ids'])==len(qs) and ws['last_result_id']==s['ids'][-1]
                assert [ex['e1']['result_id'] for ex in ws['executions']] == s['ids']
                actual.extend(result_hash(ex) for ex in ws['executions'])
                if NEW:
                    p = directory.get(session, s['project_id'])
                    assert p['project']['head_entry_id']==s['parent_entry_id']
            assert actual == json.loads((ROOT/'scenario.json').read_text())['result_hashes']
            u = post(c, 'research/'+state['original']+'/update', expected_revision=0)
            cmp = u['update_comparison']
            assert cmp['latest']['delta']['fraction']=='-3/1'
            assert cmp['adjustments'][0]['delta']['fraction']=='-2/1'
            z = c.get('/api/v1/research/'+u['run_id']+'/export.zip')
            assert research_store.verify_research_bundle(z.content)['ok']
    print(ROOT.name, '12 份研究与更新复算通过')


if __name__ == '__main__':
    {'seed':seed, 'check':check}[sys.argv[1]]()
