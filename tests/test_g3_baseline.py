# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G3-0 行为基线：每个场景重跑一次，与 tests/fixtures/g3_baseline 中冻结的摘要和执行计数逐项一致。

基线由 scripts/g3_0_freeze.py 生成（每个场景连续运行两次且一致才写入）。G3 后续阶段有意改变行为时，
先在该阶段的验收记录中列出新旧差异，再重新冻结；不要只为让测试通过而刷新基线。
"""
from __future__ import annotations

import json

import pytest

from tests.g3_baseline import BASELINE_DIR, BASELINE_VERSION, SCENARIOS, available, run_scenario

_INDEX = json.loads((BASELINE_DIR / 'baseline.json').read_text(encoding='utf-8'))
_FROZEN = {e['id']: e for e in _INDEX['scenarios']}


def _diff_paths(old, new, path='$', out=None, limit=20):
    """列出前若干处不同的位置，便于判断是有意变化还是回归。"""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(set(old) | set(new)):
            if k not in old or k not in new:
                out.append(f'{path}.{k}: {"新增" if k not in old else "缺少"}')
            else:
                _diff_paths(old[k], new[k], f'{path}.{k}', out, limit)
    elif isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            out.append(f'{path}: 长度 {len(old)} → {len(new)}')
        for i, (a, b) in enumerate(zip(old, new)):
            _diff_paths(a, b, f'{path}[{i}]', out, limit)
    elif old != new:
        out.append(f'{path}: {json.dumps(old, ensure_ascii=False)[:80]} → {json.dumps(new, ensure_ascii=False)[:80]}')
    return out


def test_baseline_covers_every_scenario():
    assert _INDEX['version'] == BASELINE_VERSION
    assert [s.id for s in SCENARIOS] == [e['id'] for e in _INDEX['scenarios']]
    clean = [e for e in _INDEX['scenarios'] if e['group'] == 'clean']
    assert clean and all('digest' in e for e in clean)  # 干净克隆可运行的场景不允许跳过
    assert all(e.get('skipped') or e.get('digest') for e in _INDEX['scenarios'])


@pytest.mark.parametrize('sc', SCENARIOS, ids=lambda s: s.id)
def test_behavior_matches_baseline(sc):
    frozen = _FROZEN[sc.id]
    miss = available(sc)
    if miss:
        pytest.skip(f'缺少本机资料：{miss}')
    if frozen.get('skipped'):
        pytest.skip(f'基线生成时缺少本机资料：{frozen["skipped"]}；在有该资料的机器上运行 scripts/g3_0_freeze.py {sc.id}')
    got = run_scenario(sc)
    assert got['counts'] == frozen['counts'], f'执行或模型调用次数变化：{frozen["counts"]} → {got["counts"]}'
    assert got['versions'] == frozen['versions'], '样本、操作集或任务版本变化'
    if got['digest'] != frozen['digest']:
        obs = BASELINE_DIR / 'observations' / f'{sc.id}.json'
        detail = _diff_paths(json.loads(obs.read_text(encoding='utf-8')), got['observation']) if obs.is_file() else []
        pytest.fail('行为与基线不一致：\n' + '\n'.join(detail))


# ---------------------------------------------------------------- G3-0 记录的旧错误，G3-4 已修（原为 strict xfail）
# 1 快答把季度问题按年报回答 → 快答入口拒绝并引导到深入研究；2 拒绝后按建议追问得 409 → 允许并只改追问的条件；
# 3 规则路径不认日韩简称 → 读取组内维护的中文名对照表。详见 docs/G3-4_规划审视与模型调用验收记录.md

def test_quick_parse_does_not_answer_quarter_question_with_annual_data():
    from tests.g3_baseline import environment
    with environment() as env:
        p = env.client.post('/api/v1/parse', json={'sample': 'cn_1858ffc4', 'question': '比亚迪2024年第二季度营收',
                                                   'mode': 'rule'}).json()
    cand = p['candidate']
    assert cand['status'] not in ('executable', 'executable_with_defaults') or cand['plan'].get('period')


def test_followup_after_rejection_is_accepted(tmp_path):
    from tests.g3_baseline import environment, xm_patches
    with environment(extra_patches=xm_patches(tmp_path)) as env:
        c = env.client
        r = c.post('/api/v1/research/start', json={'sample': 'xm_test', 'question': '丰田汽车和通用汽车 2024 年的营业收入对比',
                                                   'engine': 'rule', 'mode': 'auto'}).json()
        assert r['status'] == 'rejected'
        nxt = c.post('/api/v1/research/start', json={'sample': 'xm_test', 'question': '改问净利率', 'engine': 'rule',
                                                     'mode': 'auto', 'parent_run_id': r['run_id']})
    assert nxt.status_code == 200
