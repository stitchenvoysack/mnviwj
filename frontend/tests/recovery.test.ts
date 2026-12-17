import assert from 'node:assert/strict';
import test from 'node:test';
import { ApiError, api } from '../src/api.ts';
import { recoveryNotice } from '../src/lib/recovery.ts';

test('HTTP 200 的截断 JSON 响应会进入可恢复的网络错误路径', async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () => new Response('{"run_id":', { status: 200, headers: { 'Content-Type': 'application/json' } });
  try {
    await assert.rejects(api.researchProgress('tok-truncated'), (error) => {
      assert.ok(error instanceof ApiError);
      assert.equal(error.status, 0);
      assert.equal(error.code, 'invalid_response');
      assert.match(error.message, /核对原操作状态/);
      return true;
    });
  } finally {
    globalThis.fetch = original;
  }
});

test('非成功响应的 JSON 截断仍保留 HTTP 状态', async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () => new Response('{"detail":', { status: 503 });
  try {
    await assert.rejects(api.researchProgress('tok-unavailable'), (error) => {
      assert.ok(error instanceof ApiError);
      assert.equal(error.status, 503);
      return true;
    });
  } finally {
    globalThis.fetch = original;
  }
});

test('恢复提示按研究状态解释下一步', () => {
  const expected = {
    done: '完成的研究',
    awaiting_confirmation: '待确认',
    needs_clarification: '补充问题信息',
    cancelled: '已取消',
    budget_exhausted: '预算已耗尽',
    failed: '执行失败',
    new: '仍在处理中',
  };
  for (const [status, text] of Object.entries(expected)) assert.match(recoveryNotice(status), new RegExp(text));
});
