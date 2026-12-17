// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import { createContext, useContext, useMemo, type ReactNode } from 'react';
import type { Catalog, MetricInfo } from '../types';
import { currencyWord, effectName } from './format';

const DUPONT_FACTORS: Record<string, { zh_name: string; unit: string; formula: string }> = {
  net_profit_margin_parent: { zh_name: '归母净利率', unit: '%', formula: '归母净利润 ÷ 营业收入' },
  asset_turnover: { zh_name: '总资产周转率', unit: '次', formula: '营业收入 ÷ 平均总资产' },
  equity_multiplier: { zh_name: '权益乘数', unit: 'ratio', formula: '平均总资产 ÷ 平均归母权益' },
  dupont_roe: { zh_name: '归母 ROE（杜邦）', unit: '%', formula: '净利率 × 周转率 × 权益乘数' },
};

export interface CatalogApi {
  catalog: Catalog | null;
  metric: (id?: string | null) => Pick<MetricInfo, 'zh_name' | 'unit' | 'formula'> & Partial<MetricInfo>;
  metricName: (id?: string | null) => string;
  companyName: (code?: string | null) => string;
  /** 跨市场数据集中该公司的币种词（如“韩元”）；单一币种数据集返回 undefined */
  companyCurrency: (code?: string | null) => string | undefined;
  companyLabel: (code?: string | null) => string;
  prettyFormula: (f?: string | null) => string;
  humanize: (text?: string | null) => string;
}

const Ctx = createContext<CatalogApi | null>(null);

export function CatalogProvider({ catalog, children }: { catalog: Catalog | null; children: ReactNode }) {
  const value = useMemo<CatalogApi>(() => {
    const metrics = new Map((catalog?.metrics || []).map((m) => [m.metric_id, m]));
    const companies = new Map((catalog?.companies || []).map((c) => [c.code, c.name]));
    const fields: Record<string, string> = { ...(catalog?.fields || {}) };
    const fieldName = (id: string) => fields[id] || metrics.get(id)?.zh_name || DUPONT_FACTORS[id]?.zh_name || id;
    const prettyFormula = (f?: string | null) =>
      String(f || '')
        .replace(/avg\((\w+)\)/g, (_, id: string) => `平均${fieldName(id)}`)
        .replace(/(\w+)\[t-(\d)\]/g, (_, id: string, n: string) => `${fieldName(id)}（${n === '1' ? '上年' : `${n}年前`}）`)
        .replace(/(\w+)\[t\]/g, (_, id: string) => fieldName(id))
        .replace(/\b([a-z_]+)\b/g, (m: string) => fieldName(m))
        .replace(/\s\*\s/g, ' × ')
        .replace(/\s\/\s/g, ' ÷ ');
    const STATUS_ZH: Record<string, string> = { auto_verified: '程序核验', verified: '人工核验', declared: '接口申报' };
    const OPS: Record<string, string> = { gt: '>', ge: '≥', lt: '<', le: '≤' };
    const known = (id: string) => Boolean(fields[id] || metrics.get(id) || DUPONT_FACTORS[id]);
    const formatBigFraction = (aStr: string, bStr: string): string => {
      try {
        const a = BigInt(aStr);
        const b = BigInt(bStr);
        if (b === 0n) return `${aStr}/${bStr}`;
        const neg = (a < 0n) !== (b < 0n);
        const absA = a < 0n ? -a : a;
        const absB = b < 0n ? -b : b;
        const scaled = (absA * 10000n + absB / 2n) / absB;
        const intPart = scaled / 10000n;
        const fracPart = (scaled % 10000n).toString().padStart(4, '0');
        return `${neg && scaled > 0n ? '-' : ''}${intPart}.${fracPart}`;
      } catch {
        return `${aStr}/${bStr}`;
      }
    };
    /** Make backend check summaries readable: metric ids, Python lists/dicts, huge exact fractions, codes. */
    const humanize = (text?: string | null) =>
      effectName(text)
        .replace(/\{([^{}]*)\}/g, (m, body: string) =>
          /'\w+':\s*\d+/.test(body)
            ? body.replace(/'(\w+)':\s*(\d+)/g, (_, k: string, v: string) => `${STATUS_ZH[k] || k} ${v}`).replace(/,\s*/g, '、')
            : m,
        )
        .replace(/\[([^\[\]]*)\]/g, (m, body: string) =>
          /'\w+'/.test(body) ? body.replace(/'(\w+)'/g, (_, id: string) => fieldName(id)).replace(/,\s*/g, ' → ') : m,
        )
        .replace(/'(\w+)'/g, (m, id: string) => (known(id) ? fieldName(id) : m))
        .replace(/(-?\d{7,})\/(\d{7,})/g, (_, a: string, b: string) => formatBigFraction(a, b))
        .replace(/\b([a-z][a-z_]+)\b/g, (m: string) => (known(m) ? fieldName(m) : m))
        .replace(/ (gt|ge|lt|le) /g, (_, op: string) => ` ${OPS[op]} `)
        .replace(/\b(\d{6})\b/g, (m: string) => companies.get(m) || m);
    const metric: CatalogApi['metric'] = (id) => {
      const key = String(id || '');
      // 原始报表字段（如 parent_profit）不在指标表里，用字段表兜底，避免界面露出内部字段名。
      return (
        metrics.get(key) ||
        DUPONT_FACTORS[key] ||
        (fields[key] ? { zh_name: fields[key], unit: '元', formula: '' } : { zh_name: key || '—', unit: '', formula: '' })
      );
    };
    return {
      catalog,
      metric,
      metricName: (id) => metric(id).zh_name,
      companyName: (code) => companies.get(String(code || '')) || String(code || '—'),
      companyCurrency: (code) =>
        currencyWord((catalog?.companies || []).find((c) => c.code === String(code || ''))?.currency),
      companyLabel: (code) => {
        const c = String(code || '');
        const n = companies.get(c);
        return n ? `${n}（${c}）` : c || '—';
      },
      prettyFormula,
      humanize,
    };
  }, [catalog]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useCatalog(): CatalogApi {
  const v = useContext(Ctx);
  if (!v) throw new Error('CatalogProvider missing');
  return v;
}

/** Replace `600519` style codes in backend summaries with company names. */
export function useReadableSummary() {
  const { companyLabel } = useCatalog();
  return (text?: string | null) => String(text || '').replace(/`([^`]+)`/g, (_, code: string) => companyLabel(code));
}

/** 后端报错与说明里常见的内部字段名 → 用户能看懂的说法。 */
const ERROR_RULES: Array<[RegExp, string]> = [
  [/方案没有通过校验[:：]\s*/g, ''],
  [/conditions\s*必须为\s*1[–-]3\s*个筛选条件组成的列表/g, '筛选条件需要 1 到 3 个，而且每个都要有指标、比较方向和数值'],
  [/Fraction\((-?\d+),\s*1\)/g, '$1'],
  [/Fraction\((-?\d+),\s*(\d+)\)/g, '$1/$2'],
  [/\btop_n\b/g, '前 N 名的数量'],
  [/\bconditions\b/g, '筛选条件'],
  [/\bthresholds?(_pp)?\b/g, '门槛'],
  [/\bgroup_by\b/g, '分组方式'],
  [/\boutcome\b/g, '结果口径'],
  [/\bmetrics?\b/g, '指标'],
  [/\buser_selection\b/g, '自选组合'],
  [/\binconclusive\b/g, '无法下结论'],
];

/** 把后端的错误、说明文字整理成面向用户的中文：替换内部字段名、指标 ID、公司代码和超长分数。 */
export function useFriendlyText() {
  const { humanize, companyLabel } = useCatalog();
  return (text?: string | null) => {
    let t = String(text || '').replace(/`([^`]+)`/g, (_, code: string) => companyLabel(code));
    for (const [re, to] of ERROR_RULES) t = t.replace(re, to);
    return humanize(t).trim();
  };
}
