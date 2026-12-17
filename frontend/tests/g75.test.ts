// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import assert from 'node:assert/strict';
import test from 'node:test';
import { createElement, isValidElement, type ReactNode } from 'react';
import { compareSentence } from '../src/lib/compareText.ts';
import { keepPunct } from '../src/lib/keepPunct.ts';

const row = (name: string, value: number | null) => ({ name, value });

test('多公司比较：并列最高全部点名，全部相同时不说高低', () => {
  assert.equal(compareSentence([row('甲', 20), row('乙', 12), row('丙', null)], '%'), '甲最高（20.00%），比乙高 8.00 个百分点');
  assert.match(compareSentence([row('甲', 20), row('乙', 20), row('丙', 12)], '%') || '', /^甲、乙并列最高（20\.00%），比丙高/);
  assert.equal(compareSentence([row('甲', 20), row('乙', 20)], '%'), '甲、乙相同（20.00%）');
  assert.match(compareSentence([row('甲', 60), row('乙', 40), row('丙', 40)], '%', { lowerBetter: true }) || '', /（越低越好，乙、丙更优）$/);
  assert.equal(compareSentence([row('甲', 20), row('乙', null)], '%'), null);
});

const flat = (n: ReactNode): string => Array.isArray(n) ? n.map(flat).join('')
  : isValidElement<{ children?: ReactNode }>(n) ? flat(n.props.children) : String(n ?? '');

test('可点数字与相邻括号、标点绑在一起，文字内容不变', () => {
  const num = (t: string) => createElement('button', { key: t }, t);
  const out = keepPunct(['上升（', num('33.3%'), '）；其余 ', num('21'), ' 家（', num('52.4%'), '）。']);
  assert.equal(flat(out), '上升（33.3%）；其余 21 家（52.4%）。');
  assert.equal(flat(out[1]), '（33.3%）；');
  assert.equal(flat(out[5]), '（52.4%）。');
  assert.equal((out[3] as { type: unknown }).type, 'button'); // 两侧没有标点时不多包一层
  assert.equal(flat(keepPunct([num('1'), '，', num('2')])), '1，2');
});
