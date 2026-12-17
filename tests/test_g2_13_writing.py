"""G2-13 A4：写作指南与程序核验分开；数字由程序回填；经营原因拦截；只重写被拒条目一次；预算与超时回退。"""
from __future__ import annotations

import copy
import json

import pytest

from finance_lab.conclusion import (
    _WRITER_CONTRACT,
    _WRITER_SYSTEM,
    WRITER_PROMPT_VERSION,
    build_catalog,
    cause_claim_errors,
    fill_values,
    reverify_conclusion,
    verify_fact,
    verify_interpretation,
    write_conclusion,
)
from finance_lab.llm_client import LLMServiceError
from finance_lab.model_gateway import ModelGateway, empty_usage
from finance_lab.ops import Panel, run_program
from finance_lab.research import company_names
from finance_lab.samples import load_sample
from finance_lab.writing_guide import WRITING_GUIDE, WRITING_GUIDE_VERSION


@pytest.fixture(scope='module')
def ctx():
    panel = Panel.from_blob(load_sample('c15')[0])
    prog = {'steps': [
        {'id': 'R1', 'op': 'series', 'args': {'company': '600519', 'metrics': ['gross_margin_pct', 'revenue'], 'years': [2022, 2023, 2024]}},
        {'id': 'R2', 'op': 'cross_section', 'args': {'metric': 'roe', 'year': 2024, 'target': '600519'}},
        {'id': 'R3', 'op': 'trend', 'args': {'company': '600519', 'metric': 'revenue', 'start_year': 2022, 'end_year': 2024}},
    ]}
    res = run_program(prog, panel)['results']
    return {'results': res, 'names': company_names(panel), 'cat': build_catalog(res, 'CNY')}


def _d(ctx, ref):
    return ctx['cat'][ref]['display']


def _record(ctx, used=0, limit=10):
    return {'question': '茅台 ROE 和营收怎么样', 'currency': 'CNY', 'limitations': [], 'results': ctx['results'],
            'sub_questions': [{'id': 'Q1', 'text': '同业位置'}, {'id': 'Q2', 'text': '营收走势'}],
            'budget': {'model_calls': limit, 'op_steps': 20, 'review_rounds': 3},
            'usage': {**empty_usage(), 'model_calls': used}, 'model_calls': []}


class Script:
    def __init__(self, items):
        self.items = list(items)
        self.payloads: list[dict] = []
        self.systems: list[str] = []
        self.transport_retries = 1

    def complete_json(self, system, payload, *, prompt_version, timeout_s=None):
        self.systems.append(system)
        self.payloads.append(json.loads(json.dumps(payload, ensure_ascii=False, default=str)))
        item = self.items.pop(0) if self.items else {'facts': []}
        if isinstance(item, Exception):
            raise item
        return {'parsed': item, 'meta': {'model': 'fake', 'latency_ms': 7, 'raw_text': '{}',
                                         'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}}


ROE_FACT = {'id': 'F1', 'text': '贵州茅台 2024 年 ROE 为 {R2:target.value}，高于同业中位数 {R2:stats.median}。',
            'refs': [], 'compare': {'left': 'R2:target.value', 'right': 'R2:stats.median'}}
REV_FACT = {'id': 'F2', 'text': '贵州茅台营收 2022→2024 年增长 {R3:change}。', 'refs': ['R3:change']}


def test_prompt_is_contract_plus_guide() -> None:
    assert _WRITER_SYSTEM == _WRITER_CONTRACT + '\n\n' + WRITING_GUIDE
    assert '撰写约定' in _WRITER_CONTRACT and '写作指南' in WRITING_GUIDE
    assert WRITER_PROMPT_VERSION == 'g2-writer-v6' and WRITING_GUIDE_VERSION.startswith('g2-13-writing-guide')
    assert '【反例】' in WRITING_GUIDE  # 指南带正反例


def test_fill_values_backfills_display_and_drops_duplicate_unit(ctx) -> None:
    v = _d(ctx, 'R1:metrics[1].points[2].value')  # 形如“1,708.99 亿元”
    text, used = fill_values('营收 {R1:metrics[1].points[2].value}亿元，ROE {R2:target.value}%。', ctx['cat'])
    assert text == f'营收 {v}，ROE {_d(ctx, "R2:target.value")}。'
    assert used == ['R1:metrics[1].points[2].value', 'R2:target.value']
    assert fill_values('没有占位', ctx['cat']) == ('没有占位', [])
    # 未知编号原样保留，核对时报“引用不存在”
    text, used = fill_values('ROE 为 {R9:target.value}。', ctx['cat'])
    assert used == [] and '{R9:target.value}' in text
    chk = verify_fact({'text': text, 'refs': ['R2:target.value']}, ctx['cat'], ctx['results'], ctx['names'], causes=True)
    assert any('引用不存在' in e for e in chk['errors'])


@pytest.mark.parametrize(('text', 'bad'), [
    ('茅台 ROE 更高，得益于强大的品牌溢价。', True),
    ('营收增长说明市场需求旺盛。', True),
    ('毛利率提升主要来自提价。', True),
    ('ROE 差距主要来自归母净利率，权益乘数起反向作用。', False),   # 会计拆分
    ('毛利率提升可能与提价有关，需要年报核实。', False),            # 加了限定
    ('这只说明财报数字的变化，不说明品牌力更强。', False),           # 否定
    ('销售费用率上升。', False),                                    # 指标名本身不算
])
def test_cause_claims(text: str, bad: bool) -> None:
    assert bool(cause_claim_errors(text)) is bad


def test_cause_check_applies_to_every_layer(ctx) -> None:
    v, m = _d(ctx, 'R2:target.value'), _d(ctx, 'R2:stats.median')
    fact = {'text': f'贵州茅台 ROE 为 {v}，高于中位数 {m}，体现了品牌护城河。', 'refs': ['R2:target.value', 'R2:stats.median'],
            'compare': {'left': 'R2:target.value', 'right': 'R2:stats.median'}}
    assert verify_fact(fact, ctx['cat'], ctx['results'], ctx['names'])['ok']  # 旧口径不拦（复算旧结论用）
    assert not verify_fact(fact, ctx['cat'], ctx['results'], ctx['names'], causes=True)['ok']
    ok = {'F1': {'id': 'F1', 'refs': ['R2:target.value', 'R2:stats.median']}}
    assert not verify_interpretation({'text': '高 ROE 源于高端化战略。', 'based_on': ['F1']}, ok, ctx['cat'], causes=True)['ok']


@pytest.mark.parametrize(('case', 'needle'), [
    ('swapped_company', '不在所引用的结果中'),
    ('wrong_year', '年份'),
    ('wrong_direction', '比较措辞'),
    ('made_up_cause', '经营原因'),
])
def test_injected_writer_errors_are_dropped(ctx, case: str, needle: str) -> None:
    """模型把公司、年份、方向写错或虚构原因：该条被退回、改写仍错则删去，其余照常保留。"""
    bad = {
        'swapped_company': {'id': 'F3', 'text': '五粮液 2024 年 ROE 为 {R2:target.value}。', 'refs': []},
        'wrong_year': {'id': 'F3', 'text': '贵州茅台 2021 年 ROE 为 {R2:target.value}。', 'refs': []},
        'wrong_direction': {'id': 'F3', 'text': '贵州茅台 2024 年 ROE 为 {R2:target.value}，低于同业中位数 {R2:stats.median}。',
                            'refs': [], 'compare': {'left': 'R2:target.value', 'right': 'R2:stats.median'}},
        'made_up_cause': {'id': 'F3', 'text': '贵州茅台 2024 年 ROE 为 {R2:target.value}，得益于提价。', 'refs': []},
    }[case]
    client = Script([
        {'facts': [ROE_FACT, REV_FACT, bad], 'answers': [{'sub_question': 'Q1', 'facts': ['F1', 'F3']},
                                                          {'sub_question': 'Q2', 'facts': ['F2']}]},
        {'facts': [bad]},
    ])
    rec = _record(ctx)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert [f['id'] for f in out['facts']] == ['F1', 'F2']
    dropped = [d for d in out['dropped'] if d['id'] == 'F3']
    assert dropped and any(needle in e for e in dropped[0]['errors']), dropped
    assert out['answers'][0]['facts'] == ['F1']
    assert reverify_conclusion(out, rec, ctx['names']) == []


def test_rewrite_only_rejected_items_once_and_merge(ctx) -> None:
    good_plain = {'text': '换句话说，茅台赚钱效率在同行里靠前。', 'based_on': ['F1']}
    client = Script([
        {'facts': [ROE_FACT, REV_FACT],
         'answers': [{'sub_question': 'Q1', 'facts': ['F1'], 'plain': good_plain, 'figure': 'R2'},
                     {'sub_question': 'Q2', 'facts': ['F2'], 'plain': {'text': '营收大涨 99.99%。', 'based_on': ['F2']}}],
         'takeaway': {'text': '茅台 ROE 高，得益于品牌。', 'based_on': ['F1']}},
        # 改写轮只返回被拒的两条
        {'answers': [{'sub_question': 'Q2', 'plain': {'text': '营收这几年在往上走。', 'based_on': ['F2']}}],
         'takeaway': {'text': '茅台 ROE 在同行中靠前，营收也在增长；原因需要年报核实。', 'based_on': ['F1', 'F2']}},
        {'facts': []},  # 不应被用到
    ])
    rec = _record(ctx)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert len(client.payloads) == 2  # 最多改写一次
    second = client.payloads[1]
    assert {r['id'] for r in second['rejected']} == {'P:Q2', 'TAKEAWAY'}
    assert [f['id'] for f in second['accepted']['facts']] == ['F1', 'F2'] and second['accepted']['plain'] == ['Q1']
    # 改写轮只给了 Q2：Q1 的事实、大白话、指定图沿用第一轮
    assert out['answers'][0] == {'sub_question': 'Q1', 'facts': ['F1'], 'interpretations': [], 'plain': good_plain, 'figure': 'R2'}
    assert out['answers'][1]['facts'] == ['F2'] and out['answers'][1]['plain']['text'] == '营收这几年在往上走。'
    assert out['takeaway']['text'].startswith('茅台 ROE 在同行中靠前')
    # 回填后的事实文本与引用
    assert out['facts'][0]['text'] == f'贵州茅台 2024 年 ROE 为 {_d(ctx, "R2:target.value")}，高于同业中位数 {_d(ctx, "R2:stats.median")}。'
    assert out['facts'][0]['refs'] == ['R2:target.value', 'R2:stats.median']
    # 撰写阶段的请求数与用量
    assert out['writer'] == {'prompt_version': 'g2-writer-v6', 'guide_version': WRITING_GUIDE_VERSION, 'calls': 2,
                             'latency_ms': 14.0, 'prompt_tokens': 200, 'completion_tokens': 40}
    assert reverify_conclusion(out, rec, ctx['names']) == []


def test_model_figure_choice_is_used_only_when_valid(ctx) -> None:
    def run(fig: str) -> dict:
        client = Script([{'facts': [ROE_FACT, REV_FACT],
                          'answers': [{'sub_question': 'Q1', 'facts': ['F1', 'F2'], 'figure': fig}]}])
        rec = _record(ctx)
        out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
        return next(b for b in out['blocks']['items'] if b['type'] == 'figure')

    chosen = run('R3')
    assert chosen['result'] == 'R3' and chosen.get('chosen_by') == 'model'
    assert run('R2')['result'] == 'R2'
    ignored = run('R1')  # R1 未被本节事实引用，忽略，由程序挑选
    assert ignored['result'] != 'R1' and 'chosen_by' not in ignored


def test_budget_and_timeout_fall_back_to_verified_answer(ctx) -> None:
    # 额度用完：不发请求，程序结论
    client = Script([])
    rec = _record(ctx, used=10, limit=10)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert client.payloads == [] and out['source'] == 'rule' and out['facts'] and '额度' in out['budget_note']
    assert any(b['type'] == 'answer' for b in out['blocks']['items'])
    # 首轮超时两次（含重试）：程序结论，记录模型错误
    client = Script([LLMServiceError('timeout', 't'), LLMServiceError('timeout', 't')])
    rec = _record(ctx)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert out['source'] == 'rule' and out['model_error'] and out['writer']['calls'] == 2
    # 改写轮超时：保留首轮已通过的内容，图和限制照常
    client = Script([{'facts': [ROE_FACT, REV_FACT, {'id': 'F3', 'text': '茅台 ROE 为 1.00%。', 'refs': ['R2:target.value']}],
                      'answers': [{'sub_question': 'Q1', 'facts': ['F1', 'F3']}, {'sub_question': 'Q2', 'facts': ['F2']}]},
                     LLMServiceError('timeout', 't'), LLMServiceError('timeout', 't')])
    rec = _record(ctx)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert out['source'] == 'model' and [f['id'] for f in out['facts']] == ['F1', 'F2']
    assert {b['type'] for b in out['blocks']['items']} >= {'answer', 'figure', 'evidence'}
    assert [d['id'] for d in out['dropped']] == ['F3']
    # 预算只够首轮：改写被额度拦下
    client = Script([{'facts': [ROE_FACT, {'id': 'F3', 'text': '茅台 ROE 为 1.00%。', 'refs': ['R2:target.value']}],
                      'answers': [{'sub_question': 'Q1', 'facts': ['F1', 'F3']}]}])
    rec = _record(ctx, used=9, limit=10)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert rec['usage']['model_calls'] == 10 and rec['usage']['extra_calls'] == len(client.payloads) - 1 == 2  # 总述另写，不占额度
    assert out['source'] == 'model' and '额度' in out['budget_note']


def test_old_conclusions_are_not_held_to_new_cause_rule(ctx) -> None:
    client = Script([{'facts': [ROE_FACT], 'answers': [{'sub_question': 'Q1', 'facts': ['F1']}]}])
    rec = _record(ctx)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert out['version'] == 'g2-13-conclusion-v9' and reverify_conclusion(out, rec, ctx['names']) == []
    tampered = copy.deepcopy(out)
    tampered['interpretations'] = [{'id': 'I1', 'text': '这体现了品牌优势。', 'based_on': ['F1']}]
    assert any('经营原因' in e for x in reverify_conclusion(tampered, rec, ctx['names']) for e in x['errors'])
    tampered['version'] = 'g2-13-conclusion-v4'
    tampered.pop('blocks')
    assert reverify_conclusion(tampered, rec, ctx['names']) == []  # v4 及更早的结论按当时规则复算


def test_double_negative_is_rejected(ctx) -> None:
    from finance_lab.conclusion import double_negative_errors

    assert double_negative_errors('销售净利率累计减少 -0.41 个百分点。')
    assert double_negative_errors('营收下降了−3.5%')
    assert not double_negative_errors('销售净利率累计减少 0.41 个百分点，变化为 -0.41 个百分点。')
    ch = ctx['cat']['R3:change']['display']
    fact = {'text': f'贵州茅台营收 2022→2024 年增长 -{ch}。', 'refs': ['R3:change']}
    assert any('负数' in e for e in verify_fact(fact, ctx['cat'], ctx['results'], ctx['names'], causes=True)['errors'])


def test_attempts_count_placeholders(ctx) -> None:
    client = Script([{'facts': [ROE_FACT, REV_FACT], 'answers': [{'sub_question': 'Q1', 'facts': ['F1', 'F2']}]}])
    rec = _record(ctx)
    out = write_conclusion(rec, ModelGateway(client, rec), ctx['names'])
    assert out['attempts'][0]['placeholders'] == 3


def test_enumerated_years_in_a_span_are_checked_against_middle_years() -> None:
    """“2022–2024 年……依次为 a、b、c”：中间年份的值也算这句话里的期间（W09 实跑时 2023 年的值被误拒）。"""
    from finance_lab.conclusion import check_text
    from finance_lab.findings import extract_findings, findings_catalog

    panel = Panel.from_blob(load_sample('c15')[0])
    res = run_program({'steps': [{'id': 'R1', 'op': 'company_compare', 'args': {
        'companies': ['600519', '000858'], 'metrics': ['roe'], 'years': [2022, 2023, 2024]}}]}, panel)['results']
    items = extract_findings(res, 'CNY')
    cat = build_catalog(res, 'CNY')
    cat.update(findings_catalog(items, 'CNY'))
    gap = next(f for f in items if f['type'] == 'pair_gap')
    keys = [f'{gap["id"]}:gap_{y}' for y in (2022, 2023, 2024)]
    vals = [cat[k]['display'] for k in keys]
    names = company_names(panel)
    text = f'2022–2024 年，贵州茅台与五粮液的 ROE 之差依次为 {vals[0]}、{vals[1]}、{vals[2]}。'
    assert check_text(text, keys, cat, names) == []
    wrong = text.replace(vals[1], '99.99 个百分点')
    assert check_text(wrong, keys, cat, names)
    # “→”只是两端比较，不包含中间年份
    assert check_text(f'2022→2024 年 ROE 之差为 {vals[1]}。', keys, cat, names)


def test_operating_profit_synonym_is_checked_as_operating_profit() -> None:
    """盲读排查 W05：“经营利润”（美股 operating income 的常见译法）曾被拆成“利润”，按净利润核对而误删。"""
    from finance_lab.company_resolver import extract_mentioned_metrics
    from finance_lab.ops import Panel, run_program
    from finance_lab.research import company_names
    from finance_lab.samples import load_sample

    assert extract_mentioned_metrics('特斯拉经营利润', include_raw=True) == ['operating_profit']
    assert extract_mentioned_metrics('经营利润率', include_raw=True) == ['operating_margin_pct']
    assert extract_mentioned_metrics('经营现金流', include_raw=True) == ['operating_cash_flow']
    blob, _, meta = load_sample('us_sic3711')
    panel = Panel.from_blob(blob, meta)
    code = next(c for c in panel.codes if 'TSLA' in c or 'Tesla' in panel.name(c))
    res = run_program({'steps': [{'id': 'R1', 'op': 'series', 'args': {'company': code, 'metrics': ['operating_profit'],
                                                                         'years': [2021, 2022, 2023, 2024, 2025]}}]}, panel)['results']
    cat = build_catalog(res, 'USD')
    refs = [f'R1:metrics[0].points[{i}].value' for i in range(5)]
    vals = '、'.join(f'{y} 年 {cat[r]["display"]}' for y, r in zip(range(2021, 2026), refs))
    assert verify_fact({'id': 'F1', 'text': f'特斯拉经营利润 {vals}。', 'refs': refs}, cat, res, company_names(panel))['ok']
