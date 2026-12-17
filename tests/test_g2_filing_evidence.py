# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-5：与 SEC 报告版本绑定的离线摘录、快照与复算。"""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.filing_evidence import collect
from finance_lab.ops import Panel
from finance_lab.research import ResearchEngine
from finance_lab.research_store import build_research_bundle, verify_research_bundle
from finance_lab.samples import load_sample

SAMPLE = 'us_sic3711'
QUESTION = '特斯拉和福特汽车2025年毛利率谁更高'


@pytest.fixture(scope='module')
def study():
    blob, _, meta = load_sample(SAMPLE)
    engine = ResearchEngine(Panel.from_blob(blob, meta), template='general', currency='USD', client=None)
    record = engine.new_record(QUESTION, SAMPLE, 'auto', None)
    engine.plan(record, {})
    engine.confirm(record)
    return blob, meta, record


def test_api_confirmation_restore_export(tmp_path):
    with TestClient(create_app(tmp_path / 'filings.duckdb')) as client:
        start = client.post('/api/v1/research/start', json={
            'question': QUESTION, 'sample': SAMPLE, 'engine': 'rule', 'mode': 'confirm'}).json()
        assert start['status'] == 'awaiting_confirmation' and 'filing_evidence' not in start
        url = '/api/v1/research/' + start['run_id']
        rec = client.post(url + '/confirm', json={'expected_revision': start['revision']}).json()
        assert rec['usage']['model_calls'] == 0
        reports = rec['filing_evidence']['reports']
        assert client.get(url).json()['filing_evidence']['reports'] == reports
        assert {(r['code'], r['year']) for r in reports} == {(c, y) for c in ('F', 'TSLA') for y in (2024, 2025)}
        for r in reports:
            assert r['url'].startswith('https://www.sec.gov/Archives/edgar/data/')
            assert r['accession'].replace('-', '') in r['url']
            assert r['facts'] and all(f['metric'] == 'gross_margin_pct' and r['name'] in f['label']
                                      and str(r['year']) in f['label'] for f in r['facts'])
            if r['year'] == 2025:
                assert {p['kind'] for p in r['passages']} == {'risk', 'policy', 'segment', 'management'}
        for variant in ('share', 'audit'):
            check = verify_research_bundle(client.get(url + '/export.zip', params={'variant': variant}).content)
            assert check['ok'], check


@pytest.mark.parametrize('key', ['filed', 'period_end', 'accn', 'cik'])
def test_mismatched_snapshot_is_excluded(study, key):
    blob, meta, record = study
    bad = deepcopy(meta)
    if key == 'cik':
        next(m for m in bad['members'] if m['ticker'] == 'F')['cik'] = 1318605
    else:
        del bad['periods']['F']['2025'][key]
    reports = collect(record['results'], Panel.from_blob(blob, bad))
    assert all((r['code'], r['year']) != ('F', 2025) for r in reports)
    assert any(r['code'] == 'TSLA' for r in reports)


@pytest.mark.parametrize('field', ['excerpt', 'reading', 'anchor', 'section', 'accession', 'filed', 'ref', 'display', 'delete'])
def test_rebuilt_manifest_cannot_legitimize_wrong_evidence(study, field):
    blob, meta, original = study
    record = deepcopy(original)
    report = record['filing_evidence']['reports'][0]
    if field == 'delete':
        record.pop('filing_evidence')
    elif field in ('ref', 'display'):
        report['facts'][0][field] = '错误数值'
    elif field in ('accession', 'filed'):
        report[field] = '错误申报版本'
    else:
        report['passages'][0][field] = '因降价导致合并利润下降'
    # 重新构包会同步更新文件哈希与研究摘要。
    result = verify_research_bundle(build_research_bundle(record, blob, meta))
    assert result['files_ok'] and not result['ok'] and result['semantic_status'] == 'failed'
    assert any(m['field'] == 'filing_evidence' for m in result['mismatches'])


def test_cutoff_and_old_version(study):
    blob, meta, record = study
    results = deepcopy(record['results'])
    results.append({'op': 'screen', 'args': {'as_of': '2026-02-01'}})
    reports = collect(results, Panel.from_blob(blob, meta))
    assert {(r['code'], r['year']) for r in reports} == {('F', 2024), ('TSLA', 2024), ('TSLA', 2025)}
    assert collect(record['results'], Panel.from_blob(blob)) == []
    old = deepcopy(record)
    old.pop('filing_evidence')
    old['version'] = 'g1d-research-v1'
    assert verify_research_bundle(build_research_bundle(old, blob, meta))['ok']


def test_diagnosis_does_not_promote_management_views(study):
    blob, meta, _ = study
    observations = []
    for data in (meta, None):
        engine = ResearchEngine(Panel.from_blob(blob, data), template='general', currency='USD', client=None)
        rec = engine.new_record('特斯拉利润为什么下降', SAMPLE, 'auto', None)
        engine.plan(rec, {})
        engine.confirm(rec)
        reports = rec['filing_evidence']['reports']
        assert {r['code'] for r in reports} == ({'TSLA'} if data else set())
        observations.append([(h['id'], h['status']) for h in rec['hypotheses']])
    assert observations[0] and observations[0] == observations[1]


def test_rule_hypothesis_cannot_reverse_direction_with_valid_checks(study):
    blob, meta, _ = study
    engine = ResearchEngine(Panel.from_blob(blob, meta), template='general', currency='USD', client=None)
    record = engine.new_record('特斯拉利润为什么下降', SAMPLE, 'auto', None)
    engine.plan(record, {})
    engine.confirm(record)
    assert verify_research_bundle(build_research_bundle(record, blob, meta))['ok']
    h = record['hypotheses'][0]
    assert '下降' in h['text']
    h['text'] = h['text'].replace('下降', '上升')
    check = verify_research_bundle(build_research_bundle(record, blob, meta))
    assert not check['ok'] and any(m['field'] == 'hypotheses' for m in check['mismatches'])


def test_sales_omit_cost_notes_and_unrelated_metrics(study):
    from finance_lab.ops import run_program

    blob, meta, _ = study
    panel = Panel.from_blob(blob, meta)
    def reports_for(metric):
        step = {'id': 'R1', 'op': 'cross_section', 'args': {'metric': metric, 'year': 2025, 'target': 'TSLA'}}
        return collect(run_program({'steps': [step]}, panel)['results'], panel)

    sales = reports_for('revenue')
    assert [g['code'] for g in sales] == ['TSLA']
    assert [p['kind'] for p in sales[0]['passages']] == ['management', 'segment']
    assert not reports_for('debt_to_assets')


def test_ranking_without_target_does_not_crash() -> None:
    """G2-13 冻结基线时发现：没有目标公司的同业排名（“谁成长最快”）曾因读取 target 而报错。"""
    from finance_lab.filing_evidence import collect
    from finance_lab.ops.engine import run_program
    from finance_lab.ops.panel import Panel
    from finance_lab.samples import load_sample

    blob, _, meta = load_sample('us_sic3711')
    p = Panel.from_blob(blob, meta)
    rec = run_program({'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'metric': 'gross_margin_pct', 'year': 2024}}]}, p)
    assert isinstance(collect(rec['results'], p), list)
