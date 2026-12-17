"""Pure extraction of canonical annual values from EDGAR companyfacts (no I/O).

Rules (recorded in sample metadata):
- Annual values come from original ``10-K`` forms; ``10-K/A`` amendments are recorded as separate disclosure events, not silently adopted.
- Fiscal-year label: period end in June or later counts as that calendar year,
  otherwise the previous year (a year ending 2025-01-31 is fiscal 2024).
- A value is the one first reported in that year's 10-K (same accession number and
  period end; flows must span 350–380 days). If that 10-K lacks the tag, the
  comparative figure from the earliest later 10-K is used and noted.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Iterable

from ..base import CompanyYear, FieldValue
from .concepts import CONCEPTS, SGA_NOTE, SGA_TAG, TEMPLATE_CONCEPTS

FLOW_MIN_DAYS = 350
FLOW_MAX_DAYS = 380


from ..base import fiscal_year_label  # noqa: E402,F401  B7-0 起各市场共用


def annual_filings(submissions: dict) -> list[dict[str, Any]]:
    """Original 10-K filings from a submissions document, one per fiscal year (earliest filed wins)."""
    recent = (submissions.get('filings') or {}).get('recent') or {}
    forms = recent.get('form') or []
    out: dict[int, dict[str, Any]] = {}
    for i, form in enumerate(forms):
        if form != '10-K':
            continue
        report_date = (recent.get('reportDate') or [''])[i]
        if not report_date:
            continue
        rec = {
            'accn': recent['accessionNumber'][i],
            'form': form,
            'filed': recent['filingDate'][i],
            'period_end': report_date,
            'fiscal_year': fiscal_year_label(report_date),
        }
        prev = out.get(rec['fiscal_year'])
        if prev is None or rec['filed'] < prev['filed']:
            out[rec['fiscal_year']] = rec
    return sorted(out.values(), key=lambda r: r['fiscal_year'])


def filing_events(submissions: dict) -> list[dict[str, Any]]:
    """原始 10-K 与 10-K/A 的事件清单；修订关联到同报告期的原始申报，不改动年度取值。"""
    recent = (submissions.get('filings') or {}).get('recent') or {}
    forms = recent.get('form') or []
    originals: dict[str, dict[str, Any]] = {}
    out = []
    for i, form in enumerate(forms):
        if form not in ('10-K', '10-K/A'):
            continue
        period_end = (recent.get('reportDate') or [''])[i]
        accn = (recent.get('accessionNumber') or [''])[i]
        filed = (recent.get('filingDate') or [''])[i]
        if not period_end or not accn or not filed:
            continue
        event = {'event_id': accn, 'accession': accn, 'form': form, 'filed_at': filed,
                 'period_end': period_end, 'fiscal_year': fiscal_year_label(period_end),
                 'basis': 'amendment' if form == '10-K/A' else 'reported',
                 'amendment_filing': form == '10-K/A', 'review_status': 'pending', 'numeric_restatement': False}
        out.append(event)
        if form == '10-K':
            previous = originals.get(period_end)
            if previous is None or filed < previous['filed_at']:
                originals[period_end] = event
    for event in out:
        if event['basis'] == 'amendment':
            original = originals.get(event['period_end'])
            event['supersedes'] = original['event_id'] if original else None
    return sorted(out, key=lambda e: (e['filed_at'], e['event_id']))


def annual_filings_from_facts(facts: dict) -> list[dict[str, Any]]:
    """Original 10-K filings recovered from companyfacts (each fact carries accn, form, filed).

    Used when the submissions 'recent' list does not reach back far enough (large filers
    submit thousands of other forms). The period end is the latest period end reported
    in that filing's us-gaap facts.
    """
    by_accn: dict[str, dict[str, Any]] = {}
    for node in ((facts.get('facts') or {}).get('us-gaap') or {}).values():
        for f in (node.get('units') or {}).get('USD') or []:
            if f.get('form') != '10-K' or not f.get('accn') or not f.get('end'):
                continue
            rec = by_accn.setdefault(f['accn'], {'accn': f['accn'], 'form': '10-K', 'filed': f.get('filed') or '', 'period_end': f['end']})
            if f['end'] > rec['period_end']:
                rec['period_end'] = f['end']
            if f.get('filed') and f['filed'] < rec['filed']:
                rec['filed'] = f['filed']
    out: dict[int, dict[str, Any]] = {}
    for rec in by_accn.values():
        rec['fiscal_year'] = fiscal_year_label(rec['period_end'])
        prev = out.get(rec['fiscal_year'])
        if prev is None or rec['filed'] < prev['filed']:
            out[rec['fiscal_year']] = rec
    return sorted(out.values(), key=lambda r: r['fiscal_year'])


def merge_filings(primary: list[dict], extra: list[dict]) -> list[dict]:
    """Submissions-derived filings win; companyfacts-derived ones only fill missing years."""
    have = {f['fiscal_year'] for f in primary}
    return sorted(primary + [f for f in extra if f['fiscal_year'] not in have], key=lambda r: r['fiscal_year'])


def _usd_facts(facts: dict, tag: str) -> list[dict]:
    node = ((facts.get('facts') or {}).get('us-gaap') or {}).get(tag)
    if not node:
        return []
    units = node.get('units') or {}
    return units.get('USD') or []


def _matches_period(f: dict, kind: str, period_end: str) -> bool:
    if f.get('end') != period_end:
        return False
    start = f.get('start')
    if kind == 'instant':
        return start is None
    if not start:
        return False
    days = (date.fromisoformat(period_end) - date.fromisoformat(start)).days
    return FLOW_MIN_DAYS <= days <= FLOW_MAX_DAYS


def _find(facts: dict, tag: str, kind: str, filing: dict, later: list[dict]) -> tuple[dict | None, str | None]:
    """Fact for this tag/period from the year's own 10-K, else from the earliest later 10-K."""
    candidates = [f for f in _usd_facts(facts, tag) if _matches_period(f, kind, filing['period_end'])]
    if not candidates:
        return None, None
    own = [f for f in candidates if f.get('accn') == filing['accn']]
    if own:
        return own[0], None
    later_accns = {r['accn']: r for r in later}
    from_later = sorted(
        (f for f in candidates if f.get('accn') in later_accns and str(f.get('form', '')).startswith('10-K')),
        key=lambda f: f.get('filed') or '',
    )
    if from_later:
        return from_later[0], '原始 10-K 未披露，取自后续年报的比较期数据'
    return None, None


def _present_any_kind(facts: dict, tag: str, filing: dict, later: list[dict]) -> bool:
    """Whether a tag is reported for this period as either a balance or a flow item."""
    return any(_find(facts, tag, k, filing, later)[0] is not None for k in ('instant', 'flow'))


def _value_state(v: Decimal) -> str:
    return 'reported_zero' if v == 0 else 'reported'


def _fv(fact: dict, tag: str, note: str | None, extra_note: str | None) -> FieldValue:
    v = Decimal(str(fact['val']))
    notes = [n for n in (note, extra_note) if n]
    return FieldValue(
        value=v,
        state=_value_state(v),
        concept=f'us-gaap:{tag}',
        accn=fact.get('accn'),
        form=fact.get('form'),
        filed=fact.get('filed'),
        period_end=fact.get('end'),
        period_start=fact.get('start'),
        note='；'.join(notes) or None,
    )


def extract_field(facts: dict, field: str, filing: dict, later: list[dict], template: str = 'general') -> FieldValue:
    spec = TEMPLATE_CONCEPTS.get(template, {}).get(field) or CONCEPTS[field]
    kind = spec['kind']
    notes = spec.get('notes') or {}
    all_note = spec.get('all_note')

    for tag in spec['tags']:
        fact, later_note = _find(facts, tag, kind, filing, later)
        if fact is not None:
            return _fv(fact, tag, notes.get(tag) or all_note, later_note)

    for d in spec.get('derive') or []:
        if any(_present_any_kind(facts, t, filing, later) for t in d.get('requires_absent', [])):
            continue
        parts: list[tuple[int, dict]] = []
        ok = True
        for sign, tags in ((1, d['plus']), (-1, d['minus'])):
            for t in tags:
                f, _ = _find(facts, t, kind, filing, later)
                if f is None:
                    ok = False
                    break
                parts.append((sign, f))
            if not ok:
                break
        if not ok or not parts:
            continue
        total = sum((sign * Decimal(str(f['val'])) for sign, f in parts), Decimal(0))
        accns = sorted({f.get('accn') for _, f in parts if f.get('accn')})
        return FieldValue(
            value=total,
            state=_value_state(total),
            concept=f"derived: {d['formula']}",
            accn=accns[0] if len(accns) == 1 else ','.join(accns),
            form='10-K',
            filed=max(f['filed'] for _, f in parts) if all(f.get('filed') for _, f in parts) else None,
            period_start=parts[0][1].get('start') if len({f.get('start') for _, f in parts}) == 1 else None,
            period_end=filing['period_end'],
            note=d.get('note'),
        )

    note = spec.get('absent_note')
    if spec.get('sga_note') and _find(facts, SGA_TAG, kind, filing, later)[0] is not None:
        note = SGA_NOTE
    return FieldValue(value=None, state='not_separately_reported', period_end=filing['period_end'], note=note or '该年报未披露此科目')


def extract_company_years(
    facts: dict,
    filings: list[dict],
    years: Iterable[int],
    *,
    code: str,
    name: str,
    template: str = 'general',
) -> tuple[list[CompanyYear], list[int]]:
    """Canonical rows for the requested fiscal years; also returns the years with no 10-K."""
    by_year = {f['fiscal_year']: f for f in filings}
    rows: list[CompanyYear] = []
    missing: list[int] = []
    for y in years:
        filing = by_year.get(y)
        if filing is None:
            missing.append(y)
            continue
        later = [f for f in filings if f['filed'] > filing['filed']]
        row = CompanyYear(code=code, name=name, year=y, period_end=filing['period_end'], accn=filing['accn'],
                          filed=filing.get('filed'))
        for field in CONCEPTS:
            row.fields[field] = extract_field(facts, field, filing, later, template)
        rows.append(row)
    return rows, missing
