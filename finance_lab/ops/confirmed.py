# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""确认时执行一次 Ops，将精确内核结果投影为既有快答格式。"""
from __future__ import annotations

import hashlib
import json

from .. import semantics
from ..storage import _connect
from .engine import OPS_VERSION, num, run_program
from .panel import Panel
from .quick_record import REMOVED_REASON, compile_quick_plan, meta_digest, _compare


def _standard_view(plan, result, panel):
    """0.1 报告保留 down、旧排除原因与内容编号，分组和数值取自 Ops。"""
    year, gb = plan['year'], plan['group_by']
    excluded = dict(result['excluded'])
    for code in excluded:
        if panel.industry(code, year) != plan['industry']:
            continue
        rows = panel.year_map(code)
        missing = any(rows.get(y, {}).get(f) is None for y, fields in (
            (year - 1, ('ar', 'revenue', 'assets')), (year, ('ar', 'revenue', 'assets', 'profit')),
            (year + 1, ('assets', 'profit'))) for f in fields)
        excluded[code] = '缺相邻年份或必要字段' if missing else '基期应收、营收或资产非正'
    view = dict(version=result['version'], dataset=result['dataset'],
                params=dict(year=year, industry=plan['industry'], op=gb['op'], threshold_pp=gb['threshold_pp']),
                records=[{k: r[k] for k in ('code', 'name', 'gap_pp', 'roa_pct', 'next_roa_pct', 'down', 'observed')}
                         for r in result['records']], excluded=excluded,
                groups=[dict(n=g['n'], down=g['event_count'], rate=g['rate']) for g in result['groups']])
    view['id'] = hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()[:16]
    return view


def _input_values(panel, plan, captured, record):
    """只登记本次真正读取的指标。v6 的公开结果与旧包复算摘要保持不变。"""
    from .. import fin_values as fv
    from ..dictionary import get_metric
    from .values import _from_point

    if plan['task'] not in ('screen', 'compare', 'dupont'):
        return []  # series、cross_section 的记录已经在 output.values 中
    inputs = {key: (num(v), reason) for key, (v, reason) in captured.get('inputs', {}).items()}
    if plan['task'] == 'dupont':
        out = record['results'][-1]['output']
        if out['available']:
            for key, metric in [('base_year', 'roe_base'), ('year', 'roe_curr')]:
                inputs[out['company'], 'dupont_roe', out[key]] = (out[metric], None)
        else:
            year = captured['dupont']['failed_year']
            inputs[out['company'], 'dupont_roe', year] = (None, out['reason'])
    values = []
    by_metric = {}
    for (code, mid, year), (v, reason) in sorted(inputs.items()):
        point = {'year': year, 'value': v, 'reason': reason}
        value = _from_point(panel, code, mid, get_metric(mid)['unit'], point, fv.basis_of({}, mid))
        values.append(value)
        by_metric.setdefault((mid, year), []).append(value)
    for group in by_metric.values():
        error = fv.comparability_error(group, 'rank')
        if error:
            raise ValueError(error['message'])
    return values


def execute(plan, plugin, blob, meta, template, rule_version, *, standard=False, exclude=frozenset()):
    panel = Panel.from_blob(blob, meta)
    year, industry = plan['year'], plan['industry']
    codes = panel.members(year, industry)
    if not codes:
        raise ValueError('基准年或行业无数据')
    members = set(codes)
    selected = [(c, panel.name(c, year), panel.year_map(c) if plan['task'] == 'company_lookup' else {})
                for c in codes]
    excluded = {c: f'基准年行业为 {panel.industry(c, year)}，与所选 {industry} 不符'
                for c in panel.codes if panel.has_year(c, year) and c not in members}
    template = semantics.normalize_template((meta or {}).get('statement_template') or template)
    program = compile_quick_plan(plan, sorted(exclude), panel)
    captured = {}
    record = run_program(program, panel, template=template, capture=captured)
    missing = captured.get('excluded', {})
    if plan['task'] == 'screen' and not plan.get('conditions'):
        # 旧单条件表只展示原因。Ops 漏斗还带有指标名前缀。
        missing = {c: reason.split(': ', 1)[-1] for c, reason in missing.items()}
    excluded.update(missing)
    if plan['task'] != 'dupont':  # 单公司分解不涉及同业，旧格式不记录被移除的其他公司
        excluded.update((c, REMOVED_REASON) for c in codes if c in exclude)
    result = plugin.render_result(plan, selected=selected, dataset_sha256=panel.dataset_sha256,
                                  exclude_set=set(exclude), excluded=excluded, compute_metric=None,
                                  rule_version=rule_version, captured=captured)
    diff = _compare(plan, result, record)
    if diff is None or diff:
        raise ValueError('快答与操作程序不一致，已停止保存：' + '；'.join((diff or ['无法核对'])[:3]))
    if standard:
        result = _standard_view(plan, result, panel)
    return result, {'entry': {'status': 'replayable', 'record': record},
                    'input_values': _input_values(panel, plan, captured, record),
                    'dataset': panel.dataset_sha256, 'meta': meta_digest(meta), 'version': OPS_VERSION}


def save(con, study_id, result_id, saved):
    saved = {**saved, 'study_id': study_id, 'result_id': result_id}
    con.execute('INSERT INTO quick_ops VALUES (?, ?, ?, ?)',
                [study_id, result_id, json.dumps(saved, ensure_ascii=False), meta_digest(saved)])


def load(con, study_id, dataset, meta, result_id=None):
    sql = 'SELECT result_id, payload, digest FROM quick_ops WHERE study_id = ?'
    params = [study_id]
    if result_id is not None:
        sql += ' AND result_id = ?'
        params.append(result_id)
    entries = {}
    for rid, raw, digest in con.execute(sql, params).fetchall():
        saved = json.loads(raw)
        if (meta_digest(saved) != digest or saved['dataset'] != dataset
                or saved['study_id'] != study_id or saved['result_id'] != rid
                or saved['meta'] != meta_digest(meta) or saved['version'] != OPS_VERSION):
            raise ValueError('操作记录、数据快照或版本不匹配，请核对研究来源')
        entries[rid] = saved['entry']
    return entries


def read_entry(db_path, study_id, result_id, blob, meta):
    with _connect(db_path, read_only=True) as con:
        return load(con, study_id, hashlib.sha256(blob).hexdigest(), meta, result_id).get(result_id)
