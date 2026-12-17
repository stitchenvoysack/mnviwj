// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import type { CatalogApi } from './catalog';
import { EVENT_ZH, OP_ZH, fmtThreshold, isMoneyUnit, unitSuffix } from './format.ts';
import type { Dict } from '../types';

export interface PlanRow {
  label: string;
  value: string;
  source?: string; // explicit | default | inherited
}

const SUMMARY_ZH: Record<string, string> = {
  event_rate: '比较两组发生该变化的公司占比',
  mean_diff: '比较两组的平均变化幅度',
  list: '列出名单',
};

function src(fieldSources: Record<string, string> | undefined, ...keys: string[]): string | undefined {
  if (!fieldSources) return undefined;
  for (const k of keys) if (fieldSources[k]) return fieldSources[k];
  return undefined;
}

function condText(c: Dict, cat: CatalogApi): string {
  const m = cat.metric(c.metric);
  const th = c.threshold ?? c.threshold_pp;
  return `${m.zh_name} ${OP_ZH[c.op] || c.op} ${isMoneyUnit(m.unit) ? fmtThreshold(Number(th), m.unit) : `${th}${unitSuffix(m.unit)}`}`;
}

/** Turn a validated plan into human-readable rows tagged with where each value came from. */
export function planRows(plan: Dict | null | undefined, cat: CatalogApi, fs?: Record<string, string>): PlanRow[] {
  if (!plan) return [];
  const rows: PlanRow[] = [];
  const task = plan.task;
  const industry = { label: '比较范围', value: `${plan.industry || '—'}`, source: src(fs, 'industry') };

  if (task === 'compare') {
    const gb = plan.group_by || {};
    const out = plan.outcome || {};
    const gm = cat.metric(gb.metric);
    const om = cat.metric(out.metric);
    const nextYear = Number(plan.year) + Number(out.horizon || 1);
    rows.push({ label: '基准年', value: `${plan.year} 年`, source: src(fs, 'year') });
    rows.push(industry);
    rows.push({ label: '分组依据', value: gm.zh_name, source: src(fs, 'group_by.metric') });
    rows.push({
      label: '观察组条件',
      value: `${gm.zh_name} ${OP_ZH[gb.op] || gb.op} ${gb.threshold_pp}${unitSuffix(gm.unit)}（其余公司为对照组）`,
      source: src(fs, 'group_by.threshold_pp', 'group_by.op'),
    });
    rows.push({
      label: '看什么结果',
      value: `${nextYear} 年${om.zh_name}是否${EVENT_ZH[out.event] || out.event}`,
      source: src(fs, 'outcome.metric', 'outcome.event'),
    });
    rows.push({ label: '统计方式', value: SUMMARY_ZH[plan.summary] || plan.summary, source: src(fs, 'summary') });
    if (plan.exclude_codes?.length)
      rows.push({ label: '剔除公司', value: plan.exclude_codes.map((c: string) => cat.companyLabel(c)).join('、') });
  } else if (task === 'peer_compare') {
    const m = cat.metric(plan.metric);
    rows.push({ label: '目标公司', value: cat.companyLabel(plan.company_code), source: src(fs, 'company_code') });
    rows.push({ label: '年份', value: `${plan.year} 年`, source: src(fs, 'year') });
    rows.push(industry);
    rows.push({ label: '比较指标', value: m.zh_name, source: src(fs, 'metric') });
    const orderSrc = src(fs, 'order');
    const isDefaultOrder = orderSrc === 'task_default' || orderSrc === 'default';
    rows.push({
      label: '排名方向',
      value:
        plan.order === 'asc'
          ? isDefaultOrder
            ? '按默认规则从低到高（数值越小排名越前）'
            : '从低到高（数值越小排名越前）'
          : isDefaultOrder
            ? '按默认规则从高到低（数值越大排名越前）'
            : '从高到低（数值越大排名越前）',
      source: orderSrc,
    });
  } else if (task === 'screen') {
    rows.push({ label: '年份', value: `${plan.year} 年`, source: src(fs, 'year') });
    rows.push(industry);
    (plan.conditions || []).forEach((c: Dict, i: number) =>
      rows.push({
        label: `条件 ${i + 1}`,
        value: condText(c, cat),
        source: src(fs, `conditions[${i}].threshold`, `conditions[${i}].metric`),
      }),
    );
    if (plan.sort_by?.metric)
      rows.push({
        label: '结果排序',
        value: `按${cat.metricName(plan.sort_by.metric)}${plan.sort_by.order === 'asc' ? '从低到高' : '从高到低'}`,
        source: src(fs, 'sort_by'),
      });
    if (plan.top_n) rows.push({ label: '只取前', value: `${plan.top_n} 家`, source: src(fs, 'top_n') });
  } else if (task === 'dupont') {
    const order = (plan.chain_order || []) as string[];
    rows.push({ label: '目标公司', value: cat.companyLabel(plan.company_code), source: src(fs, 'company_code') });
    rows.push({
      label: '对比年份',
      value: `${plan.base_year ?? Number(plan.year) - 1} 年 → ${plan.year} 年`,
      source: src(fs, 'base_year', 'year'),
    });
    rows.push({
      label: '拆解顺序',
      value: order.map((f) => cat.metricName(f)).join(' → ') || '默认',
      source: src(fs, 'chain_order'),
    });
  } else if (task === 'company_lookup') {
    const yrs = (plan.years || [plan.year]) as number[];
    const codes = (plan.company_codes || []) as string[];
    if (codes.length > 1) {
      rows.push({ label: '对比公司', value: codes.map((c) => cat.companyLabel(c)).join('、'), source: src(fs, 'company_codes', 'company_code') });
    } else {
      rows.push({ label: '目标公司', value: cat.companyLabel(plan.company_code), source: src(fs, 'company_code') });
    }
    rows.push({
      label: '年份',
      value: yrs.length > 1 ? `${yrs[0]}–${yrs[yrs.length - 1]} 年` : `${yrs[0]} 年`,
      source: src(fs, 'years', 'year'),
    });
    rows.push({
      label: '查询指标',
      value: ((plan.metrics || []) as string[]).map((m) => cat.metricName(m)).join('、'),
      source: src(fs, 'metrics'),
    });
  } else {
    rows.push({ label: '任务', value: String(task) });
  }
  return rows;
}

const FIELD_ZH: Record<string, string> = {
  year: '年份',
  base_year: '起始年',
  industry: '行业',
  company_code: '公司',
  company_codes: '对比公司',
  metric: '指标',
  metrics: '指标',
  years: '年份',
  order: '排序方向',
  chain_order: '拆解顺序',
  conditions: '筛选条件',
  sort_by: '排序',
  top_n: '数量上限',
  'group_by.threshold_pp': '分组门槛',
  'group_by.op': '比较方式',
  'group_by.metric': '分组指标',
  'outcome.metric': '结果指标',
  'outcome.event': '结果方向',
  summary: '统计方式',
  method: '检验方法',
  n_permutations: '置换次数',
  perm_algorithm: '置换算法',
  permutation_seed: '随机种子',
  threshold: '门槛',
  threshold_pp: '门槛',
  op: '比较方式',
  event: '结果方向',
  group_by: '分组方式',
  outcome: '结果口径',
  thresholds: '门槛',
  sample: '数据集',
  task: '分析类型',
};

/** 设置值里的内部枚举 → 中文 */
const VALUE_ZH: Record<string, string> = {
  desc: '从高到低',
  asc: '从低到高',
  event_rate: '发生比例',
  mean_diff: '均值差',
  median_diff: '中位数差',
  perm_mean_diff_v1: '置换检验（均值差）',
  permutation_mean_diff: '置换检验（均值差）',
  fisher_exact: 'Fisher 精确检验',
  true: '是',
  false: '否',
};

function fieldLabel(field: string): string {
  if (FIELD_ZH[field]) return FIELD_ZH[field];
  const last = field.split('.').pop() || field;
  return FIELD_ZH[last] || (/^[a-z_.0-9]+$/.test(field) ? '其他设置' : field);
}

export function diffText(d: { field: string; old: unknown; new: unknown }, cat: CatalogApi): { field: string; from: string; to: string } {
  const cond = (c: Dict): string => {
    const m = cat.metric(c.metric);
    const v = c.threshold ?? c.threshold_pp;
    const unit = c.threshold_pp !== undefined ? ' 个百分点' : m.unit === '%' ? '%' : '';
    return [m.zh_name, OP_ZH[c.op] || c.op, v === undefined ? '' : isMoneyUnit(m.unit) ? fmtThreshold(Number(v), m.unit) : `${v}${unit}`].filter(Boolean).join(' ');
  };
  const fmt = (v: unknown, key = d.field): string => {
    if (v === null || v === undefined || v === '') return '—';
    if (typeof v === 'string' && /^[\[{]/.test(v.trim())) {
      try {
        return fmt(JSON.parse(v), key);
      } catch {
        /* 不是 JSON，按普通文字处理 */
      }
    }
    if (Array.isArray(v)) return v.map((x) => fmt(x, key)).join('、') || '—';
    if (typeof v === 'object') {
      const o = v as Dict;
      if (o.metric && (o.op || o.threshold !== undefined || o.threshold_pp !== undefined)) return cond(o);
      if (o.metric && o.event) return `${cat.metricName(o.metric)}${EVENT_ZH[o.event] || ''}`;
      return Object.entries(o)
        .map(([k, x]) => `${fieldLabel(k)} ${fmt(x, k)}`)
        .join('，');
    }
    const s = String(v);
    if (VALUE_ZH[s]) return VALUE_ZH[s];
    if (key === 'company_code' || key === 'company_codes') return cat.companyLabel(s);
    if (/metric|chain_order|metrics/.test(key)) return cat.metricName(s);
    if (/(^|\.)op$/.test(key)) return OP_ZH[s] || s;
    if (key.includes('event')) return EVENT_ZH[s] || s;
    return s;
  };
  return { field: fieldLabel(d.field), from: fmt(d.old), to: fmt(d.new) };
}

export function formulaList(formulas: Record<string, string> | undefined, cat: CatalogApi) {
  return Object.entries(formulas || {}).map(([id, f]) => ({ id, name: cat.metricName(id), formula: f }));
}
