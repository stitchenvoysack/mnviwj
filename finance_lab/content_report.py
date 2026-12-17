# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-13 A5：从已核验的内容生成可读报告（Markdown）。

页面、报告和复算包读的是同一份已核验内容：结论里的内容块（blocks）、事实与解读、结果摘要和局限说明。
本模块只做排版，不调用模型、不改写文字、不计算新数字：

- 正文按内容块顺序写：先回答，再按子问题写段落、图和依据，最后是限制与说明；
- 图在报告里写成“图中数值”表，数值取自同一结果的可引用数值清单（与页面图表同源）；
- 审计信息（版本、模型调用、被删去的声明数、数据摘要）放在附录。

同一份研究记录总是生成同一份报告，复核时重新生成并逐字比对（见 ``research_store.verify_research_bundle``）。
报告只使用分享包白名单里的字段，因此分享版与审计版生成的报告相同。
"""
from __future__ import annotations

from typing import Any

from .direction_check import plain_effect_names

REPORT_VERSION = 'g2-13-report-v1'
MAX_FIGURE_ROWS = 12

_COMPONENT_ZH = {
    'line': '折线图', 'multi_line': '折线图', 'multi_bar': '柱状图', 'rank_strip': '同业分布图', 'waterfall': '瀑布图',
    'share_bars': '结构条形图', 'diff_bridge': '差异瀑布图', 'peer_gap': '同行差距图', 'threshold_bars': '门槛扫描图',
    'cash_vs_profit': '利润与现金流对比图', 'scatter': '散点图', 'funnel': '筛选漏斗图', 'group_bars': '分组对比图',
    'coverage': '覆盖矩阵',
}
_SOURCE_ZH = {'model': '模型撰写，逐条经程序核对', 'rule': '程序根据计算结果生成'}


def _cell(text: Any) -> str:
    return str(text).replace('|', '\\|').replace('\n', ' ')


def _op_zh(op: str) -> str:
    from .ops import OP_SPECS

    return (OP_SPECS.get(op) or {}).get('zh') or op


def _metric_zh(metric: str | None) -> str | None:
    if not metric:
        return None
    from .dictionary import get_metric

    try:
        return get_metric(metric).get('zh_name') or metric
    except Exception:  # noqa: BLE001 - 未登记的指标按编号显示
        return metric


def _figure_lines(block: dict, by_id: dict[str, dict], step_no: dict[str, int], cat: dict[str, dict]) -> list[str]:
    r = by_id.get(block.get('result') or '')
    if r is None:
        return []
    title = _op_zh(r.get('op') or '')
    mz = _metric_zh(block.get('metric'))
    if mz:
        title += f'·{mz}'
    comp = _COMPONENT_ZH.get(block.get('component') or '', '图')
    mark = block.get('mark') or {}
    note = ''
    if mark.get('years'):
        note = f'，图中标出 {"、".join(map(str, mark["years"]))} 年' + (f'（{mark["label"]}）' if mark.get('label') else '')
    lines = [f'**图：{title}**（{comp}，第 {step_no.get(r["result_id"], "?")} 步结果 {r["result_id"]}{note}）', '']
    prefix = r['result_id'] + ':'
    rows = [e for k, e in cat.items() if k.startswith(prefix)
            and (not block.get('metric') or not e.get('metrics') or block['metric'] in e['metrics'])]
    if rows:
        lines += ['| 项目 | 数值 |', '|---|---:|']
        lines += [f'| {_cell(e["label"])} | {_cell(e["display"])} |' for e in rows[:MAX_FIGURE_ROWS]]
        if len(rows) > MAX_FIGURE_ROWS:
            lines.append(f'| （其余 {len(rows) - MAX_FIGURE_ROWS} 项见附录 A 与复算包） | |')
        lines.append('')
    return lines


def _evidence_lines(block: dict, facts: dict[str, dict], interps: dict[str, dict]) -> list[str]:
    out = [f'- [{x}] {facts[x]["text"]}' for x in block.get('facts') or [] if x in facts]
    out += [f'- [{x}] 解读：{interps[x]["text"]}' for x in block.get('interpretations') or [] if x in interps]
    return (['依据（已核对）：', ''] + out + ['']) if out else []


def _fallback_body(c: dict) -> list[str]:
    """没有内容块的旧结论：按事实、解读顺序列出。"""
    lines: list[str] = []
    if (c.get('takeaway') or {}).get('text'):
        lines += ['## 回答', '', c['takeaway']['text'], '']
    if c.get('facts'):
        lines += ['## 已核对的事实', ''] + [f'- [{f["id"]}] {f["text"]}' for f in c['facts']] + ['']
    if c.get('interpretations'):
        lines += ['## 解读', ''] + [f'- [{i["id"]}] {i["text"]}' for i in c['interpretations']] + ['']
    return lines


def _continuation_lines(cont: dict) -> list[str]:
    """G2-13 A6：与页面相同的延续说明——沿用与改变的条件，总结的跨轮来源与只作历史记录的轮次。"""
    if not cont:
        return []
    chain = cont.get('chain') or []
    head = f'> 总结研究链（共 {len(chain)} 轮）' if cont.get('kind') == 'summary' else f'> 接着第 {len(chain)} 轮（上一轮研究 `{chain[-1]}`）' if chain else '> 追问'
    kept = [f'{x["item"]} {x["after"]}' for x in cont.get('changes') or [] if x['status'] == 'kept']
    out = [head + ('。沿用：' + '；'.join(kept) if kept else '')]
    for x in cont.get('changes') or []:
        if x['status'] != 'kept':
            out.append(f'> {"换看" if x["status"] == "switched" else "已改"}{x["item"]}：{x["before"]} → {x["after"]}')
    for src in cont.get('sources') or []:
        sa = src.get('same_as')
        out.append(f'> {src["result_id"]} ' + (f'同第 {sa["round"]} 轮研究 `{sa["run_id"]}` 的 {sa["result_id"]}（{"复算一致" if src.get("matches") else "复算不一致"}）'
                                                if sa else '按当前条件新算'))
    for h in cont.get('history') or []:
        out.append(f'> 第 {h["round"]} 轮研究 `{h["run_id"]}`：{h["reason"]}')
    return ['\n'.join(o + '  ' if i < len(out) - 1 else o for i, o in enumerate(out)), '']


def _plain_num(v) -> str:
    x = v.get('value') if isinstance(v, dict) else v
    return f'{x:,.0f}' if isinstance(x, (int, float)) else str(x)


def _period_evidence_lines(r: dict) -> list[str]:
    """期间结果的计算来源：每个值用了哪几份申报、单季是直接披露还是累计差分、取整差异。"""
    o = r['output']
    rows: list[tuple[str, dict]] = []
    if r['op'] == 'series':
        rows = [(f'{o["name"]} {p["label"]}', p) for m in o['metrics'] for p in m['points']]
    elif r['op'] == 'trend':
        rows = [(f'{o["name"]} {p["label"]}', p) for p in o['points']]
    elif r['op'] == 'company_compare':
        rows = [(f'{row["name"]} {e["label"]}', row) for m in o['metrics'] for e in m['by_period'] for row in e['rows']]
    elif r['op'] == 'cross_section':
        rows = [(f'{x["name"]} {o["label"]}', x) for x in o['members']]
    out = [f'   - 版本说明：{o["version_note"]}'] if o.get('version_note') else []
    zh = {'difference': '累计差分', 'reported': '直接披露', 'reported_ytd': '年初至今披露', 'annual': '年报'}
    for head, p in rows:
        ev = p.get('evidence') or []
        if not ev:
            continue
        parts = []
        for e in ev:
            if e.get('quarter'):
                parts.append(f'{e["year"]} Q{e["quarter"]} {_metric_zh(e["field"])} {zh.get(e["method"], e["method"])} ' + ' − '.join(e['filings'])
                             + (f'（{e["updated_after_as_of"]} 来源更新）' if e.get('updated_after_as_of') else ''))
            else:
                parts.append(f'{e["year"]} 年报 ' + '、'.join(e['filings']))
        out.append(f'   - {head} 依据：' + '；'.join(parts))
        for e in ev:
            if e.get('rounding'):
                rr = e['rounding']
                out.append(f'     {e["year"]} Q{e["quarter"]} 累计差分为 {_plain_num(rr["calculated"])} 美元，与直接披露相差 '
                           f'{_plain_num(rr["difference"])} 美元，在披露取整（{rr["unit"]:,} 美元）范围内，取直接披露值')
    return out


def render_report(record: dict) -> str:
    """由研究记录（完整记录或分享包里的 research.json）生成报告正文。"""
    from .conclusion import build_catalog, report_catalog

    results = record.get('results') or []
    by_id = {r['result_id']: r for r in results}
    step_no = {r['result_id']: i + 1 for i, r in enumerate(results)}
    currency = record.get('currency') or 'CNY'
    cat = build_catalog(results, currency)
    c = record.get('conclusion') or {}
    cat = report_catalog(cat, {r for f in c.get('facts') or [] for r in f.get('refs') or []})
    facts = {f['id']: f for f in c.get('facts') or []}
    interps = {i['id']: i for i in c.get('interpretations') or []}

    lines = [f'# {record.get("question") or "研究报告"}', '']
    snap = record.get('snapshot') or {}
    lines += [f'研究编号 `{record.get("run_id")}` · 数据 `{record.get("sample")}` · 样本摘要 `{str(record.get("dataset") or "")[:16]}`'
              + (f' · 快照 `{snap.get("id")}`' if snap.get('id') else ''), '']
    lines += _continuation_lines(record.get('continuation') or {})

    blocks = (c.get('blocks') or {}).get('items') or []
    if not c:
        lines += ['（本次研究没有形成结论。）', '']
    elif not blocks:
        lines += _fallback_body(c)
    for b in blocks:
        t = b.get('type')
        if t == 'answer':
            lines += ['## 回答', '', b['text'], '']
        elif t == 'notice':
            lines += [f'> 注意：{b["text"]}', '']
        elif t == 'section':
            lines += [f'### {b["title"]}', '']
        elif t == 'paragraph':
            lines += [b['text'], '']
        elif t == 'figure':
            lines += _figure_lines(b, by_id, step_no, cat)
        elif t == 'evidence':
            lines += _evidence_lines(b, facts, interps)
        elif t == 'limits':
            lines += ['## 限制与说明', ''] + [f'- {it["text"]}' for it in b.get('items') or []] + ['']

    # 附录 A：计算步骤（结果摘要由程序按结果生成，复算时逐字核对）
    if results:
        lines += ['## 附录 A　计算步骤与结果', '']
        for r in results:
            lines.append(f'{step_no[r["result_id"]]}. {r["result_id"]} · {_op_zh(r.get("op") or "")}')
            lines += [f'   - {s}' for s in r.get('summary') or []]
            if (r['output'].get('period') or {}).get('engine') == 'period':
                lines += _period_evidence_lines(r)
            if r['op'] == 'quarter_series':
                for point in r['output']['metrics'][0]['points']:
                    if point.get('conflict'):
                        lines.append('   - 待核申报编号 ' + '、'.join(point['conflict']['filings']))
                    for e in point.get('evidence', []):
                        method = '累计差分' if e['method']=='difference' else '直接披露'
                        lines.append(f'   - Q{point["quarter"]} 依据 · {e["year"]} Q{e["quarter"]} '
                                     f'{_metric_zh(e["field"])} · {method} · ' + ' − '.join(e['filings']))
                        if e.get('rounding'):
                            r = e['rounding']
                            lines.append(f'     累计差分为 {_plain_num(r["calculated"])} 美元，与直接披露相差 {_plain_num(r["difference"])} 美元，'
                                         f'在披露取整（{r["unit"]:,} 美元）范围内，取直接披露值')
        lines.append('')

    # 附录 B：核验与审计
    lines += ['## 附录 B　核验与审计', '']
    audit = [f'报告格式：{REPORT_VERSION}']
    if c:
        audit.append(f'结论来源：{_SOURCE_ZH.get(c.get("source"), c.get("source"))}')
        vers = [f'结论 {c.get("version")}']
        if c.get('findings'):
            vers.append(f'发现 {c["findings"].get("version")}')
        if c.get('blocks'):
            vers.append(f'内容块 {c["blocks"].get("version")}')
        w = c.get('writer') or {}
        if w:
            vers.append(f'撰写提示词 {w.get("prompt_version")}、写作指南 {w.get("guide_version")}')
        audit.append('内容版本：' + '；'.join(vers))
        n_drop = len(c['dropped']) if isinstance(c.get('dropped'), list) else int(c.get('dropped_count') or 0)
        audit.append(f'未通过核对而删去的声明：{n_drop} 条（原文不进入报告）')
        if c.get('budget_note'):
            audit.append(f'额度说明：{c["budget_note"]}')
    u = record.get('usage') or {}
    if u:
        tok = (f'，输入 {u.get("prompt_tokens", 0)} / 输出 {u.get("completion_tokens", 0)} token'
               if u.get('tokens_known', True) else '，部分调用未返回用量')
        audit.append(f'模型调用：{u.get("model_calls", 0)} 次（成功 {u.get("successes", 0)}，失败 {u.get("failures", 0)}）'
                     + (f'，另为总述调用 {u["extra_calls"]} 次（不计额度）' if u.get('extra_calls') else '') + tok)
    audit.append(f'计算版本：{record.get("ops_version")}；数据集摘要（SHA-256）：{record.get("dataset")}')
    audit.append('导出时不调用模型、不改写文字；报告中的数字都来自上面的计算结果，可用复算包离线重算并重新核对。')
    lines += [f'- {a}' for a in audit]
    unaddressed = [l['text'] for l in record.get('limitations') or [] if not l.get('addressed')]
    if unaddressed:
        lines += ['', '程序登记的局限：', ''] + [f'- {t}' for t in unaddressed]
    text = '\n'.join(lines).rstrip() + '\n'
    # 旧报告须逐字重算一致，v9 起的结论才换成好懂的因子名（B-48、B-49）
    ver = str(c.get('version') or '').rpartition('-v')[2]
    return plain_effect_names(text) if ver.isdigit() and int(ver) >= 9 else text
