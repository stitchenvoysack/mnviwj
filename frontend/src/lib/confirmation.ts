import { diffText, planRows, formulaList } from './plan.ts';
import type { CatalogApi } from './catalog';
import type { ParseResponse, ResearchRecord } from '../types';

export interface ConfirmationContext {
  question: string;
  sample: string;
  studyId: string | null;
  projectId: string | null;
  parentEntryId: string | null;
}

export function confirmationChanges(a: ConfirmationContext | null, b: ConfirmationContext): string[] {
  if (!a) return ['尚未建立确认上下文'];
  const labels = { question: '问题', sample: '样本', studyId: '研究', projectId: '项目', parentEntryId: '父成果' } as const;
  return (Object.keys(labels) as Array<keyof ConfirmationContext>).filter(key => a[key] !== b[key]).map(key => labels[key]);
}

export function sameConfirmation(a: ConfirmationContext | null, b: ConfirmationContext): boolean {
  return confirmationChanges(a, b).length === 0;
}

export function quarterlyTarget(intent: 'followup' | 'new', follow: { kind: 'quick' | 'research' } | null, researchRun?: string) {
  if (intent === 'new') return { parentRun: undefined, attach: false };
  return { parentRun: follow?.kind === 'research' ? researchRun : undefined, attach: follow?.kind === 'quick' };
}

export function quickConfirmation(parsed: ParseResponse, cat: CatalogApi) {
  const candidate = parsed.candidate;
  return {
    rows: planRows(candidate.plan, cat, candidate.explanation?.field_sources),
    differences: (candidate.diff || []).map(d => diffText(d, cat)),
    formulas: formulaList(candidate.explanation?.formulas, cat),
    warnings: candidate.explanation?.defaults_used || [],
    action: '确认方案，开始计算',
  };
}

function periodText(args: Record<string, any>): string {
  if (args.years?.length) {
    const years = args.years as number[];
    const continuous = years.every((year, i) => i === 0 || year === years[i - 1] + 1);
    return years.length > 1 && continuous ? `${years[0]}–${years.at(-1)} 年` : `${years.join('、')} 年`;
  }
  const period = args.period;
  if (!period) return args.year ? `${args.year} 年` : '';
  const range = period.range || {};
  if (range.type === 'latest') return `最近 ${range.count} 个${period.frequency === 'quarter' ? '季度' : '财年'}`;
  if (range.type === 'span') return `${range.start}–${range.end}`;
  return (range.periods || []).join('、');
}

export function researchConfirmation(record: ResearchRecord, metricName: (id: string) => string = x => x) {
  const pending = record.pending;
  const steps = pending?.steps || [];
  const companies = new Set<string>();
  const metrics = new Set<string>();
  for (const step of steps) {
    const a = step.args as Record<string, any>;
    if (a.company || a.target) companies.add(a.company || a.target);
    for (const code of a.companies || []) companies.add(code);
    if (a.metric) metrics.add(a.metric);
    for (const metric of a.metrics || []) metrics.add(metric);
  }
  const periods = [...new Set(steps.map(s => periodText(s.args as Record<string, any>)).filter(Boolean))].join('；');
  const scope = [
    companies.size ? `对象：${[...companies].join('、')}` : '',
    metrics.size ? `指标：${[...metrics].map(metricName).join('、')}` : '',
    periods ? `期间：${periods}` : '',
  ].filter(Boolean).join(' · ');
  const differences = (record.continuation?.changes || []).filter(x => x.status !== 'kept')
    .map(x => `${x.item}：${x.before} → ${x.after}`);
  const warnings = [...(record.understanding?.defaults_used || []),
    ...record.limitations.filter(x => !x.addressed).map(x => x.text)];
  return {
    scope,
    differences,
    warnings,
    action: pending?.kind === 'plan' ? `确认 ${steps.length} 项分析并开始计算` : `确认追加 ${steps.length} 项分析`,
  };
}
