# free signals: https://194-242-56-10.sslip.io/m/gh
"""研究过程中所有模型请求的统一入口（G2-02）。

- 发送前占用额度：一次研究授权 N 次请求，网关保证实际发出的请求数不超过 N
  （模型客户端内部的自动重试关闭，重试由网关负责并计入额度）。
- 预留额度：规划与审视必须为结论撰写留出 ``reserve`` 次；额度为零时结论改由程序生成。
- 唯一例外是 ``off_budget=True``：结论没有总述时单独请模型写一次，不占额度，另记在 ``usage.extra_calls``，
  token 与耗时照常计入用量。
- 记录每次请求的角色、提示版本、是否成功、错误、耗时和 token 用量；用量拿不到时记为未知。

G3-4：深入研究（规划、审视、撰写）、快速回答的模型理解和“继续探索”的补充检查都经过这里，
各自用一份带额度的记录（研究记录、单次解析、单次探索），费用上限与调用日志口径一致。
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from .llm_client import LLMServiceError
from . import diagnostics as diag


class ModelBudgetExceeded(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def empty_usage() -> dict[str, Any]:
    return {'model_calls': 0, 'successes': 0, 'failures': 0, 'latency_ms': 0.0,
            'prompt_tokens': 0, 'completion_tokens': 0, 'tokens_known': True}


class ModelGateway:
    def __init__(self, client: Any, record: dict[str, Any], *, keep_client_retries: bool = False):
        self.client = client
        self.record = record
        usage = record.setdefault('usage', {})
        for k, v in empty_usage().items():
            usage.setdefault(k, v)
        record.setdefault('model_calls', [])
        # 深入研究关闭客户端内部的网络重试：每次重试都必须经过网关并计入额度。
        # 快速回答与继续探索沿用客户端的有限网络重试（同一请求的传输层重发，不是新的模型请求）。
        if not keep_client_retries and hasattr(client, 'transport_retries'):
            client.transport_retries = 0

    @property
    def limit(self) -> int:
        return int(self.record['budget']['model_calls'])

    def remaining(self) -> int:
        return max(0, self.limit - int(self.record['usage']['model_calls']))

    def call(self, role: str, system: str, payload: dict[str, Any], prompt_version: str, *,
             reserve: int = 0, timeout_s: float | None = None, full: bool = False, off_budget: bool = False) -> dict[str, Any]:
        """发送一次请求；额度不足（考虑预留）时抛出 ModelBudgetExceeded，不发送。full=True 时返回含 meta 的完整响应。"""
        if not off_budget and self.remaining() - reserve <= 0:
            raise ModelBudgetExceeded(f'模型调用额度不足（已用 {self.record["usage"]["model_calls"]}/{self.limit}，需预留 {reserve} 次）')
        from .research_progress import Cancelled, checkpoint, current
        checkpoint({'planner': '模型正在规划', 'reviewer': '模型正在审视结果', 'writer': '模型正在撰写结论',
                    'takeaway': '模型正在写总述'}.get(role, '请求模型'))
        usage = self.record['usage']
        if off_budget:
            usage['extra_calls'] = int(usage.get('extra_calls') or 0) + 1
        else:
            usage['model_calls'] += 1  # 发送前占用
        started = time.perf_counter()
        entry: dict[str, Any] = {'role': role, 'prompt_version': prompt_version, 'at': _now(), 'ok': False,
                                 **({'off_budget': True} if off_budget else {})}
        progress = current.get()
        if progress:
            progress.off_budget = off_budget
        try:
            kwargs = {'prompt_version': prompt_version}
            if timeout_s is not None:
                kwargs['timeout_s'] = timeout_s
            resp = self.client.complete_json(system, payload, **kwargs)
        except Cancelled:  # 等待模型时用户停止：请求已发出，照常计入次数，用量未知
            usage['failures'] += not off_budget
            usage['tokens_known'] = False
            entry.update(error='cancelled: 用户停止研究', latency_ms=round((time.perf_counter() - started) * 1000, 1))
            usage['latency_ms'] = round(usage['latency_ms'] + entry['latency_ms'], 1)
            self.record['model_calls'].append(entry)
            diag.event('model_call', role=role, status='error', error_code='cancelled',
                       duration_ms=entry['latency_ms'], model_calls=usage['model_calls'])
            raise
        except LLMServiceError as exc:
            usage['failures'] += not off_budget
            entry.update(error=f'{exc.code}: {exc}', latency_ms=round((time.perf_counter() - started) * 1000, 1))
            usage['latency_ms'] = round(usage['latency_ms'] + entry['latency_ms'], 1)
            self.record['model_calls'].append(entry)
            diag.event('model_call', role=role, status='error', error_code=exc.code,
                       duration_ms=entry['latency_ms'], model_calls=usage['model_calls'])
            raise
        meta = resp.get('meta') or {}
        entry.update(ok=True, model=meta.get('model'), latency_ms=meta.get('latency_ms') or round((time.perf_counter() - started) * 1000, 1),
                     raw_text=meta.get('raw_text'))
        tok = meta.get('usage') or {}
        if isinstance(tok, dict) and ('prompt_tokens' in tok or 'completion_tokens' in tok):
            entry['usage'] = {'prompt_tokens': tok.get('prompt_tokens'), 'completion_tokens': tok.get('completion_tokens')}
            usage['prompt_tokens'] += int(tok.get('prompt_tokens') or 0)
            usage['completion_tokens'] += int(tok.get('completion_tokens') or 0)
        else:
            usage['tokens_known'] = False
        usage['successes'] += not off_budget  # 成功、失败次数与额度内的 model_calls 对应
        usage['latency_ms'] = round(usage['latency_ms'] + float(entry['latency_ms'] or 0), 1)
        self.record['model_calls'].append(entry)
        diag.event('model_call', role=role, status='ok', duration_ms=float(entry['latency_ms'] or 0),
                   prompt_tokens=entry.get('usage', {}).get('prompt_tokens'),
                   completion_tokens=entry.get('usage', {}).get('completion_tokens'),
                   tokens_known=usage['tokens_known'], model_calls=usage['model_calls'])
        checkpoint()
        return resp if full else resp['parsed']
