# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G2-7：快速回答的操作程序记录。

G3-3 起，快答在确认时执行操作程序并保存记录。查看和导出优先读取该记录。
没有记录的历史研究和检查步骤按需编译和运行。
离线复核时重新编译、重新运行并重新核对，这样两类研究包都能按操作程序复算。
旧研究包没有 ``ops.json``，仍按任务插件复算（版本适配）。

G2-13 A5：可复算的方案再按深入研究的程序结论流程（发现 → 程序草稿 → 逐条核对 → 内容块）生成一句话回答
（``answer``），页面、报告与研究包读同一份；不调用模型。复核时重新生成并逐项比对；旧记录没有 ``answer``，跳过。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from .compile import check_equivalence, compile_task_plan
from .engine import OPS_VERSION, OpsValidationError, replay_program, run_program
from .panel import Panel

QUICK_OPS_FORMAT = 'g2-7-quick-ops-v1'
REMOVED_REASON = '已按指定条件移除'
_TARGET_TASKS = ('company_lookup', 'dupont', 'peer_compare')


def meta_digest(meta: dict | None) -> str | None:
    if not isinstance(meta, dict):
        return None
    return hashlib.sha256(json.dumps(meta, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def compile_quick_plan(plan: dict, exclude_codes: list[str] | None, panel: Panel) -> dict:
    """把快速回答的方案编译成操作程序；用户移除的公司改写为同业集合的显式名单。"""
    prog = compile_task_plan(plan)
    excl = {str(c) for c in exclude_codes or []}
    if excl:
        targets = {str(c) for c in (plan.get('company_codes') or [plan.get('company_code')])}
        if plan['task'] in _TARGET_TASKS and targets & excl:
            raise ValueError('目标公司已被移除，无法计算')
        for st in prog['steps']:
            if st['op'] == 'peer_set':
                y = st['args']['year']
                st['args'] = {'year': y, 'codes': [c for c in panel.members(y, st['args']['industry']) if c not in excl]}
    return prog


def _task_view(task_result: dict) -> dict:
    """按指定条件移除的公司不出现在操作程序的同业集合里，比对排除名单时去掉它们。"""
    out = dict(task_result)
    exc = task_result.get('excluded')
    if isinstance(exc, dict):
        out['excluded'] = {c: r for c, r in exc.items() if r != REMOVED_REASON}
    return out


def build_entry(plan: dict, exclude_codes: list[str] | None, task_result: dict, panel: Panel, template: str,
                *, version: str = OPS_VERSION) -> dict[str, Any]:
    """一个方案的操作程序记录：status 为 replayable（已运行并与任务结果核对一致）或 not_compiled（附原因）。"""
    try:
        prog = compile_quick_plan(plan, exclude_codes, panel)
        rec = run_program(prog, panel, template=template, version=version)
    except (OpsValidationError, ValueError, KeyError) as exc:
        return {'status': 'not_compiled', 'reason': str(exc)[:300]}
    diff = _compare(plan, task_result, rec)
    if diff is None:
        return {'status': 'unchecked', 'reason': '任务结果为旧格式（如标准分组比较），未与操作程序逐项核对', 'record': rec}
    if diff:
        return {'status': 'not_equivalent', 'reason': '；'.join(diff[:5]), 'record': rec}
    return {'status': 'replayable', 'record': rec}


def _compare(plan: dict, task_result: dict, rec: dict) -> list[str] | None:
    """逐项核对；任务结果的格式无法核对时返回 None。"""
    try:
        return check_equivalence(plan, _task_view(task_result), rec)
    except (KeyError, TypeError, IndexError, ValueError):
        return None


def _compare_standard(result, record):
    out = record['results'][-1]['output']
    excluded = {c for c, reason in result['excluded'].items() if not reason.startswith('基准年行业为')}
    if excluded != set(out['excluded']):
        return ['排除名单不一致']
    for flag, g, og in zip((True, False), result['groups'], out['groups'], strict=True):
        codes = {r['code'] for r in result['records'] if r['observed'] == flag}
        if codes != set(og['codes']) or (g['n'], g['down']) != (og['n'], og['event_count']):
            return ['分组或事件数不一致']
    return []


def verify_entry(entry: dict, plan: dict, exclude_codes: list[str] | None, task_result: dict, blob: bytes,
                 meta: dict | None) -> list[str]:
    """复核一个方案的操作程序记录；返回问题说明（空表示通过）。"""
    status = entry.get('status')
    if status == 'not_compiled':
        return []
    rec = entry.get('record')
    if not isinstance(rec, dict):
        return ['缺少操作程序运行记录']
    panel = Panel.from_blob(blob, meta)
    try:
        prog = compile_quick_plan(plan, exclude_codes, panel)
    except (ValueError, KeyError) as exc:
        return [f'方案无法编译：{exc}']
    if json.dumps(prog, sort_keys=True) != json.dumps(rec.get('program'), sort_keys=True):
        return ['操作程序与方案不一致']
    rp = replay_program(rec, blob, meta)
    if not rp['ok']:
        return [m.get('message', '复算不一致') for m in rp['mismatches'][:5]]
    diff = _compare(plan, task_result, rec)
    if status == 'replayable' and diff is None and plan.get('task') == 'compare':
        # 0.1 的事件数叫 down，且未保留检验结果。旧 unchecked 包仍按原规则处理。
        from ..tasks import get_task
        if get_task('compare').is_v01_standard(plan, exclude_codes):
            try:
                diff = _compare_standard(task_result, rec)
            except (KeyError, TypeError, IndexError, ValueError, AttributeError):
                return ['标准比较结果字段缺失或结构错误']
    if status == 'unchecked':
        return [] if diff is None else ['记录为无法核对，复算时却可以核对']
    if diff is None:
        return ['任务结果的格式无法与操作程序核对']
    if status == 'replayable' and diff:
        return ['操作程序结果与任务结果不一致：' + '；'.join(diff[:3])]
    if status == 'not_equivalent' and not diff:
        return ['记录为不一致，复算却一致']
    if status not in ('replayable', 'not_equivalent', 'unchecked'):
        return [f'未知状态 {status!r}']
    return []


QUICK_ANSWER_VERSION = 'g2-13-quick-answer-v1'
_ANSWER_KEYS = ('version', 'source', 'facts', 'interpretations', 'answers', 'plain', 'takeaway', 'findings', 'blocks')


def currency_of(meta: dict | None) -> str:
    cur = str((meta or {}).get('currency') or (meta or {}).get('unit') or '').upper()
    from ..currency import normalize
    return normalize(cur)


def quick_answer(entry: dict, panel: Panel, currency: str, *, old_text: bool = False) -> dict[str, Any] | None:
    """按已核对一致的操作程序结果生成已核验的程序结论（含一句话回答与内容块）；不可复算时返回 None。"""
    if entry.get('status') != 'replayable':
        return None
    from ..conclusion import write_conclusion
    from ..research import company_names, summarize_result

    results = [{**r, 'summary': summarize_result(r, currency)} for r in entry['record']['results']]
    rec = {'question': '', 'sub_questions': [], 'results': results, 'currency': currency, 'limitations': []}
    c = write_conclusion(rec, None, company_names(panel), old_text=old_text)
    out = {'format': QUICK_ANSWER_VERSION, 'currency': currency, **{k: c[k] for k in _ANSWER_KEYS if k in c}}
    return json.loads(json.dumps(out, ensure_ascii=False, default=str))  # 与写入 ops.json 后读回的形式一致，便于逐项比对


def answer_lead(answer: dict | None) -> str | None:
    """一句话回答：内容块中的开头一句。"""
    for b in ((answer or {}).get('blocks') or {}).get('items') or []:
        if b.get('type') == 'answer':
            return b.get('text')
    return None


def lead_adds_to_page(answer: dict | None, entry: dict | None = None) -> bool:
    """一句话回答是否比快速回答页面原有的标题多出信息。

    快速回答的标题视图已直接写出单值、排名与中位数、筛选名单；只有开头来自程序找出的发现
    （拐点、贡献和抵消、持续性等）时才有新信息，此时页面在标题上方显示这句回答。导出报告始终写这句回答。
    """
    lead = next((b for b in ((answer or {}).get('blocks') or {}).get('items') or [] if b.get('type') == 'answer'), None)
    if lead is None:
        return False
    facts = {f['id']: f for f in (answer or {}).get('facts') or []}
    return bool((facts.get((lead.get('based_on') or [''])[0]) or {}).get('finding'))


def build_ops_file(plans: list[dict], results: list[dict], blob: bytes, meta: dict | None, template: str, *, stored=None) -> dict[str, Any]:
    """研究包里的 ``ops.json``：按结果逐个记录编译后的操作程序与运行结果。"""
    panel = Panel.from_blob(blob, meta)
    by_plan = {p['plan_id']: p for p in plans}
    entries = []
    for r in results:
        p = by_plan.get(r.get('plan_id'))
        if p is None:
            continue
        e = (stored or {}).get(r['result_id']) or build_entry(p.get('params') or {}, r.get('exclude_codes'), r.get('result') or {}, panel, template)
        ans = quick_answer(e, panel, currency_of(meta))
        entries.append({'result_id': r['result_id'], 'plan_id': r['plan_id'], **e, **({'answer': ans} if ans else {})})
    return {'format': QUICK_OPS_FORMAT, 'ops_version': OPS_VERSION, 'template': template,
            'meta_sha256': meta_digest(meta), 'entries': entries}


def verify_ops_file(ops_file: Any, plans: list[dict], results: list[dict], blob: bytes, meta: dict | None,
                    *, meta_in_bundle: bool = False) -> tuple[list[dict], dict]:
    """复核 ``ops.json``。返回 (不一致清单, 统计)；不一致项的格式与研究包复核的其它条目相同。"""
    bad: list[dict] = []
    stats = {'replayed': 0, 'not_compiled': 0}

    def add(rid: str | None, pid: str | None, field: str, msg: str) -> None:
        bad.append({'plan_id': pid, 'result_id': rid, 'file': 'ops.json', 'field': field, 'message': msg})

    if not isinstance(ops_file, dict) or ops_file.get('format') != QUICK_OPS_FORMAT:
        add(None, None, 'format', '操作程序记录的格式无法识别')
        return bad, stats
    if ops_file.get('meta_sha256') != meta_digest(meta) and meta and not meta_in_bundle:
        legacy_meta = dict(meta)
        legacy_meta.pop('input_normalization', None)
        if ops_file.get('meta_sha256') == meta_digest(legacy_meta):
            meta = legacy_meta
    if ops_file.get('meta_sha256') != meta_digest(meta):
        if meta_in_bundle:
            # G3-5：包内随附的口径元数据（币种、来源、单位）与导出时不一致，是篡改，不能当作“缺少元数据”跳过
            add(None, None, 'metadata', '随附的口径元数据（dataset.json）与导出时记录的摘要不一致，币种、来源或口径可能被改动')
            return bad, stats
        # 本地私有数据的研究包不随附 dataset.json：任务插件复算照常，但操作程序未复算，不能算作全部通过
        stats['skipped'] = '没有取得导出时的口径元数据（dataset.json），未按操作程序复算'
        add(None, None, 'missing_inputs', '缺少导出时的口径元数据（dataset.json），操作程序记录未复算')
        return bad, stats
    by_plan = {p['plan_id']: p for p in plans if isinstance(p, dict) and 'plan_id' in p}
    by_rid = {e.get('result_id'): e for e in ops_file.get('entries') or [] if isinstance(e, dict)}
    for r in results:
        rid, pid = r.get('result_id'), r.get('plan_id')
        e = by_rid.get(rid)
        if e is None or e.get('plan_id') != pid or pid not in by_plan:
            add(rid, pid, 'entries', '缺少该结果的操作程序记录')
            continue
        if e.get('status') == 'not_compiled':
            stats['not_compiled'] += 1
            continue
        msgs = verify_entry(e, by_plan[pid].get('params') or {}, r.get('exclude_codes'), r.get('result') or {}, blob, meta)
        for msg in msgs:
            add(rid, pid, 'record', msg)
        if 'answer' in e and not msgs:  # G2-13 A5 起：一句话回答须能按操作程序结果重新生成
            cur = (e['answer'] or {}).get('currency') or currency_of(meta)
            # G7-4 改过分组比较的文案；旧包按旧文案重新生成，两种都只来自已复算的结果
            if not any(quick_answer(e, Panel.from_blob(blob, meta), cur, old_text=old) == e['answer'] for old in (False, True)):
                add(rid, pid, 'answer', '一句话回答或内容块与按操作程序结果重新生成的不一致')
        stats['replayed'] += 1
    return bad, stats


def quick_evidence(plan: dict, exclude_codes: list[str] | None, task_result: dict, blob: bytes, meta: dict | None,
                   *, template: str, currency: str, snapshot_id: str | None, entry=None) -> dict[str, Any]:
    """快速回答的计算依据：编译成操作程序后，与深入研究共用同一个证据接口（口径、公式、原始字段、精确值）。"""
    from ..research import summarize_result
    from ..research_branch import inspect_evidence

    panel = Panel.from_blob(blob, meta)
    entry = entry or build_entry(plan, exclude_codes, task_result, panel, template)
    base = {'entries': [], 'summary': [], 'currency': currency, 'snapshot': snapshot_id or panel.dataset_sha256,
            'operation': None, 'ops_status': entry['status'], 'ops_reason': entry.get('reason')}
    if entry['status'] != 'replayable':
        return base
    rec = entry['record']
    results = [{**r, 'summary': summarize_result(r, currency)} for r in rec['results'] if r['op'] != 'peer_set']
    fake = {'results': results, 'currency': currency, 'snapshot': {'id': base['snapshot']}, 'dataset': rec['dataset']}
    for r in results:
        ev = inspect_evidence(fake, panel, r['result_id'])
        base['entries'] += ev['entries']
        base['summary'] += ev['summary']
    base['operation'] = '、'.join(r['op'] for r in results)
    base['ops_version'] = rec['ops_version']
    return base
