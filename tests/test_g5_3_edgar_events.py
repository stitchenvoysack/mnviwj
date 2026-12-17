from __future__ import annotations

from finance_lab.disclosure import disclosure_entry
from finance_lab.ops import Panel
from finance_lab.sources.edgar.extract import annual_filings, filing_events

SUBMISSIONS = {'filings': {'recent': {
    'form': ['10-K', '10-K/A', '10-Q', '10-K/A'],
    'reportDate': ['2024-12-31', '2024-12-31', '2024-03-31', ''],
    'accessionNumber': ['A0', 'A1', 'Q1', 'A2'],
    'filingDate': ['2025-02-20', '2025-03-10', '2025-04-01', '2025-04-01'],
}}}


def test_edgar_amendments_are_separate_events_and_do_not_change_annual_selection():
    events = filing_events(SUBMISSIONS)
    assert len(events) == 2
    amendment = events[1]
    assert amendment['form'] == '10-K/A' and amendment['basis'] == 'amendment'
    assert amendment['supersedes'] == 'A0'
    assert [f['accn'] for f in annual_filings(SUBMISSIONS)] == ['A0']


def test_amendment_event_enters_disclosure_coverage_as_pending_review():
    blob = b'code,name,industry,year,revenue\nF.US,Ford,Auto,2024,100\n'
    meta = {'disclosure_events': {'F': [dict(filing_events(SUBMISSIONS)[1], revision_id='A1')]}}
    panel = Panel.from_blob(blob, meta)
    out = disclosure_entry(panel, 'F', 2024, '2025-03-01')
    assert out['status'] == 'not_yet_disclosed'
    assert out['amendment_n'] == 0
    later = disclosure_entry(panel, 'F', 2024, '2025-03-15')
    assert later['status'] == 'available'
    assert not later['restated'] and later['amendment_n'] == 1 and later['restatement_pending_n'] == 1
    assert out['version_ids'] == []  # 截止日前看不到未来修订编号
    assert later['version_ids'] == ['A1/A1']
