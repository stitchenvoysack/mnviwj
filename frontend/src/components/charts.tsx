// free signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent, type ReactNode, type RefObject } from 'react';
import { axisFocus } from '../lib/axisFocus';
import { fmtNum, fmtSigned, isNum } from '../lib/format';

/*
 * 图表绘制：不依赖图表库，颜色全部取自 CSS 变量。
 * 造型来自标志：双横线是坐标轴与合计线，衬线字母 I 是“你关心的那家公司”；数字用标题同款衬线体。
 * 画布按容器的实际宽度绘制，窄屏不整体缩小，文字始终是原字号。
 */

/* ---------- 共用件 ---------- */

export function useWidth<T extends HTMLElement>(initial = 720): [RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [w, setW] = useState(initial);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => { if (el.clientWidth > 0) setW(Math.max(260, Math.round(el.clientWidth))); };
    read();
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

interface TipState { x: number; y: number; body: ReactNode }

/** 画布：draw 收到真实宽度和悬停提示的登记函数。 */
export function Canvas({ label, draw, note }: {
  label: string;
  draw: (w: number, tip: (x: number, y: number, body: ReactNode) => { onPointerEnter: () => void; onPointerLeave: (e: PointerEvent) => void }) => { h: number; body: ReactNode } | null;
  note?: ReactNode;
}) {
  const [ref, w] = useWidth<HTMLElement>();
  const [tip, setTip] = useState<TipState | null>(null);
  const entered = useRef(0);
  // 触屏手指抬起也会触发 leave：点按后保留提示，点别处再收起
  const out = draw(w, (x, y, body) => ({ onPointerEnter: () => { entered.current = performance.now(); setTip({ x, y, body }); }, onPointerLeave: (e) => { if (e.pointerType !== 'touch') setTip(null); } }));
  useEffect(() => {
    if (!tip) return;
    // 点中另一个数据点时 enter 紧挨着先触发，提示已经换好，不要再收起
    const away = (e: globalThis.PointerEvent) => { if (e.pointerType === 'touch' && performance.now() - entered.current > 100) setTip(null); };
    document.addEventListener('pointerdown', away);
    return () => document.removeEventListener('pointerdown', away);
  }, [tip]);
  if (!out) return null;
  return (
    <figure className="chart" ref={ref}>
      <svg viewBox={`0 0 ${w} ${out.h}`} width={w} height={out.h} role="img" aria-label={label}>{out.body}</svg>
      {tip && <div className="c-tip" style={{ left: Math.min(Math.max(tip.x, 70), w - 70), top: tip.y }}>{tip.body}</div>}
      {note && <figcaption>{note}</figcaption>}
    </figure>
  );
}

/** 双横线：坐标轴与合计线。 */
export function Rails({ x1, x2, y, gap = 5, className = 'c-rail' }: { x1: number; x2: number; y: number; gap?: number; className?: string }) {
  return (
    <g className={className} aria-hidden>
      <line x1={x1} x2={x2} y1={y} y2={y} />
      <line x1={x1} x2={x2} y1={y + gap} y2={y + gap} />
    </g>
  );
}

/** 标志里的衬线 I，拉到任意高度时衬线不变形。 */
export function LetterI({ x, y1, y2, w = 16, className = 'c-i' }: { x: number; y1: number; y2: number; w?: number; className?: string }) {
  const h = Math.max(y2 - y1, 4);
  const s = Math.min(h / 2, w * 0.42); // 衬线高度
  const a = w / 2;
  const b = w * 0.2;
  const cap = Math.min(1.6, s / 2);
  return (
    <path className={className} d={
      `M${x - a} ${y1}H${x + a}V${y1 + cap}C${x + b * 1.6} ${y1 + cap + 0.6} ${x + b} ${y1 + s * 0.5} ${x + b} ${y1 + s}V${y2 - s}`
      + `C${x + b} ${y2 - s * 0.5} ${x + b * 1.6} ${y2 - cap - 0.6} ${x + a} ${y2 - cap}V${y2}H${x - a}V${y2 - cap}`
      + `C${x - b * 1.6} ${y2 - cap - 0.6} ${x - b} ${y2 - s * 0.5} ${x - b} ${y2 - s}V${y1 + s}`
      + `C${x - b} ${y1 + s * 0.5} ${x - b * 1.6} ${y1 + cap + 0.6} ${x - a} ${y1 + cap}Z`} />
  );
}

/** 估算文字宽度：中日韩字符按 1 个字宽，其余按 0.56。 */
export const textW = (s: string, size = 12) => [...s].reduce((n, c) => n + (c.charCodeAt(0) > 0x2e7f ? 1 : 0.56), 0) * size;

function wrap(s: string, width: number, size = 12, max = 2): string[] {
  const lines: string[] = [];
  let cur = '';
  // 英文按词换行，中文按字换行
  for (const c of s.match(/[\x20-\x7e]+?(?:\s|$)|[^\x20-\x7e]|[\x21-\x7e]+/g) || []) {
    if (cur && textW(cur + c, size) > width) { lines.push(cur.trim()); cur = c; } else cur += c;
  }
  if (cur.trim()) lines.push(cur.trim());
  if (lines.length <= max) return lines;
  const kept = lines.slice(0, max);
  kept[max - 1] = `${kept[max - 1].slice(0, -1)}…`;
  return kept;
}

/** 横轴下方的标签，放不下时折成两行。 */
export function AxisLabel({ x, y, text, width, className = 'c-label' }: { x: number; y: number; text: string; width: number; className?: string }) {
  return (
    <text x={x} y={y} className={className} textAnchor="middle">
      <title>{text}</title>
      {wrap(text, width).map((l, i) => <tspan key={i} x={x} dy={i ? 15 : 0}>{l}</tspan>)}
    </text>
  );
}

export function niceExtent(values: number[], padRatio = 0.08): [number, number] {
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  // 数值几乎不变时，按数值量级留出余量，避免把微小波动画成大起大落。
  const minSpan = Math.max(Math.abs(hi), Math.abs(lo)) * 0.1 || 2;
  if (hi - lo < minSpan) {
    const mid = (hi + lo) / 2;
    lo = mid - minSpan / 2;
    hi = mid + minSpan / 2;
  }
  const pad = (hi - lo) * padRatio;
  return [lo - pad, hi + pad];
}

/** 刻度小数位：跨度越大位数越少，大数取整。 */
function tickDigits(lo: number, hi: number): number {
  const span = Math.abs(hi - lo);
  return span >= 30 ? 0 : span >= 3 ? 1 : 2;
}

function ticks(lo: number, hi: number, count = 5): number[] {
  const span = hi - lo;
  const raw = span / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= count + 1) || raw;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(Number(v.toFixed(10)));
  return out;
}

/** 期数多时只标部分横轴标签，末期始终标出。 */
const showTick = (i: number, n: number, slot: number, need = 40) => {
  const every = Math.max(1, Math.ceil(need / slot));
  return (n - 1 - i) % every === 0;
};
const ZERO_NOTE = '纵轴未从 0 开始';

/* ---------- 同业位置：双线滑轨，空心点是同行，I 是目标公司 ---------- */

export interface StripPoint {
  code: string;
  name: string;
  value: number;
  highlight?: boolean;
}

export function RankStrip({ points, q1, median, q3, unit = '', format, label }: {
  points: StripPoint[];
  q1?: number | null;
  median?: number | null;
  q3?: number | null;
  unit?: string;
  /** 数值自带单位时使用（如金额换算到亿/万），此时不再加 unit。 */
  format?: (v: number) => string;
  label: string;
}) {
  if (!points.length) return null;
  // 极端值离群太远时（超出四分位区间 3 倍），坐标轴只覆盖主体，离群点贴在两端并注明。
  const iqr = isNum(q1) && isNum(q3) ? q3 - q1 : 0;
  const fenceLo = iqr > 0 ? (q1 as number) - 3 * iqr : -Infinity;
  const fenceHi = iqr > 0 ? (q3 as number) + 3 * iqr : Infinity;
  const inside = points.filter((p) => (p.value >= fenceLo && p.value <= fenceHi) || p.highlight).map((p) => p.value);
  const [lo, hi] = niceExtent(inside.length ? inside : points.map((p) => p.value), 0.04);
  const low = points.filter((p) => p.value < lo);
  const high = points.filter((p) => p.value > hi);
  const val = format ?? ((v: number) => `${fmtNum(v)}${unit}`);
  const target = points.find((p) => p.highlight);
  const peers = points.filter((p) => !p.highlight);
  return (
    <Canvas
      label={label}
      note={
        <span className="legend">
          {target && <><svg width="9" height="14" aria-hidden><LetterI x={4.5} y1={1} y2={13} w={8} /></svg>{target.name}</>}
          <i className="lg-dot" />同行
          {isNum(q1) && isNum(q3) && <><i className="lg-band" />中间 50%：{format ? format(q1) : fmtNum(q1)}–{val(q3)}</>}
        </span>
      }
      draw={(w, tip) => {
        const left = 14;
        const right = w - 14;
        const x = (v: number) => left + ((Math.min(Math.max(v, lo), hi) - lo) / (hi - lo)) * (right - left);
        const R = points.length > 24 ? 4.5 : 6;
        // 互相遮住的点错到滑轨上下
        const lanes: number[][] = [];
        const placed = [...peers].sort((a, b) => a.value - b.value).map((p) => {
          const px = x(p.value);
          let lane = lanes.findIndex((xs) => xs.every((o) => Math.abs(o - px) > R * 1.5));
          if (lane === -1) { lanes.push([]); lane = lanes.length - 1; }
          lanes[lane].push(px);
          return { ...p, px, off: (lane % 2 ? -1 : 1) * Math.ceil(lane / 2) * (R * 2 + 1.5) };
        });
        const spread = Math.ceil(Math.max(0, lanes.length - 1) / 2) * (R * 2 + 1.5);
        const half = Math.max(24, spread + 12);
        const y = 44 + half;
        const clampX = (px: number, text: string, size: number) => {
          const tw = textW(text, size) / 2;
          return Math.min(Math.max(px, tw + 2), w - tw - 2);
        };
        /** 公司名太长时省略，数值始终完整；全名在提示和明细表里 */
        const short = (p: StripPoint, size: number, tail = '') => wrap(p.name, w - 12 - textW(` ${val(p.value)}${tail}`, size), size, 1)[0] || p.name;
        const tName = target ? short(target, 16) : '';
        const tText = target ? `${tName} ${val(target.value)}` : '';
        const mText = isNum(median) ? `中位数 ${val(median)}` : '';
        const tx = target ? clampX(x(target.value), tText, 16) : 0;
        const mx = isNum(median) ? clampX(x(median), mText, 12.5) : 0;
        const near = Boolean(target && isNum(median) && Math.abs(tx - mx) < (textW(tText, 16) + textW(mText, 12.5)) / 2 + 12);
        // 两个标签挤在一起时，先试着向两侧分开；放不下再把中位数写到下方
        const tw = textW(tText, 16);
        const mw = textW(mText, 12.5);
        const toLeft = near && x((target as StripPoint).value) <= x(median as number);
        const split = near ? (toLeft
          ? { t: x(target!.value) + 10 - tw / 2, m: Math.max(x(median as number) - 4, x(target!.value) + 26) + mw / 2 }
          : { t: x(target!.value) - 10 + tw / 2, m: Math.min(x(median as number) + 4, x(target!.value) - 26) - mw / 2 }) : null;
        const apart = Boolean(split && split.t - tw / 2 > 0 && split.t + tw / 2 < w && split.m - mw / 2 > 0 && split.m + mw / 2 < w);
        const clash = near && !apart;
        // 两端各写一家：轴外的写明在轴外，否则写最低、最高的同行
        const lowText = low.length === 1 ? `${short(low[0], 12.5, '（轴外）')} ${val(low[0].value)}（轴外）` : low.length ? `另有 ${low.length} 家低于 ${val(lo)}` : peers.length ? `${short(placed[0], 12.5)} ${val(placed[0].value)}` : '';
        const top = placed[placed.length - 1];
        const highText = high.length === 1 ? `${short(high[0], 12.5, '（轴外）')} ${val(high[0].value)}（轴外）` : high.length ? `另有 ${high.length} 家高于 ${val(hi)}` : top ? `${short(top, 12.5)} ${val(top.value)}` : '';
        const lx = low.length || !placed.length ? left - 8 : Math.max(2, placed[0].px - R);
        const hx = high.length || !top ? right + 8 : Math.min(w - 2, top.px + R);
        const bottomClash = lx + textW(lowText, 12.5) + textW(highText, 12.5) + 12 > hx;
        const by = y + half + 18;
        const h = by + (bottomClash ? 20 : 4) + (clash ? 20 : 0);
        return {
          h,
          body: (
            <>
              {isNum(q1) && isNum(q3) && <rect x={x(q1)} y={y - 3.5} width={Math.max(2, x(q3) - x(q1))} height={7} className="c-mid" />}
              <Rails x1={left} x2={right} y={y - 3.5} gap={7} className="c-rail thin" />
              {isNum(median) && <line x1={x(median)} x2={x(median)} y1={y - (clash ? 8 : half - 4)} y2={y + (clash ? half - 2 : 8)} className="c-hair" />}
              {placed.map((p) => (
                <g key={p.code} className="c-hit" {...tip(p.px, y + p.off - 10, <><b>{p.name}</b> {val(p.value)}</>)}>
                  <circle cx={p.px} cy={y + p.off} r={Math.max(R + 4, 10)} fill="transparent" />
                  <circle cx={p.px} cy={y + p.off} r={R} className="c-peer" />
                </g>
              ))}
              {target && (
                <g className="c-hit" {...tip(x(target.value), y - 24, <><b>{target.name}</b> {val(target.value)}</>)}>
                  <LetterI x={x(target.value)} y1={y - 20} y2={y + 20} w={18} className="c-i halo" />
                  <LetterI x={x(target.value)} y1={y - 20} y2={y + 20} w={18} />
                </g>
              )}
              {target && <text x={apart ? split!.t : tx} y={20} className="c-big hi" textAnchor="middle"><title>{target.name}</title><tspan className="c-name">{tName}</tspan> {val(target.value)}</text>}
              {mText && <text x={apart ? split!.m : mx} y={clash ? h - 4 : 20} className="c-note" textAnchor="middle">{mText}</text>}
              {lowText && lowText !== highText && <text x={lx} y={by} className="c-note">{lowText}</text>}
              {highText && <text x={hx} y={by + (bottomClash ? 17 : 0)} className="c-note" textAnchor="end">{highText}</text>}
            </>
          ),
        };
      }}
    />
  );
}

/* ---------- 横条：对照用双线，主角用实心 ---------- */

export function GroupBars({ rows, max = 1, format }: {
  rows: Array<{ label: string; sub: string; value: number | null; tone: 'accent' | 'muted' }>;
  max?: number;
  format: (v: number) => string;
}) {
  return (
    <div className="gbars">
      {rows.map((r) => (
        <div key={r.label} className="gbar-row">
          <div className="gbar-label">
            <b>{r.label}</b>
            {r.sub && <span>{r.sub}</span>}
          </div>
          <div className="gbar-track">
            {isNum(r.value) && (
              <div className={`gbar-fill ${r.tone}`} style={{ width: `${Math.max(1, (Math.abs(r.value) / (max || 1)) * 100)}%` }} />
            )}
          </div>
          <div className="gbar-value">{isNum(r.value) ? format(r.value) : '无样本'}</div>
        </div>
      ))}
    </div>
  );
}

/* ---------- 瀑布图：起止用墨色并以双线收尾，增加实心、减少虚线框 ---------- */

export interface WaterfallStep {
  label: string;
  value: number;
  kind: 'total' | 'delta';
}

export function Waterfall({ steps, unit = '%', label }: { steps: WaterfallStep[]; unit?: string; label: string }) {
  const bars: Array<WaterfallStep & { from: number; to: number }> = [];
  let run = 0;
  for (const s of steps) {
    const from = s.kind === 'total' ? 0 : run;
    run = s.kind === 'total' ? s.value : run + s.value;
    bars.push({ ...s, from, to: run });
  }
  const levels = bars.flatMap((b) => (b.kind === 'total' ? [b.to] : [b.from, b.to]));
  const rawLo = Math.min(...levels);
  const rawHi = Math.max(...levels);
  // 默认从 0 画起；各项变化相对总量太小看不清时才截断，并画出断口
  const cut = rawLo > 0 && rawHi - rawLo < rawHi * 0.22;
  const lo = cut ? rawLo - Math.max((rawHi - rawLo) * 1.1, rawHi * 0.02) : Math.min(0, rawLo);
  const hi = cut ? rawHi : Math.max(0, rawHi);
  return (
    <Canvas label={label} note={cut ? <span className="c-axis-note">起止两柱已截短，以便看清各项变化</span> : undefined}
      draw={(w, tip) => {
        const slot = w / bars.length;
        const bw = Math.min(64, slot * 0.56);
        const top = 34;
        const bottom = 226;
        const y = (v: number) => bottom - ((v - lo) / (hi - lo || 1)) * (bottom - top);
        const small = slot < 78;
        return {
          h: bottom + 50,
          body: bars.map((b, i) => {
            const cx = slot * i + slot / 2;
            const from = b.kind === 'total' ? (cut ? lo : 0) : b.from;
            const y1 = y(Math.max(from, b.to));
            const y2 = Math.max(y(Math.min(from, b.to)), y1 + 2);
            const next = bars[i + 1];
            const cls = b.kind === 'total' ? 'c-total' : b.value >= 0 ? 'c-plus' : 'c-minus';
            const text = b.kind === 'total' ? `${fmtNum(b.value)}${unit}` : fmtSigned(b.value);
            const base = y(cut ? lo : 0);
            const down = b.kind === 'total' && !cut && b.to < 0; // 负的合计从零线向下画，双线放在零线上方
            return (
              <g key={`${b.label}${i}`} {...tip(cx, y1 - 8, <><b>{b.label}</b> {text}{b.kind === 'delta' ? (unit === '%' ? ' 个百分点' : unit) : ''}</>)}>
                <rect x={cx - slot / 2} y={0} width={slot} height={bottom + 40} fill="transparent" />
                <rect x={cx - bw / 2} y={y1} width={bw} height={y2 - y1} className={cls} />
                {b.kind === 'total' && <Rails x1={cx - bw / 2 - 5} x2={cx + bw / 2 + 5} y={down ? base - 8 : base + 4} gap={4} />}
                {b.kind === 'total' && cut && (
                  <path d={`M${cx - bw / 2 - 2} ${base - 15}l${bw / 4 + 1} -6l${bw / 4} 6l${bw / 4} -6l${bw / 4 + 3} 6`} className="c-break" />
                )}
                {next && <line x1={cx + bw / 2} x2={cx + slot - bw / 2} y1={y(b.to)} y2={y(b.to)} className="c-hair" />}
                <text x={cx} y={down ? y1 - 17 : y1 - 9} className={`${small ? 'c-num' : 'c-big'}`} textAnchor="middle">{text}</text>
                <AxisLabel x={cx} y={bottom + 28} text={b.label} width={slot - 6} />
              </g>
            );
          }),
        };
      }} />
  );
}

/* ---------- 单条走势 ---------- */

/** 期数不多时逐点标数，否则只标首尾和高低点；其余悬停查看。 */
export function LineChart({ points, unit = '', label, mark }: {
  points: Array<{ year: number; value: number | null; tick?: string }>;
  unit?: string;
  label: string;
  /** 沿用旧调用；画布宽度现在由容器决定。 */
  width?: number;
  /** 标出的年份（如拐点）及其标注。 */
  mark?: { years: number[]; label?: string };
}) {
  const valid = points.filter((p) => isNum(p.value)) as Array<{ year: number; value: number; tick?: string }>;
  if (!valid.length) return <div className="empty-chart">所选年份均无可用数据</div>;
  const [lo, hi] = niceExtent(valid.map((p) => p.value), 0.1);
  const vs = valid.map((p) => p.value);
  const last = valid[valid.length - 1];
  const extreme = new Set([valid[0], last, valid[vs.indexOf(Math.max(...vs))], valid[vs.indexOf(Math.min(...vs))]]);
  return (
    <Canvas label={label} note={lo > 0 || hi < 0 ? <span className="c-axis-note">{ZERO_NOTE}</span> : undefined}
      draw={(w, tip) => {
        const H = w < 460 ? 214 : 250;
        const top = 46;
        const axis = H - 34;
        const bottom = axis - 26;
        const inset = Math.max(Math.min(46, w * 0.1), textW(`${fmtNum(Math.max(...vs.map(Math.abs)))}${unit}`, 17) / 2 + 2);
        const slot = points.length > 1 ? (w - inset * 2) / (points.length - 1) : w;
        const x = (i: number) => (points.length === 1 ? w / 2 : inset + i * slot);
        const y = (v: number) => bottom - ((v - lo) / (hi - lo)) * (bottom - top);
        const all = slot > textW(fmtNum(Math.max(...vs.map(Math.abs))), 13) + 14;
        const segs: string[] = [];
        let cur: string[] = [];
        points.forEach((p, i) => {
          if (isNum(p.value)) cur.push(`${x(i)},${y(p.value)}`);
          else if (cur.length) { segs.push(cur.join(' ')); cur = []; }
        });
        if (cur.length) segs.push(cur.join(' '));
        return {
          h: H,
          body: (
            <>
              <Rails x1={2} x2={w - 2} y={axis} />
              {segs.map((s) => <polyline key={s} points={s} className="c-line" />)}
              {points.map((p, i) => {
                const name = p.tick ?? String(p.year);
                const marked = Boolean(mark?.years.includes(p.year));
                const key = marked || p === last;
                const v = p.value;
                const prev = points[i - 1]?.value;
                const next = points[i + 1]?.value;
                // 谷底的数字写在线下方，避免压线
                const below = isNum(v) && !marked && points.length > 1 && (i === 0 || (isNum(prev) && prev > v)) && (!isNum(next) || next > v);
                const showNum = isNum(v) && (all || extreme.has(p as typeof last) || marked);
                return (
                  <g key={p.year} {...tip(x(i), isNum(v) ? y(v) - 14 : axis - 14, <><b>{name}</b> {isNum(v) ? `${fmtNum(v)}${unit}` : '缺失'}</>)}>
                    <rect x={x(i) - slot / 2} y={0} width={slot} height={H} fill="transparent" />
                    {showTick(i, points.length, slot) && <text x={x(i)} y={H - 8} className="c-tick" textAnchor="middle">{name}</text>}
                    {isNum(v) ? (
                      <>
                        <circle cx={x(i)} cy={y(v)} r={key ? 5.5 : 4} className={key ? 'c-pt on' : 'c-pt'} />
                        {showNum && (
                          <text x={x(i)} y={below ? y(v) + 23 : y(v) - 13} className={`${key ? 'c-big' : 'c-num'} halo-t`} textAnchor="middle">
                            {fmtNum(v)}{unit}
                          </text>
                        )}
                        {marked && mark?.label && p.year === mark.years[0] && <text x={x(i)} y={y(v) - 33} className="c-mark-t" textAnchor="middle">{mark.label}</text>}
                      </>
                    ) : <text x={x(i)} y={axis - 10} className="c-note" textAnchor="middle">缺失</text>}
                  </g>
                );
              })}
            </>
          ),
        };
      }} />
  );
}

/* ---------- 多条走势：名称与末值写在线的末端 ---------- */

export interface LineSeries {
  key: string;
  name: string;
  points: Array<{ year: number; value: number | null }>;
  highlight?: boolean;
}

export function MultiLine({ series, unit = '', label, years, area, mark, tickLabels, refLine }: {
  series: LineSeries[];
  unit?: string;
  label: string;
  years: number[];
  /** 横轴标签（期间结果用序号作横坐标，标签写 24Q1 等）。 */
  tickLabels?: Record<number, string>;
  /** 浅色区间（如同业中间 50%），逐年给上下界。 */
  area?: { name: string; points: Array<{ year: number; lo: number; hi: number }> };
  /** 标出的年份（如拐点）及其标注。 */
  mark?: { years: number[]; label?: string };
  /** 参考线，例如指数的基期 100。 */
  refLine?: { value: number; label: string };
}) {
  const [full, setFull] = useState(false);
  const all = [...series.flatMap((s) => s.points.map((p) => p.value)).filter(isNum), ...(area?.points || []).flatMap((p) => [p.lo, p.hi]), ...(refLine ? [refLine.value] : [])] as number[];
  if (!series.some((s) => s.points.some((p) => isNum(p.value)))) return <div className="empty-chart">所选年份均无可用数据</div>;
  // 个别公司的极端值会把其余线压成一条：默认只覆盖主体，超出的点用箭头标出，可切换回完整范围。
  const focus = area || refLine ? null : axisFocus(series.map((s) => ({ name: s.name, values: s.points.map((p) => p.value) })));
  const cut = focus && !full ? focus : null;
  const [lo, hi] = cut ? niceExtent([cut.lo, cut.hi], 0.1) : niceExtent(all, 0.06);
  const beyond = (v: number) => (cut ? (v < lo ? -1 : v > hi ? 1 : 0) : 0);
  const lastYear = years[years.length - 1];
  const tag = (yr: number) => (yr === lastYear ? '' : `（${tickLabels?.[yr] ?? yr}）`); // 末年缺数据时，注明标签是哪一年的数值
  return (
    <Canvas label={label}
      note={(focus || area || lo > 0 || hi < 0) && (
        <span className="legend">
          {area && <><i className="lg-band" />{area.name}</>}
          {focus && (
            <span>{cut ? `${cut.outside.join('、')} 超出图的范围，以箭头标出` : `${focus.outside.join('、')} 的数值与其他公司相差很大`}
              {' '}<button type="button" className="rs-ref" onClick={() => setFull(!full)}>{full ? '放大其他公司' : '显示完整范围'}</button></span>
          )}
          {(lo > 0 || hi < 0) && <span className="c-axis-note">{ZERO_NOTE}</span>}
        </span>
      )}
      draw={(w, tip) => {
        const narrow = w < 520;
        const ends = series.map((s, i) => {
          const last = [...s.points].reverse().find((p) => isNum(p.value));
          return last ? { i, s, v: last.value as number, yr: last.year, ly: 0 } : null;
        }).filter(Boolean) as Array<{ i: number; s: LineSeries; v: number; yr: number; ly: number }>;
        const numW = Math.max(...ends.map((e) => textW(`${fmtNum(e.v)}${unit}`, 16)));
        const maxName = narrow ? 92 : 128;
        const nameW = Math.max(...ends.map((e) => Math.min(maxName, textW(e.s.name, 12.5)) + textW(tag(e.yr), 12.5)));
        const pad = narrow ? Math.max(numW, nameW) + 14 : numW + nameW + 24;
        const gap = narrow ? 34 : 21;
        const H = Math.max(narrow ? 230 : 260, ends.length * gap + 70);
        // 超出范围的点按上下两侧排行，每家一行，给标注留出高度
        const sideRow = (side: number) => series.filter((s) => s.points.some((p) => isNum(p.value) && beyond(p.value) === side));
        const above = sideRow(1);
        const below = sideRow(-1);
        const top = 28 + above.length * 14;
        const axis = H - 34;
        const bottom = axis - 16 - Math.max(0, below.length - 1) * 14;
        const left = 20;
        const right = w - pad - 6;
        const slot = years.length > 1 ? (right - left) / (years.length - 1) : right - left;
        const x = (yr: number) => (years.length === 1 ? (left + right) / 2 : left + years.indexOf(yr) * slot);
        const y = (v: number) => bottom - ((Math.min(Math.max(v, lo), hi) - lo) / (hi - lo)) * (bottom - top);
        const many = above.length + below.length > 1;
        const farText = (s: LineSeries, v: number) => `${beyond(v) < 0 ? '↓' : '↑'} ${many ? `${s.name} ` : ''}${fmtNum(v, Math.abs(v) < 100 ? 1 : 0)}`;
        const farFits = series.every((s) => s.points.every((p) => !isNum(p.value) || !beyond(p.value) || textW(farText(s, p.value), 11) + 2 <= slot));
        ends.forEach((e) => { e.ly = y(e.v); });
        ends.sort((a, b) => a.ly - b.ly);
        for (let k = 1; k < ends.length; k++) ends[k].ly = Math.max(ends[k].ly, ends[k - 1].ly + gap);
        const over = ends.length ? ends[ends.length - 1].ly - (axis - (narrow ? 18 : 6)) : 0;
        if (over > 0) for (let k = ends.length - 1; k >= 0; k--) ends[k].ly = Math.min(ends[k].ly, (k === ends.length - 1 ? axis - (narrow ? 18 : 6) : ends[k + 1].ly - gap));
        const ap = area?.points || [];
        return {
          h: H,
          body: (
            <>
              {ap.length > 1 && <path className="c-mid" d={`M${ap.map((p) => `${x(p.year)},${y(p.hi)}`).join('L')}L${[...ap].reverse().map((p) => `${x(p.year)},${y(p.lo)}`).join('L')}Z`} />}
              {refLine && <><line x1={2} x2={right + 6} y1={y(refLine.value)} y2={y(refLine.value)} className="c-ref" /><text x={2} y={y(refLine.value) - 6} className="c-note halo-t">{refLine.label}</text></>}
              <Rails x1={2} x2={right + 12} y={axis} />
              {(mark?.years || []).filter((yr) => years.includes(yr)).map((yr, k) => (
                <g key={yr}><line x1={x(yr)} x2={x(yr)} y1={top - 4} y2={axis} className="c-hair" />
                  {k === 0 && mark?.label && <text x={x(yr)} y={top - 10} className="c-mark-t" textAnchor="middle">{mark.label}</text>}</g>
              ))}
              {series.map((s, i) => {
                const segs: string[] = [];
                let cur: string[] = [];
                for (const p of s.points) {
                  if (isNum(p.value) && !beyond(p.value)) cur.push(`${x(p.year)},${y(p.value)}`);
                  else if (cur.length) { segs.push(cur.join(' ')); cur = []; }
                }
                if (cur.length) segs.push(cur.join(' '));
                const e = ends.find((q) => q.s === s);
                return (
                  <g key={s.key} className={`c-s${(i % 5) + 1}${s.highlight ? ' c-s-hi' : ''}`}>
                    {segs.map((sg) => (sg.includes(' ') ? <polyline key={sg} points={sg} className="c-mline" />
                      : <circle key={sg} cx={sg.split(',')[0]} cy={sg.split(',')[1]} r={3} className="c-mdot" />))}
                    {cut && s.points.slice(1).map((p, k) => {
                      // 一端在范围内、一端超出：虚线画到边界为止
                      const a = s.points[k];
                      if (!isNum(a.value) || !isNum(p.value) || Boolean(beyond(a.value)) === Boolean(beyond(p.value))) return null;
                      const [near, far] = beyond(a.value) ? [p, a] : [a, p];
                      const edge = beyond(far.value as number) < 0 ? lo : hi;
                      const f = (edge - (near.value as number)) / ((far.value as number) - (near.value as number));
                      return <line key={`far${p.year}`} x1={x(near.year)} y1={y(near.value as number)} x2={x(near.year) + (x(far.year) - x(near.year)) * f} y2={y(edge)} className="c-mline" style={{ strokeDasharray: '2 4' }} />;
                    })}
                    {cut && s.points.map((p) => {
                      const side = isNum(p.value) ? beyond(p.value) : 0;
                      if (!side || p.year === lastYear) return null; // 末年的数值已写在右侧标签
                      const text = farFits ? farText(s, p.value as number) : side < 0 ? '↓' : '↑';
                      const half = textW(text, 12) / 2;
                      return <text key={`t${p.year}`} x={Math.max(x(p.year), half + 2)} y={side < 0 ? bottom + 13 + below.indexOf(s) * 14 : top - 5 - above.indexOf(s) * 14} className="c-note" textAnchor="middle">{text}</text>;
                    })}
                    {e && !beyond(e.v) && <circle cx={x(e.yr)} cy={y(e.v)} r={4.5} className="c-mdot" />}
                    {e && !beyond(e.v) && Math.abs(e.ly - y(e.v)) > 5 && <line x1={x(e.yr) + 5} y1={y(e.v)} x2={right + 10} y2={e.ly} className="c-hair" />}
                  </g>
                );
              })}
              {ends.map((e) => (
                <g key={e.s.key} className={`c-s${(e.i % 5) + 1}`}>
                  <text x={right + 14} y={e.ly + 5} className="c-big ser">{fmtNum(e.v)}{unit}</text>
                  <text x={narrow ? right + 14 : right + 22 + numW} y={e.ly + (narrow ? 19 : 5)} className="c-note">
                    <title>{e.s.name}</title>{textW(e.s.name, 12.5) > maxName + 2 ? wrap(e.s.name, maxName - 8, 12.5, 1)[0] : e.s.name}{tag(e.yr)}
                  </text>
                </g>
              ))}
              {years.map((yr, i) => {
                const name = tickLabels?.[yr] ?? String(yr);
                const rows = series.map((s, k) => ({ s, k, v: s.points.find((p) => p.year === yr)?.value }));
                const band = ap.find((p) => p.year === yr);
                return (
                  <g key={yr} className="c-col" {...tip(x(yr), top + 4, (
                    <><b>{name}</b>{rows.map((r) => <span key={r.s.key} className={`tip-row c-s${(r.k % 5) + 1}`}><i />{r.s.name}<em>{isNum(r.v) ? `${fmtNum(r.v)}${unit}` : '缺失'}</em></span>)}
                      {band && <span className="tip-row"><i />{area!.name}<em>{fmtNum(band.lo)}–{fmtNum(band.hi)}{unit}</em></span>}</>
                  ))}>
                    <rect x={x(yr) - slot / 2} y={0} width={Math.max(slot, 10)} height={H} fill="transparent" />
                    <line x1={x(yr)} x2={x(yr)} y1={top} y2={axis} className="c-cross" />
                    {showTick(i, years.length, slot) && <text x={x(yr)} y={H - 8} className="c-tick" textAnchor="middle">{name}</text>}
                  </g>
                );
              })}
            </>
          ),
        };
      }} />
  );
}

/* ---------- 与同行的差距：I 的一端是目标公司，另一端是同行中位数 ---------- */

export function GapLetters({ rows, unit = '', label, name, refName = '同行中位数' }: {
  rows: Array<{ year: number; target: number | null; median: number | null }>;
  unit?: string;
  label: string;
  name: string;
  refName?: string;
}) {
  const all = rows.flatMap((r) => [r.target, r.median]).filter(isNum) as number[];
  if (!all.length) return <div className="empty-chart">所选年份均无可用数据</div>;
  const [lo, hi] = niceExtent(all, 0);
  const lastYear = [...rows].reverse().find((r) => isNum(r.target) && isNum(r.median))?.year;
  return (
    <Canvas label={label} note={<span className="legend">大字：{name}　小字：{refName}{unit && `　单位：${unit}`}</span>}
      draw={(w, tip) => {
        const slot = w / rows.length;
        const top = 34;
        const bottom = 206;
        const y = (v: number) => bottom - ((v - lo) / (hi - lo || 1)) * (bottom - top);
        const H = 284;
        return {
          h: H,
          body: (
            <>
              <Rails x1={2} x2={w - 2} y={236} />
              {rows.map((r, i) => {
                const cx = slot * i + slot / 2;
                const now = r.year === lastYear;
                const { target: t, median: m } = r;
                const both = isNum(t) && isNum(m);
                const up = both ? t >= m : true;
                return (
                  <g key={r.year} {...tip(cx, isNum(t) ? Math.min(y(t), isNum(m) ? y(m) : 999) - 26 : 60, (
                    <><b>{r.year}</b><span className="tip-row"><i />{name}<em>{isNum(t) ? `${fmtNum(t)}${unit}` : '缺失'}</em></span>
                      <span className="tip-row"><i />{refName}<em>{isNum(m) ? `${fmtNum(m)}${unit}` : '缺失'}</em></span></>
                  ))}>
                    <rect x={cx - slot / 2} y={0} width={slot} height={H} fill="transparent" />
                    {both && <LetterI x={cx} y1={y(Math.max(t, m))} y2={Math.max(y(Math.min(t, m)), y(Math.max(t, m)) + 4)} w={18} className={now ? 'c-i' : 'c-i ink'} />}
                    {isNum(t) && !both && <circle cx={cx} cy={y(t)} r={4.5} className="c-pt" />}
                    {isNum(t) && <text x={cx} y={up ? y(t) - 9 : y(t) + 20} className={`c-big${now ? ' hi' : ''}`} textAnchor="middle">{fmtNum(t)}</text>}
                    {isNum(m) && <text x={cx} y={up ? y(m) + 18 : y(m) - 8} className="c-num dim" textAnchor="middle">{fmtNum(m)}</text>}
                    {!isNum(t) && <text x={cx} y={224} className="c-note" textAnchor="middle">缺失</text>}
                    <text x={cx} y={260} className="c-tick" textAnchor="middle">{r.year}</text>
                    {both && <text x={cx} y={278} className={`c-note${now ? ' hi' : ''}`} textAnchor="middle">{fmtSigned(t - m)}</text>}
                  </g>
                );
              })}
            </>
          ),
        };
      }} />
  );
}

/* ---------- 竖条：一定包含 0，缺失写“缺失” ---------- */

export function PairedBars({ categories, series, unit = '', label, mark, markLabel }: {
  categories: string[];
  series: Array<{ name: string; values: Array<number | null> }>;
  unit?: string;
  label: string;
  /** 需要标注的类别（例如背离年份）。 */
  mark?: Set<string>;
  markLabel?: string;
}) {
  const all = series.flatMap((s) => s.values).filter(isNum) as number[];
  if (!all.length) return <div className="empty-chart">没有可用数据</div>;
  const lo = Math.min(0, ...all);
  const hi = Math.max(0, ...all);
  const single = series.length === 1;
  const digits = all.every(Number.isInteger) && all.every((v) => Math.abs(v) < 1000) ? 0 : 2; // 家数等计数不带小数
  return (
    <Canvas label={label}
      note={!single && (
        <span className="legend">{series.map((s, i) => <span key={s.name} className="legend"><i className={i ? 'lg-box' : 'lg-fill'} />{s.name}</span>)}</span>
      )}
      draw={(w, tip) => {
        const slot = w / categories.length;
        const bw = Math.min(56, (slot * 0.78) / series.length);
        const wide = Math.max(...all.map((v) => textW(`${fmtNum(v, digits)}${single ? unit : ''}`, single ? 17 : 14)));
        const direct = wide <= (single ? slot - 4 : bw - 2);
        const top = mark?.size && markLabel ? 48 : 30;
        const bottom = 206 - (lo < 0 ? 20 : 0);
        const y = (v: number) => bottom - ((v - lo) / (hi - lo || 1)) * (bottom - top);
        const H = 262;
        const sub = direct ? [] : ticks(lo, hi, 3);
        return {
          h: H,
          body: (
            <>
              {sub.filter((t) => t !== 0).map((t) => (
                <g key={t}><line x1={0} x2={w} y1={y(t)} y2={y(t)} className="c-grid" /><text x={0} y={y(t) - 4} className="c-note">{fmtNum(t, tickDigits(lo, hi))}{unit}</text></g>
              ))}
              {categories.map((c, ci) => {
                const cx = slot * ci + slot / 2;
                const x0 = cx - (bw * series.length) / 2;
                const on = Boolean(mark?.has(c));
                const peak = Math.min(...series.map((s) => (isNum(s.values[ci]) ? y(Math.max(0, s.values[ci] as number)) : y(0))));
                return (
                  <g key={c} {...tip(cx, peak - 10, (
                    <><b>{c}</b>{series.map((s) => <span key={s.name} className="tip-row"><i />{s.name}<em>{isNum(s.values[ci]) ? `${fmtNum(s.values[ci] as number, digits)}${unit}` : '缺失'}</em></span>)}</>
                  ))}>
                    <rect x={cx - slot / 2} y={0} width={slot} height={H} fill="transparent" />
                    {on && markLabel && <text x={cx} y={peak - 26} className="c-mark-t" textAnchor="middle">{markLabel}</text>}
                    {series.map((s, si) => {
                      const v = s.values[ci];
                      const bx = x0 + bw * si;
                      if (!isNum(v)) return <text key={s.name} x={bx + bw / 2} y={y(0) - 8} className="c-note" textAnchor="middle">缺失</text>;
                      const y1 = y(Math.max(0, v));
                      const y2 = Math.max(y(Math.min(0, v)), y1 + 1.5);
                      const cls = single ? (on || !mark?.size ? 'c-plus' : 'c-total') : si ? 'c-open' : 'c-plus';
                      return (
                        <g key={s.name}>
                          <rect x={bx + 1.5} y={y1} width={bw - 3} height={y2 - y1} className={cls} />
                          {direct && <text x={bx + bw / 2} y={v >= 0 ? y1 - 8 : y2 + 17} className={single ? 'c-big' : 'c-num'} textAnchor="middle">{fmtNum(v, digits)}{single ? unit : ''}</text>}
                        </g>
                      );
                    })}
                    <AxisLabel x={cx} y={H - 26} text={c} width={slot - 4} />
                  </g>
                );
              })}
              <Rails x1={2} x2={w - 2} y={y(0) + 1} gap={4} />
            </>
          ),
        };
      }} />
  );
}

/* ---------- 象限散点 ---------- */

export interface ScatterPoint {
  code: string;
  name: string;
  x: number;
  y: number;
  highlight?: boolean;
}

function quartiles(vs: number[]): [number, number] {
  const s = [...vs].sort((a, b) => a - b);
  const q = (p: number) => {
    const i = (s.length - 1) * p;
    const lo = Math.floor(i);
    return s[lo] + (s[Math.min(lo + 1, s.length - 1)] - s[lo]) * (i - lo);
  };
  return [q(0.25), q(0.75)];
}

/** 以两个中位数为界分四个象限，I 是目标公司。不画拟合线，不写相关或因果；离群点贴边并注明家数。 */
export function Scatter({ points, xMedian, yMedian, xLabel, yLabel, xUnit = '', yUnit = '', label }: {
  points: ScatterPoint[];
  xMedian?: number | null;
  yMedian?: number | null;
  xLabel: string;
  yLabel: string;
  xUnit?: string;
  yUnit?: string;
  label: string;
}) {
  if (points.length < 2) return null;
  const fence = (vs: number[]): [number, number] => {
    const [a, b] = quartiles(vs);
    const iqr = b - a;
    return iqr > 0 ? [a - 3 * iqr, b + 3 * iqr] : [-Infinity, Infinity];
  };
  const [fxl, fxh] = fence(points.map((p) => p.x));
  const [fyl, fyh] = fence(points.map((p) => p.y));
  const core = points.filter((p) => (p.x >= fxl && p.x <= fxh && p.y >= fyl && p.y <= fyh) || p.highlight);
  const base = core.length >= 2 ? core : points;
  const [xlo, xhi] = niceExtent(base.map((p) => p.x));
  const [ylo, yhi] = niceExtent(base.map((p) => p.y));
  const outside = points.filter((p) => p.x < xlo || p.x > xhi || p.y < ylo || p.y > yhi).length;
  const target = points.find((p) => p.highlight);
  const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);
  return (
    <Canvas label={label}
      note={<span className="legend">
        {target && <><svg width="9" height="14" aria-hidden><LetterI x={4.5} y1={1} y2={13} w={8} /></svg>{target.name}</>}
        <i className="lg-dot" />其他公司　细线：两个指标的中位数{outside > 0 && `　另有 ${outside} 家数值极端，贴在边缘`}
      </span>}
      draw={(w, tip) => {
        const H = Math.min(400, Math.max(300, w * 0.55));
        const L = 40;
        const R = w - 10;
        const T = 30;
        const B = H - 46;
        const sx = (v: number) => L + ((clamp(v, xlo, xhi) - xlo) / (xhi - xlo)) * (R - L);
        const sy = (v: number) => B - ((clamp(v, ylo, yhi) - ylo) / (yhi - ylo)) * (B - T);
        const info = (p: ScatterPoint) => <><b>{p.name}</b><span className="tip-row"><i />{xLabel}<em>{fmtNum(p.x)}{xUnit}</em></span><span className="tip-row"><i />{yLabel}<em>{fmtNum(p.y)}{yUnit}</em></span></>;
        const flip = target && sx(target.x) > R - textW(target.name, 14) - 20;
        return {
          h: H,
          body: (
            <>
              {ticks(ylo, yhi, 4).map((t) => <text key={`y${t}`} x={L - 10} y={sy(t) + 4} className="c-tick" textAnchor="end">{fmtNum(t, tickDigits(ylo, yhi))}</text>)}
              {ticks(xlo, xhi, w < 460 ? 3 : 5).map((t) => <text key={`x${t}`} x={sx(t)} y={B + 25} className="c-tick" textAnchor="middle">{fmtNum(t, tickDigits(xlo, xhi))}</text>)}
              <Rails x1={L} x2={R} y={B + 4} />
              {isNum(xMedian) && <line x1={sx(xMedian)} x2={sx(xMedian)} y1={T} y2={B + 4} className="c-hair" />}
              {isNum(yMedian) && <line x1={L} x2={R} y1={sy(yMedian)} y2={sy(yMedian)} className="c-hair" />}
              <text x={0} y={14} className="c-note">↑ {yLabel}{yUnit && `（${yUnit}）`}</text>
              <text x={R} y={H - 4} className="c-note" textAnchor="end">{xLabel}{xUnit && `（${xUnit}）`} →</text>
              {points.filter((p) => !p.highlight).map((p) => (
                <g key={p.code} className="c-hit" {...tip(sx(p.x), sy(p.y) - 10, info(p))}>
                  <circle cx={sx(p.x)} cy={sy(p.y)} r={11} fill="transparent" />
                  <circle cx={sx(p.x)} cy={sy(p.y)} r={5} className="c-peer" />
                </g>
              ))}
              {target && (
                <g className="c-hit" {...tip(sx(target.x), sy(target.y) - 18, info(target))}>
                  <LetterI x={sx(target.x)} y1={sy(target.y) - 14} y2={sy(target.y) + 14} w={14} className="c-i halo" />
                  <LetterI x={sx(target.x)} y1={sy(target.y) - 14} y2={sy(target.y) + 14} w={14} />
                  <text x={sx(target.x) + (flip ? -13 : 13)} y={sy(target.y) + 5} className="c-mark-t halo-t" textAnchor={flip ? 'end' : 'start'}>{target.name}</text>
                </g>
              )}
            </>
          ),
        };
      }} />
  );
}
