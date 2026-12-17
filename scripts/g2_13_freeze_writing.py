# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-13 写作对照集：按题运行真实应用，保存计算结果与读者看到的文字。

两种用法（在 finance-lab 目录）：

1. 冻结“改写前”的基线（A1，已完成，结果在 tests/fixtures/g2_13_writing/frozen/）：
       PYTHONPATH=<旧代码目录> .isolated/bin/python scripts/g2_13_freeze_writing.py --label 6998019
   旧代码可用 git archive 6998019 解出；输出仍写回本仓库的 frozen/。

2. 评测当前代码（盲读用）：
       PYTHONPATH=. .isolated/bin/python scripts/g2_13_freeze_writing.py --out <目录> --runs 2 --label <提交号>
   输出 <目录>/run1/<id>.json、<目录>/run2/<id>.json ……，不覆盖 frozen/。
   盲读答卷用 scripts/g2_13_blind_pack.py 生成。

每道题都在新的研究里运行（快速回答先重置工作区，与页面“新研究”相同；深入研究不接父研究），
不会被同一样本的上一题当成追问。同一份代码建议至少跑两次：模型每次的规划与措辞不同，
只跑一次会把随机波动误当成版本差异（G2-13 盲读排查）。

保存内容：
- 样本快照哈希、计算结果（快速回答的执行记录 / 深入研究的结果）；
- 读者看到的文字：
  - 快速回答：页面文字（frontend/scripts/quick-text.tsx 按执行记录用真实视图组件渲染，脚本结束时自动运行，
    需要 node）；当前代码还保存页面上方的一句话回答（只在它比原标题多出信息时显示）；
  - 深入研究：规则引擎与模型引擎各跑一次（--no-model 只跑规则）；当前代码保存可读报告的正文
    （/research/{id}/report.md 去掉附录，与页面内容块相同）。

模型调用计入 .env 中配置的模型账户。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / 'tests/fixtures/g2_13_writing/cases.json'
OUT = ROOT / 'tests/fixtures/g2_13_writing/frozen'


def _conclusion_text(c: dict | None) -> dict[str, Any] | None:
    if not c:
        return None
    return {
        'source': c.get('source'),  # rule = 程序撰写；model = 模型撰写并经程序核对
        'version': c.get('version'),
        'takeaway': (c.get('takeaway') or {}).get('text'),
        'facts': [{'id': f['id'], 'text': f['text'], 'refs': f.get('refs')} for f in c.get('facts') or []],
        'interpretations': [{'id': i['id'], 'text': i['text']} for i in c.get('interpretations') or []],
        'plain': {k: v.get('text') for k, v in (c.get('plain') or {}).items()},
        'answers': c.get('answers') or [],
        'dropped': len(c.get('dropped') or []),
    }


def _report_body(client, run_id: str) -> str | None:
    """当前代码（G2-13 A5 起）：可读报告去掉附录，即页面上读者看到的内容。旧代码没有这个接口，返回 None。"""
    md = client.get(f'/api/v1/research/{run_id}/report.md')
    if md.status_code != 200:
        return None
    text = md.text
    cut = text.find('\n## 附录')
    return text[:cut] if cut > 0 else text


def _research(client, case: dict, engine: str) -> dict[str, Any]:
    t0 = time.time()
    r = client.post('/api/v1/research/start', json={'sample': case['sample'], 'question': case['question'],
                                                     'engine': engine, 'mode': 'auto'})
    out: dict[str, Any] = {'engine': engine, 'http_status': r.status_code, 'seconds': round(time.time() - t0, 1)}
    if r.status_code != 200:
        out['error'] = r.text[:500]
        return out
    rec = r.json()
    out.update({
        'run_id': rec.get('run_id'), 'status': rec.get('status'), 'snapshot': (rec.get('snapshot') or {}).get('id'),
        'intent': (rec.get('plan') or {}).get('intent') or rec.get('intent'),
        'sub_questions': rec.get('sub_questions'), 'clarification': rec.get('clarification'),
        'steps': [{'op': s.get('op'), 'args': s.get('args')} for s in rec.get('steps') or []],
        'results': rec.get('results') or [],
        'limitations': [l.get('text') for l in rec.get('limitations') or []],
        'usage': rec.get('usage'),
        'text': _conclusion_text(rec.get('conclusion')),
    })
    out['report_body'] = _report_body(client, rec['run_id'])
    z = client.get(f'/api/v1/research/{rec["run_id"]}/export.zip')
    if z.status_code == 200:
        from finance_lab.research_store import verify_research_bundle

        rep = verify_research_bundle(z.content)
        out['export'] = {'sha256': hashlib.sha256(z.content).hexdigest(), 'replay_ok': rep.get('ok')}
    return out


def _quick(client, case: dict) -> dict[str, Any]:
    out: dict[str, Any] = {'parse_mode': None}
    # 每道题在新的研究里提问（与页面“新研究”相同），否则会被当成对同一样本上一题的修改
    client.post('/api/v1/workspace/reset', json={'sample': case['sample']})
    for mode in ('rule', 'model'):
        p = client.post('/api/v1/parse', json={'sample': case['sample'], 'question': case['question'], 'mode': mode})
        if p.status_code != 200:
            out[f'parse_{mode}'] = {'http_status': p.status_code, 'error': p.text[:300]}
            continue
        pj = p.json()
        cand = pj.get('candidate') or {}
        out[f'parse_{mode}'] = {'status': cand.get('status'), 'summary': cand.get('summary'),
                                'clarification': cand.get('clarification'), 'reason': cand.get('reason') or cand.get('message')}
        if pj.get('candidate_digest') and str(cand.get('status', '')).startswith('executable'):
            out['parse_mode'] = mode
            c = client.post('/api/v1/confirm', json={'sample': case['sample'], 'study_id': pj.get('study_id'),
                                                     'candidate_digest': pj['candidate_digest'], 'operation_id': pj['operation_id'],
                                                     'expected_revision': pj.get('expected_revision', 0)})
            if c.status_code != 200:
                out['confirm_error'] = c.text[:300]
                break
            cj = c.json()
            exs = cj.get('executions') or []
            ex = exs[-1] if exs else cj.get('execution')
            out['execution'] = ex
            sid = cj.get('study_id')
            e1 = (ex or {}).get('e1') or {}
            if e1.get('result_id'):  # 当前代码（G2-13 A5 起）的一句话回答（与页面相同的取法）；旧代码没有这个接口
                a = client.get(f'/api/v1/studies/{e1.get("study_id") or sid}/answer/{e1["result_id"]}', params={'sample': case['sample']})
                if a.status_code == 200:
                    aj = a.json()
                    out['answer'] = {'lead': aj.get('lead'), 'shown_on_page': bool(aj.get('adds_to_page')), 'status': aj.get('status')}
            md = client.get(f'/api/v1/studies/{sid}/report.md', params={'sample': case['sample']})
            if md.status_code == 200:
                text = md.text
                # 报告第 2 节（主分析结果）即现有导出的正文；整份报告很长，只保留这一节
                start = text.find('## 2.')
                end = text.find('\n## 3.', start)
                out['export_main_section'] = text[start:end if end > 0 else start + 6000] if start >= 0 else text[:6000]
            break
    return out


def _render_page_text(out_dir: Path) -> None:
    """用前端真实视图组件把快速回答的执行记录渲染成页面文字（写回每题的 quick.page_text）。"""
    import shutil
    import subprocess

    fe = ROOT / 'frontend'
    if not shutil.which('npx') or not shutil.which('node'):
        print('未找到 node，跳过页面文字渲染；之后可手动运行 frontend/scripts/quick-text.tsx', flush=True)
        return
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / 'qt.cjs'
        subprocess.run(['npx', 'esbuild', 'scripts/quick-text.tsx', '--bundle', '--platform=node', '--format=cjs',
                        '--jsx=automatic', f'--outfile={bundle}', '--log-level=error'], cwd=fe, check=True)
        subprocess.run(['node', str(bundle), str(out_dir)], cwd=fe, check=True, stdout=subprocess.DEVNULL)


def _run_once(spec: dict, only: set[str], out_dir: Path, args) -> None:
    from fastapi.testclient import TestClient

    from finance_lab.api import create_app
    from finance_lab.samples import load_sample
    import finance_lab

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Path(tmp) / 'freeze.duckdb')
        with TestClient(app) as client:
            for case in spec['cases']:
                if only and case['id'] not in only:
                    continue
                client.get('/api/v1/workspace', params={'sample': case['sample']})
                blob, _, meta = load_sample(case['sample'])
                frozen: dict[str, Any] = {'case': case, 'set_version': spec['version'], 'code_label': args.label,
                                          'code_path': str(Path(finance_lab.__file__).parent),
                                          'sample_sha256': hashlib.sha256(blob).hexdigest(),
                                          'frozen_at': time.strftime('%Y-%m-%d')}
                t0 = time.time()
                if case['mode'] == 'quick':
                    frozen['quick'] = _quick(client, case)
                    cat_path = out_dir / f'_catalog_{case["sample"]}.json'  # 前端渲染页面文字时需要指标目录
                    if not cat_path.exists():
                        cat_path.write_text(json.dumps(client.get('/api/v1/catalog', params={'sample': case['sample']}).json(),
                                                       ensure_ascii=False), 'utf-8')
                    st = frozen['quick'].get('parse_mode') or 'no_plan'
                else:
                    frozen['research_rule'] = _research(client, case, 'rule')
                    if not args.no_model:
                        frozen['research_model'] = _research(client, case, 'auto')
                    st = '/'.join(str(frozen[k].get('status')) for k in ('research_rule', 'research_model') if k in frozen)
                frozen['seconds'] = round(time.time() - t0, 1)
                (out_dir / f'{case["id"]}.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=1, default=str), 'utf-8')
                print(out_dir.name, case['id'], case['mode'], st, f'{frozen["seconds"]}s', flush=True)
    if not args.no_page_text:
        _render_page_text(out_dir)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='', help='只跑这些题，如 W05,W09')
    ap.add_argument('--no-model', action='store_true', help='深入研究只跑规则引擎')
    ap.add_argument('--label', default='', help='产出这些文案的代码版本（提交号）')
    ap.add_argument('--out', default='', help='输出目录；不填时写入 tests/fixtures/g2_13_writing/frozen/（冻结基线）')
    ap.add_argument('--runs', type=int, default=1, help='同一份代码跑几次（每次写到 <out>/runN/）')
    ap.add_argument('--no-page-text', action='store_true', help='不渲染快速回答的页面文字')
    args = ap.parse_args()
    spec = json.loads(CASES.read_text('utf-8'))
    only = {x for x in args.only.split(',') if x}
    if not args.out:
        if args.runs != 1:
            ap.error('冻结基线只跑一次；评测请用 --out 指定目录')
        _run_once(spec, only, OUT, args)
        return 0
    base = Path(args.out).resolve()
    for i in range(1, args.runs + 1):
        _run_once(spec, only, base / f'run{i}', args)
    (base / 'run_info.json').write_text(json.dumps({'label': args.label, 'runs': args.runs, 'set_version': spec['version'],
                                                    'no_model': args.no_model, 'only': sorted(only),
                                                    'at': time.strftime('%Y-%m-%d %H:%M')}, ensure_ascii=False, indent=1), 'utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
