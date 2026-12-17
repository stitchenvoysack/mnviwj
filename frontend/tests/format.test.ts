import assert from 'node:assert/strict';
import test from 'node:test';
import { effectName, fmtDelta, fmtGap, fmtSigned, fmtThreshold, fmtValue, gapDigits, setCurrency, signOf } from '../src/lib/format.ts';
import { diffText, planRows } from '../src/lib/plan.ts';
import type { CatalogApi } from '../src/lib/catalog.tsx';

const UNIT: Record<string, string> = { revenue: '元', gross_margin: '%', turnover: '次' };
const cat = {
  metric: (id: string) => ({ zh_name: id, unit: UNIT[id] }), metricName: (id: string) => id,
  companyName: (c: string) => c, companyLabel: (c: string) => c,
} as unknown as CatalogApi;

test('金额门槛换算到亿/万并带币种，且不四舍五入', () => {
  setCurrency('USD');
  assert.equal(fmtThreshold(1e11, '元'), '1,000 亿美元');
  assert.equal(fmtThreshold(1.2e8, '元'), '1.2 亿美元');
  assert.equal(fmtThreshold(123456789, '元'), '1.23456789 亿美元');
  assert.equal(fmtThreshold(99995000, '元'), '9,999.5 万美元');
  assert.equal(fmtThreshold(-3.4e12, '元'), '−34,000 亿美元');
  assert.equal(fmtThreshold(0, '元'), '0 美元');
  assert.equal(fmtThreshold(5000, '万元', '元'), '5,000 万元');
  setCurrency(null);
  assert.equal(fmtThreshold(1e8, '元'), '1 亿元');
});

test('非金额门槛保留用户写的原值', () => {
  assert.equal(fmtThreshold(99.995, '%'), '99.995%');
  assert.equal(fmtThreshold(1.005, '次'), '1.005 次');
  assert.equal(fmtThreshold(null, '元'), '—');
});

test('差多少：金额换算，百分比写成百分点，次数保留三位', () => {
  assert.equal(fmtGap(-1.2e8, '元'), '1.20 亿元');
  assert.equal(fmtGap(-3.456, '%'), '3.46 个百分点');
  assert.equal(fmtGap(0.1234, '次'), '0.123 次');
  assert.equal(fmtGap(-12.345, '天'), '12.3 天');
  // 差值与数值本身的小数位一致
  for (const u of ['次', '天', '%']) assert.equal(fmtGap(1, u).match(/\d\.(\d+)/)![1].length, fmtValue(1, u).match(/\d\.(\d+)/)![1].length);
  assert.equal(signOf(0.004, gapDigits('次')), '+');
});

test('四舍五入后为 0 的差值不带正负号', () => {
  for (const v of [0, -0, 0.004, -0.004]) assert.equal(fmtSigned(v), '0.00');
  assert.equal(fmtSigned(-0.005), '−0.01');
  assert.equal(fmtSigned(0.01), '+0.01');
  assert.equal(signOf(-0.004), '');
  assert.equal(fmtDelta(-0.0004, '次'), '0.000');
});

test('方案确认与方案变更里的金额条件带单位，百分比条件不变', () => {
  const plan = { task: 'screen', year: 2025, conditions: [
    { metric: 'revenue', op: 'gt', threshold: 1e11 }, { metric: 'gross_margin', op: 'ge', threshold: 12.345 }] };
  const text = planRows(plan, cat).map((r) => r.value).join('|');
  assert.match(text, /revenue \S+ 1,000 亿元/);
  assert.match(text, /gross_margin \S+ 12\.345%/);
  assert.doesNotMatch(text, /100000000000/);
  const d = diffText({ field: 'conditions', old: [plan.conditions[0]], new: [{ ...plan.conditions[0], threshold: 5e10 }] }, cat);
  assert.match(d.from, /1,000 亿元$/); assert.match(d.to, /500 亿元$/);
});

test('拆解因子名里的“（负向）”换成“的影响”', () => {
  assert.equal(effectName('期间费用变化（负向）'), '期间费用变化的影响');
  assert.equal(effectName('期间费用变化（负向）贡献 50.12 亿美元'), '期间费用变化的影响 50.12 亿美元');
  assert.equal(effectName('毛利额变化'), '毛利额变化');
  assert.equal(effectName(undefined), '');
});
