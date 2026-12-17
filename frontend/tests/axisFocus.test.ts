import assert from 'node:assert/strict';
import test from 'node:test';
import { axisFocus } from '../src/lib/axisFocus.ts';

const s = (name: string, ...values: Array<number | null>) => ({ name, values });
const cars = [
  s('福特', 15.1, 13.8, 13.2, 12.9, 6.8), s('特斯拉', 25.3, 25.6, 18.2, 17.9, 18.0),
  s('通用', 20.8, null, null, null, null), s('帕卡', null, 19.2, 23.6, 22.7, 20.1),
];

test('一家公司极端时放大其余公司，并写明是谁超出', () => {
  const f = axisFocus([...cars, s('Lucid', -471, -171, -225, -114, -92.8)]);
  assert.deepEqual(f, { lo: 6.8, hi: 25.6, outside: ['Lucid'] });
});

test('只有个别年份极端也能识别，正常年份仍算主体', () => {
  const f = axisFocus([...cars, s('甲', 20, 19, -300, 18, 17)]);
  assert.deepEqual(f?.outside, ['甲']);
  assert.equal(f?.lo, 6.8);
});

test('没有极端值、公司太少或超出的公司太多时，保持完整范围', () => {
  assert.equal(axisFocus(cars), null);
  assert.equal(axisFocus([cars[0], s('Lucid', -471, -171, -225, -114, -92.8)]), null);
  assert.equal(axisFocus([...cars, s('甲', -400), s('乙', -500), s('丙', -600)]), null);
  assert.equal(axisFocus([]), null);
});

test('规模差距大但不极端的金额不截断；数值完全相同也不出错', () => {
  assert.equal(axisFocus([s('福特', 1762, 1850, 1873), s('通用', 1718, 1874, 1850), s('特斯拉', 968, 977, 948), s('帕卡', 351, 337, 284), s('Lucid', 6, 8, 14)]), null);
  assert.equal(axisFocus([s('甲', 5, 5), s('乙', 5, 5), s('丙', 5, 900)]), null);
});
