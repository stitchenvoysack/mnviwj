"""Web catalog endpoint and execution annotations used by the React front end."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from finance_lab.api import create_app


def _confirm(client: TestClient, parsed: dict, sample: str = 'c15') -> dict:
    resp = client.post(
        '/api/v1/confirm',
        json={
            'sample': sample,
            'study_id': parsed['study_id'],
            'candidate_digest': parsed['candidate_digest'],
            'operation_id': parsed['operation_id'],
            'expected_revision': parsed['expected_revision'],
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_catalog_describes_dataset_tasks_metrics_and_examples(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path / 'cat.duckdb'))
    cat = client.get('/api/v1/catalog', params={'sample': 'c15'}).json()
    assert cat['coverage']['company_count'] == 36
    assert cat['coverage']['years'] == [2021, 2022, 2023, 2024]
    assert {t['task'] for t in cat['tasks']} == {'compare', 'peer_compare', 'screen', 'dupont', 'company_lookup'}
    assert all(t['available'] for t in cat['tasks'])
    names = {m['metric_id']: m for m in cat['metrics']}
    assert names['gross_margin_pct']['zh_name'] == '毛利率' and names['gross_margin_pct']['available']
    assert cat['fields']['revenue'] == '营业收入'
    assert any(c['name'] == '贵州茅台' for c in cat['companies'])
    assert 'api_key' not in str(cat['model']).lower()

    small = client.get('/api/v1/catalog', params={'sample': 'annual'}).json()
    dupont = next(t for t in small['tasks'] if t['task'] == 'dupont')
    assert dupont['available'] is False
    gm = next(m for m in small['metrics'] if m['metric_id'] == 'gross_margin_pct')
    assert gm['available'] is False and 'cost_of_revenue' in gm['missing_fields']


def test_every_catalog_example_is_executable_by_rule_parser(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path / 'ex.duckdb'))
    for sample in ('c15', 'annual', 'demo'):
        cat = client.get('/api/v1/catalog', params={'sample': sample}).json()
        assert cat['examples'], sample
        for ex in cat['examples']:
            client.post('/api/v1/workspace/reset', json={'sample': sample})
            p = client.post('/api/v1/parse', json={'sample': sample, 'question': ex['question'], 'mode': 'rule'}).json()
            assert p['candidate']['status'].startswith('executable'), (sample, ex, p['candidate'].get('summary_zh'))
            assert p['candidate']['plan']['task'] == ex['task'], (sample, ex)


def test_executions_are_tagged_and_compare_gets_display_test(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path / 'ann.duckdb'))
    client.get('/api/v1/workspace', params={'sample': 'c15'})
    p = client.post(
        '/api/v1/parse',
        json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗', 'mode': 'rule'},
    ).json()
    conf = _confirm(client, p)
    ex = conf['execution']
    assert ex['origin'] == 'user'
    assert '应收增速减营收增速' in ex['summary_zh']
    st = ex['display_stat_test']
    assert st['method'] == 'fisher_exact' and 0 <= st['p_value'] <= 1

    sid = conf['study_id']
    client.post('/api/v1/mandatory-checks', json={'sample': 'c15', 'study_id': sid})
    ws = client.get('/api/v1/workspace', params={'sample': 'c15', 'study_id': sid}).json()
    origins = [e['origin'] for e in ws['executions']]
    assert origins[0] == 'user' and origins.count('user') == 1 and 'check' in origins
    # Auxiliary checks never move the follow-up target.
    assert ws['last_result_id'] == ex['e1']['result_id']


def test_follow_up_steps_carry_exact_comparison_bound_to_both_results(tmp_path: Path) -> None:
    from fractions import Fraction

    client = TestClient(create_app(tmp_path / 'cmp.duckdb'))
    client.get('/api/v1/workspace', params={'sample': 'c15'})
    first = _confirm(
        client,
        client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年山西汾酒的资产负债率在同业中排第几', 'mode': 'rule'}).json(),
    )
    assert first['execution'].get('step_comparison') is None
    p2 = client.post(
        '/api/v1/parse', json={'sample': 'c15', 'question': '换成2023年', 'mode': 'rule', 'study_id': first['study_id']}
    ).json()
    second = _confirm(client, p2)
    cmp = second['execution']['step_comparison']
    assert cmp is not None
    # Asked 2024 first, then 2023: the comparison still reads chronologically.
    assert (cmp['base_label'], cmp['target_label']) == ('2023年', '2024年')
    assert {cmp['base_result_id'], cmp['target_result_id']} == {
        first['execution']['e1']['result_id'],
        second['execution']['e1']['result_id'],
    }
    by_label = {it['label']: it for it in cmp['items']}
    debt = by_label['资产负债率']
    assert Fraction(debt['delta_fraction']) == Fraction(debt['target_fraction']) - Fraction(debt['base_fraction'])
    assert round(debt['base'], 2) == 35.88 and round(debt['target'], 2) == 34.19
    assert by_label['行业排名']['delta'] == 0
    assert '下降约 1.69 个百分点' in cmp['summary_zh'] and '保持第 24 位' in cmp['summary_zh']  # G1-B：资产负债率默认从低到高排（原从高到低第 13 位）

    ws = client.get('/api/v1/workspace', params={'sample': 'c15', 'study_id': first['study_id']}).json()
    restored = [e for e in ws['executions'] if e['origin'] == 'user'][-1]
    assert restored['step_comparison']['summary_zh'] == cmp['summary_zh']


def test_threshold_follow_up_comparison_reports_sign_flip_and_moved_companies(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path / 'cmp2.duckdb'))
    client.get('/api/v1/workspace', params={'sample': 'c15'})
    first = _confirm(
        client,
        client.post(
            '/api/v1/parse', json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗', 'mode': 'rule'}
        ).json(),
    )
    p2 = client.post(
        '/api/v1/parse',
        json={'sample': 'c15', 'question': '把阈值改成10个百分点', 'mode': 'rule', 'study_id': first['study_id']},
    ).json()
    cmp = _confirm(client, p2)['execution']['step_comparison']
    assert '方向发生反转' in cmp['summary_zh'] and '5 家公司换组' in cmp['summary_zh']
    gap = next(it for it in cmp['items'] if it['label'] == '组间差')
    assert gap['base'] > 0 > gap['target']


def test_b01_b02_b03_b09_b10_and_b08_replay(tmp_path: Path) -> None:
    from finance_lab.replay import verify_bundle

    client = TestClient(create_app(tmp_path / 'reg.duckdb'))
    client.get('/api/v1/workspace', params={'sample': 'c15'})

    # B-02: out of bounds advice/prediction rejected, unsupported compare metric clarifies, mean_diff recognized
    assert client.post('/api/v1/parse', json={'sample': 'c15', 'question': '帮我预测明年茅台股价', 'mode': 'rule'}).json()['candidate']['status'] == 'rejected'
    p_unsup = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2023年存货周转天数增加的公司次年毛利率更容易下降吗', 'mode': 'rule'}).json()
    assert p_unsup['candidate']['status'] == 'clarify'
    client.post('/api/v1/workspace/reset', json={'sample': 'c15'})
    p_mean = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA平均变化差多少', 'mode': 'rule'}).json()
    assert p_mean['candidate']['plan']['summary'] == 'mean_diff'

    # B-10: peer_compare order source default vs explicit vs inherited
    p_pc_def = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年山西汾酒的资产负债率在同业中排第几', 'mode': 'rule'}).json()
    assert p_pc_def['candidate']['explanation']['field_sources']['order'] == 'task_default'
    p_pc_exp = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年山西汾酒的资产负债率按升序在同业中排第几', 'mode': 'rule'}).json()
    assert p_pc_exp['candidate']['explanation']['field_sources']['order'] == 'explicit'

    # B-01 & B-09 & B-08: compare -> outcome.metric switch -> report.md + evidence.json + replay
    base = _confirm(client, client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗', 'mode': 'rule'}).json())
    sid = base['study_id']
    # B-01: different task question inside active study parsed as new scope
    p_new_pc = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的毛利率在同业中处于什么分位', 'mode': 'rule', 'study_id': sid}).json()
    assert p_new_pc['candidate']['status'].startswith('executable')
    assert p_new_pc['candidate']['plan']['task'] == 'peer_compare'
    assert p_new_pc['candidate'].get('scope') == 'new'

    # B-03 & B-09: switch outcome.metric to net_margin
    p_nm = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '换成销售净利率再看一遍', 'mode': 'rule', 'study_id': sid}).json()
    assert p_nm['candidate']['status'].startswith('executable')
    c_nm = _confirm(client, p_nm)
    cmp_nm = c_nm['execution']['step_comparison']
    assert cmp_nm is not None
    assert cmp_nm['base_label'] == '总资产收益率（ROA）' and cmp_nm['target_label'] == '销售净利率'
    assert '两组成员不变' in cmp_nm['summary_zh']

    # B-08: export report + verify_bundle checks step_comparisons
    exp = client.post('/api/v1/export', json={'sample': 'c15', 'study_id': sid}).json()
    assert '追问步骤对比' in exp['report_md']
    zp = tmp_path / 'b08_bundle.zip'
    zp.write_bytes(client.get(exp['download_zip_url']).content)
    v = verify_bundle(zp)
    assert v['ok'] is True, v.get('semantic_mismatches')


def test_p1a_compound_screen_followups_preserve_all_constraints(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path / 'p1a.duckdb'))
    client.get('/api/v1/workspace', params={'sample': 'c15'})
    base = _confirm(
        client,
        client.post('/api/v1/parse', json={'sample': 'c15', 'question': '筛选2024年毛利率高于60%的公司', 'mode': 'rule'}).json(),
    )
    sid = base['study_id']

    # 1. year + threshold
    p1 = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '换成2023年，门槛改成70%', 'mode': 'rule', 'study_id': sid}).json()['candidate']
    assert p1['status'].startswith('executable')
    assert p1['plan']['year'] == 2023
    assert p1['plan']['conditions'] == [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 70}]

    # 2. threshold + top_n
    p2 = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '毛利率改成高于70%，只看前5名', 'mode': 'rule', 'study_id': sid}).json()['candidate']
    assert p2['status'].startswith('executable')
    assert p2['plan']['top_n'] == 5
    assert p2['plan']['conditions'] == [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 70}]

    # 3. replace metric explicitly
    p3 = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '资产负债率改成低于30%', 'mode': 'rule', 'study_id': sid}).json()['candidate']
    assert p3['status'].startswith('executable')
    assert p3['plan']['conditions'] == [{'metric': 'debt_to_assets', 'op': 'lt', 'threshold': 30}]
    assert p3['plan']['sort_by']['metric'] == 'debt_to_assets'

    # 4. append two conditions at once
    p4 = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '再加上资产负债率低于30%且净利率高于10%', 'mode': 'rule', 'study_id': sid}).json()['candidate']
    assert p4['status'].startswith('executable')
    assert p4['plan']['conditions'] == [
        {'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60},
        {'metric': 'debt_to_assets', 'op': 'lt', 'threshold': 30},
        {'metric': 'net_margin', 'op': 'gt', 'threshold': 10},
    ]

    # Control: single append
    p5 = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '再加上资产负债率低于30%', 'mode': 'rule', 'study_id': sid}).json()['candidate']
    assert p5['status'].startswith('executable')
    assert p5['plan']['conditions'] == [
        {'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60},
        {'metric': 'debt_to_assets', 'op': 'lt', 'threshold': 30},
    ]

    # Round 2 P1-A: year + threshold + top_n + OR screening clarification
    p6 = client.post('/api/v1/parse', json={'sample': 'c15', 'question': '换成2023年，毛利率低于50%，只看前3名', 'mode': 'rule', 'study_id': sid}).json()['candidate']
    assert p6['status'].startswith('executable')
    assert p6['plan']['year'] == 2023 and p6['plan']['top_n'] == 3
    assert p6['plan']['conditions'] == [{'metric': 'gross_margin_pct', 'op': 'lt', 'threshold': 50}]

    for or_q in ('毛利率高于70%或资产负债率低于30%', '再加上资产负债率低于30%或净利率高于10%'):
        p_or = client.post('/api/v1/parse', json={'sample': 'c15', 'question': or_q, 'mode': 'rule', 'study_id': sid}).json()['candidate']
        assert p_or['status'] == 'clarify' and not p_or.get('plan'), or_q


def test_p1b_replay_detects_step_comparison_tampering_even_with_rehashed_manifest(tmp_path: Path) -> None:
    import hashlib
    import json
    import zipfile
    from finance_lab.replay import verify_bundle

    client = TestClient(create_app(tmp_path / 'p1b.duckdb'))
    client.get('/api/v1/workspace', params={'sample': 'c15'})
    base = _confirm(
        client,
        client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗', 'mode': 'rule'}).json(),
    )
    sid = base['study_id']
    _confirm(client, client.post('/api/v1/parse', json={'sample': 'c15', 'question': '换成销售净利率再看一遍', 'mode': 'rule', 'study_id': sid}).json())
    exp = client.post('/api/v1/export', json={'sample': 'c15', 'study_id': sid}).json()
    orig_zip = tmp_path / 'orig_p1b.zip'
    orig_zip.write_bytes(client.get(exp['download_zip_url']).content)
    assert verify_bundle(orig_zip)['ok'] is True

    def _tamper(tag: str, mutator) -> Path:
        out_zip = tmp_path / f'tamper_{tag}.zip'
        with zipfile.ZipFile(orig_zip, 'r') as zin:
            files = {name: zin.read(name) for name in zin.namelist()}
        ev = json.loads(files['evidence.json'].decode('utf-8'))
        mutator(ev)
        ev_bytes = json.dumps(ev, ensure_ascii=False, sort_keys=True, indent=2).encode('utf-8')
        files['evidence.json'] = ev_bytes
        man = json.loads(files['manifest.json'].decode('utf-8'))
        man['files_sha256']['evidence.json'] = hashlib.sha256(ev_bytes).hexdigest()
        files['manifest.json'] = json.dumps(man, ensure_ascii=False, sort_keys=True, indent=2).encode('utf-8')
        with zipfile.ZipFile(out_zip, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
            for name, blob in files.items():
                zout.writestr(name, blob)
        return out_zip

    for tag, fn in [
        ('summary', lambda ev: ev['step_comparisons'][0].__setitem__('summary_zh', '篡改摘要')),
        ('base_label', lambda ev: ev['step_comparisons'][0].__setitem__('base_label', '虚假口径')),
        ('snapshot_id', lambda ev: ev['step_comparisons'][0].__setitem__('snapshot_id', 'fake')),
        ('delete_field', lambda ev: ev.pop('step_comparisons', None)),
        ('duplicate', lambda ev: ev['step_comparisons'].append(dict(ev['step_comparisons'][0]))),
    ]:
        z = _tamper(tag, fn)
        res = verify_bundle(z)
        assert res['ok'] is False, (tag, res)

    # Round 2 P1-B: deleting both evidence.step_comparisons AND manifest.step_comparisons_version while keeping report.md must fail
    out_zip = tmp_path / 'tamper_both_removed.zip'
    with zipfile.ZipFile(orig_zip, 'r') as zin:
        files = {name: zin.read(name) for name in zin.namelist()}
    ev = json.loads(files['evidence.json'].decode('utf-8'))
    ev.pop('step_comparisons', None)
    ev_bytes = json.dumps(ev, ensure_ascii=False, sort_keys=True, indent=2).encode('utf-8')
    files['evidence.json'] = ev_bytes
    man = json.loads(files['manifest.json'].decode('utf-8'))
    man.pop('step_comparisons_version', None)
    man['files_sha256']['evidence.json'] = hashlib.sha256(ev_bytes).hexdigest()
    files['manifest.json'] = json.dumps(man, ensure_ascii=False, sort_keys=True, indent=2).encode('utf-8')
    with zipfile.ZipFile(out_zip, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
        for name, blob in files.items():
            zout.writestr(name, blob)
    assert verify_bundle(out_zip)['ok'] is False


def test_p1c_summary_mode_switch_does_not_claim_reversal_and_replays(tmp_path: Path) -> None:
    from finance_lab.replay import verify_bundle

    # Direction 1: event_rate -> mean_diff
    client1 = TestClient(create_app(tmp_path / 'p1c_a.duckdb'))
    client1.get('/api/v1/workspace', params={'sample': 'c15'})
    b1 = _confirm(client1, client1.post('/api/v1/parse', json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗', 'mode': 'rule'}).json())
    c1 = _confirm(client1, client1.post('/api/v1/parse', json={'sample': 'c15', 'question': '改成比较平均变化', 'mode': 'rule', 'study_id': b1['study_id']}).json())
    cmp1 = c1['execution']['step_comparison']
    assert cmp1 is not None
    assert '方向发生反转' not in cmp1['summary_zh']
    assert '不能直接相减' in cmp1['summary_zh']
    assert [it['label'] for it in cmp1['items']] == ['观察组公司数', '对照组公司数']
    exp1 = client1.post('/api/v1/export', json={'sample': 'c15', 'study_id': b1['study_id']}).json()
    z1 = tmp_path / 'p1c_1.zip'
    z1.write_bytes(client1.get(exp1['download_zip_url']).content)
    assert verify_bundle(z1)['ok'] is True

    # Direction 2: mean_diff -> event_rate
    client2 = TestClient(create_app(tmp_path / 'p1c_b.duckdb'))
    client2.get('/api/v1/workspace', params={'sample': 'c15'})
    b2 = _confirm(client2, client2.post('/api/v1/parse', json={'sample': 'c15', 'question': '2023年应收比营收增速快，次年ROA平均变化差多少', 'mode': 'rule'}).json())
    c2 = _confirm(client2, client2.post('/api/v1/parse', json={'sample': 'c15', 'question': '改成比较下降比例', 'mode': 'rule', 'study_id': b2['study_id']}).json())
    cmp2 = c2['execution']['step_comparison']
    assert cmp2 is not None
    assert '方向发生反转' not in cmp2['summary_zh']
    assert '不能直接相减' in cmp2['summary_zh']
    assert [it['label'] for it in cmp2['items']] == ['观察组公司数', '对照组公司数']
