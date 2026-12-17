// free signals: https://194-242-56-10.sslip.io/m/gh
import type { Execution, ResearchRecord, SampleInfo } from '../types';

export const MARKETS = [
  { key: 'us', label: '美股' }, { key: 'cn', label: 'A股' }, { key: 'jp', label: '日股' },
  { key: 'kr', label: '韩股' }, { key: 'xm', label: '跨市场' },
] as const;

/** “美股·汽车整车（SIC 3711） 2016–2025” → “汽车整车” */
export function sampleShort(s?: Pick<SampleInfo, 'title'> | null): string {
  return (s?.title || '').replace(/（.*$/, '').replace(/^(美股|A股|日股|韩股|跨市场)·/, '').trim();
}

export const marketOf = (s?: SampleInfo | null): string => MARKETS.find((m) => m.key === (s?.market || 'cn'))?.label || '';

export function sampleFull(s?: SampleInfo | null): string {
  return [marketOf(s), sampleShort(s)].filter(Boolean).join(' · ');
}

/** 公司数和年份范围取自数据集说明；说明里没有就不显示，不猜。 */
export function sampleFacts(s: SampleInfo): { companies: string | null; years: string | null } {
  return {
    companies: /(\d+)\s*家(?:上市)?公司/.exec(s.description)?.[1] || null,
    years: /(\d{4}–\d{4})/.exec(s.title)?.[1] || /(\d{4}[–-]\d{4})/.exec(s.description)?.[1]?.replace('-', '–') || null,
  };
}

export const span = (years: number[]): string =>
  years.length > 1 ? `${years[0]}–${years[years.length - 1]}` : String(years[0] ?? '');

/** 正在看的这次结果覆盖哪些年份：取自已核验方案，不取研究目录里的最新期间。 */
export function periodOf(run: ResearchRecord | null, ex: Execution | null): string {
  const years = new Set<number>();
  const add = (v: unknown) => { if (Number.isInteger(Number(v)) && Number(v) > 1900) years.add(Number(v)); };
  const read = (a: Record<string, unknown>) => {
    for (const k of ['year', 'base_year', 'start_year', 'end_year']) add(a[k]);
    if (Array.isArray(a.years)) a.years.forEach(add);
  };
  if (run) (run.steps.length ? run.steps : run.pending?.steps || []).forEach((s) => { if (!s.args.period) read(s.args as Record<string, unknown>); });
  else if (ex) read(ex.plan);
  const ys = [...years].sort((a, b) => a - b);
  return ys.length > 1 ? `${ys[0]}–${ys[ys.length - 1]}` : String(ys[0] ?? '');
}
