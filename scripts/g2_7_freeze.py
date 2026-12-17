"""G2-7：在统一执行内核之前，冻结五类快速回答任务与深入研究的旧包，并记录两条执行路径的结果摘要。

用法（只在改动执行逻辑之前运行一次；之后由 tests/test_g2_unified_kernel.py 读取）：
    PYTHONPATH=. .isolated/bin/python scripts/g2_7_freeze.py
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'tests' / 'fixtures' / 'g2_7_frozen'

QUICK = {  # 规则通道问题 → 期望任务类型
    'c15': [
        ('2024年贵州茅台的毛利率和净利率是多少', 'company_lookup'),
        ('2024年贵州茅台的资产负债率在同业中排第几', 'peer_compare'),
        ('2024年毛利率大于60%且资产负债率小于30%的公司有哪些', 'screen'),
        ('贵州茅台2024年ROE变化做杜邦分解', 'dupont'),
        ('2023年净利率大于20%的公司，次年净利率更容易上升吗', 'compare'),
    ],
    'us_sic3711': [
        ('2025年特斯拉的毛利率在同业中排第几', 'peer_compare'),
        ('2025年毛利率大于10%的公司有哪些', 'screen'),
    ],
}
RESEARCH = {
    'cn_1858ffc4': ['长安汽车利润为什么下降', '比亚迪和长城汽车谁的毛利率更高？'],
    'us_sic3711': ['特斯拉利润增长，钱收回来了吗'],
}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main() -> int:
    from finance_lab.api import create_app

    OUT.mkdir(parents=True, exist_ok=True)
    c = TestClient(create_app(Path(tempfile.mkdtemp()) / 'freeze.duckdb'))
    index: dict = {'quick': [], 'research': []}
    for sample, items in QUICK.items():
        for q, task in items:
            p = c.post('/api/v1/parse', json={'sample': sample, 'question': q, 'mode': 'rule'}).json()
            cand = p.get('candidate') or {}
            got = (cand.get('plan') or {}).get('task')
            if cand.get('status') not in ('executable', 'executable_with_defaults') or got != task:
                print('解析未得到期望任务：', sample, q, cand.get('status'), got, file=sys.stderr)
                return 1
            r = c.post('/api/v1/confirm', json={'sample': sample, 'candidate_digest': p['candidate_digest'],
                                                 'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']})
            assert r.status_code == 200, r.text
            sid = r.json()['study_id']
            z = c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': sample})
            assert z.status_code == 200, z.text
            name = f'quick_{sample}_{task}.zip'
            (OUT / name).write_bytes(z.content)
            index['quick'].append({'file': name, 'sample': sample, 'question': q, 'task': task, 'sha256': _sha(z.content)})
    for sample, qs in RESEARCH.items():
        for i, q in enumerate(qs):
            rec = c.post('/api/v1/research/start', json={'sample': sample, 'question': q, 'engine': 'rule', 'mode': 'auto'}).json()
            assert rec['status'] == 'done', (q, rec.get('status'))
            for variant in ('share', 'audit'):
                z = c.get(f"/api/v1/research/{rec['run_id']}/export.zip", params={'variant': variant})
                assert z.status_code == 200, z.text
                name = f'research_{sample}_{i + 1}_{variant}.zip'
                (OUT / name).write_bytes(z.content)
                index['research'].append({'file': name, 'sample': sample, 'question': q, 'variant': variant,
                                          'sha256': _sha(z.content)})
    (OUT / 'index.json').write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps({k: len(v) for k, v in index.items()}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
