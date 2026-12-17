// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import { fmtDelta, fmtValue } from './format.ts';

interface Row { name: string; value: number | null }

/** 多家公司同一年同一指标的一句话：点名最高者（并列时全部点名），全部相同时不制造高低之分。 */
export function compareSentence(rows: Row[], unit: string, opts: { lowerBetter?: boolean } = {}): string | null {
  const have = rows.filter((r): r is { name: string; value: number } => r.value != null).sort((a, b) => b.value - a.value);
  if (have.length < 2) return null;
  const hi = have[0];
  const lo = have[have.length - 1];
  const names = (list: Row[]) => list.map((r) => r.name).join('、');
  if (hi.value === lo.value) return `${names(have)}相同（${fmtValue(hi.value, unit)}）`;
  const top = have.filter((r) => r.value === hi.value);
  const bottom = have.filter((r) => r.value === lo.value);
  const gap = fmtDelta(hi.value - lo.value, unit).replace(/^[+−-]/, '');
  return `${names(top)}${top.length > 1 ? '并列' : ''}最高（${fmtValue(hi.value, unit)}），比${names(bottom)}高 ${gap}`
    + (opts.lowerBetter ? `（越低越好，${names(bottom)}更优）` : '');
}
