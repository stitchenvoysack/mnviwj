// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { fmtNum, fmtPct, fmtSigned, fmtValue, isNum } from '../../lib/format';
import { useCatalog } from '../../lib/catalog';
import type { Dict } from '../../types';
import { GroupBars, Waterfall, LineChart } from '../charts';
import { TableWrap } from './common';

export function numeric(x: unknown): number | null {
  if (typeof x === 'number') return Number.isFinite(x) ? x : null;
  if (x && typeof x === 'object' && 'value' in x) return numeric(x.value);
  if (typeof x !== 'string' || !x.trim()) return null;
  const [a, b] = x.split('/');
  const v = b === undefined ? Number(a) : Number(a) / Number(b);
  return Number.isFinite(v) ? v : null;
}

export function RankingTable({ rows, metric, unit, target }: {
  rows: Dict[]; metric: string; unit: string; target?: string;
}) {
  const ranked = [...rows].sort((a,b) => (a.rank ?? Infinity) - (b.rank ?? Infinity));
  return <TableWrap caption="同业排名明细">
    <thead><tr><th className="num">排名</th><th>公司</th><th className="num">{metric}</th><th className="num">百分位</th></tr></thead>
    <tbody>{ranked.map(r => {
      const highlight = r.is_target || (target && r.code === target);
      return <tr key={r.code} className={highlight ? 'row-target' : ''}>
        <td className="num">{r.rank ?? '—'}</td>
        <th scope="row">{r.name}<span className="code">{r.code}</span>{highlight && <span className="pill pill-accent">目标</span>}</th>
        <td className="num">{fmtValue(numeric(r.metric_value ?? r.value), unit)}</td>
        <td className="num">{fmtNum(numeric(r.percentile), 1)}</td>
      </tr>;
    })}</tbody>
  </TableWrap>;
}

export function AnnualSeries({ points, div, ...props }: Omit<React.ComponentProps<typeof LineChart>, 'points'> & {
  points: Dict[]; div: number;
}) {
  return <LineChart {...props} points={points.map(p => {
    const v = p.available === false ? null : numeric(p.value);
    return { year:p.year, value:v === null ? null : v / div };
  })} />;
}

export function ComparisonBars({ groups, mean, condition }: {groups: Dict[]; mean: boolean; condition: string}) {
  const rows = groups.map((g,i) => ({
    label: (i ? '对照组' : '观察组') + '（' + (g.n ?? 0) + ' 家）',
    sub: i ? '其余公司' : condition,
    value: g.n ? numeric(mean ? g.mean_change : g.rate) : null,
    tone: i ? 'muted' as const : 'accent' as const,
  }));
  return <GroupBars rows={rows} max={mean ? Math.max(.01,...rows.map(r => Math.abs(r.value ?? 0))) : 1}
    format={v => mean ? fmtSigned(v) : fmtPct(v)} />;
}

export function DupontBridge({ data, order, contributions }: {data: Dict; order: string[]; contributions: Dict}) {
  const cat = useCatalog();
  const start = numeric(data.roe_base_pct ?? data.roe_base);
  const end = numeric(data.roe_curr_pct ?? data.roe_curr);
  const deltas = order.map(key => numeric(contributions[key]));
  if (start == null || end == null || order.length !== 3 || deltas.some(v => !isNum(v)))
    return <p className="footnote">分解数据不完整，暂时无法绘图。</p>;
  return <Waterfall label="ROE 变化分解瀑布图" steps={[
    { label: data.base_year + ' ROE', value: start, kind: 'total' },
    ...order.map((f,i) => ({label:cat.metricName(f), value:deltas[i]!, kind:'delta' as const})),
    { label: (data.target_year ?? data.year) + ' ROE', value: end, kind: 'total' },
  ]} />;
}
