/** 名次图的取点与标签规则。不依赖 React，可直接测试。 */
export interface RankPoint { period: string; rank: number | null; n: number; tied?: boolean; tieCount?: number }
export interface RankSeries { label: string; points: RankPoint[] }
export interface RankMember { index: number; label: string }
export interface RankNode { key: string; period: string; rank: number; n: number; tied: boolean; tieCount: number; members: RankMember[] }
export interface RankSegment { index: number; from: string; to: string; r1: number; r2: number; under: number }

export const rankPeriods = (series: RankSeries[]) => [...new Set(series.flatMap((s) => s.points.map((p) => p.period)))].sort();
const at = (s: RankSeries, period: string) => s.points.find((p) => p.period === period);

/** 同一期间、同一名次只留一个点，记下落在这里的每一家。 */
export function rankNodes(series: RankSeries[]): RankNode[] {
  const nodes = new Map<string, RankNode>();
  for (const period of rankPeriods(series)) {
    series.forEach((s, index) => {
      const p = at(s, period);
      if (p?.rank == null) return;
      const key = `${period}|${p.rank}`;
      const node = nodes.get(key) || { key, period, rank: p.rank, n: p.n, tied: false, tieCount: 0, members: [] };
      node.members.push({ index, label: s.label });
      node.tied = node.tied || Boolean(p.tied);
      node.tieCount = Math.max(node.tieCount, p.tieCount || 0);
      nodes.set(key, node);
    });
  }
  return [...nodes.values()];
}

/** 逐家连线，缺失的期间断开；under 是压在它上面的重合线条数，用来加宽，让下面的颜色露出来。 */
export function rankSegments(series: RankSeries[]): RankSegment[] {
  const periods = rankPeriods(series);
  const seen = new Map<string, number>();
  const out: RankSegment[] = [];
  series.forEach((s, index) => {
    for (let i = 1; i < periods.length; i++) {
      const a = at(s, periods[i - 1])?.rank;
      const b = at(s, periods[i])?.rank;
      if (a == null || b == null) continue;
      const key = `${i}|${a}|${b}`;
      const under = seen.get(key) || 0;
      seen.set(key, under + 1);
      out.push({ index, from: periods[i - 1], to: periods[i], r1: a, r2: b, under });
    }
  });
  return out.reverse(); // 先画靠后的公司，目标公司在最上面
}

/** 还有没画出来的并列公司时给一句说明；不把图上的家数当作全行业并列家数。 */
export function tieNote(node: RankNode): string {
  if (!node.tied) return '';
  if (node.tieCount > node.members.length) return `全行业共 ${node.tieCount} 家并列此名次，其余未画出`;
  return node.members.length === 1 ? '另有其他公司并列此名次，未画出' : '';
}

export const nodeText = (node: RankNode) => [`${node.period} 年第 ${node.rank} 名，共 ${node.n} 家`,
  `${node.members.map((m) => m.label).join('、')}${node.members.length > 1 ? '并列' : ''}`, tieNote(node)].filter(Boolean).join('；');

export interface EndLabel { rank: number; text: string; first: boolean; y: number }
/** 末端标签按真实名次放置；太长、挨得太近或线没画到最后一期时返回 null，改用图例。 */
export function endLabels(series: RankSeries[], y: (rank: number) => number, width: (text: string) => number, room: number): EndLabel[] | null {
  const last = rankPeriods(series).at(-1);
  if (!last || series.some((s) => at(s, last)?.rank == null)) return null;
  const labels = rankNodes(series).filter((node) => node.period === last)
    .map((node) => ({ rank: node.rank, text: node.members.map((m) => m.label).join('、'), first: node.members.some((m) => m.index === 0), y: y(node.rank) }))
    .sort((a, b) => a.y - b.y);
  const tight = labels.some((l, i) => width(l.text) > room || (i > 0 && l.y - labels[i - 1].y < 16));
  return tight ? null : labels;
}
