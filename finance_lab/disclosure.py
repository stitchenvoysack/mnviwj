# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G5-3：报告期、披露日、版本与截止日状态的统一只读视图。

as_of 视图只含当时可见版本；revision_audit 是明确标记的事后完整审计。
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any

STATUS_ZH = {
    'available': '截止日可用', 'not_yet_disclosed': '截止日尚未披露', 'unknown_date': '披露日期未知',
    'no_disclosure': '没有披露记录', 'partial': '部分报告或指标可用',
}


def available_at(item: Any) -> str | None:
    """版本实际可用日：显式 available_at 优先，其次 em@更新日，最后才是原始披露日。"""
    if isinstance(item, dict):
        explicit = item.get('available_at')
        revision = str(item.get('revision_id') or '')
        filed = item.get('filed_at') or item.get('filed')
    else:
        explicit = getattr(item, 'available_at', None)
        revision = str(getattr(item, 'revision_id', '') or '')
        filed = getattr(item, 'filed_at', None)
    filed_text = str(filed) if filed else None
    candidate = str(explicit) if explicit else (revision[3:] if revision.startswith('em@') else filed_text)
    if candidate is None:
        return None
    try:
        available = date.fromisoformat(candidate)
        original = date.fromisoformat(filed_text) if filed_text else None
    except ValueError as exc:
        raise ValueError('披露日期或版本可用日无效') from exc
    if original and available < original:
        raise ValueError('版本可用日不得早于原始披露日')
    return candidate


def field_available_at(period: dict, field: str | None = None) -> str | None:
    """年度字段的独立原始披露日也服从同一版本可用日规则。"""
    if field is None or field not in (period.get('field_filed') or {}):
        return available_at(period)
    item = dict(period)
    item.pop('filed_at', None)
    item['filed'] = period['field_filed'][field]
    return available_at(item)


def _group() -> dict[str, Any]:
    return {'dates': [], 'versions': set(), 'slot_versions': {}, 'sources': set(), 'amendments': set(),
            'numeric_restatements': set(), 'version_dates': {}, 'version_sources': {}, 'has_records': False}


def _add(group: dict, version: tuple[str, str], *, filed: Any, slot: tuple, source: str | None,
         amendment: bool, numeric_restatement: bool = False, available: Any = None) -> None:
    group['has_records'] = True
    usable = available or filed
    if usable:
        group['dates'].append(str(usable))
    if not any(version):
        return
    group['versions'].add(version)
    group['slot_versions'].setdefault(slot, set()).add(version)
    if usable:
        group['version_dates'][version] = str(usable)
    if source:
        group['sources'].add(source)
        group['version_sources'][version] = source
    if amendment:
        group['amendments'].add(version)
    if numeric_restatement:
        group['numeric_restatements'].add(version)


def _public_group(group: dict, as_of: str | None) -> dict[str, Any]:
    versions = {v for v in group['versions'] if not as_of or group['version_dates'].get(v) and group['version_dates'][v] <= as_of}
    slots = {slot: {v for v in values if v in versions} for slot, values in group['slot_versions'].items()}
    slots = {slot: values for slot, values in slots.items() if values}
    dates = sorted({d for d in group['dates'] if not as_of or d <= as_of})
    amendments = group['amendments'] & versions
    numeric = group['numeric_restatements'] & versions
    if not group['has_records']:
        status = 'no_disclosure'
    elif as_of and not dates:
        status = 'unknown_date' if not group['dates'] else 'not_yet_disclosed'
    else:
        status = 'available'
    return {'status': status, 'status_zh': STATUS_ZH[status], 'dates': dates, 'versions': versions, 'slots': slots,
            'amendments': amendments, 'numeric_restatements': numeric,
            'sources': sorted({group['version_sources'][v] for v in versions if v in group['version_sources']}),
            'has_records': group['has_records'], 'known_date': bool(group['dates'])}


def disclosure_entry(panel, code: str, year: int, as_of: str | None = None, metric: str | None = None) -> dict[str, Any]:
    period = panel.period(code, year) or {}
    annual = _group()
    if period:
        annual['has_records'] = True
        for field in (period.get('field_filed') or {}):
            value = field_available_at(period, field)
            if value:
                annual['dates'].append(value)
        accn = period.get('accn')
        version = (str(accn or ''), str(period.get('revision_id') or accn or ''))
        _add(annual, version, filed=period.get('filed'), slot=(year, None, 'FY', period.get('period_end')),
             source=period.get('source'), amendment=period.get('basis') == 'amendment',
             numeric_restatement=period.get('numeric_restatement') is True, available=available_at(period))

    quarterly = _group()
    raw = (panel.quarter_data or {}).get(code, {}).get(str(year), [])
    for item in raw:
        p = item.get('period') or {}
        version = (str(item.get('accession') or ''), str(item.get('revision_id') or item.get('accession') or ''))
        _add(quarterly, version, filed=item.get('filed_at'),
             slot=(p.get('fiscal_year'), p.get('fiscal_quarter'), p.get('period_type'), p.get('period_end')),
             source=item.get('source'), amendment=item.get('basis') == 'amendment',
             numeric_restatement=item.get('numeric_restatement') is True, available=available_at(item))

    events = [e for e in (getattr(panel, 'disclosure_events', None) or {}).get(code, []) if e.get('fiscal_year') == year]
    for event in events:
        accn = event.get('accession') or event.get('event_id')
        version = (str(accn or ''), str(event.get('revision_id') or accn or ''))
        _add(annual, version, filed=event.get('filed_at'), slot=(year, None, 'FY', event.get('period_end')),
             source='edgar', amendment=event.get('basis') == 'amendment',
             numeric_restatement=event.get('numeric_restatement') is True or event.get('review_status') == 'numeric_restatement',
             available=available_at(event))

    groups = {name: _public_group(group, as_of) for name, group in (('annual', annual), ('quarterly', quarterly))}
    dates = sorted({d for group in groups.values() for d in group['dates']})
    versions = set().union(*(g['versions'] for g in groups.values()))
    slots = [slot for g in groups.values() for slot in g['slots'].values()]
    amendments = set().union(*(g['amendments'] for g in groups.values()))
    numeric = set().union(*(g['numeric_restatements'] for g in groups.values()))
    statuses = {g['status'] for g in groups.values() if g['has_records']}

    metric_info = None
    if metric:
        value, reason = panel.metric(code, metric, year)
        filed = panel.field_availability(code, year, [metric]) if value is not None else None
        metric_status = ('no_disclosure' if value is None else 'unknown_date' if as_of and not filed
                         else 'not_yet_disclosed' if as_of and filed > as_of else 'available')
        metric_info = {'metric_id': metric, 'status': metric_status, 'status_zh': STATUS_ZH[metric_status],
                       'filed': filed if not as_of or filed and filed <= as_of else None, 'reason': reason}
        statuses.add(metric_status)
    if not statuses:
        statuses.add('no_disclosure')
    status = statuses.pop() if len(statuses) == 1 else 'partial'

    by_report = {}
    for name, group in groups.items():
        by_report[name] = {'status': group['status'], 'status_zh': group['status_zh'],
                           'first_filed': group['dates'][0] if group['dates'] else None,
                           'last_filed': group['dates'][-1] if group['dates'] else None,
                           'version_n': len(group['versions']), 'period_n': len(group['slots']),
                           'version_ids': sorted(f'{a}/{r}' for a, r in group['versions']),
                           'amendment_n': len(group['amendments']),
                           'multiple_versions': any(len(v) > 1 for v in group['slots'].values()),
                           'sources': group['sources']}
    return {
        'company': code, 'year': year, 'status': status, 'status_zh': STATUS_ZH[status],
        'period_end': period.get('period_end') or next((r.get('period', {}).get('period_end') for r in raw if r.get('period')), None),
        'first_filed': dates[0] if dates else None, 'last_filed': dates[-1] if dates else None,
        'as_of': as_of, 'available_n': len(dates), 'unknown_date': not any(g['known_date'] for g in groups.values()),
        'version_n': len(versions), 'period_n': len(slots),
        'version_ids': sorted(f'{a}/{r}' for a, r in versions),
        'amendment_n': len(amendments), 'restatement_pending_n': len(amendments - numeric),
        'restated_period_n': sum(len(v) > 1 for v in slots), 'multiple_versions': any(len(v) > 1 for v in slots),
        'restated': bool(numeric),
        'sources': sorted(set().union(*(g['sources'] for g in groups.values()))),
        'accounting_standard': period.get('accounting_standard') or panel.accounting_standard,
        'by_report': by_report, 'metric': metric_info,
    }


def legacy_v8_disclosure_entry(panel, code: str, year: int, as_of: str | None = None) -> dict[str, Any]:
    """完整的 v8 输出契约，仅供重放；新的历史研究使用 as_of 隔离后的当前契约。"""
    period = panel.period(code, year) or {}
    raw = (panel.quarter_data or {}).get(code, {}).get(str(year), [])
    dates, versions, sources, amendments = [], set(), set(), set()
    slot_versions: dict[tuple, set] = {}
    for value in (period.get('field_filed') or {}).values():
        if value:
            dates.append(str(value))
    if period.get('filed'):
        dates.append(str(period['filed']))
    if period.get('accn'):
        version = (str(period['accn']), str(period.get('revision_id') or period['accn']))
        versions.add(version)
        slot_versions.setdefault((year, None, 'FY', period.get('period_end')), set()).add(version)
    for item in raw:
        filed = item.get('filed_at')
        if filed:
            dates.append(str(filed))
        version = (str(item.get('accession') or ''), str(item.get('revision_id') or ''))
        versions.add(version)
        p = item.get('period') or {}
        slot = (p.get('fiscal_year'), p.get('fiscal_quarter'), p.get('period_type'), p.get('period_end'))
        slot_versions.setdefault(slot, set()).add(version)
        if item.get('source'):
            sources.add(str(item['source']))
        if item.get('basis') == 'amendment':
            amendments.add(version)
    events = [e for e in (getattr(panel, 'disclosure_events', None) or {}).get(code, []) if e.get('fiscal_year') == year]
    for event in events:
        filed = event.get('filed_at')
        if filed:
            dates.append(str(filed))
        accn = event.get('accession') or event.get('event_id') or ''
        version = (str(accn), str(event.get('revision_id') or accn))
        versions.add(version)
        slot_versions.setdefault((year, None, 'FY', event.get('period_end')), set()).add(version)
        if event.get('basis') == 'amendment':
            amendments.add(version)
        sources.add('edgar')
    dates = sorted(set(dates))
    versions.discard(('', ''))
    if not period and not raw and not events:
        status = 'no_disclosure'
    elif as_of and not dates:
        status = 'unknown_date'
    elif as_of and not any(d <= as_of for d in dates):
        status = 'not_yet_disclosed'
    else:
        status = 'available'
    return {
        'company': code, 'year': year, 'status': status, 'status_zh': STATUS_ZH[status],
        'period_end': period.get('period_end') or next((r.get('period', {}).get('period_end') for r in raw if r.get('period')), None),
        'first_filed': dates[0] if dates else None, 'last_filed': dates[-1] if dates else None,
        'as_of': as_of, 'available_n': sum(d <= as_of for d in dates) if as_of else len(dates),
        'unknown_date': not dates, 'version_n': len(versions), 'period_n': len(slot_versions),
        'version_ids': sorted(f'{a}/{r}' for a, r in versions), 'amendment_n': len(amendments),
        'restated_period_n': sum(len(v) > 1 for v in slot_versions.values()),
        'multiple_versions': any(len(v) > 1 for v in slot_versions.values()),
        'restated': bool(amendments), 'sources': sorted(sources),
        'accounting_standard': period.get('accounting_standard') or panel.accounting_standard,
    }


def legacy_v8_late_disclosure_entry(panel, code: str, year: int, as_of: str | None = None,
                                    metric: str | None = None) -> dict[str, Any]:
    """3e0b5c5 的晚期 v8 披露契约，仅供该版本记录重放。"""
    def add(group, version, *, filed, slot, source, amendment, numeric_restatement=False):
        group['has_records'] = True
        if not any(version):
            return
        group['versions'].add(version)
        group['slot_versions'].setdefault(slot, set()).add(version)
        if filed:
            group['dates'].append(str(filed))
            group['version_dates'][version] = str(filed)
        if source:
            group['sources'].add(source)
            group['version_sources'][version] = source
        if amendment:
            group['amendments'].add(version)
        if numeric_restatement:
            group['numeric_restatements'].add(version)

    period = panel.period(code, year) or {}
    annual, quarterly = _group(), _group()
    if period:
        annual['has_records'] = True
        for value in (period.get('field_filed') or {}).values():
            if value:
                annual['dates'].append(str(value))
        accn = period.get('accn')
        add(annual, (str(accn or ''), str(period.get('revision_id') or accn or '')),
            filed=period.get('filed'), slot=(year, None, 'FY', period.get('period_end')),
            source=period.get('source'), amendment=period.get('basis') == 'amendment',
            numeric_restatement=period.get('numeric_restatement') is True)
    raw = (panel.quarter_data or {}).get(code, {}).get(str(year), [])
    for item in raw:
        p = item.get('period') or {}
        add(quarterly, (str(item.get('accession') or ''), str(item.get('revision_id') or item.get('accession') or '')),
            filed=item.get('filed_at'),
            slot=(p.get('fiscal_year'), p.get('fiscal_quarter'), p.get('period_type'), p.get('period_end')),
            source=item.get('source'), amendment=item.get('basis') == 'amendment',
            numeric_restatement=item.get('numeric_restatement') is True)
    events = [e for e in (getattr(panel, 'disclosure_events', None) or {}).get(code, []) if e.get('fiscal_year') == year]
    for event in events:
        accn = event.get('accession') or event.get('event_id')
        add(annual, (str(accn or ''), str(event.get('revision_id') or accn or '')),
            filed=event.get('filed_at'), slot=(year, None, 'FY', event.get('period_end')),
            source='edgar', amendment=event.get('basis') == 'amendment',
            numeric_restatement=event.get('numeric_restatement') is True or event.get('review_status') == 'numeric_restatement')
    groups = {name: _public_group(group, as_of) for name, group in (('annual', annual), ('quarterly', quarterly))}
    dates = sorted({d for group in groups.values() for d in group['dates']})
    versions = set().union(*(g['versions'] for g in groups.values()))
    slots = [slot for g in groups.values() for slot in g['slots'].values()]
    amendments = set().union(*(g['amendments'] for g in groups.values()))
    numeric = set().union(*(g['numeric_restatements'] for g in groups.values()))
    statuses = {g['status'] for g in groups.values() if g['has_records']}
    metric_info = None
    if metric:
        value, reason = panel.metric(code, metric, year)
        filed = (panel.field_availability(code, year, [metric], use_available_at=False)
                 if value is not None else None)
        metric_status = ('no_disclosure' if value is None else 'unknown_date' if as_of and not filed
                         else 'not_yet_disclosed' if as_of and filed > as_of else 'available')
        metric_info = {'metric_id': metric, 'status': metric_status, 'status_zh': STATUS_ZH[metric_status],
                       'filed': filed, 'reason': reason}
        statuses.add(metric_status)
    if not statuses:
        statuses.add('no_disclosure')
    status = statuses.pop() if len(statuses) == 1 else 'partial'
    by_report = {}
    for name, group in groups.items():
        by_report[name] = {'status': group['status'], 'status_zh': group['status_zh'],
                           'first_filed': group['dates'][0] if group['dates'] else None,
                           'last_filed': group['dates'][-1] if group['dates'] else None,
                           'version_n': len(group['versions']), 'period_n': len(group['slots']),
                           'version_ids': sorted(f'{a}/{r}' for a, r in group['versions']),
                           'amendment_n': len(group['amendments']),
                           'multiple_versions': any(len(v) > 1 for v in group['slots'].values()),
                           'sources': group['sources']}
    return {
        'company': code, 'year': year, 'status': status, 'status_zh': STATUS_ZH[status],
        'period_end': period.get('period_end') or next((r.get('period', {}).get('period_end') for r in raw if r.get('period')), None),
        'first_filed': dates[0] if dates else None, 'last_filed': dates[-1] if dates else None,
        'as_of': as_of, 'available_n': len(dates), 'unknown_date': not dates,
        'version_n': len(versions), 'period_n': len(slots),
        'version_ids': sorted(f'{a}/{r}' for a, r in versions),
        'amendment_n': len(amendments), 'restatement_pending_n': len(amendments - numeric),
        'restated_period_n': sum(len(v) > 1 for v in slots), 'multiple_versions': any(len(v) > 1 for v in slots),
        'restated': bool(numeric), 'sources': sorted(set().union(*(g['sources'] for g in groups.values()))),
        'accounting_standard': period.get('accounting_standard') or panel.accounting_standard,
        'by_report': by_report, 'metric': metric_info,
    }


def revision_audit(panel, code: str, year: int) -> dict[str, Any]:
    out = disclosure_entry(panel, code, year)
    out['post_hoc'] = True
    out['audit_note'] = '事后完整修订审计，含历史截止日之后才公开的版本；不得用于当时研究结论'
    return out


def summarize(entries: list[dict[str, Any]], *, legacy_unknown: bool = False,
              require_pending: bool = False) -> dict[str, Any]:
    counts = Counter(e['status'] for e in entries)
    current = any('restatement_pending_n' in e for e in entries)
    out = {'n': len(entries), 'by_status': dict(sorted(counts.items())),
           'restated_n': sum(e['restated'] for e in entries)}
    if current or require_pending:
        out['restatement_pending_n'] = sum(e.get('restatement_pending_n', 0) for e in entries)
    out.update(multi_version_n=sum(e['multiple_versions'] for e in entries),
               unknown_date_n=(sum(e['unknown_date'] for e in entries) if legacy_unknown or not current
                               else counts.get('unknown_date', 0)))
    return out
