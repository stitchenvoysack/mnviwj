// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import assert from 'node:assert/strict';
import test from 'node:test';
import { quarterlyTarget, quickConfirmation, researchConfirmation, sameConfirmation, type ConfirmationContext } from '../src/lib/confirmation.ts';

const base: ConfirmationContext = { question: '福特毛利率', sample: 'c15', studyId: 'ST', projectId: 'RP', parentEntryId: 'RE' };

test('问题、样本、研究或父成果变化都会使旧确认失效', () => {
  assert.equal(sameConfirmation(base, { ...base }), true);
  for (const key of ['question', 'sample', 'studyId', 'projectId', 'parentEntryId'] as const) {
    assert.equal(sameConfirmation(base, { ...base, [key]: `${base[key]}-other` }), false, key);
  }
  assert.equal(sameConfirmation(null, base), false);
});

test('季度问题只有明确追问才继承父研究或当前快答', () => {
  assert.deepEqual(quarterlyTarget('followup', { kind: 'research' }, 'RR_parent'), { parentRun: 'RR_parent', attach: false });
  assert.deepEqual(quarterlyTarget('followup', { kind: 'quick' }), { parentRun: undefined, attach: true });
  assert.deepEqual(quarterlyTarget('new', { kind: 'research' }, 'RR_parent'), { parentRun: undefined, attach: false });
  assert.deepEqual(quarterlyTarget('new', { kind: 'quick' }), { parentRun: undefined, attach: false });
});

test('深入确认摘要显示范围、父成果差异、警告和实际步数', () => {
  const record: any = {
    pending: { kind: 'plan', steps: [
      { op: 'series', args: { company: 'F', metrics: ['gross_margin_pct'], years: [2023, 2025] } },
      { op: 'cross_section', args: { target: 'F', metric: 'gross_margin_pct', year: 2025 } },
    ] },
    continuation: { changes: [{ item: '年份', before: '2025', after: '2023', status: 'changed' }] },
    understanding: { defaults_used: ['默认按降序'] },
    limitations: [{ text: '样本较少', addressed: false }],
  };
  const view = researchConfirmation(record, x => x === 'gross_margin_pct' ? '毛利率' : x);
  assert.equal(view.scope, '对象：F · 指标：毛利率 · 期间：2023、2025 年；2025 年');
  assert.deepEqual(view.differences, ['年份：2025 → 2023']);
  assert.deepEqual(view.warnings, ['默认按降序', '样本较少']);
  assert.equal(view.action, '确认 2 项分析并开始计算');
  record.pending.steps.push({ op: 'compare', args: { target: 'F', metric: 'gross_margin_pct', year: 2025 } });
  assert.match(researchConfirmation(record).scope, /期间：2023、2025 年；2025 年$/); // 相同期间只写一次
});

test('连续年份压缩为区间，非连续年份逐项列出', () => {
  const record: any = { pending: { kind: 'plan', steps: [
    { op: 'series', args: { company: 'F', years: [2022, 2023, 2024] } },
  ] }, limitations: [] };
  assert.match(researchConfirmation(record).scope, /2022–2024 年/);
  record.pending.steps[0].args.years = [2022, 2024];
  assert.match(researchConfirmation(record).scope, /2022、2024 年/);
});

test('快答确认共用展示提取但不改变提交标识', () => {
  const parsed: any = { candidate: { plan: null, explanation: { defaults_used: ['默认年份'] } } };
  const view = quickConfirmation(parsed, {} as any);
  assert.deepEqual(view.warnings, ['默认年份']);
  assert.equal(view.action, '确认方案，开始计算');
});
