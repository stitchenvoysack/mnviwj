# free signals: https://194-242-56-10.sslip.io/m/gh
"""G5-4：使用已导入的最新快照手动更新一份单公司年度 series 研究。"""
from __future__ import annotations

import hashlib
from copy import deepcopy
from fractions import Fraction
from typing import Any

from . import fin_values as FV
from .dictionary import delta_unit, get_metric
from .ops import Panel, replay_program, run_program
from .ops.engine import _canon, num
from .research import ResearchEngine, ResearchError, _now, build_limitations, summarize_result
from .research_store import ResearchConflict, ResearchStore, ensure_snapshot, load_snapshot

UPDATE_VERSION = 'g5-4-manual-update-v1'
COMPARISON_VERSION = 'g5-4-comparison-v2'
LEGACY_COMPARISON_VERSION = 'g5-4-comparison-v1'


def _supported_step(record: dict) -> dict | None:
    if record.get('status') != 'done' or not (record.get('snapshot') or {}).get('id'):
        return None
    steps = record.get('steps') or []
    if len(steps) != 1:
        return None
    step = steps[0]
    args = step.get('args') or {}
    if step.get('op') != 'series' or not args.get('company') or len(args.get('metrics') or []) != 1:
        return None
    if 'period' not in args:
        return step if args.get('years') else None
    period = args.get('period') or {}
    transform = args.get('transform') or {'type': 'level'}
    if period.get('frequency') != 'annual' or period.get('basis', 'reported') != 'reported' \
            or transform.get('type') != 'level':
        return None
    return step


def update_capability(record: dict) -> dict[str, Any]:
    step = _supported_step(record)
    if step:
        args = step['args']
        fixed = 'period' not in args or (args.get('period') or {}).get('range', {}).get('type') != 'latest'
        return {'supported': True, 'fixed_period': fixed,
                'note': '使用已导入的最新数据，不联网取数，也不调用模型'}
    return {'supported': False,
            'reason': '目前仅支持已完成、带快照的单公司单指标年度走势研究'}


def _plan_digest(step: dict) -> str:
    return hashlib.sha256(_canon({'op': step['op'], 'args': step['args']}).encode()).hexdigest()


def _rows(record: dict, panel: Panel) -> list[dict]:
    result = (record.get('results') or [])[0]
    out = result.get('output') or {}
    args = (record.get('steps') or [{}])[0].get('args') or {}
    company, mid = args['company'], args['metrics'][0]
    values = [deepcopy(v) for v in out.get('values') or []
              if v.get('company') == company and v.get('metric_id') == mid]
    if values:
        return sorted(values, key=lambda v: v['period']['fiscal_year'])
    metric = next(m for m in out['metrics'] if m['metric_id'] == mid)
    basis = FV.basis_of(args, mid)
    values = []
    for point in metric.get('points') or []:
        year = point.get('fiscal_year', point.get('year'))
        key = str(point.get('key') or year)
        values.append(FV.record(panel, code=company, mid=mid, unit=metric['unit'], value=point.get('value'),
                                reason=point.get('reason'), key=key, label=point.get('label') or f'{year} 财年',
                                fiscal_year=year, start=point.get('start'), end=point.get('end'),
                                filed=point.get('filed'), basis=basis, evidence=point.get('evidence') or []))
    return sorted(values, key=lambda v: v['period']['fiscal_year'])


def _fraction(row: dict | None) -> Fraction | None:
    value = (row or {}).get('value')
    return Fraction(value['fraction']) if value and value.get('fraction') else None


def _difference(before: dict | None, after: dict | None) -> dict | None:
    a, b = _fraction(before), _fraction(after)
    return num(b - a) if a is not None and b is not None else None


def _incomparable(before: dict, after: dict) -> str | None:
    if before['unit'] != after['unit']:
        return '单位变化'
    if before['unit'] == '元' and before.get('currency') != after.get('currency'):
        return '币种变化'
    if before.get('basis') != after.get('basis'):
        return '统计口径变化'
    if before.get('accounting_standard') and after.get('accounting_standard') \
            and before['accounting_standard'] != after['accounting_standard']:
        return '会计准则变化'
    return None


def _same_input(before: dict, after: dict) -> bool:
    keys = ('value', 'missing_reason', 'basis', 'available_on', 'accounting_standard', 'evidence')
    return all(before.get(k) == after.get(k) for k in keys)


def _display(value: Fraction, unit: str, currency: str) -> str:
    from .conclusion import _disp
    return _disp(value, unit, currency)


def _comparison_summary(comparison: dict) -> list[str]:
    latest = comparison.get('latest')
    unit, currency = comparison['unit'], comparison['currency']
    metric_zh = comparison['metric_name']
    summary: list[str] = []
    if latest:
        year, after = latest['year'], latest['current']
        value = _fraction(after)
        if value is None:
            summary.append(f'{year} 年{metric_zh}在新版数据中缺失（{after.get("missing_reason") or "缺少数据"}），不计算同比。')
        else:
            shown = _display(value, unit, currency)
            delta = _fraction({'value': latest['delta']})
            previous_value = _fraction(latest['previous'])
            if latest['incomparable']:
                summary.append(f'{year} 年{metric_zh}为 {shown}；与上年口径变化，无法直接比较。')
            elif previous_value is None:
                summary.append(f'{year} 年{metric_zh}为 {shown}；缺少上年可比数据，不计算同比。')
            elif delta == 0:
                summary.append(f'{year} 年{metric_zh}为 {shown}，与上年持平。')
            else:
                direction = '上升' if delta > 0 else '下降'
                amount = _display(abs(delta), delta_unit(unit), currency)
                summary.append(f'{year} 年{metric_zh}为 {shown}，比上年{direction} {amount}。')
    incomparable, adjustments = comparison.get('incomparable') or [], comparison.get('adjustments') or []
    withdrawn = comparison.get('withdrawn_years') or []
    if withdrawn and len(summary) < 2:
        summary.append(f'{"、".join(map(str, withdrawn))} 年原本存在的数据在新版中消失，请核对是否发生数据撤回或覆盖收缩。')
    elif incomparable and len(summary) < 2:
        summary.append(f'{incomparable[-1]["year"]} 年{incomparable[-1]["reason"]}，无法直接比较。')
    elif adjustments and len(summary) < 2:
        item = adjustments[-1]
        year, before, after = item['year'], item['previous'], item['current']
        a, b = _fraction(before), _fraction(after)
        if a is not None and b is not None:
            delta = b - a
            direction = '上调' if delta > 0 else '下调' if delta < 0 else '数值不变但依据更新'
            action = '重述' if item['kind'] == 'restatement' else '数据调整'
            amount = f'（{direction} {_display(abs(delta), delta_unit(unit), currency)}）' if delta else ''
            summary.append(f'{year} 年发生{action}：由 {_display(a, unit, currency)}变为 {_display(b, unit, currency)}{amount}。')
        elif b is not None:
            summary.append(f'{year} 年新增可见数据 {_display(b, unit, currency)}。')
        elif a is not None:
            summary.append(f'{year} 年新版数据缺失，不使用其他年份替代。')
        else:
            summary.append(f'{year} 年披露依据已更新，数值仍不可计算。')
    return summary[:2]


def compare_updates(previous: dict, current: dict, previous_panel: Panel, current_panel: Panel,
                    *, version: str = COMPARISON_VERSION) -> dict[str, Any]:
    if version not in (LEGACY_COMPARISON_VERSION, COMPARISON_VERSION):
        raise ValueError('未知的更新对照契约版本')
    old = {v['period']['fiscal_year']: v for v in _rows(previous, previous_panel)}
    new = {v['period']['fiscal_year']: v for v in _rows(current, current_panel)}
    company = current['steps'][0]['args']['company']
    mid = current['steps'][0]['args']['metrics'][0]
    unit = (next(iter(new.values()), None) or next(iter(old.values())))['unit']
    currency = current.get('currency') or 'CNY'
    metric_zh = get_metric(mid)['zh_name']
    rolling = ((current['steps'][0]['args'].get('period') or {}).get('range') or {}).get('type') == 'latest'
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    window_size = int((((current['steps'][0]['args'].get('period') or {}).get('range') or {}).get('count')) or len(old))
    complete_window = len(new) >= window_size
    normal_removed = {y for y in removed if rolling and added and new and max(new) > max(old) and y < min(new)
                      and (complete_window or version == LEGACY_COMPARISON_VERSION)}
    withdrawn = [y for y in removed if y not in normal_removed]
    adjustments, incomparable = [], []
    for year in sorted(set(old) & set(new)):
        before, after = old[year], new[year]
        reason = _incomparable(before, after)
        if reason:
            incomparable.append({'year': year, 'reason': reason, 'previous': before, 'current': after, 'delta': None})
            continue
        if _same_input(before, after):
            continue
        a, b = _fraction(before), _fraction(after)
        value_changed = a != b
        evidence_changed = any(before.get(k) != after.get(k)
                               for k in ('available_on', 'accounting_standard', 'evidence', 'missing_reason'))
        explicitly_restated = bool(value_changed and ((current_panel.period(company, year) or {}).get('numeric_restatement') is True))
        adjustments.append({'year': year, 'kind': 'restatement' if explicitly_restated else 'adjustment',
                            'value_changed': value_changed, 'evidence_changed': evidence_changed,
                            'previous': before, 'current': after, 'delta': _difference(before, after)})

    latest = None
    if new:
        year = max(new)
        after = new[year]
        before = new.get(year - 1)
        reason = _incomparable(before, after) if before else None
        delta = _difference(before, after) if not reason else None
        latest = {'year': year, 'previous_year': year - 1, 'previous': before, 'current': after,
                  'delta': delta, 'incomparable': reason}
    changed = bool(added or adjustments or incomparable or
                   (withdrawn if version == COMPARISON_VERSION else removed and not rolling))
    comparison = {'version': version, 'previous_run_id': previous['run_id'], 'current_run_id': current['run_id'],
                  'company': company, 'metric_id': mid, 'metric_name': metric_zh, 'unit': unit, 'currency': currency,
                  'rolling': rolling, 'added_years': added, 'removed_years': removed, 'latest': latest,
                  'adjustments': adjustments, 'incomparable': incomparable, 'changed': changed}
    if version == COMPARISON_VERSION:
        comparison['withdrawn_years'] = withdrawn
    comparison['summary'] = _comparison_summary(comparison)
    return comparison


def verify_update_comparison(record: dict, panel: Panel, previous: dict | None = None,
                             previous_panel: Panel | None = None) -> list[str]:
    comparison = record.get('update_comparison')
    if not comparison:
        return []
    if comparison.get('version') not in (LEGACY_COMPARISON_VERSION, COMPARISON_VERSION):
        return ['未知的更新对照契约版本']
    if previous is not None and previous_panel is not None:
        expected = compare_updates(previous, record, previous_panel, panel, version=comparison['version'])
        return [] if _canon(comparison) == _canon(expected) else ['更新对照与两份原始研究的独立重算不一致']
    errors = []
    if comparison.get('current_run_id') != record.get('run_id') \
            or comparison.get('previous_run_id') != (record.get('update_of') or {}).get('run_id'):
        errors.append('更新对照的研究引用不一致')
    if comparison.get('summary') != _comparison_summary(comparison):
        errors.append('更新对照摘要与保存的新旧数值不一致')
    rows = {v['period']['fiscal_year']: v for v in _rows(record, panel)}
    entries = ([comparison['latest']] if comparison.get('latest') else []) \
        + list(comparison.get('adjustments') or []) + list(comparison.get('incomparable') or [])
    for entry in entries:
        year = entry['year']
        current = entry.get('current')
        if year not in rows or _canon(rows[year]) != _canon(current):
            errors.append(f'{year} 年新版证据与研究结果不一致')
        expected = _difference(entry.get('previous'), current)
        if entry.get('incomparable') or entry.get('reason'):
            expected = None
        if entry.get('delta') != expected:
            errors.append(f'{year} 年对照差额与精确值不一致')
    changed = bool(comparison.get('added_years') or comparison.get('adjustments') or comparison.get('incomparable')
                   or (comparison.get('withdrawn_years') if comparison['version'] == COMPARISON_VERSION
                       else comparison.get('removed_years') and not comparison.get('rolling')))
    if comparison.get('changed') is not changed:
        errors.append('更新对照的变化状态不一致')
    return errors


def update_research(store: ResearchStore, session_id: str, run_id: str, *, target_sample: str,
                    target_blob: bytes, target_meta: dict, expected_revision: int,
                    snapshot_root=None) -> dict[str, Any]:
    original = store.load(session_id, run_id)
    if original.get('revision') != expected_revision:
        raise ResearchConflict('研究记录已被更新，请刷新后再操作')
    step = _supported_step(original)
    if not step:
        raise ResearchError('update_unsupported', update_capability(original)['reason'])
    if target_sample != original['sample']:
        raise PermissionError('只能更新到原研究所属数据集的最新已发布快照')
    original_snap = original['snapshot']
    try:
        original_blob, original_meta = load_snapshot(original_snap['id'], root=snapshot_root)
    except KeyError:
        raise ResearchError('snapshot_missing', '原研究快照缺失，无法更新；原结果仍可单独查看。') from None
    if ensure_snapshot(original_blob, original_meta, root=snapshot_root)['id'] != original_snap['id']:
        raise ResearchError('snapshot_mismatch', '原研究快照身份校验失败')
    original_panel = Panel.from_blob(original_blob, original_meta)
    if original_panel.dataset_sha256 != original['dataset']:
        raise ResearchError('snapshot_mismatch', '原研究与快照的数据集摘要不一致')
    recorded = {**original['program_run'], 'results': original['results']}
    if not replay_program(recorded, original_blob, original_meta)['ok']:
        raise ResearchError('original_replay_failed', '原研究未能通过复算，保留原结果但不执行更新')

    target_panel = Panel.from_blob(target_blob, target_meta)
    company = step['args']['company']
    if not target_panel.has_company(company):
        raise ResearchError('company_missing', '最新数据集中没有原研究的公司，未创建更新研究')
    from .dataset_reader import dataset_version
    from .export_policy import decide
    target_snap = {**ensure_snapshot(target_blob, target_meta, root=snapshot_root),
                   'sample_title': target_meta.get('title') or original['sample'],
                   'dataset_version': dataset_version(target_blob, target_meta)}
    if decide(target_meta, 'zip_share')['content'] == 'minimal':
        target_snap['export_limited'] = True
    link = {'run_id': original['run_id'], 'revision': original['revision'],
            'snapshot_id': target_snap['id'], 'plan_digest': _plan_digest(step)}
    existing = store.find_update(session_id, link)
    if existing:
        return existing
    if target_snap['id'] == original_snap['id']:
        return {**original, 'update_notice': {'status': 'latest', 'text': '已是最新数据，没有创建重复研究。'}}

    args = deepcopy(step['args'])
    program = {'steps': [{'id': 'R1', 'op': 'series', 'args': args}]}
    from .currency import normalize as normalize_currency
    currency = normalize_currency(str(target_meta.get('currency') or target_meta.get('unit') or original.get('currency') or ''))
    engine = ResearchEngine(target_panel, template=original['template'], currency=currency, client=None)
    budget = dict(original.get('budget') or {})
    if budget.get('review_rounds') is None:
        budget.pop('review_rounds', None)
    current = engine.new_record(original['question'], original['sample'], original.get('mode') or 'confirm', budget)
    current.update(engine='rule', snapshot=target_snap, update_of={**link, 'version': UPDATE_VERSION},
                   understanding={'source': 'manual_update', 'reason': '使用已导入的最新数据，沿用原研究方案；未调用模型'})
    current['steps'] = [{'op': 'series', 'args': args, 'actor': 'program', 'round': 0,
                         'reason': '使用已导入的最新数据，沿用原研究方案'}]
    result = run_program(program, target_panel, template=original['template'])
    current['program_run'] = {k: result[k] for k in ('ops_version', 'dataset', 'template', 'program', 'program_digest', 'currencies')
                              if k in result}
    current['results'] = result['results']
    for item in current['results']:
        item['summary'] = summarize_result(item, currency)
    current['status'] = 'done'
    current['limitations'] = build_limitations(current)
    from .filing_evidence import VERSION, collect
    current['filing_evidence'] = {'version': VERSION, 'reports': collect(current['results'], target_panel)}
    current['actions'].append({'actor': 'user', 'action': 'update', 'round': 0, 'at': _now(),
                               'reason': '用户选择“更新这份研究”，使用已导入的最新数据'})
    comparison = compare_updates(original, current, original_panel, target_panel)
    if not comparison['changed']:
        return {**original, 'update_notice': {'status': 'unchanged', 'text': '这项研究的数据没有变化，没有创建重复研究。'}}
    current['update_comparison'] = comparison
    engine.conclude(current)
    current['updated_at'] = _now()
    return store.save(session_id, current)
