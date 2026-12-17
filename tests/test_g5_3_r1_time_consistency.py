from __future__ import annotations

from finance_lab.disclosure import disclosure_entry, revision_audit
from finance_lab.ops import Panel, run_program
from tests.test_g5_3_restatements import _book, _raw
from tests.test_g5_3_coverage import CSV, META, _panel


def test_future_conflicting_versions_do_not_pollute_historical_value():
    rows = [_raw(100, '2025-04-30', 'A'), _raw(120, '2025-05-10', 'B'), _raw(140, '2025-05-10', 'C')]
    out = _book(rows, '2025-05-01').window('revenue', 2024, 1, 'single')
    assert out.value == 100 and not out.reason


def test_revision_evidence_is_scoped_by_field_and_query_order():
    revenue = [_raw(100, '2025-04-30', 'A'), _raw(120, '2025-05-10', 'A', revision='r2', basis='amendment')]
    profit = []
    for value, filed, revision, basis in ((11, '2025-04-30', 'r1', 'reported'), (12, '2025-05-10', 'r2', 'amendment')):
        row = _raw(value, filed, 'A', revision=revision, basis=basis)
        row['field'] = 'profit'
        profit.append(row)
    book = _book(revenue + profit)
    r1 = book.window('revenue', 2024, 1, 'single')
    p = book.window('profit', 2024, 1, 'single')
    r2 = book.window('revenue', 2024, 1, 'single')
    assert [v['value'] for v in r1.evidence[0]['revision_history']['versions']] == ['100', '120']
    assert [v['value'] for v in p.evidence[0]['revision_history']['versions']] == ['11', '12']
    assert r2.evidence[0]['revision_history'] == r1.evidence[0]['revision_history']


def test_historical_view_excludes_future_revisions_but_audit_is_post_hoc():
    blob = CSV.encode()
    meta = dict(META)
    meta['disclosure_events'] = {'X': [{'event_id': 'AM24', 'accession': 'AM24', 'revision_id': 'AM24',
                                       'form': '10-K/A', 'basis': 'amendment', 'fiscal_year': 2023,
                                       'period_end': '2023-12-31', 'filed_at': '2024-07-01'}]}
    panel = Panel.from_blob(blob, meta)
    out = disclosure_entry(panel, 'X', 2023, '2024-05-01')
    assert out['version_n'] == 1 and out['last_filed'] == '2024-03-31'
    assert not out['restated'] and out['amendment_n'] == 0
    audit = revision_audit(panel, 'X', 2023)
    assert audit['post_hoc'] and audit['version_n'] == 2 and audit['amendment_n'] == 1
    assert audit['last_filed'] == '2024-07-01'


def test_quarter_revision_history_hides_future_values():
    rows = [_raw(100, '2025-04-30', 'A'), _raw(120, '2025-07-01', 'B', revision='r2', basis='amendment')]
    out = _book(rows, '2025-05-01').window('revenue', 2024, 1, 'single')
    assert out.value == 100
    assert [v['value'] for v in out.evidence[0]['revision_history']['versions']] == ['100']


def test_balanced_cohort_is_constructed_after_as_of_filtering():
    program = {'steps': [{'id': 'R1', 'op': 'coverage', 'args': {
        'metric': 'revenue', 'start_year': 2023, 'end_year': 2024, 'companies': ['X'],
        'sample_mode': 'balanced', 'as_of': '2024-12-31'}}]}
    out = run_program(program, _panel())['results'][0]['output']
    assert out['available_cells'] == 0
    assert out['cohort']['candidates'] == []
    assert all(p['effective'] == [] for p in out['cohort']['periods'])
