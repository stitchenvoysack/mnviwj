/**
 * G5-2R3 新增视图：全部为纯展示组件，输入为后端已算好的结果（分位数、贡献、排名、指数都不在前端计算）。
 * 与基础图表同一套画法：双线轴、衬线 I 表示目标公司、增加实心减少虚线框、数字用衬线体。
 */
import { Fragment, useEffect, useState, type ReactNode } from 'react';
import { fmtNum, fmtSigned } from '../../lib/format';
import type { Dict } from '../../types';
import { AxisLabel, Canvas, LetterI, MultiLine, Rails, textW, useWidth } from '../charts';
import { endLabels, nodeText, rankNodes, rankPeriods, rankSegments, tieNote, type RankNode, type RankSeries } from '../../lib/rankPath';

const fmt = (v: number, digits = 2) => (Number.isFinite(v) ? fmtNum(v, digits) : '缺失');
const signed = (v: number, digits = 2) => (Number.isFinite(v) ? fmtSigned(v, digits) : '缺失');

export function Frame({ title, note, children, table }: { title: string; note?: ReactNode; children: ReactNode; table?: ReactNode }) {
  return (
    <div className="rs-chart">
      <div className="rs-chart-title"><b>{title}</b>{note && <span className="muted">{note}</span>}</div>
      {children}
      {table && <details className="chart-table"><summary>查看数值</summary><div className="table-wrap"><table className="dtable">{table}</table></div></details>}
    </div>
  );
}

function Table({ head, rows }: { head: string[]; rows: Array<Array<string | number>> }) {
  return (
    <>
      <thead><tr>{head.map((h, i) => <th key={h} className={i ? 'num' : undefined}>{h}</th>)}</tr></thead>
      <tbody>{rows.map((r, k) => <tr key={k}>{r.map((c, i) => (i ? <td key={i} className="num">{c}</td> : <th key={i} scope="row">{c}</th>))}</tr>)}</tbody>
    </>
  );
}

/* ---------- 1. 因子分解树：算式写成一张对齐的表 ---------- */
export interface FactorNode {
  id: string;
  label: string;
  op?: 'mul' | 'add' | 'sub';
  base?: number | null;
  curr?: number | null;
  contribution?: number | null;
  valueUnit?: string;
  contributionUnit?: string;
  children?: FactorNode[];
}

const OP: Record<string, [string, string]> = { mul: ['×', '相乘'], add: ['+', '相加'], sub: ['−', '相减'] };

export function FactorTreeView({ root, unit = '', title }: { root: FactorNode; unit?: string; title: string }) {
  const [closed, setClosed] = useState<Record<string, boolean>>({});
  const flat = (n: FactorNode): FactorNode[] => [n, ...(n.children || []).flatMap(flat)];
  const most = Math.max(...flat(root).slice(1).map((n) => Math.abs(n.contribution ?? 0)), 1e-9);
  const row = (n: FactorNode, depth: number, i: number): ReactNode => {
    const kids = n.children || [];
    const shut = closed[n.id];
    const c = n.contribution;
    return (
      <Fragment key={n.id}>
        <tr className={depth === 0 ? 'ft-root' : undefined}>
          <th scope="row">
            <span className="ft-name" style={{ paddingLeft: Math.max(0, depth - 1) * 22 }}>
              {depth > 0 && <i className="ft-op" title={n.op ? OP[n.op][1] : undefined}>{i > 0 || n.op === 'sub' ? OP[n.op || 'add'][0] : '='}</i>}
              {n.label}
              {depth > 0 && kids.length > 0 && (
                <button type="button" className="ft-toggle" aria-expanded={!shut} aria-label={`${shut ? '展开' : '收起'}${n.label}`}
                  onClick={() => setClosed((s) => ({ ...s, [n.id]: !s[n.id] }))}>{shut ? '展开' : '收起'}</button>
              )}
            </span>
          </th>
          <td className="num dim">{n.base != null ? `${fmt(n.base)}${n.valueUnit ?? unit}` : '—'}</td>
          <td className="num">{n.curr != null ? `${fmt(n.curr)}${n.valueUnit ?? unit}` : '—'}</td>
          <td className="ft-bar" aria-hidden>
            {c != null && depth > 0 && <i className={c >= 0 ? 'plus' : 'minus'} style={{ width: `${Math.max(2, (Math.abs(c) / most) * 50)}%` }} />}
          </td>
          <td className="num ft-c">{c != null ? `${signed(c)}${n.contributionUnit ?? unit}` : '—'}</td>
        </tr>
        {!shut && kids.map((k, j) => row(k, depth + 1, j))}
      </Fragment>
    );
  };
  return (
    <Frame title={title}>
      <div className="table-wrap plain">
        <table className="factor-tree">
          <thead><tr><th>算式</th><th className="num">基期</th><th className="num">本期</th><th aria-hidden /><th className="num">对变化的贡献</th></tr></thead>
          <tbody>{row(root, 0, 0)}</tbody>
        </table>
      </div>
    </Frame>
  );
}

/* ---------- 2. 哑铃图：空心点是对照公司，I 是目标公司 ---------- */
export interface DumbbellRow {
  label: string;
  from: number;
  to: number;
  difference: number;
  unit?: string;
  differenceUnit?: string;
}

export function DumbbellChart({ rows, unit = '', title, fromLabel = '基准', toLabel = '目标', note }: {
  rows: DumbbellRow[]; unit?: string; title: string; fromLabel?: string; toLabel?: string; note?: string;
}) {
  const lo = Math.min(0, ...rows.flatMap((r) => [r.from, r.to]));
  const hi = Math.max(...rows.flatMap((r) => [r.from, r.to]));
  const v = (x: number) => `${fmt(x)}${unit}`;
  return (
    <Frame title={title} note={note} table={
      <Table head={['指标', fromLabel, toLabel, '差额']} rows={rows.map((r) => [r.label, v(r.from), v(r.to), `${signed(r.difference)}${r.differenceUnit ?? unit}`])} />
    }>
      <Canvas label={title}
        note={<span className="legend"><i className="lg-dot" />{fromLabel}<svg width="9" height="14" aria-hidden><LetterI x={4.5} y1={1} y2={13} w={8} /></svg>{toLabel}</span>}
        draw={(w, tip) => {
          const rowH = 62;
          const numW = Math.max(...rows.flatMap((r) => [textW(v(r.from), 14), textW(v(r.to), 15)]));
          const x0 = numW + 14;
          const x = (n: number) => x0 + ((n - lo) / (hi - lo || 1)) * (w - x0 * 2);
          return {
            h: rows.length * rowH + 6,
            body: rows.map((r, i) => {
              const y = i * rowH + 38;
              const close = Math.abs(x(r.from) - x(r.to)) < numW + 8;
              return (
                <g key={r.label} {...tip(x(r.to), y - 22, <><b>{r.label}</b><span className="tip-row"><i />{fromLabel}<em>{v(r.from)}</em></span><span className="tip-row"><i />{toLabel}<em>{v(r.to)}</em></span></>)}>
                  <rect x={0} y={i * rowH} width={w} height={rowH} fill="transparent" />
                  <text x={0} y={y - 22} className="c-label">{r.label}</text>
                  <text x={w} y={y - 22} className="c-num" textAnchor="end">{signed(r.difference)}{r.differenceUnit ?? unit}</text>
                  <line x1={0} x2={w} y1={y} y2={y} className="c-grid" />
                  <Rails x1={Math.min(x(r.from), x(r.to))} x2={Math.max(x(r.from), x(r.to))} y={y - 2} gap={4} className="c-rail thin" />
                  <circle cx={x(r.from)} cy={y} r={5.5} className="c-peer" />
                  <LetterI x={x(r.to)} y1={y - 11} y2={y + 11} w={12} />
                  {close // 两点太近：对照值写到另一侧，不压目标公司的数
                    ? <text x={x(r.from) + (r.from <= r.to ? -11 : 11)} y={y + 5} className="c-num dim halo-t" textAnchor={r.from <= r.to ? 'end' : 'start'}>{v(r.from)}</text>
                    : <text x={x(r.from)} y={y + 20} className="c-num dim" textAnchor="middle">{v(r.from)}</text>}
                  <text x={x(r.to)} y={y + 24} className="c-num hi" textAnchor="middle">{v(r.to)}</text>
                </g>
              );
            }),
          };
        }} />
    </Frame>
  );
}

/* ---------- 3. 季度热力图：正值鸢尾紫、负值赭色，缺失用斜纹 ---------- */
export interface PeriodCell {
  year: number;
  quarter: number;
  value: number | null;
  reason?: string;
}

export function PeriodHeatmap({ cells, unit = '', title, note, fiscal = true }: {
  cells: PeriodCell[]; unit?: string; title: string; note?: string; fiscal?: boolean;
}) {
  const years = [...new Set(cells.map((c) => c.year))].sort();
  const vals = cells.map((c) => c.value).filter((v): v is number => v != null);
  const maxAbs = Math.max(...vals.map(Math.abs), 1e-9);
  const minAbs = Math.min(...vals.map(Math.abs), maxAbs);
  const mixed = vals.some((v) => v < 0);
  const get = (y: number, q: number) => cells.find((c) => c.year === y && c.quarter === q);
  const missing = years.some((y) => [1, 2, 3, 4].some((q) => get(y, q)?.value == null));
  return (
    <Frame title={title} note={note}>
      <div className="heat" role="table" aria-label={title}>
        <div role="row" className="heat-row head"><span role="columnheader" />{[1, 2, 3, 4].map((q) => <span key={q} role="columnheader">{fiscal ? '财季' : ''} Q{q}</span>)}</div>
        {years.map((y) => (
          <div role="row" className="heat-row" key={y}>
            <span role="rowheader">{y}</span>
            {[1, 2, 3, 4].map((q) => {
              const c = get(y, q);
              const v = c?.value;
              // 都为正时按最小到最大拉开深浅；有正有负时以零为中点
              const t = v == null ? 0 : mixed ? Math.abs(v) / maxAbs : maxAbs === minAbs ? 0.5 : (v - minAbs) / (maxAbs - minAbs);
              const pct = Math.round(10 + t * 78);
              return v == null
                ? <span key={q} role="cell" className="miss" title={`${y} Q${q}：缺失（${c?.reason || '未披露'}）`}>缺失</span>
                : <span key={q} role="cell" className={pct > 52 ? 'deep' : undefined} title={`${y} Q${q}：${fmt(v)}${unit}`}
                    style={{ background: `color-mix(in srgb, var(${v < 0 ? '--chart-4' : '--chart-1'}) ${pct}%, var(--surface))` }}>{fmt(v)}</span>;
            })}
          </div>
        ))}
      </div>
      <p className="chart-foot">颜色越深数值越{mixed ? '远离零，赭色为负' : '大'}{missing && '；斜纹为缺失，不按零计'}</p>
    </Frame>
  );
}

/* ---------- 4. 同业分位带 ---------- */
export interface BandPoint {
  period: string;
  median: number | null;
  q25: number | null;
  q75: number | null;
  target: number | null;
  n: number;
  sampleNote?: string;
}

export function QuantileBand({ points, unit = '', title, name, note }: { points: BandPoint[]; unit?: string; title: string; name: string; note?: string }) {
  const valid = points.filter((p) => p.median != null && p.q25 != null && p.q75 != null);
  if (!valid.length) return null;
  const years = valid.map((_, i) => i);
  return (
    <Frame title={title} note={note} table={
      <Table head={['期间', name, '中位数', '25% 分位', '75% 分位', '有效家数']}
        rows={points.map((p) => [p.period, ...[p.target, p.median, p.q25, p.q75].map((v) => (v != null ? `${fmt(v)}${unit}` : '缺失')), p.n])} />
    }>
      <MultiLine label={title} unit={unit} years={years} tickLabels={Object.fromEntries(valid.map((p, i) => [i, p.period]))}
        area={{ name: '同业中间 50%', points: valid.map((p, i) => ({ year: i, lo: p.q25!, hi: p.q75! })) }}
        series={[
          { key: 'target', name, highlight: true, points: valid.map((p, i) => ({ year: i, value: p.target })) },
          { key: 'median', name: '同业中位数', points: valid.map((p, i) => ({ year: i, value: p.median })) },
        ]} />
    </Frame>
  );
}

/* ---------- 5. 排名轨迹：名次写在线上的圆里 ---------- */
/** 一个点代表这一期、这个名次上的所有公司；外圈按公司分色。 */
function NodeRing({ x, y, r, node }: { x: number; y: number; r: number; node: RankNode }) {
  const k = node.members.length;
  if (k === 1) return null;
  const R = r + 3.5;
  const at = (a: number) => `${x + R * Math.sin(a)} ${y - R * Math.cos(a)}`;
  return node.members.map((m, i) => {
    const a = (i / k) * 2 * Math.PI + 0.12;
    const b = ((i + 1) / k) * 2 * Math.PI - 0.12;
    return <path key={m.index} className={`c-ring c-s${(m.index % 5) + 1}`} d={`M${at(a)}A${R} ${R} 0 ${b - a > Math.PI ? 1 : 0} 1 ${at(b)}`} />;
  });
}

export function RankPath({ series, title }: { series: RankSeries[]; title: string }) {
  const [ref, w] = useWidth<HTMLElement>();
  const [hover, setHover] = useState<string | null>(null);
  const [pin, setPin] = useState<string | null>(null);
  const shownKey = hover ?? pin;
  useEffect(() => {
    if (!shownKey) return;
    const close = () => { setHover(null); setPin(null); };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    const onDown = (e: PointerEvent) => { if (!(e.target as Element).closest?.('.c-hit')) close(); };
    window.addEventListener('keydown', onKey);
    document.addEventListener('pointerdown', onDown);
    return () => { window.removeEventListener('keydown', onKey); document.removeEventListener('pointerdown', onDown); };
  }, [shownKey]);

  const nodes = rankNodes(series);
  if (!nodes.length) return null;
  const periods = rankPeriods(series);
  const lo = Math.min(...nodes.map((p) => p.rank));
  const hi = Math.max(...nodes.map((p) => p.rank));
  const cell = (s: RankSeries, p: string) => {
    const pt = s.points.find((q) => q.period === p);
    return pt?.rank != null ? `${pt.rank} / ${pt.n}${pt.tied ? '（并列）' : ''}` : '缺失';
  };
  const measure = (t: string) => textW(t, 12.5);
  const layout = (pad: number) => {
    const slot = (w - pad - 22) / Math.max(periods.length - 1, 1);
    const r = Math.min(12, Math.max(8, slot * 0.3));
    // 同一期里挨得最近的两个名次也要分得开
    const gaps = periods.flatMap((p) => {
      const rs = nodes.filter((x) => x.period === p).map((x) => x.rank).sort((a, b) => a - b);
      return rs.slice(1).map((v, i) => v - rs[i]);
    });
    const need = gaps.length ? ((2 * r + 9) / Math.min(...gaps)) * (hi - lo) : 0;
    const plot = Math.min(400, Math.max(Math.min(266, (hi - lo + 1) * 30 + 6), need, 100));
    const y = (rank: number) => 24 + (hi === lo ? plot / 2 : ((rank - lo) / (hi - lo)) * plot);
    return { slot, r, y, H: plot + 90 };
  };
  const room = w * 0.3;
  const wide = layout(Math.min(room, Math.max(...series.map((s) => measure(s.label)))) + 30);
  let ends = endLabels(series, wide.y, measure, room);
  const pad = ends ? Math.max(...ends.map((e) => measure(e.text))) + 36 : 40;
  const { slot, r, y, H } = layout(pad);
  ends = ends && ends.map((e) => ({ ...e, y: y(e.rank) }));
  const right = w - pad;
  const x = (p: string) => 22 + periods.indexOf(p) * slot;
  const axis = H - 32;

  const shown = nodes.find((node) => node.key === shownKey);
  const head = shown && `${shown.period} 年第 ${shown.rank} 名，共 ${shown.n} 家`;
  const extra = shown && tieNote(shown);
  const tipW = shown ? Math.max(measure(head!), measure(extra!), ...shown.members.map((m) => measure(m.label) + 20)) + 24 : 0;
  const below = w < 480 || tipW > w * 0.6;
  const tip = shown && (
    <div className={`c-tip${below ? ' below' : ''}`} role="status"
      style={below ? undefined : { left: Math.min(Math.max(x(shown.period), tipW / 2), w - tipW / 2), top: y(shown.rank) - r - 7 }}>
      <b>{head}</b>
      {shown.members.map((m) => <div key={m.index} className={`tip-row c-s${(m.index % 5) + 1}`}><i />{m.label}</div>)}
      {shown.members.length > 1 && <div>以上 {shown.members.length} 家并列</div>}
      {extra && <div>{extra}</div>}
    </div>
  );
  const toggle = (key: string) => {
    setHover(null);
    setPin(pin === key ? null : key);
  };
  return (
    <Frame title={title} note="圆里是名次，越靠上越靠前" table={<Table head={['公司', ...periods]} rows={series.map((s) => [s.label, ...periods.map((p) => cell(s, p))])} />}>
      {!ends && (
        <div className="legend c-legend">
          {series.map((s, i) => <span key={s.label} className={`c-s${(i % 5) + 1}`}><i />{s.label}</span>)}
        </div>
      )}
      <figure className="chart" ref={ref}>
        <svg viewBox={`0 0 ${w} ${H}`} width={w} height={H} role="group" aria-label={title}>
          <Rails x1={2} x2={right + 12} y={axis} />
          {rankSegments(series).map((g) => (
            <line key={`${g.index}|${g.from}`} className={`c-mline c-s${(g.index % 5) + 1}`} x1={x(g.from)} y1={y(g.r1)} x2={x(g.to)} y2={y(g.r2)}
              style={{ strokeWidth: (g.index === 0 ? 2.4 : 1.6) + g.under * 4 }} />
          ))}
          {nodes.map((node) => {
            const main = node.members.some((m) => m.index === 0);
            const cx = x(node.period);
            const cy = y(node.rank);
            const many = node.members.length > 1;
            return (
              <g key={node.key} className={`c-hit c-s${(node.members[0].index % 5) + 1}`} role="button" tabIndex={0} aria-label={nodeText(node)} aria-pressed={pin === node.key}
                onPointerEnter={(e) => { if (e.pointerType === 'mouse') setHover(node.key); }}
                onPointerLeave={(e) => { if (e.pointerType === 'mouse') { setHover(null); setPin(null); } }}
                onFocus={(e) => { if (e.currentTarget.matches(':focus-visible')) setHover(node.key); }}
                onBlur={() => { setHover(null); setPin(null); }}
                onClick={() => toggle(node.key)}
                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(node.key); } }}>
                <circle className="c-hit-area" cx={cx} cy={cy} r={Math.min(Math.max(r + 5, 16), Math.max(slot / 2, r))} />
                {many && <circle className="c-gap" cx={cx} cy={cy} r={r + 6} />}
                <circle cx={cx} cy={cy} r={r} className={main ? 'c-node on' : 'c-node'} />
                <NodeRing x={cx} y={cy} r={r} node={node} />
                <text x={cx} y={cy + 4.5} textAnchor="middle" className={`c-num${main ? ' inv' : ''}`}>{node.rank}</text>
                {(many || node.tied) && slot >= 30 && <text x={cx + r + 5} y={cy - r - 1} className="c-tie">{many ? `${node.members.length} 家` : '并列'}</text>}
              </g>
            );
          })}
          {ends?.map((e) => <text key={e.rank} x={right + r + 11} y={e.y + 4} className={`c-label${e.first ? ' hi' : ''}`}>{e.text}</text>)}
          {periods.map((p) => <text key={p} x={x(p)} y={H - 6} textAnchor="middle" className="c-tick">{slot < 34 ? p.slice(2) : p}</text>)}
        </svg>
        {tip}
      </figure>
    </Frame>
  );
}

/* ---------- 6. 分面小图：同一刻度，其余公司作浅色背景 ---------- */
export interface SmallSeries {
  label: string;
  points: { period: string; value: number | null }[];
}

export function SmallMultiples({ series, unit = '', title, note, sharedScale = true }: {
  series: SmallSeries[]; unit?: string; title: string; note?: string; sharedScale?: boolean;
}) {
  const periods = [...new Set(series.flatMap((s) => s.points.map((p) => p.period)))].sort();
  const values = (list: SmallSeries[]) => list.flatMap((s) => s.points.map((p) => p.value)).filter((v): v is number => v != null);
  const line = (s: SmallSeries, x: (p: string) => number, y: (v: number) => number) => {
    const segs: string[][] = [[]];
    s.points.forEach((p) => (p.value == null ? segs.push([]) : segs[segs.length - 1].push(`${x(p.period)},${y(p.value)}`)));
    return segs.filter((g) => g.length > 1).map((g) => g.join(' '));
  };
  return (
    <Frame title={title} note={[note, sharedScale ? '同一刻度，浅线为其他公司' : '各图刻度不同'].filter(Boolean).join(' · ')}
      table={<Table head={['公司', ...periods]} rows={series.map((s) => [s.label, ...periods.map((p) => { const v = s.points.find((q) => q.period === p)?.value; return v != null ? fmt(v) : '缺失'; })])} />}>
      <div className="small-grid">
        {series.map((s) => {
          const vs = values(sharedScale ? series : [s]);
          const lo = Math.min(...vs);
          const hi = Math.max(...vs);
          const last = [...s.points].reverse().find((p) => p.value != null);
          return (
            <div key={s.label}>
              <p><span>{s.label}</span><b>{last ? `${fmt(last.value!)}${unit}` : '缺失'}</b></p>
              <Canvas label={`${s.label}走势`} draw={(w, tip) => {
                const x = (p: string) => 6 + (periods.indexOf(p) / Math.max(periods.length - 1, 1)) * (w - 12);
                const y = (v: number) => 78 - ((v - lo) / (hi - lo || 1)) * 68;
                const slot = w / Math.max(periods.length - 1, 1);
                return {
                  h: 112,
                  body: (
                    <>
                      {sharedScale && series.filter((o) => o !== s).flatMap((o) => line(o, x, y)).map((pts) => <polyline key={pts} points={pts} className="c-ghost" />)}
                      {line(s, x, y).map((pts) => <polyline key={pts} points={pts} className="c-line" />)}
                      {last && <circle cx={x(last.period)} cy={y(last.value!)} r={4.5} className="c-pt on" />}
                      <Rails x1={0} x2={w} y={90} gap={4} />
                      <text x={0} y={110} className="c-tick">{periods[0]}</text>
                      <text x={w} y={110} className="c-tick" textAnchor="end">{periods[periods.length - 1]}</text>
                      {s.points.map((p) => <rect key={p.period} x={x(p.period) - slot / 2} y={0} width={slot} height={92} fill="transparent"
                        {...tip(x(p.period), p.value != null ? y(p.value) - 8 : 60, <><b>{p.period}</b> {p.value != null ? `${fmt(p.value)}${unit}` : '缺失'}</>)} />)}
                    </>
                  ),
                };
              }} />
            </div>
          );
        })}
      </div>
    </Frame>
  );
}

/* ---------- 7. 箱线分布：五个数写在滑轨上 ---------- */
export interface BoxRow {
  label: string;
  min: number;
  q25: number;
  median: number;
  q75: number;
  max: number;
  n: number;
}

export function BoxPlot({ rows, unit = '', title, note }: { rows: BoxRow[]; unit?: string; title: string; note?: string }) {
  // 两端离中间 50% 太远时截短坐标，端点写明“轴外”，箱体才看得清
  const lo = Math.min(...rows.map((r) => Math.max(r.min, r.q25 - 3 * (r.q75 - r.q25))));
  const hi = Math.max(...rows.map((r) => Math.min(r.max, r.q75 + 3 * (r.q75 - r.q25))));
  return (
    <Frame title={title} note={note} table={
      <Table head={['分组', '最小', '25% 分位', '中位数', '75% 分位', '最大', '家数']}
        rows={rows.map((r) => [r.label, ...[r.min, r.q25, r.median, r.q75, r.max].map((v) => `${fmt(v)}${unit}`), r.n])} />
    }>
      <Canvas label={title} note={<span className="legend"><i className="lg-band" />中间 50% 的公司　两端为最低和最高</span>}
        draw={(w) => {
          const rowH = 126;
          const x = (v: number) => 10 + ((v - lo) / (hi - lo || 1)) * (w - 20);
          const clip = (v: number) => Math.min(Math.max(v, lo), hi);
          return {
            h: rows.length * rowH,
            body: rows.map((r, i) => {
              const y = i * rowH + 54;
              const t = (v: number) => `${fmt(v)}${unit}${v < lo || v > hi ? '（轴外）' : ''}`;
              const put = (v: number, extra = 0) => Math.min(Math.max(x(clip(v)), (textW(t(v), 14) + extra) / 2), w - (textW(t(v), 14) + extra) / 2);
              // 四个下方数字排开，太近时下移一行
              const lower = [r.min, r.q25, r.q75, r.max].map((v) => ({ v, px: put(v), row: 0 }));
              const ends = [-Infinity, -Infinity, -Infinity];
              lower.forEach((p) => {
                const half = textW(t(p.v), 14) / 2;
                p.row = Math.max(0, ends.findIndex((e) => p.px - half > e + 8));
                ends[p.row] = p.px + half;
              });
              return (
                <g key={r.label}>
                  {rows.length > 1 && <text x={0} y={y - 40} className="c-label">{r.label}</text>}
                  <line x1={x(clip(r.min))} x2={x(clip(r.max))} y1={y} y2={y} className="c-stem" strokeDasharray={r.max > hi || r.min < lo ? '5 4' : undefined} />
                  <line x1={x(clip(r.min))} x2={x(clip(r.min))} y1={y - 7} y2={y + 7} className="c-stem" />
                  <line x1={x(clip(r.max))} x2={x(clip(r.max))} y1={y - 7} y2={y + 7} className="c-stem" />
                  <rect x={x(r.q25)} y={y - 13} width={Math.max(3, x(r.q75) - x(r.q25))} height={26} className="c-box" />
                  <line x1={x(r.median)} x2={x(r.median)} y1={y - 19} y2={y + 19} className="c-stem strong" />
                  <text x={put(r.median, 66)} y={y - 27} className="c-big" textAnchor="middle"><tspan className="c-name">中位数</tspan> {t(r.median)}</text>
                  {lower.map((p, k) => <text key={k} x={p.px} y={y + 34 + p.row * 17} className="c-num dim" textAnchor="middle">{t(p.v)}</text>)}
                </g>
              );
            }),
          };
        }} />
    </Frame>
  );
}

/* ---------- 8. 正负贡献 ---------- */
export interface DivergingRow {
  label: string;
  value: number;
  note?: string;
}

export function DivergingBar({ rows, unit = '', title }: { rows: DivergingRow[]; unit?: string; title: string }) {
  const sorted = [...rows].sort((a, b) => Math.abs(b.value) - Math.abs(a.value));
  const neg = Math.max(0, ...rows.map((r) => -r.value));
  const pos = Math.max(0, ...rows.map((r) => r.value));
  return (
    <Frame title={title} note="按影响大小排列；实心为增加，虚线框为减少">
      <Canvas label={title} draw={(w, tip) => {
        const labelW = Math.min(w * 0.34, Math.max(...rows.map((r) => textW(r.label, 13))) + 14);
        const numW = Math.max(...rows.map((r) => textW(`${signed(r.value)}${unit}`, 15))) + 12;
        const plot = w - labelW - numW * ((neg ? 1 : 0) + (pos ? 1 : 0));
        const k = plot / (neg + pos || 1);
        const zero = labelW + (neg ? numW + neg * k : 0);
        const rowH = 42;
        return {
          h: sorted.length * rowH + 4,
          body: (
            <>
              {sorted.map((r, i) => {
                const y = i * rowH + 21;
                const len = Math.max(Math.abs(r.value) * k, 2);
                const plus = r.value >= 0;
                return (
                  <g key={r.label} {...tip(zero + (plus ? len / 2 : -len / 2), y - 12, <><b>{r.label}</b> {signed(r.value)}{unit}{r.note && `（${r.note}）`}</>)}>
                    <rect x={0} y={y - 21} width={w} height={rowH} fill="transparent" />
                    {i > 0 && <line x1={0} x2={w} y1={y - 21} y2={y - 21} className="c-grid" />}
                    <text x={0} y={y + 5} className="c-label">{r.label}</text>
                    <rect x={plus ? zero : zero - len} y={y - 8} width={len} height={16} className={plus ? 'c-plus' : 'c-minus'} />
                    <text x={plus ? zero + len + 9 : zero - len - 9} y={y + 5} textAnchor={plus ? 'start' : 'end'} className="c-num strong">{signed(r.value)}{unit}</text>
                  </g>
                );
              })}
              <line x1={zero} x2={zero} y1={0} y2={sorted.length * rowH + 4} className="c-stem" />
            </>
          ),
        };
      }} />
    </Frame>
  );
}

/* ---------- 9. 内部构成：一条横条加一张对照清单 ---------- */
export interface StackRow {
  label: string;
  parts: { name: string; value: number | null }[];
}

export function StackedBar({ rows, unit = '', title }: { rows: StackRow[]; unit?: string; title: string }) {
  return (
    <Frame title={title}>
      {rows.map((r) => {
        const shown = r.parts.filter((p) => p.value != null && p.value > 0);
        const other = r.parts.filter((p) => p.value == null || p.value <= 0);
        const total = shown.reduce((s, p) => s + p.value!, 0) || 1;
        return (
          <div key={r.label} className="mix">
            {rows.length > 1 && <p className="mix-name">{r.label}</p>}
            <div className="mix-bar" role="img" aria-label={`${r.label}：${shown.map((p) => `${p.name} ${fmt(p.value!)}${unit}`).join('，')}`}>
              {shown.map((p, i) => <i key={p.name} className={`mix-${(i % 6) + 1}`} style={{ flexGrow: p.value! / total }} title={`${p.name} ${fmt(p.value!)}${unit}`} />)}
            </div>
            <ul>
              {shown.map((p, i) => <li key={p.name}><i className={`mix-${(i % 6) + 1}`} />{p.name}<b>{fmt(p.value!)}{unit}</b></li>)}
              {other.map((p) => <li key={p.name} className="off"><i />{p.name}<b>{p.value == null ? '缺失' : `${fmt(p.value)}${unit}`}</b></li>)}
            </ul>
            {other.length > 0 && <p className="chart-foot">缺失或不大于零的项目只列出，不画进横条。</p>}
          </div>
        );
      })}
    </Frame>
  );
}

/* ---------- 10. 基期指数走势 ---------- */
export interface IndexedSeries {
  label: string;
  points: { period: string; value: number | null }[];
}

export function IndexedTrend({ series, title, base }: { series: IndexedSeries[]; title: string; base?: string | number }) {
  const periods = [...new Set(series.flatMap((s) => s.points.map((p) => p.period)))].sort();
  return (
    <Frame title={title} note={`${base ? `${base} 年` : '基期'} = 100，只比相对变化`}
      table={<Table head={['公司', ...periods]} rows={series.map((s) => [s.label, ...periods.map((p) => { const v = s.points.find((q) => q.period === p)?.value; return v != null ? fmt(v, 1) : '缺失'; })])} />}>
      <MultiLine label={title} years={periods.map((_, i) => i)} tickLabels={Object.fromEntries(periods.map((p, i) => [i, p]))}
        refLine={{ value: 100, label: '100' }}
        series={series.map((s) => ({ key: s.label, name: s.label, points: periods.map((p, i) => ({ year: i, value: s.points.find((q) => q.period === p)?.value ?? null })) }))} />
    </Frame>
  );
}

/* ---------- 11. 直方分布 ---------- */
export interface HistBin {
  lo: number;
  hi: number;
  count: number;
}

export function Histogram({ bins, unit = '', title, n, target, note }: {
  bins: HistBin[]; unit?: string; title: string; n: number; target?: { name: string; value: number } | null; note?: string;
}) {
  const most = Math.max(...bins.map((b) => b.count), 1);
  const at = target ? bins.findIndex((b, i) => target.value >= b.lo && (target.value < b.hi || i === bins.length - 1)) : -1;
  return (
    <Frame title={title} note={[note, `${n} 家`].filter(Boolean).join(' · ')}
      table={<Table head={['区间', '家数']} rows={bins.map((b) => [`${fmt(b.lo, 1)} 至 ${fmt(b.hi, 1)}${unit}`, b.count])} />}>
      <Canvas label={title} note={at >= 0 ? <span className="legend"><i className="lg-fill" />{target!.name}所在的一段</span> : undefined}
        draw={(w, tip) => {
          const slot = (w - 40) / bins.length;
          const base = 168;
          const every = Math.max(1, Math.ceil(46 / slot));
          return {
            h: 204,
            body: (
              <>
                {bins.map((b, i) => {
                  const h = (b.count / most) * 130;
                  const x = 20 + i * slot;
                  return (
                    <g key={i} {...tip(x + slot / 2, base - h - 8, <><b>{b.count} 家</b> {fmt(b.lo, 1)} 至 {fmt(b.hi, 1)}{unit}</>)}>
                      <rect x={x} y={0} width={slot} height={base} fill="transparent" />
                      {b.count > 0 && <rect x={x + 1} y={base - h} width={Math.max(slot - 2, 2)} height={h} className={i === at ? 'c-plus' : 'c-soft'} />}
                      {b.count > 0 && <text x={x + slot / 2} y={base - h - 8} textAnchor="middle" className={`c-num${i === at ? ' hi' : ''}`}>{b.count}</text>}
                    </g>
                  );
                })}
                <Rails x1={18} x2={w - 18} y={base + 2} gap={4} />
                {[...bins.map((b) => b.lo), bins[bins.length - 1].hi].map((v, i) => (i % every === 0 || i === bins.length ? (
                  i !== bins.length && bins.length - i < every ? null
                    : <text key={i} x={20 + i * slot} y={base + 26} textAnchor="middle" className="c-tick">{fmt(v, Math.abs(bins[0].hi - bins[0].lo) >= 3 ? 0 : 1)}</text>
                ) : null))}
              </>
            ),
          };
        }} />
    </Frame>
  );
}

/* ---------- 12. 斜率图 ---------- */
export interface SlopeRow {
  label: string;
  from: number;
  to: number;
  change: number;
  changeUnit?: string;
}

export function SlopeChart({ rows, unit = '', title, note, fromLabel, toLabel }: {
  rows: SlopeRow[]; unit?: string; title: string; note?: string; fromLabel: string; toLabel: string;
}) {
  const all = rows.flatMap((r) => [r.from, r.to]);
  const lo = Math.min(...all);
  const hi = Math.max(...all);
  const v = (n: number) => `${fmt(n)}${unit}`;
  return (
    <Frame title={title} note={note} table={
      <Table head={['公司', fromLabel, toLabel, '变化']} rows={rows.map((r) => [r.label, v(r.from), v(r.to), `${signed(r.change)}${r.changeUnit ?? unit}`])} />
    }>
      <Canvas label={title} draw={(w, tip) => {
        const H = Math.max(210, rows.length * 38 + 60);
        const y = (n: number) => H - 54 - ((n - lo) / (hi - lo || 1)) * (H - 80);
        const L = Math.max(...rows.map((r) => textW(v(r.from), 15))) + 14;
        const R = w - Math.min(w * 0.45, Math.max(...rows.map((r) => Math.max(textW(v(r.to), 17), textW(`${r.label} ${signed(r.change)}${r.changeUnit ?? unit}`, 12)))) + 18);
        const spread = (key: 'from' | 'to', gap: number) => {
          const list = rows.map((r, i) => ({ i, y: y(r[key]) })).sort((a, b) => a.y - b.y);
          for (let k = 1; k < list.length; k++) list[k].y = Math.max(list[k].y, list[k - 1].y + gap);
          const over = list[list.length - 1].y - (H - 50);
          if (over > 0) for (let k = list.length - 1; k >= 0; k--) list[k].y = Math.min(list[k].y, k === list.length - 1 ? H - 50 : list[k + 1].y - gap);
          return new Map(list.map((l) => [l.i, l.y]));
        };
        const a = spread('from', 17);
        const b = spread('to', 35);
        return {
          h: H,
          body: (
            <>
              <line x1={L} x2={L} y1={8} y2={H - 28} className="c-hair" />
              <line x1={R} x2={R} y1={8} y2={H - 28} className="c-hair" />
              {rows.map((r, i) => (
                <g key={r.label} className={`c-s${(i % 5) + 1}${i === 0 ? ' c-s-hi' : ''}`}
                  {...tip((L + R) / 2, (y(r.from) + y(r.to)) / 2 - 10, <><b>{r.label}</b> {signed(r.change)}{r.changeUnit ?? unit}</>)}>
                  <line x1={L} y1={y(r.from)} x2={R} y2={y(r.to)} stroke="transparent" strokeWidth={14} />
                  <line x1={L} y1={y(r.from)} x2={R} y2={y(r.to)} className="c-mline" />
                  <circle cx={L} cy={y(r.from)} r={4} className="c-mdot open" />
                  <circle cx={R} cy={y(r.to)} r={4.5} className="c-mdot" />
                  <text x={L - 11} y={a.get(i)! + 5} textAnchor="end" className="c-num">{v(r.from)}</text>
                  <text x={R + 12} y={b.get(i)! + 3} className="c-big ser">{v(r.to)}</text>
                  <text x={R + 12} y={b.get(i)! + 18} className="c-note">{r.label} {signed(r.change)}{r.changeUnit ?? unit}</text>
                </g>
              ))}
              <AxisLabel x={L} y={H - 8} text={fromLabel} width={80} className="c-tick" />
              <AxisLabel x={R} y={H - 8} text={toLabel} width={80} className="c-tick" />
            </>
          ),
        };
      }} />
    </Frame>
  );
}

export type { Dict };
