# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import json
import threading
from copy import deepcopy
from pathlib import Path

import pytest

from finance_lab.ops import Panel, replay_program, run_program
from finance_lab.research import ResearchEngine, build_limitations, summarize_result
from finance_lab.research_store import ResearchStore, ensure_snapshot, load_snapshot
from finance_lab.research_update import compare_updates, update_capability, update_research


def _csv(revised=False, new_year=False, missing_latest=False, unrelated=False):
    lines = ['code,name,industry,year,revenue,cost_of_revenue,assets']
    for year in (2022, 2023, 2024):
        margin = 38 if revised and year == 2024 else 40
        lines.append(f'X,公司X,测试行业,{year},1000,{1000 * (100 - margin) // 100},{100 + year + (1000 if unrelated else 0)}')
    if new_year:
        cost = '' if missing_latest else 650
        lines.append(f'X,公司X,测试行业,2025,{"" if missing_latest else 1000},{cost},2025')
    return ('\n'.join(lines) + '\n').encode()


def _meta(revised=False, new_year=False, standard=None):
    periods = {}
    for year in (2022, 2023, 2024):
        periods[str(year)] = {'period_end': f'{year}-12-31', 'filed': f'{year + 1}-03-31', 'accn': f'A{year}'}
    if revised:
        periods['2024']['numeric_restatement'] = True
    if new_year:
        periods['2025'] = {'period_end': '2025-12-31', 'filed': '2026-03-31', 'accn': 'A2025'}
    return {'title': '更新测试', 'currency': 'CNY', 'kind': 'test', 'periods': {'X': periods},
            **({'accounting_standard': standard} if standard else {})}


def _record(blob, meta, *, latest=True, as_of=None):
    panel = Panel.from_blob(blob, meta)
    engine = ResearchEngine(panel, template='general', currency='CNY', client=None)
    record = engine.new_record('看看公司 X 的毛利率', 'sample', 'confirm', None)
    if latest:
        period = {'frequency': 'annual', 'range': {'type': 'latest', 'count': 3}}
        if as_of:
            period['as_of'] = as_of
        args = {'company': 'X', 'metrics': ['gross_margin_pct'], 'period': period}
    else:
        args = {'company': 'X', 'metrics': ['gross_margin_pct'], 'years': [2022, 2023, 2024]}
    record['steps'] = [{'op': 'series', 'args': args, 'actor': 'program', 'round': 0}]
    result = run_program({'steps': [{'id': 'R1', 'op': 'series', 'args': args}]}, panel)
    record['program_run'] = {k: v for k, v in result.items() if k not in ('results', 'signals', 'reused')}
    record['results'] = result['results']
    for item in record['results']:
        item['summary'] = summarize_result(item, 'CNY')
    record['status'] = 'done'
    record['limitations'] = build_limitations(record)
    from finance_lab.filing_evidence import VERSION, collect
    record['filing_evidence'] = {'version': VERSION, 'reports': collect(record['results'], panel)}
    engine.conclude(record)
    return record


def _setup(tmp_path, *, latest=True, as_of=None):
    root = tmp_path / 'snapshots'
    blob, meta = _csv(), _meta()
    snapshot = ensure_snapshot(blob, meta, root=root)
    store = ResearchStore(tmp_path / 'research.duckdb')
    original = _record(blob, meta, latest=latest, as_of=as_of)
    original['snapshot'] = snapshot
    store.save('session', original)
    return store, original, root


def _update(store, original, root, revised=True, new_year=True, **kwargs):
    blob = _csv(revised=revised, new_year=new_year, **kwargs)
    meta = _meta(revised=revised, new_year=new_year)
    return update_research(store, 'session', original['run_id'], target_sample='sample', target_blob=blob,
                           target_meta=meta, expected_revision=original['revision'], snapshot_root=root)


def test_update_rolls_latest_years_separates_revision_and_is_idempotent(tmp_path):
    store, original, root = _setup(tmp_path)
    current = _update(store, original, root)
    assert current['run_id'] != original['run_id']
    assert current['update_comparison']['version'] == 'g5-4-comparison-v2'
    assert current['update_of']['run_id'] == original['run_id']
    assert current['usage']['model_calls'] == 0 and current['model_calls'] == []
    points = current['results'][0]['output']['metrics'][0]['points']
    assert [p['year'] for p in points] == [2023, 2024, 2025]
    comparison = current['update_comparison']
    assert comparison['latest']['delta']['fraction'] == '-3/1'
    assert comparison['added_years'] == [2025] and comparison['removed_years'] == [2022]
    assert comparison['withdrawn_years'] == []
    assert len(comparison['adjustments']) == 1
    adjustment = comparison['adjustments'][0]
    assert adjustment['year'] == 2024 and adjustment['delta']['fraction'] == '-2/1'
    assert adjustment['kind'] == 'restatement'
    assert len(comparison['summary']) == 2
    assert '35.00%' in comparison['summary'][0] and '下降 3.00 个百分点' in comparison['summary'][0]
    assert '40.00%' in comparison['summary'][1] and '38.00%' in comparison['summary'][1]
    assert '2.00 个百分点' in comparison['summary'][1]
    assert store.load('session', original['run_id'])['dataset'] == original['dataset']
    assert replay_program({**original['program_run'], 'results': original['results']}, *load_snapshot(original['snapshot']['id'], root=root))['ok']
    assert replay_program({**current['program_run'], 'results': current['results']},
                          *load_snapshot(current['snapshot']['id'], root=root))['ok']
    repeated = _update(store, original, root)
    assert repeated['run_id'] == current['run_id'] and len(store.list('session')) == 2


def test_same_snapshot_and_unrelated_field_change_do_not_create_history(tmp_path):
    store, original, root = _setup(tmp_path)
    latest = update_research(store, 'session', original['run_id'], target_sample='sample',
                             target_blob=_csv(), target_meta=_meta(), expected_revision=0, snapshot_root=root)
    assert latest['run_id'] == original['run_id'] and latest['update_notice']['status'] == 'latest'
    unchanged = _update(store, original, root, revised=False, new_year=False, unrelated=True)
    assert unchanged['run_id'] == original['run_id'] and unchanged['update_notice']['status'] == 'unchanged'
    assert len(store.list('session')) == 1


def test_fixed_years_do_not_roll(tmp_path):
    store, original, root = _setup(tmp_path, latest=False)
    current = _update(store, original, root)
    points = current['results'][0]['output']['metrics'][0]['points']
    assert [p['year'] for p in points] == [2022, 2023, 2024]
    assert current['update_comparison']['added_years'] == []
    assert current['update_comparison']['adjustments'][0]['delta']['fraction'] == '-2/1'
    assert update_capability(original)['fixed_period'] is True


def test_historical_cutoff_is_not_removed(tmp_path):
    store, original, root = _setup(tmp_path, as_of='2024-12-31')
    current = _update(store, original, root, revised=False)
    assert current['run_id'] == original['run_id']
    assert current['update_notice']['status'] == 'unchanged'


def test_missing_latest_year_is_not_replaced_by_prior_year(tmp_path):
    store, original, root = _setup(tmp_path)
    current = _update(store, original, root, revised=False, missing_latest=True)
    latest = current['update_comparison']['latest']
    assert latest['year'] == 2025 and latest['current']['value'] is None and latest['delta'] is None
    assert '缺失' in current['update_comparison']['summary'][0]
    assert '下降' not in current['update_comparison']['summary'][0]


def test_changed_accounting_standard_is_not_numerically_compared(tmp_path):
    store, original, root = _setup(tmp_path)
    blob, meta = _csv(revised=True, new_year=True), _meta(revised=True, new_year=True, standard='新准则')
    current = update_research(store, 'session', original['run_id'], target_sample='sample', target_blob=blob,
                              target_meta=meta, expected_revision=0, snapshot_root=root)
    comparison = current['update_comparison']
    assert comparison['incomparable'] and not comparison['adjustments']
    assert all(x['delta'] is None for x in comparison['incomparable'])
    assert comparison['latest']['delta']['fraction'] == '-3/1'


def test_update_enforces_ownership_revision_snapshot_and_sample(tmp_path):
    store, original, root = _setup(tmp_path)
    with pytest.raises(PermissionError):
        update_research(store, 'other', original['run_id'], target_sample='sample', target_blob=_csv(),
                        target_meta=_meta(), expected_revision=0, snapshot_root=root)
    with pytest.raises(ValueError, match='刷新'):
        update_research(store, 'session', original['run_id'], target_sample='sample', target_blob=_csv(),
                        target_meta=_meta(), expected_revision=1, snapshot_root=root)
    with pytest.raises(PermissionError):
        update_research(store, 'session', original['run_id'], target_sample='other', target_blob=_csv(),
                        target_meta=_meta(), expected_revision=0, snapshot_root=root)


def test_updated_and_original_bundles_replay_independently(tmp_path):
    from finance_lab.research_store import build_research_bundle, verify_research_bundle

    store, original, root = _setup(tmp_path)
    current = _update(store, original, root)
    for record in (original, current):
        blob, meta = load_snapshot(record['snapshot']['id'], root=root)
        previous = None
        if record is current:
            previous_blob, previous_meta = load_snapshot(original['snapshot']['id'], root=root)
            previous = (original, previous_blob, previous_meta)
        bundle = build_research_bundle(record, blob, meta, previous=previous)
        verdict = verify_research_bundle(bundle)
        assert verdict['ok'], verdict['mismatches']
    changed = deepcopy(current)
    changed['update_comparison']['summary'][0] = '篡改后的对照'
    blob, meta = load_snapshot(current['snapshot']['id'], root=root)
    bundle = build_research_bundle(changed, blob, meta)
    assert not verify_research_bundle(bundle)['ok']


def test_joint_baseline_delta_and_summary_tampering_is_rejected(tmp_path):
    from finance_lab.research_store import build_research_bundle, verify_research_bundle
    from finance_lab.research_update import _comparison_summary

    store, original, root = _setup(tmp_path)
    current = _update(store, original, root)
    previous_blob, previous_meta = load_snapshot(original['snapshot']['id'], root=root)
    blob, meta = load_snapshot(current['snapshot']['id'], root=root)
    previous = (original, previous_blob, previous_meta)

    changed = deepcopy(current)
    latest = changed['update_comparison']['latest']
    latest['previous']['value'] = {'value': 30, 'fraction': '30/1'}
    latest['delta'] = {'value': 5, 'fraction': '5/1'}
    changed['update_comparison']['summary'] = _comparison_summary(changed['update_comparison'])
    assert '上升 5.00 个百分点' in changed['update_comparison']['summary'][0]
    bundle = build_research_bundle(changed, blob, meta, previous=previous)
    verdict = verify_research_bundle(bundle)
    assert not verdict['ok'] and any(m['field'] == 'update_comparison' for m in verdict['mismatches'])

    changed = deepcopy(current)
    adjustment = changed['update_comparison']['adjustments'][0]
    adjustment['previous']['value'] = {'value': 30, 'fraction': '30/1'}
    adjustment['delta'] = {'value': 8, 'fraction': '8/1'}
    changed['update_comparison']['summary'] = _comparison_summary(changed['update_comparison'])
    assert '上调 8.00 个百分点' in changed['update_comparison']['summary'][1]
    bundle = build_research_bundle(changed, blob, meta, previous=previous)
    assert not verify_research_bundle(bundle)['ok']


def test_update_comparison_without_previous_inputs_is_explicitly_unverifiable(tmp_path):
    import io
    import zipfile
    from finance_lab.research_store import build_research_bundle, verify_research_bundle

    store, original, root = _setup(tmp_path)
    current = _update(store, original, root)
    blob, meta = load_snapshot(current['snapshot']['id'], root=root)
    bundle = build_research_bundle(current, blob, meta)
    with zipfile.ZipFile(io.BytesIO(bundle)) as zf:
        manifest = json.loads(zf.read('manifest.json'))
    assert manifest['comparison_replay_status'] == 'missing_previous_inputs'
    verdict = verify_research_bundle(bundle)
    assert not verdict['ok'] and any('对照不可独立复算' in m['message'] for m in verdict['mismatches'])


def test_concurrent_updates_are_atomic_and_return_the_same_record(tmp_path):
    store, original, root = _setup(tmp_path)
    barrier = threading.Barrier(2)
    find_update = store.find_update

    def synchronized_find(*args):
        found = find_update(*args)
        barrier.wait(timeout=10)
        return found

    store.find_update = synchronized_find
    results, errors = [], []

    def run():
        try:
            results.append(_update(store, original, root))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert len(results) == 2 and results[0]['run_id'] == results[1]['run_id']
    assert len(store.list('session')) == 2


@pytest.mark.parametrize('years,missing,new_year', [([2022, 2023], [2024], False),
                                                   ([2023, 2024], [2022], False),
                                                   ([2024, 2025], [2022, 2023], True)])
def test_disappearing_years_are_not_misreported_as_normal_rollover(tmp_path, years, missing, new_year):
    store, original, root = _setup(tmp_path)
    lines = _csv(new_year=new_year).decode().splitlines()
    blob = ('\n'.join([lines[0]] + [line for line in lines[1:] if int(line.split(',')[3]) in years]) + '\n').encode()
    meta = _meta(new_year=new_year)
    meta['periods']['X'] = {str(y): v for y, v in meta['periods']['X'].items() if int(y) in years}
    current = update_research(store, 'session', original['run_id'], target_sample='sample', target_blob=blob,
                              target_meta=meta, expected_revision=0, snapshot_root=root)
    comparison = current['update_comparison']
    assert current['run_id'] != original['run_id'] and comparison['withdrawn_years'] == missing
    assert '撤回或覆盖收缩' in comparison['summary'][-1]
    assert store.load('session', original['run_id'])['dataset'] == original['dataset']


def test_v1_update_record_from_e921466_still_exports_and_replays():
    from finance_lab.research_store import build_research_bundle, verify_research_bundle

    path = Path(__file__).resolve().parent / 'fixtures' / 'g5_history' / 'g5_4_v1_update.json'
    fixture = json.loads(path.read_text())
    current = fixture['current']
    assert current['update_comparison']['version'] == 'g5-4-comparison-v1'
    assert 'withdrawn_years' not in current['update_comparison']
    previous = (fixture['original'], fixture['previous']['csv'].encode(), fixture['previous']['meta'])
    bundle = build_research_bundle(current, fixture['current_data']['csv'].encode(), fixture['current_data']['meta'],
                                   previous=previous)
    verdict = verify_research_bundle(bundle)
    assert verdict['ok'], verdict['mismatches']


def test_updated_export_api_includes_verifiable_previous_snapshot(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from finance_lab import api as api_module
    from finance_lab import research_store
    from finance_lab.api import create_app
    from finance_lab.research_store import verify_research_bundle
    from finance_lab.samples import BUILTIN_SAMPLES

    root = tmp_path / 'snapshots'
    monkeypatch.setattr(research_store, 'SNAPSHOT_ROOT', root)
    csv_path, meta_path = tmp_path / 'panel.csv', tmp_path / 'panel.json'
    base_meta = {**_meta(), 'schema_version': '2.0', 'source': '本地更新验收', 'unit': '元', 'scope': '合并',
                 'kind': 'akshare_em', 'industry_version': 'test-v1', 'as_of': '2026-12-20',
                 'columns': {'revenue': 'OPERATE_INCOME', 'cost_of_revenue': 'OPERATE_COST', 'assets': 'TOTAL_ASSETS'}}
    csv_path.write_bytes(_csv())
    meta_path.write_text(json.dumps(base_meta))
    monkeypatch.setitem(BUILTIN_SAMPLES, 'g54_api', ('更新 API 测试', csv_path, '测试行业'))
    monkeypatch.setattr(api_module, '_SAMPLE_CATALOG', [
        {'key': 'g54_api', 'title': '更新 API 测试', 'description': '本地合成'}])
    store = ResearchStore(tmp_path / 'api.duckdb')
    original = _record(_csv(), base_meta)
    original['sample'] = 'g54_api'
    original['snapshot'] = ensure_snapshot(_csv(), base_meta)
    store.save('session', original)
    client = TestClient(create_app(tmp_path / 'api.duckdb'))
    client.cookies.set('fl_session_id', 'session')

    meta_path.write_text(json.dumps({**base_meta, 'periods': _meta(revised=True, new_year=True)['periods']}))
    csv_path.write_bytes(_csv(revised=True, new_year=True))
    updated = client.post(f"/api/v1/research/{original['run_id']}/update", json={'expected_revision': 0})
    assert updated.status_code == 200, updated.text
    assert updated.json()['run_id'] != original['run_id']
    exported = client.get(f"/api/v1/research/{updated.json()['run_id']}/export.zip")
    assert exported.status_code == 200
    verdict = verify_research_bundle(exported.content)
    assert verdict['ok'], verdict['mismatches']


def test_research_update_api_uses_current_published_sample_without_model():
    from tests.g3_baseline import environment

    with environment() as env:
        parsed = env.client.post('/api/v1/parse', json={
            'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'mode': 'rule'}).json()
        confirmed = env.client.post('/api/v1/confirm', json={'sample': 'c15', **{k: parsed[k] for k in (
            'candidate_digest', 'operation_id', 'expected_revision')}}).json()
        result_id = confirmed['execution']['e1']['result_id']
        started = env.client.post(f'/api/v1/records/{result_id}/research')
        assert started.status_code == 200, started.text
        record = started.json()
        assert record['status'] == 'done' and record['update_capability']['supported'], record['steps']
        response = env.client.post(f"/api/v1/research/{record['run_id']}/update",
                                   json={'expected_revision': record['revision']})
        assert response.status_code == 200, response.text
        out = response.json()
        assert out['run_id'] == record['run_id'] and out['update_notice']['status'] == 'latest'
        assert out['usage']['model_calls'] == record['usage']['model_calls'] == 0
        stale = env.client.post(f"/api/v1/research/{record['run_id']}/update", json={'expected_revision': 99})
        assert stale.status_code == 409 and '刷新' in stale.text
        complex_study = env.client.post('/api/v1/research/start', json={
            'sample': 'c15', 'question': '贵州茅台2021到2024年毛利率', 'mode': 'auto', 'engine': 'rule',
            'token': 'tok-g54-complex'}).json()
        assert complex_study['status'] == 'done' and not complex_study['update_capability']['supported']
        rejected = env.client.post(f"/api/v1/research/{complex_study['run_id']}/update",
                                   json={'expected_revision': complex_study['revision']})
        assert rejected.status_code == 400 and '单公司单指标年度走势' in rejected.text
