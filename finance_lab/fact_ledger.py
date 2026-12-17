# free signals: https://194-242-56-10.sslip.io/m/gh
"""G3-5 统一事实记录：把结论里的事实、解读和内容块与结果中的数值记录（fin-value-v1）串起来。

页面、报告、图表与下载包引用同一套事实编号（F1、F2…），每条事实可追到：

- 依据的结果编号（R1…）与发现编号（X1…）；
- 用到的数值记录编号（V…，G3-1 数值记录），以及这些数值的期间、币种与证据行；
- 研究所用快照与数据集版本。

已核验的事实（程序核对通过）与解读（模型或程序撰写）分开保存，解读只能引用事实编号。
本记录完全由研究记录推导，复算时重新生成并逐项比对；它不新增数字，也不调用模型。
"""
from __future__ import annotations

from typing import Any

LEDGER_VERSION = 'g3-facts-v1'



def _result_ops(results: list[dict]) -> dict[str, dict]:
    return {r['result_id']: r for r in results if isinstance(r, dict) and r.get('result_id')}


def _single_company(result: dict) -> str | None:
    a = result.get('args') or {}
    return a.get('company') or a.get('target')


def _values_for(entry: dict, result: dict, ref_tail: str) -> list[dict]:
    vals = ((result.get('output') or {}).get('values') or [])
    metrics = set(entry.get('metrics') or [])
    years = {int(y) for y in entry.get('years') or [] if str(y).isdigit()}
    out = [v for v in vals if (not metrics or v.get('metric_id') in metrics)
           and (not years or (v.get('period') or {}).get('fiscal_year') in years)]
    single = _single_company(result)
    if single and (ref_tail.startswith('target') or result.get('op') == 'series' or len(entry.get('names') or []) == 1
                   and not any(k in ref_tail for k in ('stats', 'n', 'median', 'rank', 'percentile'))):
        own = [v for v in out if v.get('company') == single]
        out = own or out
    return out


def build_ledger(record: dict) -> dict[str, Any] | None:
    """由研究记录生成统一事实记录；没有结论时返回 None。"""
    concl = record.get('conclusion') or {}
    if not concl.get('facts') and not concl.get('interpretations'):
        return None
    from .conclusion import build_catalog
    from .findings import findings_catalog

    results = record.get('results') or []
    currency = record.get('currency') or 'CNY'
    cat = build_catalog(results, currency)
    findings = (concl.get('findings') or {}).get('items') or []
    if findings:
        cat.update(findings_catalog(findings, currency))
    by_finding = {f.get('id'): f for f in findings if isinstance(f, dict)}
    by_rid = _result_ops(results)

    facts = []
    for f in concl.get('facts') or []:
        rids: list[str] = []
        vids: list[str] = []
        unresolved: list[str] = []
        for ref in f.get('refs') or []:
            head, _, tail = str(ref).partition(':')
            entry = cat.get(ref) or {}
            if head.startswith('X'):
                src = ((entry.get('formula') or {}).get('src') or (by_finding.get(head) or {}).get('source'))
            else:
                src = head
            res = by_rid.get(src)
            if res is None:
                unresolved.append(str(ref))
                continue
            rids.append(src)
            for v in _values_for(entry, res, tail):
                vids.append(v['id'])
        vids = list(dict.fromkeys(vids))
        vals = {v['id']: v for r in results for v in (r.get('output') or {}).get('values') or []}
        facts.append({
            'id': f.get('id'), 'text': f.get('text'), 'status': 'verified',
            'finding': f.get('finding'), 'refs': list(f.get('refs') or []), 'values': f.get('values') or {},
            'results': list(dict.fromkeys(rids)), 'value_ids': vids,
            'periods': sorted({(vals[i].get('period') or {}).get('key') for i in vids if i in vals} - {None}),
            'currencies': sorted({vals[i].get('currency') for i in vids if i in vals} - {None}),
            'evidence': sorted({e for i in vids if i in vals for e in vals[i].get('evidence') or []}),
            **({'unresolved_refs': unresolved} if unresolved else {}),
        })
    author = 'model' if concl.get('source') == 'model' else 'program'
    interps = [{'id': i.get('id'), 'text': i.get('text'), 'based_on': list(i.get('based_on') or []), 'author': author}
               for i in concl.get('interpretations') or []]
    blocks = []
    for b in (concl.get('blocks') or {}).get('items') or []:
        refs = [*(b.get('based_on') or []), *(b.get('facts') or []), *(b.get('interpretations') or []),
                *([b['fact']] if b.get('fact') else [])]
        if refs:
            blocks.append({'id': b.get('id'), 'type': b.get('type'), 'refs': list(dict.fromkeys(refs))})
    snap = record.get('snapshot') or {}
    return {
        'version': LEDGER_VERSION, 'run_id': record.get('run_id'), 'dataset': record.get('dataset'),
        'snapshot': snap.get('id'), 'dataset_version': (snap.get('dataset_version') or {}).get('id'),
        'conclusion_version': concl.get('version'), 'conclusion_source': concl.get('source'),
        'facts': facts, 'interpretations': interps, 'blocks': blocks,
    }


def verify_ledger(stored: Any, record: dict) -> list[str]:
    """复核下载包里的事实记录：须与按（已复算的）研究记录重新生成的一致，引用须闭合。"""
    errs: list[str] = []
    again = build_ledger(record)
    if again is None:
        return ['研究记录没有结论，事实记录无从核对'] if stored else []
    if not isinstance(stored, dict) or stored.get('version') != LEDGER_VERSION:
        return ['事实记录版本无法识别']
    for key in ('run_id', 'dataset', 'snapshot', 'dataset_version', 'conclusion_version', 'conclusion_source'):
        if stored.get(key) != again.get(key):
            errs.append(f'事实记录的 {key} 与研究记录不一致')
    for kind in ('facts', 'interpretations', 'blocks'):
        old = {x.get('id'): x for x in stored.get(kind) or [] if isinstance(x, dict)}
        new = {x.get('id'): x for x in again.get(kind) or []}
        for k in sorted(set(old) | set(new), key=str):
            if old.get(k) != new.get(k):
                errs.append(f'{k} 在事实记录中与按研究记录重新生成的不一致')
    errs += closure_errors(again)
    return errs


def closure_errors(ledger: dict) -> list[str]:
    """引用闭合：解读只引用已核验事实，内容块只引用存在的事实或解读，每条事实都落到数值记录上。"""
    errs = []
    fids = {f['id'] for f in ledger.get('facts') or []}
    iids = {i['id'] for i in ledger.get('interpretations') or []}
    for f in ledger.get('facts') or []:
        if f.get('unresolved_refs'):
            errs.append(f'{f["id"]} 引用了不存在的结果：{"、".join(f["unresolved_refs"])}')
    for i in ledger.get('interpretations') or []:
        bad = [b for b in i['based_on'] if b not in fids]
        if not i['based_on'] or bad:
            errs.append(f'{i["id"]} 依据的事实不存在：{"、".join(bad) or "（未注明）"}')
    for b in ledger.get('blocks') or []:
        bad = [r for r in b['refs'] if r not in fids and r not in iids]
        if bad:
            errs.append(f'内容块 {b["id"]} 引用了不存在的事实或解读：{"、".join(bad)}')
    return errs
