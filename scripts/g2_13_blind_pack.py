# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-13 写作对照集的盲读答卷：随机分配 A/B，生成答卷、评分表与对照密钥；读者评完后汇总解盲。

用法（在 finance-lab 目录）：

1. 生成答卷（组织者运行；密钥只给组织者）：
       .isolated/bin/python scripts/g2_13_blind_pack.py pack \\
           --old tests/fixtures/g2_13_writing/frozen --new <评测目录>/run1 --out <答卷目录> [--seed 20261216]
   输出：
   - <答卷目录>/答卷/W01.md …：每题的问题与 A、B 两版读者看到的文字（不含版本、编号、哈希）；
   - <答卷目录>/评分表.csv：每位读者复制一份填写；
   - <答卷目录>/_密钥_仅组织者.json：每题 A、B 分别是哪一版，与随机种子。发答卷前把它移走。

2. 汇总解盲（读者交回评分表后）：
       .isolated/bin/python scripts/g2_13_blind_pack.py score --key <答卷目录>/_密钥_仅组织者.json \\
           --sheets 读者1.csv 读者2.csv --out 盲读结果.md

两版文字的取法：
- 快速回答：页面文字（前端真实视图组件渲染）；新版在页面上显示一句话回答时，放在最前面。
  没有形成方案时，写系统的追问与选项，或无法回答的原因。
- 深入研究：优先用模型引擎的结果（用户实际会用的），没有时用规则引擎。新版用可读报告正文（与页面内容块相同）；
  旧版按当时页面的顺序拼出：一句话总结、大白话、事实、解读。
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

RECALL = ['结论', '依据', '限制']
FIELDS = (['题号', '问题', '更喜欢（A/B/平局）']
          + [f'{v}能说出{x}（是/否）' for v in 'AB' for x in RECALL]
          + ['发现的错误（写明 A 或 B）', '备注'])
_ID_LINE = re.compile(r'^(研究编号|> 接着第|> 总结研究链|> R\d+ 同第|> 第 \d+ 轮研究|> 已改|> 换看)')


def _clarify_text(c: dict | None) -> str | None:
    if not c:
        return None
    lines = [f'系统追问：{c.get("question") or "需要补充信息"}']
    lines += [f'- {o}' for o in c.get('options') or []]
    return '\n'.join(lines)


def _quick_text(q: dict) -> str:
    ex = q.get('execution')
    if ex:
        page = (q.get('page_text') or {}).get('summary') or q.get('export_main_section') or '（页面文字缺失：请先渲染页面文字）'
        ans = q.get('answer') or {}
        if ans.get('shown_on_page') and ans.get('lead'):
            page = ans['lead'] + '\n\n' + page
        return page
    for mode in ('model', 'rule'):
        t = _clarify_text((q.get(f'parse_{mode}') or {}).get('clarification'))
        if t:
            return t
    for mode in ('model', 'rule'):
        r = (q.get(f'parse_{mode}') or {}).get('reason')
        if r:
            return f'无法回答：{r}'
    return '（没有得到回答）'


def _old_research_text(r: dict) -> str:
    t = r.get('text') or {}
    out: list[str] = []
    if t.get('takeaway'):
        out += ['## 回答', t['takeaway']]
    plain = [v for v in (t.get('plain') or {}).values() if v]
    if plain:
        out += ['## 大白话', *plain]
    if t.get('facts'):
        out += ['## 事实（已核对）', *[f'- {f["text"]}' for f in t['facts']]]
    if t.get('interpretations'):
        out += ['## 解读', *[f'- {i["text"]}' for i in t['interpretations']]]
    return '\n\n'.join(out)


def _research_text(r: dict) -> str:
    if r.get('http_status') and r.get('http_status') != 200:
        return f'研究没有完成（服务返回 {r["http_status"]}）。'
    if r.get('status') in ('needs_clarification',) or (r.get('clarification') and not r.get('text')):
        return _clarify_text(r.get('clarification')) or '系统需要补充信息，但没有给出追问。'
    body = r.get('report_body')
    if body:
        lines = [ln for ln in body.splitlines() if not _ID_LINE.match(ln.strip())]
        if lines and lines[0].startswith('# '):
            lines = lines[1:]  # 标题就是问题，答卷里另列
        text = '\n'.join(lines).strip()
    else:
        text = _old_research_text(r)
    if r.get('status') == 'budget_exhausted':
        text = '（状态：预算用尽，部分完成）\n\n' + text
    return text or '（没有形成结论）'


def reader_text(d: dict) -> str:
    if 'quick' in d:
        return _quick_text(d['quick'])
    r = d.get('research_model') or d.get('research_rule') or {}
    return _research_text(r)


def pack(args) -> int:
    old_dir, new_dir, out = Path(args.old), Path(args.new), Path(args.out)
    cases = sorted(p.stem for p in new_dir.glob('W*.json'))
    if not cases:
        print(f'{new_dir} 里没有题目文件', file=sys.stderr)
        return 1
    rng = random.Random(args.seed)
    (out / '答卷').mkdir(parents=True, exist_ok=True)
    key: dict = {'seed': args.seed, 'old': str(old_dir), 'new': str(new_dir), 'cases': {}}
    rows = []
    for cid in cases:
        new = json.loads((new_dir / f'{cid}.json').read_text('utf-8'))
        old_path = old_dir / f'{cid}.json'
        if not old_path.exists():
            print(f'跳过 {cid}：旧版没有这道题', file=sys.stderr)
            continue
        old = json.loads(old_path.read_text('utf-8'))
        texts = {'old': reader_text(old), 'new': reader_text(new)}
        a = rng.choice(['old', 'new'])
        b = 'new' if a == 'old' else 'old'
        key['cases'][cid] = {'A': a, 'B': b, 'identical': texts['old'] == texts['new']}
        q = new['case']['question']
        md = [f'# {cid}　{q}', '', f'数据：{new["case"]["sample"]}　·　回答方式：{"快速回答" if new["case"]["mode"] == "quick" else "深入研究"}', '',
              '---', '', '## A', '', texts[a], '', '---', '', '## B', '', texts[b], '']
        (out / '答卷' / f'{cid}.md').write_text('\n'.join(md), 'utf-8')
        rows.append([cid, q] + [''] * (len(FIELDS) - 2))
    with open(out / '评分表.csv', 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)
    (out / '_密钥_仅组织者.json').write_text(json.dumps(key, ensure_ascii=False, indent=1), 'utf-8')
    same = sum(1 for v in key['cases'].values() if v['identical'])
    print(f'已生成 {len(rows)} 题答卷；其中 {same} 题两版文字完全相同。发答卷前把 _密钥_仅组织者.json 移出答卷目录。')
    return 0


def _norm_pref(v: str) -> str:
    v = (v or '').strip().upper()
    return 'A' if v.startswith('A') else 'B' if v.startswith('B') else 'TIE' if v else ''


def score(args) -> int:
    key = json.loads(Path(args.key).read_text('utf-8'))
    sheets = []
    for p in args.sheets:
        with open(p, encoding='utf-8-sig') as f:
            sheets.append((Path(p).stem, {r['题号']: r for r in csv.DictReader(f)}))
    lines = ['# G2-13 写作对照盲读结果', '', f'读者 {len(sheets)} 位：' + '、'.join(n for n, _ in sheets), '']
    lines += ['| 题号 | A / B | ' + ' | '.join(n for n, _ in sheets) + ' | 多数偏好 | 读者分歧 |', '|---|---|' + '---|' * len(sheets) + '---|---|']
    tally = Counter()
    disagree, missing = [], []
    for cid, k in sorted(key['cases'].items()):
        prefs = []
        for _, rows in sheets:
            p = _norm_pref((rows.get(cid) or {}).get('更喜欢（A/B/平局）', ''))
            prefs.append(k[p] if p in ('A', 'B') else ('平局' if p == 'TIE' else ''))
        if '' in prefs:
            missing.append(cid)
        c = Counter(x for x in prefs if x)
        top = c.most_common()
        major = top[0][0] if top and (len(top) == 1 or top[0][1] > top[1][1]) else '平局'
        tally[major] += 1
        split = len(set(x for x in prefs if x)) > 1
        if split:
            disagree.append(cid)
        name = {'old': '旧版', 'new': '新版'}
        lines.append(f'| {cid} | {name[k["A"]]} / {name[k["B"]]}{"（文字相同）" if k.get("identical") else ""} | '
                     + ' | '.join(name.get(x, x or '未填') for x in prefs) + f' | {name.get(major, major)} | {"是" if split else ""} |')
    n = len(key['cases'])
    lines += ['', f'- 新版多数偏好：{tally["new"]} / {n}', f'- 旧版多数偏好：{tally["old"]} / {n}', f'- 平局：{tally["平局"]} / {n}']
    lines += [f'- 读者偏好不一致的题：{"、".join(disagree) or "无"}', f'- 有读者未填的题：{"、".join(missing) or "无"}']
    lines += ['', '## 可复述性', '', '读完不回看，能说出该版的结论、依据、限制的题数（按密钥换回新旧版）。', '',
              '| 读者 | 版本 | ' + ' | '.join(RECALL) + ' |', '|---|---|' + '---|' * len(RECALL)]
    for name, rows in sheets:
        for ver in ('new', 'old'):
            cells = []
            for x in RECALL:
                yes = total = 0
                for cid, k in key['cases'].items():
                    side = 'A' if k['A'] == ver else 'B'
                    v = ((rows.get(cid) or {}).get(f'{side}能说出{x}（是/否）') or '').strip()
                    if v:
                        total += 1
                        yes += v.startswith('是')
                cells.append(f'{yes}/{total}')
            lines.append(f'| {name} | {"新版" if ver == "new" else "旧版"} | ' + ' | '.join(cells) + ' |')
    errs = [(name, cid, (r.get('发现的错误（写明 A 或 B）') or '').strip()) for name, rows in sheets for cid, r in rows.items()]
    errs = [e for e in errs if e[2]]
    lines += ['', '## 读者发现的错误（需逐条核对）', '']
    for name, cid, text in errs:
        k = key['cases'].get(cid, {})
        lines.append(f'- {cid}（A={"新版" if k.get("A") == "new" else "旧版"}）{name}：{text}')
    if not errs:
        lines.append('- 无')
    Path(args.out).write_text('\n'.join(lines) + '\n', 'utf-8')
    print(f'已写入 {args.out}：新版 {tally["new"]}、旧版 {tally["old"]}、平局 {tally["平局"]}（共 {n} 题）')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('pack', help='生成答卷、评分表与密钥')
    p.add_argument('--old', default='tests/fixtures/g2_13_writing/frozen')
    p.add_argument('--new', required=True, help='评测目录中的一次运行，如 <评测目录>/run1')
    p.add_argument('--out', required=True)
    p.add_argument('--seed', type=int, default=20261216)
    s = sub.add_parser('score', help='汇总评分表并解盲')
    s.add_argument('--key', required=True)
    s.add_argument('--sheets', nargs='+', required=True)
    s.add_argument('--out', required=True)
    args = ap.parse_args()
    return pack(args) if args.cmd == 'pack' else score(args)


if __name__ == '__main__':
    sys.exit(main())
