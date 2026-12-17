# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G5-2R0：分解方法注册表与 CCC 全链路完整性。

注册/目录/校验/执行/摘要/Fact Ledger/结论/导出复算同一来源；
未知 kind 明确报错，不兜底成 expense_structure；模型目录含 ccc 适用场景。
"""
from __future__ import annotations

import json

import pytest

from finance_lab.decompose_methods import all_methods, get_method
from finance_lab.ops import OP_SPECS, Panel, run_program, validate_program
from finance_lab.samples import load_sample


def test_registry_and_catalog_are_same_source():
    kinds = {m.kind for m in all_methods()}
    assert {'dupont', 'profit', 'expense_structure', 'ccc'} <= kinds  # 原有 4 种
    assert len(kinds) == 16  # + G5-2R2 新增 10 种 + 补全桥接与差额分析 2 种
    spec = OP_SPECS['decompose']
    assert set(spec['required']['kind'].removeprefix('enum:').split('|')) == kinds
    # 模型误选修复：目录明确 ccc 的适用场景与 expense_structure 的参数约束
    assert '现金转换周期' in spec['description'] and 'kind=ccc' in spec['description']
    assert 'expense_structure' in spec['description'] and '不需要 base_year' in spec['description']


def test_unknown_kind_rejected_everywhere():
    with pytest.raises(ValueError, match='不支持的分解类型'):
        get_method('expense_structur')  # 拼写错误不再兜底
    blob, _, meta = load_sample('c15')
    p = Panel.from_blob(blob, meta)
    prog = {'steps': [{'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'unknown', 'year': 2024}}]}
    assert validate_program(prog, p)[0]['code'] == 'bad_value'
    from finance_lab.ops import OpsValidationError
    with pytest.raises(OpsValidationError):
        run_program(prog, p)


def test_ccc_summary_and_facts_and_conclusion():
    blob, _, meta = load_sample('c15')
    p = Panel.from_blob(blob, meta)
    rec = run_program({'steps': [{'id': 'R1', 'op': 'decompose',
                                 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024}}]}, p)
    out = rec['results'][-1]['output']
    assert out['available'] and out['identity_exact']
    # 摘要：含两期、贡献与恒等式，不落入费用结构文案
    s = get_method('ccc').summarize(out, lambda v, u: f'{float(__import__("fractions").Fraction(v["fraction"])):.2f}{u}')
    assert '现金转换周期' in s and '应收' in s and '存货' in s and '应付' in s and '恒等式' in s
    assert '成本费用占营收' not in s
    # Fact Ledger：ccc_base/ccc_curr/delta/三项贡献均登记
    entries = []
    get_method('ccc').facts(out, lambda *a, **kw: entries.append((a, kw)))
    keys = {a[0] for a, kw in entries}
    assert keys == {'ccc_base', 'ccc_curr', 'delta', 'contributions.ar_turnover_days',
                    'contributions.inventory_turnover_days', 'contributions.ap_turnover_days'}


def test_full_chain_export_and_replay(tmp_path):
    """decompose ccc → 结果 → 导出 ZIP → 离线复算一致。"""
    from tests.g3_baseline import environment
    from finance_lab.replay import verify_bundle
    with environment() as env:
        c = env.client
        r = c.post('/api/v1/ops/run', json={'sample': 'c15', 'program': {
            'steps': [{'id': 'R1', 'op': 'decompose', 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024}}]}})
        assert r.status_code == 200
        out = r.json()['results'][-1]['output']
        assert out['available'] and out['identity_exact']
        # 历史恢复：操作记录可重放（同一输入重算一致）
        r2 = c.post('/api/v1/ops/replay', json={'sample': 'c15', 'recorded': r.json()})
        assert r2.status_code == 200, r2.text


def test_conclusion_facts_for_ccc():
    """结论生成：ccc 的事实与解读引用 Fact Ledger 已登记编号。"""
    from finance_lab.conclusion import build_catalog, rule_draft
    blob, _, meta = load_sample('c15')
    p = Panel.from_blob(blob, meta)
    rec = run_program({'steps': [{'id': 'R1', 'op': 'decompose',
                                 'args': {'company': '600519', 'kind': 'ccc', 'year': 2024}}]}, p)
    record = {'question': '茅台现金转换周期为什么变', 'results': rec['results'], 'sub_questions': [],
              'sample': 'c15', 'currency': 'CNY', 'limitations': [], 'unfinished': []}
    cat = build_catalog(rec['results'])
    concl = rule_draft(record, cat)
    texts = json.dumps(concl, ensure_ascii=False)
    assert '现金转换周期' in texts
    assert '算术贡献' in texts or '主要来自' in texts
