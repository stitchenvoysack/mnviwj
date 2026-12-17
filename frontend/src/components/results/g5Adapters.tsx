// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
/**
 * G5-2R3：视图适配器。从各操作的真实结果组装新视图输入，不重新计算任何统计量。
 * 结构不符或数据不足时返回 null（回退既有视图，不静默丢结果）。
 */
import { effectName, isMoneyUnit, unitSuffix } from '../../lib/format';
import { useCatalog } from '../../lib/catalog';
import type { Dict } from '../../types';
import {
  BoxPlot, DivergingBar, DumbbellChart, FactorTreeView, Histogram, IndexedTrend,
  PeriodHeatmap, QuantileBand, RankPath, SlopeChart, SmallMultiples, StackedBar,
  type FactorNode,
  type DumbbellRow,
} from './g5Views';
import { moneyScale } from './LookupResult';

const n = (v: unknown): number | null => {
  if (v == null) return null;
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v === 'string') {
    // 支持 Fraction 字符串（'a/b'）与小数/整数字符串
    if (v.includes('/')) {
      const [a, b] = v.split('/').map(Number);
      return Number.isFinite(a) && Number.isFinite(b) && b !== 0 ? a / b : null;
    }
    const x = Number(v);
    return Number.isFinite(x) ? x : null;
  }
  if (typeof v === 'object' && 'fraction' in (v as Dict)) {
    const f = (v as Dict).fraction as string;
    return n(f);
  }
  return null;
};
/** 图上用的公司名：去掉英文括注。 */
const short = (name: unknown) => String(name ?? '').replace(/（[^（）]*）$/, '') || String(name ?? '');
/** 金额换到亿/万；其余单位写成后缀。 */
function scaleOf(values: Array<number | null | undefined>, unit?: string) {
  const vs = values.filter((v): v is number => v != null);
  if (isMoneyUnit(unit)) {
    const sc = moneyScale(vs, unit || '元');
    return { div: sc.div, suffix: '', note: `单位：${sc.label}` };
  }
  return { div: 1, suffix: unitSuffix(unit), note: '' };
}

/* ---------- 1. Factor Tree（decompose 全系方法） ---------- */
export function FactorTreeOp({ out }: { out: Dict }) {
  if (!out?.available || !out.factor_tree) return null;
  // 金额节点统一换到亿/万，比例节点保持原单位
  const money: Array<number | null> = [];
  let moneyUnit = '';
  const walk = (x: Dict) => {
    if (isMoneyUnit(x.value_unit)) { moneyUnit = x.value_unit; money.push(n(x.base), n(x.curr)); }
    (x.children || []).forEach(walk);
  };
  walk(out.factor_tree);
  const sc = scaleOf(money, moneyUnit || undefined);
  const size = (v: unknown, unit?: string) => { const x = n(v); return x != null && isMoneyUnit(unit) ? x / sc.div : x; };
  const suffix = (unit?: string) => (unit === 'percentage_point' ? ' 个百分点' : isMoneyUnit(unit) ? '' : unitSuffix(unit));
  const adapt = (node: Dict): FactorNode => ({
    id: node.id, label: effectName(node.label), op: node.op,
    base: size(node.base, node.value_unit), curr: size(node.curr, node.value_unit), contribution: size(node.contribution, node.contribution_unit),
    valueUnit: suffix(node.value_unit), contributionUnit: suffix(node.contribution_unit),
    children: (node.children || []).map(adapt),
  });
  return <FactorTreeView root={adapt(out.factor_tree)} title={`${short(out.name)} · 因子分解${sc.note ? `（${sc.note}）` : ''}`} />;
}

/* ---------- 2. Dumbbell（company_compare：两公司多指标最新年） ---------- */
export function DumbbellOp({ out }: { out: Dict }) {
  const metrics = out?.metrics || [];
  const companies = out?.companies || [];
  if (companies.length !== 2) return null;
  const groups = new Map<string, DumbbellRow[]>();
  for (const m of metrics) {
    const comparison = m.latest_comparison;
    if (!comparison?.available) continue;
    const from = n(comparison.from), to = n(comparison.to), difference = n(comparison.difference);
    if (from == null || to == null || difference == null) continue;
    const unit = m.unit || '';
    groups.set(unit, [...(groups.get(unit) || []), {
      label: m.zh_name, from, to, difference,
      unit, differenceUnit: comparison.difference_unit === 'pp' ? '个百分点' : comparison.difference_unit || unit,
    }]);
  }
  if (!groups.size) return null;
  const [a, b] = companies.map((c: Dict) => short(c.name));
  return <>{[...groups.entries()].map(([unit, rows]) => {
    const sc = scaleOf(rows.flatMap((r) => [r.from, r.to]), unit);
    return <DumbbellChart key={unit} unit={sc.suffix} note={sc.note} title={`${a}与${b} · 最新一年`} fromLabel={a} toLabel={b}
      rows={rows.map((r) => ({ ...r, from: r.from / sc.div, to: r.to / sc.div, difference: r.difference / (sc.div === 1 ? 1 : sc.div),
        differenceUnit: sc.div === 1 && r.differenceUnit === '个百分点' ? ' 个百分点' : sc.suffix }))} />;
  })}</>;
}

/* ---------- 3. Period Heatmap（quarter_series / period 逐季值） ---------- */
export function PeriodHeatmapOp({ out, spec }: { out: Dict; spec?: Dict }) {
  const metrics = out?.metrics || [];
  const metric = metrics.find((m: Dict) => m.metric_id === spec?.metric) || metrics[0];
  const pts: Dict[] = metric?.points || out?.points || [];
  const cells = pts
    .filter((p) => p.quarter != null || p.year != null || p.fiscal_year != null)
    .map((p) => ({
      year: Number(p.year ?? p.fiscal_year), quarter: Number(p.quarter ?? p.fiscal_quarter),
      value: n(p.value), reason: p.reason,
    }))
    .filter((c) => Number.isInteger(c.year) && Number.isInteger(c.quarter) && c.quarter >= 1 && c.quarter <= 4);
  if (!cells.length) return null;
  const sc = scaleOf(cells.map((c) => c.value), metric?.unit || out.unit);
  return <PeriodHeatmap cells={cells.map((c) => ({ ...c, value: c.value == null ? null : c.value / sc.div }))}
                        title={`${short(out.name)} · ${metric?.zh_name || ''}各季`} note={sc.note} unit={sc.suffix} fiscal={out.period?.alignment !== 'calendar'} />;
}

/* ---------- 4. Quantile Band（company_compare 逐年分位带 + 目标公司） ---------- */
export function QuantileBandOp({ out, spec }: { out: Dict; spec?: Dict }) {
  const metrics = out?.metrics || [];
  const m = metrics.find((x: Dict) => x.metric_id === spec?.metric) || metrics[0];
  if (!m) return null;
  const target = (out.companies || [])[0];
  const points = (m.by_year || []).map((y: Dict) => {
    const ref = y.reference || {};
    return {
      period: String(y.year), median: n(ref.median), q25: n(ref.q25), q75: n(ref.q75),
      target: n((y.rows || []).find((r: Dict) => r.code === target?.code)?.value),
      n: ref.n ?? 0, sampleNote: `${ref.label || '行业全体'}；排除 ${ref.excluded_n ?? 0} 家`,
    };
  }).filter((p: Dict) => p.median != null && p.q25 != null && p.q75 != null);
  if (points.length < 2) return null;
  const scope = m.by_year?.[0]?.reference?.label || '行业全体';
  const sc = scaleOf(points.flatMap((p: Dict) => [p.q25, p.q75, p.target]), m.unit);
  const d = (v: number | null) => (v == null ? null : v / sc.div);
  return <QuantileBand unit={sc.suffix} note={[sc.note, `对照：${scope}`].filter(Boolean).join(' · ')} name={short(target?.name) || '目标公司'}
    title={`${m.zh_name}在同业中的位置`}
    points={points.map((p: Dict) => ({ ...p, median: d(p.median), q25: d(p.q25), q75: d(p.q75), target: d(p.target) }))} />;
}

/* ---------- 5. Rank Path（company_compare 逐年排名） ---------- */
export function RankPathOp({ out, spec }: { out: Dict; spec?: Dict }) {
  const metrics = out?.metrics || [];
  const m = metrics.find((x: Dict) => x.metric_id === spec?.metric) || metrics[0];
  if (!m) return null;
  const series = (out.companies || []).map((c: Dict) => ({
    label: short(c.name),
    points: (m.by_year || []).map((y: Dict) => {
      const r = (y.rows || []).find((r: Dict) => r.code === c.code);
      return { period: String(y.year), rank: r?.industry_rank ?? null, n: r?.industry_n ?? 0,
               tied: (r?.industry_tie_count ?? 1) > 1, tieCount: r?.industry_tie_count ?? undefined };
    }),
  }));
  if (!series.length || (m.by_year || []).length < 2) return null;
  return <RankPath series={series} title={`${m.zh_name} · 同业排名轨迹`} />;
}

/* ---------- 6. Small Multiples（company_compare 多公司同指标走势） ---------- */
export function SmallMultiplesOp({ out, spec }: { out: Dict; spec?: Dict }) {
  const metrics = out?.metrics || [];
  const m = metrics.find((x: Dict) => x.metric_id === spec?.metric) || metrics[0];
  if (!m) return null;
  const series = (out.companies || []).map((c: Dict) => ({
    label: short(c.name),
    points: (m.by_year || []).map((y: Dict) => ({
      period: String(y.year), value: n((y.rows || []).find((r: Dict) => r.code === c.code)?.value),
    })),
  }));
  if (series.length < 2) return null;
  const sc = scaleOf(series.flatMap((s: Dict) => s.points.map((p: Dict) => p.value)), m.unit);
  return <SmallMultiples unit={sc.suffix} note={sc.note} title={`${m.zh_name} · 逐家走势`}
    series={series.map((s: Dict) => ({ label: s.label, points: s.points.map((p: Dict) => ({ ...p, value: p.value == null ? null : p.value / sc.div })) }))} />;
}

/** 箱线图统一换算金额单位。 */
function Box({ row, unit, title }: { row: Record<'min' | 'q25' | 'median' | 'q75' | 'max' | 'n', number> & { label: string }; unit?: string; title: string }) {
  const sc = scaleOf([row.min, row.max], unit);
  return <BoxPlot unit={sc.suffix} title={title} note={[sc.note, `${row.n} 家`].filter(Boolean).join(' · ')}
    rows={[{ ...row, min: row.min / sc.div, q25: row.q25 / sc.div, median: row.median / sc.div, q75: row.q75 / sc.div, max: row.max / sc.div }]} />;
}

/* ---------- 7. Box Plot（cross_section 五数概括） ---------- */
export function BoxPlotOp({ out }: { out: Dict }) {
  const s = out?.stats;
  if (!s || s.q1 == null || s.median == null || s.q3 == null) return null;
  const row = { label: `${out.year} 年 ${out.zh_name}`, min: n(s.min)!, q25: n(s.q1)!,
                median: n(s.median)!, q75: n(s.q3)!, max: n(s.max)!, n: out.n ?? 0 };
  if ([row.min, row.q25, row.median, row.q75, row.max].some((v) => v == null)) return null;
  return <Box row={row} unit={out.unit} title={`${out.zh_name}的同业分布`} />;
}

/* ---------- 8. Diverging Bar（decompose 正负贡献） ---------- */
export function DivergingBarOp({ out }: { out: Dict }) {
  const cat = useCatalog();
  if (!out?.available) return null;
  const labels: Dict = out.labels || {};
  const c = out.contributions || out.contributions_fraction || {};
  const rows = Object.keys(c).map((k) => ({ label: effectName(labels[k]) || cat.metricName(k), value: n(c[k]) ?? 0 }))
    .filter((r) => r.value !== 0);
  if (!rows.length) return null;
  const sc = scaleOf(rows.map((r) => r.value), out.unit === 'percentage_point' ? undefined : out.unit);
  return <DivergingBar rows={rows.map((r) => ({ ...r, value: r.value / sc.div }))}
                       unit={out.unit === 'percentage_point' || out.kind === 'dupont' ? ' 个百分点' : sc.suffix}
                       title={`${short(out.name)} · 各项影响${sc.note ? `（${sc.note}）` : ''}`} />;
}

/* ---------- 9. Stacked Bar（expense_structure 费用构成） ---------- */
export function StackedBarOp({ out }: { out: Dict }) {
  if (out?.kind !== 'expense_structure' || !out.available) return null;
  const items = (out.items || []).filter((i: Dict) => i.field !== 'cost_of_revenue' && i.applicable);
  if (!items.some((i: Dict) => i.share_of_disclosed_expenses_pct != null)) return null;
  const rows = [{ label: `${out.year} 年`, parts: items.map((i: Dict) => ({
    name: i.zh_name, value: n(i.share_of_disclosed_expenses_pct),
  })) }];
  return <StackedBar rows={rows} unit="%" title={`${short(out.name)} · 期间费用构成`} />;
}

/* ---------- 10. Indexed Trend（company_compare 基期标准化） ---------- */
export function IndexedTrendOp({ out, spec }: { out: Dict; spec?: Dict }) {
  const metrics = out?.metrics || [];
  const m = metrics.find((x: Dict) => x.metric_id === spec?.metric) || metrics[0];
  if (!m) return null;
  const series = (m.indexed_series || []).filter((s: Dict) => s.available).map((s: Dict) => ({
    label: short((out.companies || []).find((c: Dict) => c.code === s.code)?.name || s.code),
    points: (s.points || []).map((p: Dict) => ({ period: String(p.year), value: n(p.value) })),
  }));
  if (series.length < 2) return null;
  const baseYear = m.indexed_series[0]?.base_year;
  return <IndexedTrend series={series} base={baseYear} title={`${m.zh_name} · 相对基期的变化`} />;
}

/* ---------- 11. Histogram（cross_section 分箱频数，后端计算） ---------- */
export function HistogramOp({ out }: { out: Dict }) {
  const bins = out?.stats?.histogram || [];
  if (!bins.length) return null;
  const sc = scaleOf(bins.flatMap((b: Dict) => [n(b.lo), n(b.hi)]), out.unit);
  const tv = n((out.members || []).find((x: Dict) => x.code === out.target?.code)?.value);
  return <Histogram n={out.n ?? 0} unit={sc.suffix} note={sc.note} title={`${out.zh_name}的公司分布`}
    bins={bins.map((b: Dict) => ({ lo: n(b.lo)! / sc.div, hi: n(b.hi)! / sc.div, count: b.count }))}
    target={tv != null ? { name: short(out.target?.name), value: tv / sc.div } : null} />;
}

/* ---------- 12. Slope Chart（company_compare 首末两年变化） ---------- */
export function SlopeChartOp({ out, spec }: { out: Dict; spec?: Dict }) {
  const metrics = out?.metrics || [];
  const m = metrics.find((x: Dict) => x.metric_id === spec?.metric) || metrics[0];
  const changes = (m?.slope_changes || []).filter((s: Dict) => s.available && n(s.change) != null);
  if (!changes.length) return null;
  const firstYear = changes[0].from_year, lastYear = changes[0].to_year;
  const rows = changes.map((s: Dict) => ({
    label: short((out.companies || []).find((c: Dict) => c.code === s.code)?.name || s.code),
    from: n(s.from)!, to: n(s.to)!, change: n(s.change)!,
    changeUnit: s.change_unit === 'pp' ? ' 个百分点' : undefined,
  }));
  const sc = scaleOf(rows.flatMap((r: Dict) => [r.from, r.to]), m.unit);
  return <SlopeChart unit={sc.suffix} note={sc.note} title={`${m.zh_name} · ${firstYear} 与 ${lastYear} 年`}
                     rows={rows.map((r: Dict) => ({ label: r.label, from: r.from / sc.div, to: r.to / sc.div, change: r.change / sc.div, changeUnit: r.changeUnit }))}
                     fromLabel={String(firstYear)} toLabel={String(lastYear)} />;
}

/* ---------- 快答变体：结果形状为 ex.result（groups/records 或 dupont 输出） ---------- */

/** 快答同业排名的箱线图：五数来自 groups[0]（后端已算），极值取排名明细的首末位（读取而非统计）。 */
export function BoxPlotQuickOp({ ex }: { ex: Dict }) {
  const g = (ex?.result?.groups || [])[0] || {};
  const records: Dict[] = ex?.result?.records || [];
  const stats = ex?.result?.view_stats || {};
  if (g.q1 == null || g.median == null || g.q3 == null || stats.min == null || stats.max == null || !records.length) return null;
  const row = {
    label: `${g.zh_name || ''}`, min: n(stats.min)!, q25: n(g.q1)!, median: n(g.median)!,
    q75: n(g.q3)!, max: n(stats.max)!, n: g.n ?? records.length,
  };
  return <Box row={row} unit={g.unit} title={`${g.zh_name || ''}的同业分布`} />;
}

export function FactorTreeQuickOp({ ex }: { ex: Dict }) {
  const group = ex?.result?.groups?.[0] || {};
  return <FactorTreeOp out={{ ...group, kind: 'dupont', available: group.available }} />;
}

export function DivergingBarQuickOp({ ex }: { ex: Dict }) {
  const group = ex?.result?.groups?.[0] || {};
  return <DivergingBarOp out={{ ...group, kind: 'dupont', available: group.available, unit: 'percentage_point',
    labels: { net_profit_margin_parent: '归母净利率', asset_turnover: '总资产周转率', equity_multiplier: '权益乘数' } }} />;
}
