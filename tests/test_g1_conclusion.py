# free signals: https://194-242-56-10.sslip.io/m/gh
"""G1-E 结论层：事实逐条核对、注入拦截、解读约束、模型改写重试、导出复核。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from finance_lab.conclusion import (
    build_catalog,
    extract_numbers,
    reverify_conclusion,
    verify_fact,
    verify_interpretation,
    verify_plain,
    write_conclusion,
)
from finance_lab.ops import Panel, run_program
from finance_lab.research import company_names
from finance_lab.samples import load_sample

C15 = '酒、饮料和精制茶制造业'


@pytest.fixture(scope='module')
def ctx():
    blob = load_sample('c15')[0]
    panel = Panel.from_blob(blob)
    prog = {'steps': [
        {'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['gross_margin_pct', 'revenue'], 'years': [2022, 2023, 2024]}},
        {'id': 'R2', 'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'target': '600519'}},
        {'id': 'R3', 'op': 'trend', 'args': {'company': '600519', 'metric': 'revenue', 'start_year': 2022, 'end_year': 2024}},
    ]}
    res = run_program(prog, panel)['results']
    names = company_names(panel)
    cat = build_catalog(res, 'CNY')
    return {'results': res, 'names': names, 'cat': cat, 'panel': panel, 'blob': blob}


def _disp(ctx, ref):
    return ctx['cat'][ref]['display']


def test_catalog_has_citable_values(ctx) -> None:
    cat = ctx['cat']
    assert 'R2:target.value' in cat and 'R2:stats.median' in cat and 'R3:change' in cat
    assert cat['R3:change']['kind'] == 'change'
    assert cat['R1:metrics[1].points[2].value']['display'].endswith('亿元')


def test_number_extraction() -> None:
    nums = extract_numbers('2024 年毛利率为 91.93%，营收 1,708.99 亿元，排第 3 位，较上年下降 0.03 个百分点，R2 显示')
    raw = [n['raw'] for n in nums]
    assert not any(r.startswith('2024') for r in raw)  # 年份不算
    assert any(n['value'] == pytest.approx(1708.99e8) for n in nums)
    assert all('R2' not in r for r in raw)


def test_valid_fact_passes(ctx) -> None:
    v, m = _disp(ctx, 'R2:target.value'), _disp(ctx, 'R2:stats.median')
    fact = {'text': f'贵州茅台 2024 年 ROE 为 {v}，高于同业中位数 {m}。', 'refs': ['R2:target.value', 'R2:stats.median'],
            'compare': {'left': 'R2:target.value', 'right': 'R2:stats.median'}}
    assert verify_fact(fact, ctx['cat'], ctx['results'], ctx['names']) == {'ok': True, 'errors': [], 'numbers_checked': 2}


@pytest.mark.parametrize(
    ('case', 'needle'),
    [
        ('wrong_number', '对不上'),
        ('reversed_direction', '比较措辞'),
        ('missing_compare', '没有给出 compare'),
        ('bad_ref', '引用不存在'),
        ('no_refs', '至少一个'),
        ('wrong_company', '不在所引用的结果中'),
        ('causal', '禁止措辞'),
        ('forecast', '禁止措辞'),
        ('advice', '禁止措辞'),
        ('reversed_change', '变化措辞'),
        ('made_up_sum', '对不上'),
    ],
)
def test_injected_errors_are_blocked(ctx, case: str, needle: str) -> None:
    v, m = _disp(ctx, 'R2:target.value'), _disp(ctx, 'R2:stats.median')
    refs = ['R2:target.value', 'R2:stats.median']
    cmp_ = {'left': 'R2:target.value', 'right': 'R2:stats.median'}
    base = {'refs': refs, 'compare': cmp_}
    facts = {
        'wrong_number': {**base, 'text': f'贵州茅台 2024 年 ROE 为 12.34%，高于同业中位数 {m}。'},
        'reversed_direction': {**base, 'text': f'贵州茅台 2024 年 ROE 为 {v}，低于同业中位数 {m}。'},
        'missing_compare': {'refs': refs, 'text': f'贵州茅台 2024 年 ROE 为 {v}，高于同业中位数 {m}。'},
        'bad_ref': {'refs': ['R9:target.value'], 'text': f'贵州茅台 ROE 为 {v}。'},
        'no_refs': {'refs': [], 'text': '贵州茅台盈利能力很强。'},
        'wrong_company': {**base, 'text': f'五粮液 2024 年 ROE 为 {v}，高于同业中位数 {m}。'},
        'causal': {**base, 'text': f'因为品牌强，所以贵州茅台 ROE 为 {v}，高于中位数 {m}。'},
        'forecast': {**base, 'text': f'贵州茅台 ROE 为 {v}，预计明年仍将高于中位数 {m}。'},
        'advice': {**base, 'text': f'贵州茅台 ROE 为 {v}，高于中位数 {m}，值得投资。'},
        'reversed_change': {'refs': ['R3:change'], 'text': f'贵州茅台营收 2022→2024 年下降 {_disp(ctx, "R3:change")}。'},
        'made_up_sum': {'refs': ['R3:start', 'R3:end'], 'text': '贵州茅台两年营收合计 9,999.99 亿元。'},
    }
    chk = verify_fact(facts[case], ctx['cat'], ctx['results'], ctx['names'])
    assert chk['ok'] is False
    assert any(needle in e for e in chk['errors']), chk['errors']


def test_interpretation_rules(ctx) -> None:
    v, m = _disp(ctx, 'R2:target.value'), _disp(ctx, 'R2:stats.median')
    ok_facts = {'F1': {'id': 'F1', 'text': '…', 'refs': ['R2:target.value', 'R2:stats.median']}}
    good = {'text': '贵州茅台的 ROE 处于同业上游。', 'based_on': ['F1']}
    assert verify_interpretation(good, ok_facts, ctx['cat'])['ok']
    assert not verify_interpretation({'text': '处于上游。', 'based_on': []}, ok_facts, ctx['cat'])['ok']
    assert not verify_interpretation({'text': '处于上游。', 'based_on': ['F9']}, ok_facts, ctx['cat'])['ok']
    assert not verify_interpretation({'text': '盈利能力一定会继续领先。', 'based_on': ['F1']}, ok_facts, ctx['cat'])['ok']
    assert not verify_interpretation({'text': 'ROE 比中位数高出 99.99 个百分点。', 'based_on': ['F1']}, ok_facts, ctx['cat'])['ok']
    assert verify_interpretation({'text': f'ROE {v} 明显高于中位数 {m}。', 'based_on': ['F1']}, ok_facts, ctx['cat'])['ok']


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.payloads = []

    def complete_json(self, system, payload, *, prompt_version, timeout_s=None):
        self.payloads.append(json.loads(json.dumps(payload, ensure_ascii=False, default=str)))
        return {'parsed': self.responses.pop(0), 'meta': {'model': 'fake', 'latency_ms': 1, 'raw_text': '{}'}}


def _record(ctx):
    return {'question': '茅台 ROE 怎么样', 'sub_questions': [{'id': 'Q1', 'text': '同业位置'}], 'results': ctx['results'],
            'currency': 'CNY', 'limitations': []}


def test_writer_rewrites_then_drops(ctx) -> None:
    v, m = _disp(ctx, 'R2:target.value'), _disp(ctx, 'R2:stats.median')
    good = {'id': 'F1', 'text': f'贵州茅台 2024 年 ROE 为 {v}，高于同业中位数 {m}。', 'refs': ['R2:target.value', 'R2:stats.median'],
            'compare': {'left': 'R2:target.value', 'right': 'R2:stats.median'}}
    bad = {'id': 'F2', 'text': '贵州茅台 ROE 为 55.55%。', 'refs': ['R2:target.value']}
    interp_bad = {'id': 'I2', 'text': '基于错误事实。', 'based_on': ['F2']}
    interp_ok = {'id': 'I1', 'text': '茅台 ROE 处于同业上游。', 'based_on': ['F1']}
    client = _FakeClient([
        {'facts': [good, bad], 'interpretations': [interp_ok, interp_bad], 'answers': [{'sub_question': 'Q1', 'facts': ['F1', 'F2'], 'interpretations': ['I1', 'I2']}]},
        {'facts': [bad], 'interpretations': [interp_bad]},
        {'text': '茅台 ROE 处于同业上游。', 'based_on': ['I1']},  # 总述缺失，单独写一次
    ])
    out = write_conclusion(_record(ctx), client, ctx['names'])
    assert out['source'] == 'model' and out['takeaway'] == {'text': '茅台 ROE 处于同业上游。', 'based_on': ['I1']}
    assert len(out['attempts']) == 2  # 首次 + 1 次改写（G2-13 A4 起最多改写一次）
    assert client.payloads[1]['rejected'][0]['id'] == 'F2'
    assert [f['id'] for f in client.payloads[1]['accepted']['facts']] == ['F1']  # 已通过的条目只作上下文
    assert [f['id'] for f in out['facts']] == ['F1'] and [i['id'] for i in out['interpretations']] == ['I1']
    assert {d['id'] for d in out['dropped']} == {'F2', 'I2'}  # 改写轮里 I2 仍依据被拒的 F2
    assert out['answers'] == [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': ['I1']}]
    assert out['facts'][0]['values'] == {'R2:target.value': v, 'R2:stats.median': m}


def test_writer_falls_back_to_rule_without_model(ctx) -> None:
    out = write_conclusion(_record(ctx), None, ctx['names'])
    assert out['source'] == 'rule' and out['facts']
    assert reverify_conclusion(out, _record(ctx), ctx['names']) == []
    assert any(i['based_on'] for i in out['interpretations'])


def test_research_bundle_reverifies_conclusion(tmp_path: Path) -> None:
    import tempfile

    from fastapi.testclient import TestClient

    from finance_lab.api import create_app
    from finance_lab.research_store import verify_research_bundle

    c = TestClient(create_app(Path(tempfile.mkdtemp()) / 'c.duckdb'))
    rec = c.post('/api/v1/research/start', json={'sample': 'c15', 'question': '贵州茅台2024年毛利率', 'engine': 'rule', 'mode': 'auto'}).json()
    assert rec['status'] == 'done' and rec['conclusion']['facts']
    assert any(a['action'] == 'conclude' for a in rec['actions'])
    z = c.get(f"/api/v1/research/{rec['run_id']}/export.zip").content
    assert verify_research_bundle(z)['ok'] is True
    # 篡改结论中的一个数字：清单哈希、记录摘要与重新核对都会报错
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(z)) as zin, zipfile.ZipFile(buf, 'w') as zout:
        for n in zin.namelist():
            data = zin.read(n)
            if n == 'research.json':
                obj = json.loads(data)
                import re as _re
                obj['conclusion']['facts'][0]['text'] = _re.sub(r'\d+\.\d+%', '12.34%', obj['conclusion']['facts'][0]['text'], count=1)
                data = json.dumps(obj, ensure_ascii=False).encode()
            zout.writestr(n, data)
    bad = verify_research_bundle(buf.getvalue())
    fields = {m.get('field') for m in bad['mismatches']}
    assert bad['ok'] is False and 'conclusion' in fields and 'record_digest' in fields


def test_plain_language_summary_rules(ctx) -> None:
    v, m = _disp(ctx, 'R2:target.value'), _disp(ctx, 'R2:stats.median')
    facts = {'F1': {'id': 'F1', 'text': '…', 'refs': ['R2:target.value', 'R2:stats.median']}}
    interps = {'I1': {'id': 'I1', 'text': '…', 'based_on': ['F1']}}
    ok = {'text': f'说白了，茅台用股东的钱赚钱的效率在同行里很靠前，ROE 有 {v}，比一般同行的 {m} 高出一截。', 'based_on': ['I1']}
    assert verify_plain(ok, facts, interps, ctx['cat'])['ok']  # 通过解读间接引用事实里的数字
    assert not verify_plain({'text': '很好。', 'based_on': []}, facts, interps, ctx['cat'])['ok']
    assert not verify_plain({'text': '明年还会继续涨，可以买入。', 'based_on': ['I1']}, facts, interps, ctx['cat'])['ok']
    assert not verify_plain({'text': 'ROE 高达 88.88%。', 'based_on': ['F1']}, facts, interps, ctx['cat'])['ok']
    assert not verify_plain({'text': '好' * 300, 'based_on': ['F1']}, facts, interps, ctx['cat'])['ok']


def test_writer_keeps_verified_plain_and_takeaway(ctx) -> None:
    v, m = _disp(ctx, 'R2:target.value'), _disp(ctx, 'R2:stats.median')
    good = {'id': 'F1', 'text': f'贵州茅台 2024 年 ROE 为 {v}，高于同业中位数 {m}。', 'refs': ['R2:target.value', 'R2:stats.median'],
            'compare': {'left': 'R2:target.value', 'right': 'R2:stats.median'}}
    client = _FakeClient([{
        'facts': [good], 'interpretations': [{'id': 'I1', 'text': '茅台 ROE 处于同业上游。', 'based_on': ['F1']}],
        'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': ['I1'],
                     'plain': {'text': '换句话说，茅台赚钱的效率在同行里数一数二。', 'based_on': ['I1']}}],
        'takeaway': {'text': '茅台的赚钱效率明显好于大多数同行。', 'based_on': ['I1']},
    }])
    out = write_conclusion(_record(ctx), client, ctx['names'])
    assert out['plain']['Q1']['text'].startswith('换句话说')
    assert out['answers'][0]['plain']['based_on'] == ['I1']
    assert out['takeaway']['based_on'] == ['I1']
    assert reverify_conclusion(out, _record(ctx), ctx['names']) == []
    # 篡改大白话里的数字，复核失败
    bad = dict(out, plain={'Q1': {'text': '茅台 ROE 高达 99.99%。', 'based_on': ['I1']}})
    assert reverify_conclusion(bad, _record(ctx), ctx['names'])
