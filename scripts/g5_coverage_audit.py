# free signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R0：覆盖率阈值核查。分别统计有效计算、合法拒绝、异常失败与未覆盖案例。

    PYTHONPATH=. .isolated/bin/python scripts/g5_coverage_audit.py

输出 reports/g5/coverage_audit.json：每类案例数与明细，用于解释覆盖率阈值变化。
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from finance_lab.ops import OpsValidationError
from finance_lab.ops.confirmed import execute
from finance_lab.ops.equivalence import generate_plans
from finance_lab.ops.golden import edge_plans
from finance_lab.ops.panel import Panel
from finance_lab.samples import load_sample
from finance_lab.storage import RULE_VERSION
from finance_lab.tasks import get_task
from finance_lab.compat import task_executor


def main() -> None:
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    cases = [(p, d) for p, d in edge_plans(panel, 'c15') if d]
    for plan in list(generate_plans(panel, 'c15'))[::7]:
        target = {plan.get('company_code'), *(plan.get('company_codes') or [])}
        cases.append((plan, [c for c in panel.members(plan['year'], plan['industry']) if c not in target][:2]))

    out = {'compared': 0, 'legal_missing_data': [], 'legal_target_removed': 0,
           'divergence': [], 'unexpected_error': []}
    for plan, drop in cases:
        try:
            new = execute(plan, get_task(plan['task']), blob, meta, 'general', RULE_VERSION, exclude=set(drop))[0]
        except OpsValidationError as exc:
            codes = {e['code'] for e in exc.errors}
            if codes == {'missing_data'}:
                out['legal_missing_data'].append({'task': plan['task'],
                                                  'metric': plan.get('metric') or plan.get('metrics'),
                                                  'year': plan.get('year')})
            else:
                out['unexpected_error'].append({'plan': plan, 'codes': sorted(codes)})
            continue
        except ValueError as exc:
            if str(exc) == '目标公司已被移除，无法计算' and plan['company_code'] in drop:
                out['legal_target_removed'] += 1
            else:
                out['unexpected_error'].append({'plan': plan, 'error': str(exc)[:200]})
            continue
        old = task_executor.execute_extended_dsl(plan, blob=blob, db_path=None, snapshot_id=None, session_id=None,
                                                 exclude_set=set(drop))
        if json.loads(json.dumps(new)) == json.loads(json.dumps(old)):
            out['compared'] += 1
        else:
            out['divergence'].append({'task': plan['task'], 'metric': plan.get('metric') or plan.get('metrics')})

    total = len(cases)
    compared = out['compared']
    legal = len(out['legal_missing_data']) + out['legal_target_removed']
    out['summary'] = {'total': total, 'compared_ok': compared,
                      'legal_rejected': legal, 'divergence': len(out['divergence']),
                      'unexpected_error': len(out['unexpected_error']),
                      'coverage_pct': round(100 * compared / total, 2)}
    print(json.dumps(out['summary'], ensure_ascii=False, indent=1))
    print('missing_data 按指标:', Counter(str(m['metric']) for m in out['legal_missing_data']))
    dest = Path('reports/g5/coverage_audit.json')
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'written {dest}')


if __name__ == '__main__':
    main()
