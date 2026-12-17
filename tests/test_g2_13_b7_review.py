# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B7 跨市场研究与复算独立审阅（开发报告/B7_跨市场研究与复算独立审阅.md）13 项的自动断言。

跨市场用例用手写的小样本（四家公司、三种币种、来源记为 EDINET / OpenDART），不依赖本机才有的日韩样本，
也不联网、不调用模型。A 股季度用例用仓库内的 cn_1858ffc4。
"""
from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from finance_lab.ops import Panel, replay_program, run_program, validate_program

ROOT = Path(__file__).resolve().parents[1]
CUR = {'F': 'USD', 'GM': 'USD', '005380.KR': 'KRW', '7203.JP': 'JPY'}
HEAD = 'code,name,industry,year,sub_industry,revenue,cost_of_revenue,operating_profit,profit,parent_profit,assets,total_liabilities,total_equity,parent_equity'


def _mixed_blob() -> bytes:
    rows = [HEAD]
    for code, name, k in (('F', '福特汽车', 1), ('GM', '通用汽车', 2), ('005380.KR', '现代汽车', 1000), ('7203.JP', '丰田汽车', 100)):
        for y in (2022, 2023, 2024):
            rev = 100 * k * (y - 2020)
            rows.append(f'{code},{name},汽车整车（跨市场）,{y},,{rev},{rev * 7 // 10},{rev // 10},{rev // 20},{rev // 25},'
                        f'{rev * 2},{rev},{rev},{rev}')
    return ('\n'.join(rows) + '\n').encode()


MIXED_META = {'schema_version': 2, 'title': '跨市场·测试组合', 'source': '手写测试样例', 'unit': '原币', 'scope': '合并',
              'industry_version': 'test', 'as_of': '2024-12-31', 'kind': 'composite', 'currency': 'MIXED',
              'company_currency': CUR, 'market': 'xm', 'statement_template': 'general',
              'source_ids': ['edinet_api', 'opendart_api'],
              'fields': HEAD.split(',')[5:]}


def _panel() -> Panel:
    return Panel.from_blob(_mixed_blob(), MIXED_META)


def _prog(*steps):
    return {'steps': [{'id': f'R{i + 1}', 'op': op, 'args': a} for i, (op, a) in enumerate(steps)]}


DIFF = ('diff_results', {'base': {'ref': 'R1'}, 'target': {'ref': 'R2'}})


@pytest.fixture
def xm_sample(tmp_path, monkeypatch):
    """把手写跨市场样本登记为内置样本 xm_test（与真实 xm 样本同样经 samples.XM_ROOT 读取）。"""
    import finance_lab.samples as samples
    d = tmp_path / 'xm' / 'xm_test'
    d.mkdir(parents=True)
    (d / 'panel.csv').write_bytes(_mixed_blob())
    (d / 'panel.json').write_text(json.dumps(MIXED_META, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(samples, 'XM_ROOT', tmp_path / 'xm')
    assert 'xm_test' in samples.SAMPLES
    return 'xm_test'


# ---------------------------------------------------------------- P0 · 01 快速回答导出

def _quick_export(sample_key: str, question: str):
    import tempfile
    from finance_lab.samples import load_sample
    from finance_lab.storage import get_snapshot_coverage, import_snapshot
    from finance_lab.study_service import DuckDBStudyStore, StudyService
    blob, _, meta = load_sample(sample_key)
    db = Path(tempfile.mkdtemp()) / 'q.duckdb'
    sid = import_snapshot(db, blob, meta, sample_key=sample_key, owner_session=None)['snapshot_id']
    ctx = get_snapshot_coverage(db, sid, session_id='s1')
    svc = StudyService(DuckDBStudyStore(db))
    kw = dict(snapshot_id=sid, dataset_key=sample_key, context=ctx)
    plan = svc.parse_question('s1', **kw, question=question, mode='rule')
    done = svc.confirm_and_execute('s1', **kw, **{k: plan[k] for k in ('candidate_digest', 'operation_id', 'expected_revision')})
    return blob, svc.export_study('s1', study_id=done['study_id'], raw_csv_blob=blob, raw_metadata=meta)


def test_01_quick_export_of_restricted_sample_has_only_missing_inputs(xm_sample, tmp_path):
    from finance_lab.replay import verify_bundle
    blob, bundle = _quick_export(xm_sample, '现代汽车2024年营收是多少')
    pkg = bundle['manifest']['data_packaging']
    assert pkg['shareable'] is False and pkg['replay_status'] == 'missing_inputs'
    assert set(pkg['denied_sources']) == {'edinet_api', 'opendart_api'}
    with zipfile.ZipFile(io.BytesIO(bundle['zip_bytes'])) as z:
        names = set(z.namelist())
        need = json.loads(z.read('missing_inputs.json'))
        everything = b''.join(z.read(n) for n in names)
    # 不含样本、元数据、逐公司明细、溯源原值、报告或结果
    assert names == {'manifest.json', 'missing_inputs.json'}
    assert need['status'] == 'missing_inputs' and need['dataset_sha256'] == bundle['manifest']['dataset_sha256']
    assert '现代汽车'.encode() not in everything and b'400000' not in everything  # 2024 年营收原值
    p = tmp_path / 'b.zip'
    p.write_bytes(bundle['zip_bytes'])
    rep = verify_bundle(p)
    assert rep['ok'] is False and rep['replay_status'] == 'missing_inputs'  # 缺输入不能显示复算通过


def test_01_quick_export_of_allowed_sample_still_replays():
    _, bundle = _quick_export('us_sic3711', '福特汽车2024年营业收入是多少')
    pkg = bundle['manifest']['data_packaging']
    assert pkg['shareable'] is True and 'replay_status' not in pkg
    with zipfile.ZipFile(io.BytesIO(bundle['zip_bytes'])) as z:
        assert 'dataset.csv' in z.namelist() and 'missing_inputs.json' not in z.namelist()


# ---------------------------------------------------------------- P1 · 02 03 04 08 10 引用结果的口径

def test_02_cross_currency_diff_rejected_same_currency_and_ratio_pass():
    p = _panel()
    s = lambda c, m='revenue': ('series', {'company': c, 'metrics': [m], 'years': [2024]})  # noqa: E731
    errs = validate_program(_prog(s('GM'), s('7203.JP'), DIFF), p)
    assert [e['code'] for e in errs] == ['mixed_currency'] and errs[0]['step'] == 'R3'
    assert validate_program(_prog(s('GM'), s('F'), DIFF), p) == []  # 同币种金额
    rec = run_program(_prog(s('GM', 'net_margin'), s('7203.JP', 'net_margin'), DIFF), p)  # 比率可跨币种
    assert rec['results'][2]['output']['items'][0]['delta'] is not None


def test_03_diff_of_different_metrics_or_units_rejected():
    p = _cn()
    errs = validate_program(_prog(('cross_section', {'year': 2024, 'metric': 'revenue'}),
                                  ('cross_section', {'year': 2024, 'metric': 'gross_margin_pct'}), DIFF), p)
    assert [e['code'] for e in errs] == ['diff_mismatch'] and '金额与比例' in errs[0]['message']
    errs = validate_program(_prog(('cross_section', {'year': 2024, 'metric': 'net_margin'}),
                                  ('cross_section', {'year': 2024, 'metric': 'gross_margin_pct'}), DIFF), p)
    assert [e['code'] for e in errs] == ['diff_mismatch'] and '排名' in errs[0]['message']
    ok = _prog(('cross_section', {'year': 2023, 'metric': 'revenue'}), ('cross_section', {'year': 2024, 'metric': 'revenue'}), DIFF)
    assert validate_program(ok, p) == []


def _cn():
    from finance_lab.period_store import attach
    from finance_lab.samples import load_sample
    b, _, m = load_sample('cn_1858ffc4')
    return Panel.from_blob(b, attach('cn_1858ffc4', b, m))


def _q(basis, periods, **kw):
    return {'frequency': 'quarter', 'basis': basis, 'range': {'type': 'list', 'periods': periods}, **kw}


def test_04_quarter_diff_aligns_by_period_key_and_rejects_mixed_basis():
    p = _cn()
    ser = lambda basis, periods: ('series', {'company': '002594', 'metrics': ['revenue'], 'period': _q(basis, periods)})  # noqa: E731
    errs = validate_program(_prog(ser('single', ['2024Q2']), ser('ytd', ['2024Q2']), DIFF), p)
    assert [e['code'] for e in errs] == ['diff_mismatch'] and '单季' in errs[0]['message'] and '累计' in errs[0]['message']
    # 同一口径、同一年的多季逐期对齐，不会互相覆盖
    a = ('series', {'company': '002594', 'metrics': ['revenue', 'cost_of_revenue'], 'period': _q('single', ['2024Q2', '2024Q3'])})
    rec = run_program(_prog(a, ser('single', ['2024Q2', '2024Q3']), DIFF), p)
    items = rec['results'][2]['output']['items']
    assert len(items) == 2 and len({i['label'] for i in items}) == 2 and all(i['delta']['value'] == 0 for i in items)


def test_08_replay_detects_currency_tampering():
    from copy import deepcopy
    p = _panel()
    rec = run_program(_prog(('series', {'company': '7203.JP', 'metrics': ['revenue'], 'years': [2024]})), p)
    assert rec['results'][0]['currency'] == 'JPY' and rec['currencies'] == dict(sorted(CUR.items()))
    assert replay_program(rec, _mixed_blob(), MIXED_META)['ok']
    tagged = deepcopy(rec)
    tagged['results'][0]['currency'] = 'USD'
    rep = replay_program(tagged, _mixed_blob(), MIXED_META)
    assert not rep['ok'] and {(m.get('result_id'), m['field']) for m in rep['mismatches']} == {('R1', 'currency')}
    alt = deepcopy(MIXED_META)
    alt['company_currency'] = {**CUR, '7203.JP': 'USD'}
    rep = replay_program(rec, _mixed_blob(), alt)
    assert not rep['ok'] and any(m.get('company') == '7203.JP' for m in rep['mismatches'])


def test_10_peer_set_subset_with_one_currency_passes():
    p = _panel()
    cs = ('cross_section', {'peers': {'ref': 'R1'}, 'year': 2024, 'metric': 'revenue'})
    assert validate_program(_prog(('peer_set', {'codes': ['F', 'GM'], 'year': 2024}), cs), p) == []
    rec = run_program(_prog(('peer_set', {'codes': ['F', 'GM'], 'year': 2024}), cs), p)
    assert rec['results'][1]['currency'] == 'USD' and rec['results'][1]['output']['n'] == 2
    errs = validate_program(_prog(('peer_set', {'codes': ['F', '7203.JP'], 'year': 2024}), cs), p)
    assert [e['code'] for e in errs] == ['mixed_currency']
    # 目标公司也算在比较范围内
    errs = validate_program(_prog(('peer_set', {'codes': ['F', 'GM'], 'year': 2024}),
                                  ('cross_section', {'peers': {'ref': 'R1'}, 'year': 2024, 'metric': 'revenue',
                                                     'target': '005380.KR'})), p)
    assert [e['code'] for e in errs] == ['mixed_currency']


# ---------------------------------------------------------------- 07 截止日后期数不足

@pytest.mark.parametrize('day,keys', [('2017-01-01', []), ('2019-05-01', ['2019Q1'])])
def test_07_too_few_periods_after_cutoff(day, keys):
    p = _cn()
    period = lambda n: {'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': n}, 'as_of': day}  # noqa: E731
    out = run_program(_prog(('trend', {'company': '002594', 'metric': 'revenue', 'period': period(4)})), p)['results'][0]
    assert out['output']['keys'] == keys and out['output']['change'] is None and out['output']['change_rate_pct'] is None
    assert [s['code'] for s in out['signals']] == ['insufficient_periods']
    cs = run_program(_prog(('cross_section', {'metric': 'revenue', 'period': period(1)})), p)['results'][0]
    if keys:
        assert cs['output']['key'] == keys[0] and cs['output']['n'] == 0 and cs['output']['members'] == []
        assert [s['code'] for s in cs['signals']] == ['small_sample', 'high_missing']
    else:
        assert cs['output']['n'] == 0 and cs['output']['members'] == [] and cs['signals'][0]['code'] == 'insufficient_periods'
    from finance_lab.research import summarize_result
    assert summarize_result(out, '元') and summarize_result(cs, '元')  # 摘要不报错


def test_07_annual_trend_with_cutoff_before_any_report():
    p = _cn()
    out = run_program(_prog(('trend', {'company': '002594', 'metric': 'revenue',
                                       'period': {'frequency': 'annual', 'range': {'type': 'latest', 'count': 3},
                                                  'as_of': '2016-01-01'}})), p)['results'][0]
    assert out['output']['keys'] == [] and out['output']['change'] is None


# ---------------------------------------------------------------- 05 06 09 11 12 研究流程

def test_05_single_company_amount_in_mixed_sample_keeps_main_result(xm_sample):
    from tests.test_g1_research import _client, _confirm, _start
    c = _client()
    r = _confirm(c, _start(c, '现代汽车2024年营收是多少', sample=xm_sample, engine='rule'))
    assert r['status'] == 'done' and r['snapshot'].get('export_limited') is True
    assert all(x['op'] != 'cross_section' for x in r['results'])  # 跨币种的同业金额分布不补
    assert any('同业参照' in u and '币种不同' in u for u in r['unfinished'])
    assert r['results'][0]['currency'] == 'KRW'
    # 用户主动要求跨币种金额排名仍被拒绝
    assert _start(c, '丰田汽车和通用汽车 2024 年的营业收入对比', sample=xm_sample, engine='rule')['status'] == 'rejected'


def test_12_annual_restricted_sample_flags_export_limited(xm_sample):
    from tests.test_g1_research import _client, _confirm, _start
    c = _client()
    r = _confirm(c, _start(c, '现代汽车2024年净利率是多少', sample=xm_sample, engine='rule'))
    assert r['snapshot'].get('export_limited') is True
    z = c.get(f"/api/v1/research/{r['run_id']}/export.zip")
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        assert set(zf.namelist()) == {'manifest.json', 'missing_inputs.json'}
    ok = _start(c, '福特汽车2024年净利率是多少', sample='us_sic3711', engine='rule')
    assert not ok['snapshot'].get('export_limited')


def test_followup_after_cutoff_round_keeps_companies():
    """截止日追问（peer_set 名单）之后再问“哪家营收最高”：沿用名单，不报“没有确定公司”（B7 复验第 6 轮）。"""
    from tests.test_g1_research import _client, _confirm, _start
    c = _client()
    r = _confirm(c, _start(c, '福特和通用汽车 2020–2024 年的净利率', sample='us_sic3711', engine='rule'))
    r = _confirm(c, _start(c, '截至 2023 年 6 月 30 日，当时能看到哪些数据？', sample='us_sic3711', engine='rule',
                           parent_run_id=r['run_id']))
    nxt = _start(c, '哪家营收最高？', sample='us_sic3711', engine='rule', parent_run_id=r['run_id'])
    assert nxt['status'] == 'awaiting_confirmation'
    assert sorted(nxt['pending']['steps'][0]['args']['companies']) == ['F', 'GM']


def _plan(c, q, parent=None, sample='cn_1858ffc4'):
    from tests.test_g1_research import _start
    return _start(c, q, sample=sample, engine='rule', **({'parent_run_id': parent} if parent else {}))


def test_06_switch_to_annual_keeps_cutoff():
    from tests.test_g1_research import _client, _confirm
    c = _client()
    r1 = _confirm(c, _plan(c, '截至2023年6月30日，比亚迪最近四个季度营收'))
    nxt = _plan(c, '切回年度', r1['run_id'])
    assert nxt['pending']['steps'][0]['args']['period']['as_of'] == '2023-06-30'
    done = _confirm(c, nxt)
    pts = done['results'][0]['output']['metrics'][0]['points']
    assert pts[-1]['key'] == '2022' and all(str(p.get('filed') or '')[:10] <= '2023-06-30' for p in pts)


def test_09_listed_quarters_and_second_half():
    from tests.test_g1_research import _client
    c = _client()
    for q in ('比亚迪2024年第二季度和第三季度的营收分别是多少', '比亚迪2024年第二、三季度营收', '比亚迪2024年Q2、Q3营收'):
        r = _plan(c, q)
        assert r['pending']['steps'][0]['args']['period']['range']['periods'] == ['2024Q2', '2024Q3'], q
    r = _plan(c, '比亚迪2024年第二季度和2023年第三季度营收')  # 重复写年份
    assert r['pending']['steps'][0]['args']['period']['range']['periods'] == ['2023Q3', '2024Q2']
    for q in ('比亚迪2024年前三季度累计营收', '比亚迪2024年前三季度营收'):  # 前三季度＝截至第三季度累计，不是最近三季
        p = _plan(c, q)['pending']['steps'][0]['args']['period']
        assert p['range'] == {'type': 'list', 'periods': ['2024Q3']} and p['basis'] == 'ytd', q
    r = _plan(c, '比亚迪2024年上半年和下半年的收入分别是多少')
    assert r['status'] == 'needs_clarification' and '第三、第四季度' in r['understanding']['reason']


def test_11_paired_clauses_bind_own_metrics():
    from tests.test_g1_research import _client
    c = _client()
    r = _plan(c, '比亚迪2024年上半年累计营收和第二季度净利润分别是多少')
    steps = [s['args'] for s in r['pending']['steps']]
    assert [(s['metrics'], s['period']['basis']) for s in steps] == [(['revenue'], 'ytd'), (['profit'], 'single')]
    r = _plan(c, '比亚迪2024年上半年累计和第二季度单季营收分别是多少')  # 原用例：同一指标同时问累计和单季
    steps = [s['args'] for s in r['pending']['steps']]
    assert [(s['metrics'], s['period']['basis']) for s in steps] == [(['revenue'], 'ytd'), (['revenue'], 'single')]


# ---------------------------------------------------------------- P2 · 13 仓库分发范围

def test_13_git_does_not_track_samples_from_unconfirmed_sources():
    """仓库只分发转发授权已确认（allowed / restricted）的来源；日韩与跨市场样本只在本机构建。"""
    from finance_lab.research_store import period_permissions
    try:
        out = subprocess.run(['git', 'ls-files', '--cached', 'samples'], cwd=ROOT, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip('不在 git 仓库中')
    staged_deleted = subprocess.run(['git', 'diff', '--cached', '--name-only', '--diff-filter=D'], cwd=ROOT,
                                    capture_output=True, text=True).stdout.split()
    tracked = set(out.stdout.split()) - set(staged_deleted)
    bad = []
    for f in sorted(tracked):
        if not f.endswith('panel.json'):
            continue
        meta = json.loads((ROOT / f).read_text(encoding='utf-8'))
        if period_permissions({'source_ids': meta.get('source_ids') or []}):
            bad.append(f)
    assert bad == []
    assert not [f for f in tracked if f.startswith(('samples/jp/', 'samples/kr/', 'samples/xm/', 'samples/periods/jp_',
                                                    'samples/periods/kr_'))]
