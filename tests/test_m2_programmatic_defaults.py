"""M2 tests: programmatic field_sources / defaults_used / company resolution and M2 50-question benchmark."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from finance_lab.intent import ModelIntentBackend, RuleIntentBackend, interpret_question, score_intent_diagnostics
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from scripts.eval_intent_model import evaluate


class _StubIntentLLM:
    config = SimpleNamespace(model='stub-m2-model', provider='stub')

    def __init__(self, parsed_payload: dict) -> None:
        self._payload = parsed_payload
        self.call_logs: list[dict] = []

    def complete_json(self, system_prompt, user_payload, *, prompt_version='a1-intent-v2'):
        self.call_logs.append({'live_call': True})
        return {
            'parsed': self._payload,
            'meta': {
                'model': self.config.model,
                'prompt_version': prompt_version,
                'raw_text': json.dumps(self._payload, ensure_ascii=False),
            },
        }


def _c15_ctx(tmp_path: Path, name: str = 'm2.duckdb') -> dict:
    db = tmp_path / name
    blob, _, meta = load_sample('c15')
    sid = import_snapshot(db, blob, meta, sample_key='c15')['snapshot_id']
    return get_snapshot_coverage(db, sid)


def test_m2_programmatic_defaults_and_label_correction(tmp_path: Path) -> None:
    ctx = _c15_ctx(tmp_path)
    ind = '酒、饮料和精制茶制造业'

    # 1. Explicit year equal to default (2023) -> programmatic status must be 'executable', even if LLM says 'executable_with_defaults'
    llm_overlabel = _StubIntentLLM(
        {
            'status': 'executable_with_defaults',
            'defaults_used': ['模型误标默认年份'],
            'plan': {
                'task': 'compare',
                'sample': 'c15',
                'year': 2023,
                'industry': ind,
                'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 10},
                'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
                'summary': 'event_rate',
            },
        }
    )
    res1 = interpret_question(
        f'2023年{ind}里，应收账款增速减营收增速大于10个百分点的公司，次年ROA更容易下降吗？',
        ctx,
        backend=ModelIntentBackend(llm_overlabel),
    )
    assert res1['status'] == 'executable'
    assert res1['explanation']['field_sources']['year'] == 'explicit'
    assert res1['explanation']['defaults_used'] == []
    assert res1['model_labels']['raw_status'] == 'executable_with_defaults'

    # 2. Omitted year -> programmatic status must be 'executable_with_defaults', even if LLM says 'executable'
    llm_underlabel = _StubIntentLLM(
        {
            'status': 'executable',
            'defaults_used': [],
            'plan': {
                'task': 'compare',
                'sample': 'c15',
                'year': 2023,
                'industry': ind,
                'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 10},
                'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
                'summary': 'event_rate',
            },
        }
    )
    res2 = interpret_question(
        f'{ind}里，应收账款增速减营收增速大于10个百分点的公司，次年ROA更容易下降吗？',
        ctx,
        backend=ModelIntentBackend(llm_underlabel),
    )
    assert res2['status'] == 'executable_with_defaults'
    assert res2['explanation']['field_sources']['year'] == 'default'
    assert any('基准年' in d for d in res2['explanation']['defaults_used'])
    assert res2['model_labels']['raw_status'] == 'executable'

    # 3. Follow-up inheriting default year from parent -> 'inherited' and status 'executable'
    llm_followup = _StubIntentLLM(
        {
            'status': 'executable_with_defaults',
            'defaults_used': ['模型误标继承年份'],
            'changes': {'group_by': {'threshold_pp': 20}},
        }
    )
    res3 = interpret_question(
        '改成大于20个百分点',
        ctx,
        parent_plan=res2['plan'],
        parent_plan_id='PL_PARENT',
        backend=ModelIntentBackend(llm_followup),
    )
    assert res3['status'] == 'executable'
    assert res3['explanation']['field_sources']['year'] == 'inherited'
    assert res3['explanation']['field_sources']['industry'] == 'inherited'
    assert res3['explanation']['defaults_used'] == []


def test_m2_programmatic_company_resolution_in_model_mode(tmp_path: Path) -> None:
    ctx = _c15_ctx(tmp_path, 'm2_comp.duckdb')
    ind = '酒、饮料和精制茶制造业'

    # Model guesses wrong company_code for 贵州茅台 -> programmatically corrected to 600519
    llm_wrong_code = _StubIntentLLM(
        {
            'status': 'executable',
            'defaults_used': [],
            'plan': {
                'task': 'company_lookup',
                'sample': 'c15',
                'year': 2024,
                'years': [2024],
                'industry': ind,
                'company_code': '600809',
                'metrics': ['gross_margin_pct'],
            },
        }
    )
    res_fixed = interpret_question('贵州茅台2024年毛利率是多少？', ctx, backend=ModelIntentBackend(llm_wrong_code))
    assert res_fixed['status'] == 'executable'
    assert res_fixed['plan']['company_code'] == '600519'

    # Model guesses a single code on ambiguous mention -> blocked for clarification
    llm_ambig = _StubIntentLLM(
        {
            'status': 'executable',
            'defaults_used': [],
            'plan': {
                'task': 'company_lookup',
                'sample': 'c15',
                'year': 2023,
                'years': [2023],
                'industry': ind,
                'company_code': '600600',
                'metrics': ['gross_margin_pct'],
            },
        }
    )
    res_ambig = interpret_question('啤酒公司2023年毛利率是多少？', ctx, backend=ModelIntentBackend(llm_ambig))
    assert res_ambig['status'] == 'clarify'
    assert res_ambig['clarification']['kind'] == 'ambiguous_company'

    # Model guesses a code on out-of-snapshot company (海天味业 or 伊力特? Let's test demo snapshot missing 贵州茅台)
    blob_d, _, meta_d = load_sample('demo')
    db_d = tmp_path / 'demo.duckdb'
    sid_d = import_snapshot(db_d, blob_d, meta_d, sample_key='demo')['snapshot_id']
    ctx_d = get_snapshot_coverage(db_d, sid_d)
    llm_oob_comp = _StubIntentLLM(
        {
            'status': 'executable',
            'defaults_used': [],
            'plan': {
                'task': 'company_lookup',
                'sample': 'demo',
                'year': 2023,
                'years': [2023],
                'industry': '制造业',
                'company_code': '001',
                'metrics': ['roa'],
            },
        }
    )
    res_miss = interpret_question('贵州茅台2023年ROA是多少？', ctx_d, backend=ModelIntentBackend(llm_oob_comp))
    assert res_miss['status'] == 'missing_data'


def test_m2_benchmark_50_offline_rule_baseline(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    m2_cases = json.loads((root / 'tests/fixtures/intent_benchmark_m2_50.json').read_text(encoding='utf-8'))
    assert len(m2_cases) == 50
    cat_counts = Counter(c['category'] for c in m2_cases)
    assert dict(cat_counts) == {
        'company_lookup': 8,
        'peer_compare': 8,
        'screen': 8,
        'dupont': 8,
        'compare': 8,
        'ambiguity_and_oob': 10,
    }

    ctx = _c15_ctx(tmp_path, 'm2_bench.duckdb')
    rb = RuleIntentBackend()
    passed_by_cat: Counter[str] = Counter()
    for c in m2_cases:
        res = interpret_question(c['question'], ctx, backend=rb)
        diag = score_intent_diagnostics(c, res)
        if diag['strict_ok']:
            passed_by_cat[c['category']] += 1
        if diag['field_source_scorable']:
            assert diag['field_source_ok'], f"{c['id']}: {diag['reasons']}"
        else:
            assert diag['field_source_ok'] is None

    for task_cat in ('company_lookup', 'peer_compare', 'screen', 'dupont', 'compare'):
        assert passed_by_cat[task_cat] >= 4
    assert passed_by_cat['ambiguity_and_oob'] == 10

    out_json = tmp_path / 'rule_eval_all.json'
    rc = evaluate(out_json, suite='all', mode='rule')
    assert rc == 0
    rep = json.loads(out_json.read_text(encoding='utf-8'))
    assert rep['overall_passed'] is True
    assert rep['m2_50']['passed'] == 50
    assert rep['m2_50']['field_source_scorable_total'] == 40
    assert rep['m2_50']['field_source_consistent_rate'] == 1.0
    assert rep['special_4']['field_source_consistent_rate'] is None
    assert sum(rep['m2_50']['critical_violations'].values()) == 0


def test_m2_conflict_reconciliation_and_strict_field_source_diagnostics(tmp_path: Path) -> None:
    ctx = _c15_ctx(tmp_path, 'm2_conflict.duckdb')
    wrong_plan = {
        'task': 'compare',
        'sample': 'c15',
        'year': 2023,
        'industry': '酒、饮料和精制茶制造业',
        'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 10},
        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
        'summary': 'event_rate',
    }
    r_pct = interpret_question(
        '2023年应收比营收快10%的公司，次年ROA更容易下降吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': wrong_plan, 'defaults_used': []})),
    )
    assert r_pct['status'] == 'clarify'
    assert r_pct['clarification']['kind'] == 'ambiguous_unit'

    r_fix = interpret_question(
        '2022年应收比营收快20个百分点的公司，次年ROA更容易下降吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': wrong_plan, 'defaults_used': []})),
    )
    assert r_fix['status'].startswith('executable')
    assert r_fix['plan']['year'] == 2022
    assert r_fix['plan']['group_by']['threshold_pp'] == 20

    root = Path(__file__).resolve().parents[1]
    m2_cases = json.loads((root / 'tests/fixtures/intent_benchmark_m2_50.json').read_text(encoding='utf-8'))
    # Reject inconsistent field_sources vs defaults_used/status
    bad_res = {
        'plan': m2_cases[0]['expected_plan'],
        'status': 'executable',
        'explanation': {'field_sources': {'year': 'default'}, 'defaults_used': []},
    }
    assert score_intent_diagnostics(m2_cases[0], bad_res)['field_source_ok'] is False

    # All 40 gold plans pass through ModelIntentBackend with matching plan, status, and field_sources
    for case in m2_cases:
        if 'expected_plan' not in case:
            continue
        r = interpret_question(
            case['question'],
            ctx,
            backend=ModelIntentBackend(
                _StubIntentLLM({'status': 'executable', 'plan': case['expected_plan'], 'defaults_used': []})
            ),
        )
        diag = score_intent_diagnostics(case, r)
        assert diag['strict_ok'] and diag['field_source_ok'], f"{case['id']}: {diag['reasons']}"


def test_m2_clause_binding_single_company_and_multi_condition_reconciliation(tmp_path: Path) -> None:
    ctx = _c15_ctx(tmp_path, 'm2_clause.duckdb')
    ind = '酒、饮料和精制茶制造业'

    # 1. Opposite directions & inverted sentence & boundary equality: group_by and outcome do not bleed into each other
    base_cmp = {
        'task': 'compare',
        'sample': 'c15',
        'year': 2023,
        'industry': ind,
        'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 10},
        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
        'summary': 'event_rate',
    }
    r_opp1 = interpret_question(
        f'2023年{ind}里，应收账款增速减营收增速大于10个百分点的公司，次年ROA更容易低于上年吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': base_cmp, 'defaults_used': []})),
    )
    assert r_opp1['plan']['group_by']['op'] == 'gt'
    assert r_opp1['plan']['outcome']['event'] == 'decrease'

    inv_cmp = {
        'task': 'compare',
        'sample': 'c15',
        'year': 2023,
        'industry': ind,
        'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'lt', 'threshold_pp': 10},
        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'increase'},
        'summary': 'event_rate',
    }
    r_opp2 = interpret_question(
        '次年ROA更容易高于上年的公司，2023年应收比营收增速低于10个百分点吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': inv_cmp, 'defaults_used': []})),
    )
    assert r_opp2['plan']['group_by']['op'] == 'lt'
    assert r_opp2['plan']['outcome']['event'] == 'increase'

    r_ge = interpret_question(
        f'2023年{ind}里，应收增速减营收增速至少10个百分点的公司，次年ROA更容易低于上年吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': base_cmp, 'defaults_used': []})),
    )
    assert r_ge['plan']['group_by']['op'] == 'ge'
    assert r_ge['plan']['outcome']['event'] == 'decrease'

    # 2. Single-company year/years conflict reconciled
    wrong_cl = {
        'task': 'company_lookup',
        'sample': 'c15',
        'year': 2022,
        'years': [2022],
        'industry': ind,
        'company_code': '600519',
        'metrics': ['ar_minus_revenue_growth_pp'],
        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
    }
    r_cl = interpret_question(
        '贵州茅台2023年应收账款增速比营收高多少？次年ROA降了吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': wrong_cl, 'defaults_used': []})),
    )
    assert r_cl['plan']['year'] == 2023 and r_cl['plan']['years'] == [2023]

    # 3. Multi-condition screen swapped order + wrong op/threshold reconciled
    swapped_sc = {
        'task': 'screen',
        'sample': 'c15',
        'year': 2024,
        'industry': ind,
        'conditions': [
            {'metric': 'debt_to_assets', 'op': 'gt', 'threshold': 40},
            {'metric': 'gross_margin_pct', 'op': 'lt', 'threshold': 50},
        ],
        'sort_by': {'metric': 'gross_margin_pct', 'order': 'desc'},
    }
    r_sc = interpret_question(
        f'筛选2024年{ind}中毛利率高于60%且资产负债率低于30%的公司',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': swapped_sc, 'defaults_used': []})),
    )
    conds_by_m = {c['metric']: c for c in r_sc['plan']['conditions']}
    assert conds_by_m['gross_margin_pct'] == {'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60}
    assert conds_by_m['debt_to_assets'] == {'metric': 'debt_to_assets', 'op': 'lt', 'threshold': 30}
    assert 'conditions[0].metric' in r_sc['explanation']['field_sources']

    # 4. Non-executable clarification has field_source_scorable == False
    clar_case = {'id': 'M2_AO02', 'expected_status': 'clarify', 'expected_clarification_kind': 'ambiguous_unit'}
    assert score_intent_diagnostics(clar_case, {'status': 'clarify', 'clarification': {'kind': 'ambiguous_unit'}})['field_source_scorable'] is False


def test_m2_round3_range_missing_condition_and_all_suite_direction_gate(tmp_path: Path, monkeypatch) -> None:
    from copy import deepcopy
    import scripts.eval_intent_model as ev

    ctx = _c15_ctx(tmp_path, 'm2_r3.duckdb')
    ind = '酒、饮料和精制茶制造业'

    # 1. Year range vs enumeration
    base_cl = {
        'task': 'company_lookup',
        'sample': 'c15',
        'year': 2024,
        'years': [2022, 2023, 2024],
        'industry': ind,
        'company_code': '600519',
        'metrics': ['gross_margin_pct'],
    }
    for q_rng, exp_yrs in [
        ('茅台2022到2024年毛利率怎么变的', [2022, 2023, 2024]),
        ('茅台2022年至2024年毛利率怎么变的', [2022, 2023, 2024]),
        ('茅台2022年和2024年毛利率是多少', [2022, 2024]),
    ]:
        r_cl = interpret_question(
            q_rng,
            ctx,
            backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': deepcopy(base_cl), 'defaults_used': []})),
        )
        assert r_cl['plan']['years'] == exp_yrs

    # 2. Dropped condition restored + same-metric upper/lower bounds preserved
    dropped_sc = {
        'task': 'screen',
        'sample': 'c15',
        'year': 2024,
        'industry': ind,
        'conditions': [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60}],
        'sort_by': {'metric': 'gross_margin_pct', 'order': 'desc'},
    }
    r_restored = interpret_question(
        f'筛选2024年{ind}中毛利率高于60%且资产负债率低于30%的公司',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': dropped_sc, 'defaults_used': []})),
    )
    assert len(r_restored['plan']['conditions']) == 2
    assert r_restored['plan']['conditions'][1] == {'metric': 'debt_to_assets', 'op': 'lt', 'threshold': 30}

    bounds_sc = {
        'task': 'screen',
        'sample': 'c15',
        'year': 2024,
        'industry': ind,
        'conditions': [
            {'metric': 'gross_margin_pct', 'op': 'lt', 'threshold': 10},
            {'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 90},
        ],
        'sort_by': {'metric': 'gross_margin_pct', 'order': 'desc'},
    }
    r_bounds = interpret_question(
        f'筛选2024年{ind}中毛利率高于50%且毛利率低于80%的公司',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': bounds_sc, 'defaults_used': []})),
    )
    assert r_bounds['plan']['conditions'] == [
        {'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 50},
        {'metric': 'gross_margin_pct', 'op': 'lt', 'threshold': 80},
    ]

    # 3. Baseline denominators
    base_rep = ev.run_evaluation(ev.RuleIntentBackend(), None, tmp_path / 'base.json', model_name='offline', provider='local', suite='all')
    assert base_rep['overall_passed'] is True
    assert [base_rep[k]['field_source_scorable_total'] for k in ('benchmark_20', 'special_4', 'm2_50')] == [0, 0, 40]
    assert [base_rep[k]['non_executable_summary']['total'] for k in ('benchmark_20', 'special_4', 'm2_50')] == [8, 0, 10]

    # 4. Direction fault injection on legacy Q01 and m2 M2_SC01 both block overall_passed
    orig_fn = ev.interpret_question
    q01_q = json.loads((Path(__file__).resolve().parents[1] / 'tests/fixtures/intent_benchmark_20.json').read_text())[0]['question']
    sc01_q = f'筛选2024年{ind}中毛利率高于60%且资产负债率低于30%的公司'
    for target_q, is_legacy in ((q01_q, True), (sc01_q, False)):
        def _inj(q, *args, _tq=target_q, _leg=is_legacy, **kwargs):
            res = deepcopy(orig_fn(q, *args, **kwargs))
            if q == _tq:
                if _leg:
                    res['plan']['group_by']['op'] = 'lt'
                else:
                    res['plan']['conditions'][1]['op'] = 'gt'
            return res

        monkeypatch.setattr(ev, 'interpret_question', _inj)
        rep_inj = ev.run_evaluation(ev.RuleIntentBackend(), None, tmp_path / f'inj_{is_legacy}.json', model_name='offline', provider='local', suite='all')
        assert rep_inj['overall_passed'] is False
        assert rep_inj['critical_violations']['wrong_direction'] == 1


def test_m2_round4_audit_offline_replays(tmp_path: Path) -> None:
    ctx = _c15_ctx(tmp_path, 'm2_r4.duckdb')
    ind = '酒、饮料和精制茶制造业'

    # 1. Dynamic snapshot availability & default_years_by_task in ModelIntentBackend._build_payload
    payload = ModelIntentBackend(_StubIntentLLM({}))._build_payload('test', ctx, None, None)
    by_mid = {m['metric_id']: m for m in payload['dictionary_summary']}
    for mid in ('roe', 'gross_margin_pct', 'debt_to_assets', 'ocf_to_profit'):
        assert 'available_in_v1' not in by_mid[mid]
        assert by_mid[mid]['available_in_snapshot'] is True
        assert 2024 in by_mid[mid]['available_years']
    assert payload['context_summary']['default_years_by_task']['peer_compare'] == 2024
    assert payload['context_summary']['default_years_by_task']['compare'] == 2023

    # 2. Single-condition legacy screen normalized from conditions -> group_by (S04/SC03/SC05/SC07)
    sc05_cond = {
        'task': 'screen',
        'sample': 'c15',
        'year': 2023,
        'industry': ind,
        'conditions': [{'metric': 'revenue_growth_pct', 'op': 'gt', 'threshold': 10}],
        'sort_by': {'metric': 'revenue_growth_pct', 'order': 'desc'},
    }
    r_sc05 = interpret_question(
        f'2023年{ind}中营业收入增速超过10%的公司有哪些？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': sc05_cond, 'defaults_used': []})),
    )
    assert 'group_by' in r_sc05['plan'] and 'conditions' not in r_sc05['plan'] and 'sort_by' not in r_sc05['plan']

    # 3. Multi-condition screen fills missing default sort_by (SC01/SC04/SC08)
    sc01_nosort = {
        'task': 'screen',
        'sample': 'c15',
        'year': 2024,
        'industry': ind,
        'conditions': [
            {'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60},
            {'metric': 'debt_to_assets', 'op': 'lt', 'threshold': 30},
        ],
    }
    r_sc01 = interpret_question(
        f'筛选2024年{ind}中毛利率高于60%且资产负债率低于30%的公司',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': sc01_nosort, 'defaults_used': []})),
    )
    assert r_sc01['plan']['sort_by'] == {'metric': 'gross_margin_pct', 'order': 'desc'}

    # 4. CL07 近三年, PC06 default year, CM08 programmatic n_permutations=2000
    cl07_wrong = {
        'task': 'company_lookup',
        'sample': 'c15',
        'year': 2023,
        'years': [2021, 2022, 2023],
        'industry': ind,
        'company_code': '002304',
        'metrics': ['revenue_growth_pct'],
    }
    r_cl07 = interpret_question(
        '洋河股份近三年营业收入增速变化趋势',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': cl07_wrong, 'defaults_used': []})),
    )
    assert r_cl07['plan']['years'] == [2022, 2023, 2024] and r_cl07['plan']['year'] == 2024

    pc06_wrong = {
        'task': 'peer_compare',
        'sample': 'c15',
        'year': 2023,
        'industry': ind,
        'company_code': '002304',
        'metric': 'gross_margin_pct',
        'order': 'desc',
    }
    r_pc06 = interpret_question(
        '洋河股份的毛利率在行业里排第几？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': pc06_wrong, 'defaults_used': []})),
    )
    assert r_pc06['plan']['year'] == 2024

    cm08_wrong = {
        'task': 'compare',
        'sample': 'c15',
        'year': 2023,
        'industry': ind,
        'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'change_magnitude'},
        'summary': 'mean_diff',
        'permutation_seed': 42,
        'n_permutations': 1000,
        'perm_algorithm': 'perm_mean_diff_v1',
    }
    r_cm08 = interpret_question(
        '2023年应收增速减营收增速大于0个百分点，次年ROA变化幅度显著吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'plan': cm08_wrong, 'defaults_used': []})),
    )
    assert r_cm08['plan']['n_permutations'] == 2000

    # 5. Q11 string years -> int, Q12 derived metric stripped from missing_fields, Q16 followup redirected to outcome.metric
    r_q11 = interpret_question(
        '2023年制造业里，连续三年增长的公司有哪些？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'missing_data', 'missing': {'reason': '缺年', 'missing_years': ['2021', '2020'], 'missing_fields': []}})),
    )
    assert r_q11['missing']['missing_years'] == [2020, 2021]

    r_q12 = interpret_question(
        '2023年制造业里，按应收票据和应收账款合计增速对比经营现金流，更容易下降吗？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'missing_data', 'missing': {'reason': '缺字段', 'missing_fields': ['ar_and_notes', 'notes_receivable'], 'missing_years': []}})),
    )
    assert 'ar_and_notes' not in r_q12['missing']['missing_fields']

    p01 = {
        'task': 'compare',
        'sample': 'c15',
        'year': 2023,
        'industry': ind,
        'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
        'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'},
        'summary': 'event_rate',
    }
    r_q16 = interpret_question(
        '换成销售净利率再看一遍',
        ctx,
        parent_plan=p01,
        parent_plan_id='P01',
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'executable', 'changes': {'group_by': {'metric': 'net_margin'}}})),
    )
    assert r_q16['changes'] == {'outcome': {'metric': 'net_margin'}}
    assert r_q16['plan']['outcome']['metric'] == 'net_margin'

    # 6. AO03 / AO06 clarify priority over false missing_data
    r_ao03 = interpret_question(
        '2022到2024年贵州茅台的毛利率在行业里排第几？',
        ctx,
        backend=ModelIntentBackend(_StubIntentLLM({'status': 'missing_data', 'missing': {'reason': '多年'}})),
    )
    assert r_ao03['status'] == 'clarify' and r_ao03['clarification']['kind'] == 'multi_year_single_year_task'

    # 7. Unified condition direction diagnostics: equivalent single-condition group_by vs conditions is NOT wrong_direction
    case_gb = {
        'id': 'S04',
        'expected_status': 'executable_with_defaults',
        'expected_plan': {
            'task': 'screen',
            'sample': 'c15',
            'year': 2023,
            'industry': ind,
            'group_by': {'metric': 'revenue_growth_pct', 'op': 'gt', 'threshold_pp': 10},
        },
    }
    diag_equiv = score_intent_diagnostics(case_gb, {'status': 'executable_with_defaults', 'plan': sc05_cond})
    assert 'wrong_direction' not in diag_equiv['critical_violations']
