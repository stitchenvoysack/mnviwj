// free signals: https://194-242-56-10.sslip.io/m/gh
/** 多公司走势的纵轴范围：极端值把其余线压扁时，只覆盖主体，并说明哪些公司超出范围。 */
export interface FocusSeries { name: string; values: Array<number | null | undefined> }
export interface AxisFocus { lo: number; hi: number; outside: string[] }

const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const median = (xs: number[]): number => {
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

const FAR = 8; // 距中位数超过 8 倍的典型偏离才算极端
const SQUASH = 3; // 完整范围至少是主体的 3 倍，才值得放大
const MAX_OUTSIDE = 2; // 超出的公司再多，就不是个别极端值

/** 需要放大主体时返回主体的最小、最大值和超出范围的公司；不需要时返回 null。 */
export function axisFocus(series: FocusSeries[]): AxisFocus | null {
  const own = series.map((s) => ({ name: s.name, values: s.values.filter(num) })).filter((s) => s.values.length);
  if (own.length < 3) return null;
  const all = own.flatMap((s) => s.values);
  const mid = median(all);
  const typical = median(all.map((v) => Math.abs(v - mid)));
  if (!(typical > 0)) return null;
  const far = (v: number) => Math.abs(v - mid) > FAR * typical;
  const outside = own.filter((s) => s.values.some(far));
  if (!outside.length || outside.length > MAX_OUTSIDE || own.length - outside.length < 2) return null;
  const body = all.filter((v) => !far(v));
  const lo = Math.min(...body);
  const hi = Math.max(...body);
  if (Math.max(...all) - Math.min(...all) < SQUASH * (hi - lo)) return null;
  return { lo, hi, outside: outside.map((s) => s.name) };
}
