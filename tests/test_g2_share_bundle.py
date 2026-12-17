# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G2-04：分享包按白名单导出，模型原文、诊断与失败草稿不随包；审计版需主动选择。"""
from __future__ import annotations

import io
import json
import zipfile

from finance_lab.llm_client import LLMServiceError
from finance_lab.research_store import verify_research_bundle
from tests.test_g1_research import FakeModel, _CROSS, _SERIES_ONE_YEAR, _client, _plan, _start

MARK = 'ZZ_SECRET_MARKER_7f3a'


class MarkedModel(FakeModel):
    """规划、审视、撰写（含一次超时重试和失败草稿）都在模型原文里带标记。"""

    def __init__(self):
        super().__init__(
            planner=[{**_plan(_SERIES_ONE_YEAR), '_debug': f'{MARK}-planner'}],
            reviewer=[{'action': 'add_steps', 'reason': '补同业参照', 'steps': [_CROSS], '_debug': f'{MARK}-reviewer'},
                      {'action': 'finish', 'reason': '够了', '_debug': f'{MARK}-reviewer2'}],
        )
        bad = {'facts': [{'id': 'F1', 'text': f'贵州茅台 ROE 为 99.99%（{MARK}-draft）。', 'refs': ['R1:metrics[0].points[0].value']}],
               'interpretations': [{'id': 'I1', 'text': f'{MARK}-interp', 'based_on': ['F1']}], '_debug': f'{MARK}-writer'}
        self.writer = [LLMServiceError('timeout', f'{MARK}-timeout'), bad, bad]

    def __call__(self, url, headers, payload, timeout):
        if '结论撰写模块' in payload['messages'][0]['content']:
            item = self.writer.pop(0) if self.writer else {'facts': []}
            if isinstance(item, Exception):
                raise item
            return {'choices': [{'message': {'content': json.dumps(item, ensure_ascii=False)}}]}
        return super().__call__(url, headers, payload, timeout)


def _scan(z: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(z)) as zf:
        return sum(zf.read(n).decode('utf-8', 'ignore').count(MARK) for n in zf.namelist())


def test_share_bundle_has_no_model_raw_text() -> None:
    c = _client(MarkedModel())
    rec = _start(c, '茅台的股东回报到底怎么样，值不值得关注', mode='auto', budget={'model_calls': 6, 'op_steps': 10, 'review_rounds': 3})
    assert rec['status'] == 'done'
    roles = [m['role'] for m in rec['model_calls']]
    assert roles.count('writer') >= 2 and 'planner' in roles and 'reviewer' in roles
    share = c.get(f"/api/v1/research/{rec['run_id']}/export.zip").content
    audit = c.get(f"/api/v1/research/{rec['run_id']}/export.zip", params={'variant': 'audit'}).content
    assert _scan(share) == 0
    assert _scan(audit) > 0
    v = verify_research_bundle(share)
    assert v['ok'] is True and v['results_checked'] >= 1
    with zipfile.ZipFile(io.BytesIO(share)) as zf:
        man = json.loads(zf.read('manifest.json'))
    assert man['variant'] == 'share' and man['contains']['model_raw_outputs'] is False and man['contains']['sample_data'] is True
    # 网页返回值不含模型原文（raw_text）；未通过核对的草稿原因仍展示给本人查看
    web = json.dumps(c.get(f"/api/v1/research/{rec['run_id']}").json(), ensure_ascii=False)
    assert f'{MARK}-planner' not in web and f'{MARK}-reviewer' not in web and f'{MARK}-writer' not in web
