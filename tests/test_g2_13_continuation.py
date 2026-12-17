# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-13 A6：连续研究与综合总结。

验收路径：比较茅台和五粮液盈利能力 → 去掉 2021 年 → 看看现金流 → 总结刚才的发现。
检查年份继承、旧分支可回看、跨轮引用可核对、跨会话拒绝，以及只改一个条件时写明哪些沿用、哪些已变。
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.continuation import excluded_years, is_summary, verify_sources
from finance_lab.content_report import render_report
from finance_lab.research_store import verify_research_bundle

ROOT = '/api/v1/research'
PATH = ['比较茅台和五粮液盈利能力', '去掉 2021 年', '看看现金流', '总结刚才的发现']


def _start(c, question, parent=None):
    r = c.post(ROOT + '/start', json={'sample': 'c15', 'question': question, 'engine': 'rule', 'mode': 'auto',
                                      'parent_run_id': parent})
    return r


@pytest.fixture(scope='module')
def chain(tmp_path_factory):
    app = create_app(tmp_path_factory.mktemp('a6') / 'a6.duckdb')
    with TestClient(app) as c:
        recs, parent = [], None
        for q in PATH:
            r = _start(c, q, parent)
            assert r.status_code == 200, r.text
            recs.append(r.json())
            parent = recs[-1]['run_id']
        yield app, c, recs


def _years(step):
    return step['args']['years']


def test_question_patterns() -> None:
    assert excluded_years('去掉 2021 年') == [2021]
    assert excluded_years('剔除2021和2022年再看') == [2021, 2022]
    assert excluded_years('看看 2021 年') == []
    assert is_summary('总结刚才的发现') and is_summary('帮我汇总一下前面的结论')
    assert not is_summary('总结 2024 年的毛利率')  # 带年份的是新问题，不是总结研究链


def test_years_are_excluded_inherited_and_changes_stated(chain) -> None:
    _, _, (root, drop, cash, summary) = chain
    root_years = sorted({y for s in root['steps'] for y in _years(s)})
    assert 2021 in root_years
    # 去掉 2021 年：重算上一轮的指标，年份为原范围去掉 2021
    assert [_years(s) for s in drop['steps']] == [[y for y in root_years if y != 2021]]
    ch = {x['key']: x for x in drop['continuation']['changes']}
    assert ch['years']['status'] == 'changed' and ch['years']['before'] == '2021–2024 年' and ch['years']['after'] == '2022–2024 年'
    assert ch['companies']['status'] == 'kept' and ch['metrics']['status'] == 'kept'
    # 看看现金流：沿用去掉 2021 后的年份与公司，只换指标
    assert cash['steps'][0]['args']['metrics'] == ['operating_cash_flow'] and _years(cash['steps'][0]) == [2022, 2023, 2024]
    ch = {x['key']: x for x in cash['continuation']['changes']}
    assert ch['years']['status'] == 'kept' and ch['companies']['status'] == 'kept' and ch['metrics']['status'] == 'switched'
    assert summary['continuation']['chain'] == [root['run_id'], drop['run_id'], cash['run_id']]


def test_summary_cites_earlier_rounds_and_marks_history(chain) -> None:
    _, _, (root, drop, cash, summary) = chain
    cont = summary['continuation']
    assert cont['kind'] == 'summary' and summary['status'] == 'done'
    assert [s['args']['metrics'] for s in summary['steps']] == [['roa'], ['operating_cash_flow']]
    src = {s['result_id']: s for s in cont['sources']}
    assert src['R1']['same_as']['run_id'] == drop['run_id'] and src['R1']['same_as']['round'] == 2
    assert src['R2']['same_as']['run_id'] == cash['run_id'] and src['R2']['same_as']['round'] == 3
    assert all(s['matches'] for s in cont['sources'])
    # 被引用的那一轮的结果摘要哈希与总结的结果逐项一致
    by_run = {r['run_id']: r for r in (root, drop, cash)}
    for s in cont['sources']:
        old = next(r for r in by_run[s['same_as']['run_id']]['results'] if r['result_id'] == s['same_as']['result_id'])
        assert old['digest'] == s['digest']
    assert [h['run_id'] for h in cont['history']] == [root['run_id']] and '年份' in cont['history'][0]['reason']
    # 总结按指标分节，开头直接回答“谁更高”
    items = summary['conclusion']['blocks']['items']
    assert [b['title'] for b in items if b['type'] == 'section'] == ['总资产收益率（ROA）', '经营活动现金流净额']
    lead = next(b for b in items if b['type'] == 'answer')
    assert '每年都是贵州茅台更高' in lead['text']
    assert not summary['conclusion'].get('dropped')


def test_old_branch_stays_viewable(chain) -> None:
    _, c, (root, *_rest) = chain
    again = c.get(f'{ROOT}/{root["run_id"]}').json()
    assert again['results'] == root['results'] and again.get('continuation') is None
    assert any(2021 in _years(s) for s in again['steps'])  # 条件改变前的结果仍可回看


def test_bundles_verify_and_report_matches_page(chain) -> None:
    _, c, recs = chain
    for rec in recs:
        z = c.get(f'{ROOT}/{rec["run_id"]}/export.zip')
        assert z.status_code == 200
        assert verify_research_bundle(z.content)['ok'], rec['question']
    summary = recs[-1]
    md = c.get(f'{ROOT}/{summary["run_id"]}/report.md').text
    assert '总结研究链（共 3 轮）' in md and f'同第 2 轮研究 `{recs[1]["run_id"]}` 的 R1（复算一致）' in md
    assert f'第 1 轮研究 `{recs[0]["run_id"]}`：条件已改变（年份），只作历史记录' in md
    md2 = c.get(f'{ROOT}/{recs[1]["run_id"]}/report.md').text
    assert '已改年份：2021–2024 年 → 2022–2024 年' in md2


def test_tampered_cross_round_reference_is_detected(chain) -> None:
    _, c, recs = chain
    summary = recs[-1]
    rec = copy.deepcopy(summary)
    rec['continuation']['sources'][0]['digest'] = '0' * 64
    assert verify_sources(rec)
    z = c.get(f'{ROOT}/{summary["run_id"]}/export.zip').content
    with zipfile.ZipFile(io.BytesIO(z)) as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    body = json.loads(files['research.json'])
    body['continuation']['sources'][0]['digest'] = '0' * 64
    files['research.json'] = json.dumps(body, ensure_ascii=False, indent=1).encode()
    files['report.md'] = render_report(body).encode()
    man = json.loads(files['manifest.json'])
    for f in man.get('files') or []:
        if f.get('path') in files:
            f['sha256'] = hashlib.sha256(files[f['path']]).hexdigest()
    files['manifest.json'] = json.dumps(man, ensure_ascii=False, indent=1).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for n, b in files.items():
            zf.writestr(n, b)
    rep = verify_research_bundle(buf.getvalue())
    assert not rep['ok']
    assert any(m.get('field') in ('continuation', 'record_digest') for m in rep['mismatches'])


def test_other_session_cannot_continue_or_cite(chain) -> None:
    app, _, recs = chain
    with TestClient(app) as other:  # 新客户端没有原会话的 cookie
        r = _start(other, '总结刚才的发现', recs[-1]['run_id'])
        assert r.status_code in (403, 404), r.text
        assert other.get(f'{ROOT}/{recs[0]["run_id"]}').status_code in (403, 404)


def test_cannot_drop_a_year_the_parent_never_had(chain) -> None:
    _, c, recs = chain
    r = _start(c, '去掉 2019 年', recs[1]['run_id'])
    assert r.status_code >= 400 and '2019' in r.text
