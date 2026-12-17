// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import assert from 'node:assert/strict';
import test from 'node:test';
import { endLabels, nodeText, rankNodes, rankSegments, tieNote, type RankSeries } from '../src/lib/rankPath.ts';

const s = (label: string, ranks: Array<number | null>, tie: number[] = []): RankSeries => ({
  label, points: ranks.map((rank, i) => ({ period: String(2021 + i), rank, n: 8, tied: (tie[i] || 1) > 1, tieCount: tie[i] })),
});
const read = (list: RankSeries[]) => rankNodes(list).map((n) => `${n.key}:${n.members.map((m) => m.label).sort().join('+')}`).sort();

test('两家同名次后分开：重合处只有一个点，两家都读得到', () => {
  const a = s('甲', [2, 1], [2, 1]); const b = s('乙', [2, 4], [2, 1]);
  assert.deepEqual(read([a, b]), ['2021|2:乙+甲', '2022|1:甲', '2022|4:乙']);
  assert.deepEqual(read([a, b]), read([b, a]));
  assert.equal(nodeText(rankNodes([a, b])[0]), '2021 年第 2 名，共 8 家；甲、乙并列');
});

test('三家末期并列：任何输入顺序读出的公司集合相同', () => {
  const x = [s('甲', [1, 3], [1, 3]), s('乙', [2, 3], [1, 3]), s('丙', [5, 3], [1, 3])];
  for (const order of [[0, 1, 2], [2, 1, 0], [1, 0, 2]]) assert.deepEqual(read(order.map((i) => x[i])), read(x));
  assert.equal(rankNodes(x).find((n) => n.key === '2022|3')!.members.length, 3);
});

test('全程同名次：线都在，下面的线更宽', () => {
  const seg = rankSegments([s('甲', [2, 2, 2]), s('乙', [2, 2, 2])]);
  assert.equal(seg.length, 4);
  assert.deepEqual(seg.map((x) => x.under), [1, 1, 0, 0]);
  assert.equal(seg.at(-1)!.index, 0);
});

test('缺一期：不画点也不连线，末端缺失改用图例', () => {
  const list = [s('甲', [1, null, 2]), s('乙', [3, 3, null])];
  assert.deepEqual(rankSegments(list).map((x) => x.index), [1]);
  assert.equal(rankNodes(list).length, 4);
  assert.equal(endLabels(list, (r) => r * 40, (t) => t.length * 12, 200), null);
});

test('单家可见但并列：说明还有其他公司，不拿可见家数当行业并列数', () => {
  assert.equal(tieNote(rankNodes([s('甲', [3], [4])])[0]), '全行业共 4 家并列此名次，其余未画出');
  const unknown: RankSeries = { label: '甲', points: [{ period: '2021', rank: 3, n: 8, tied: true }] };
  assert.equal(tieNote(rankNodes([unknown])[0]), '另有其他公司并列此名次，未画出');
  assert.equal(tieNote(rankNodes([s('甲', [3])])[0]), '');
});

test('末端标签：放得下时在真实位置，太长或太挤时整组移入图例', () => {
  const list = [s('甲', [1, 2]), s('乙', [2, 2]), s('丙', [3, 3])];
  assert.deepEqual(endLabels(list, (r) => r * 40, (t) => t.length * 12, 200)!.map((l) => [l.text, l.y]), [['甲、乙', 80], ['丙', 120]]);
  assert.equal(endLabels(list, (r) => r * 40, (t) => t.length * 12, 30), null);
  assert.equal(endLabels(list, (r) => r * 10, (t) => t.length * 12, 200), null);
});
