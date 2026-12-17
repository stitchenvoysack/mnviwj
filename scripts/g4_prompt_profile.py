# free signals: https://194-242-56-10.sslip.io/m/gh
"""G4-3：提示组成离线统计。用 FakeModel 捕获模型研究的全部请求，报告各部分字节占比。

    PYTHONPATH=. .isolated/bin/python scripts/g4_prompt_profile.py

不联网、不产生费用。输出每角色请求的 system/payload 字节、payload 顶层键占比，
定位重复的公司名单、指标字典、历史与方法指南。
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.g3_baseline import environment, research_chain
from tests.test_g1_research import FakeModel, _plan, _SERIES_ONE_YEAR, _CROSS


def _payload_of(body: dict) -> dict:
    return body


def main() -> None:
    import argparse
    import os
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--strategy', choices=['full', 'compact_review'], default='full')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    os.environ['FINANCE_LAB_PROMPT_STRATEGY'] = args.strategy
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR), _plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': '补同业参照', 'steps': [_CROSS]},
                               {'action': 'finish', 'reason': '足够'},
                               {'action': 'finish', 'reason': '足够'}])
    with environment(fake) as env:
        research_chain(env, 'c15', ['茅台的股东回报到底怎么样，值不值得关注', '去掉 2021 年'], engine=None, export=False)

    report = []
    for i, (role, body) in enumerate(fake.payloads):
        system_keys = {}
        payload_str = json.dumps(body, ensure_ascii=False)
        for k, v in body.items():
            system_keys[k] = len(json.dumps(v, ensure_ascii=False).encode('utf-8'))
        report.append({'seq': i, 'role': role, 'payload_bytes': len(payload_str.encode('utf-8')),
                       'parts_bytes': dict(sorted(system_keys.items(), key=lambda kv: -kv[1]))})
    out = Path(args.out) if args.out else Path('reports/g4') / f'prompt_profile_{args.strategy}.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    for r in report:
        print(f"#{r['seq']} {r['role']} total={r['payload_bytes']}B parts={r['parts_bytes']}")
    print(f'written {out}')


if __name__ == '__main__':
    main()
