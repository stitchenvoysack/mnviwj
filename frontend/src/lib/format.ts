import type { TaskId } from '../types';

export const TASK_LABEL: Record<TaskId, string> = {
  compare: '分组比较',
  peer_compare: '同业排名',
  screen: '条件筛选',
  dupont: '杜邦分解',
  company_lookup: '单公司查询',
};

/** 任务名称；同一个 company_lookup 方案点名多家时叫“多家公司对比”。 */
export function taskLabelOf(plan: { task?: string; company_codes?: unknown } | null | undefined): string {
  const t = plan?.task as TaskId | undefined;
  if (!t) return '';
  if (t === 'company_lookup' && Array.isArray(plan?.company_codes) && plan.company_codes.length > 1) return '多家公司对比';
  return TASK_LABEL[t] || t;
}

/** 澄清选项可能是字符串，也可能被后端或模型返回成对象（曾导致 React #31 白屏）。统一转成文字。 */
export function optionText(o: unknown): string {
  if (o == null) return '';
  if (typeof o === 'string') return o.trim();
  if (typeof o === 'number' || typeof o === 'boolean') return String(o);
  if (Array.isArray(o)) return o.map(optionText).filter(Boolean).join('；');
  if (typeof o === 'object') {
    const r = o as Record<string, unknown>;
    for (const k of ['label', 'text', 'question', 'value', 'title', 'zh', 'option']) {
      if (typeof r[k] === 'string' && (r[k] as string).trim()) return (r[k] as string).trim();
    }
    return Object.values(r).map(optionText).filter(Boolean).join('；');
  }
  return '';
}

/** 像“请补充或修正该条件的数值与单位”这样的提示句不是可以直接提交的回答，不做成按钮。 */
const HINT_RE = /^(请|需要|可以在问题里|在问题里)[^，。]{0,12}(补充|修正|指明|写明|说明|提供|指定)/;

export function splitOptions(list: unknown): { picks: string[]; hints: string[] } {
  const picks: string[] = [];
  const hints: string[] = [];
  const seen = new Set<string>();
  for (const raw of Array.isArray(list) ? list : []) {
    const t = optionText(raw);
    if (!t || seen.has(t)) continue;
    seen.add(t);
    (HINT_RE.test(t) ? hints : picks).push(t);
  }
  return { picks, hints };
}

export const OP_ZH: Record<string, string> = { gt: '高于', ge: '不低于', lt: '低于', le: '不高于' };
export const OP_SYM: Record<string, string> = { gt: '>', ge: '≥', lt: '<', le: '≤' };
export const EVENT_ZH: Record<string, string> = { decrease: '下降', increase: '上升', change_magnitude: '变化' };

export const SOURCE_LABEL: Record<string, { text: string; tone: 'blue' | 'amber' | 'gray' }> = {
  explicit: { text: '来自你的问题', tone: 'blue' },
  default: { text: '系统默认', tone: 'amber' },
  task_default: { text: '默认规则', tone: 'gray' },
  inherited: { text: '沿用上一步', tone: 'gray' },
};

export const STATUS_META: Record<string, { text: string; tone: 'green' | 'amber' | 'red' | 'gray' }> = {
  executable: { text: '可以计算', tone: 'green' },
  executable_with_defaults: { text: '含默认设置', tone: 'amber' },
  clarify: { text: '需要你补充', tone: 'amber' },
  missing_data: { text: '数据不足', tone: 'red' },
  rejected: { text: '超出能力范围', tone: 'red' },
  invalid_plan: { text: '方案无效', tone: 'red' },
  backend_error: { text: '解析失败', tone: 'red' },
};

/** 拆解因子名里的“（负向）”指它在公式里取负号，直接显示会被读成负贡献（B-49）。 */
export function effectName(name?: string | null): string {
  return String(name || '').replace(/（负向）(?:的?贡献)?/g, '的影响');
}

export function isNum(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v);
}

export function fmtNum(v: unknown, digits = 2): string {
  if (!isNum(v)) return '—';
  return v.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits }).replace('-', '−'); // 负号与 fmtSigned 一致
}

export function fmtSigned(v: unknown, digits = 2): string {
  if (!isNum(v)) return '—';
  const s = fmtNum(Math.abs(v), digits);
  return `${signOf(v, digits)}${s}`;
}

/* 金额币种：指标字典里的“元”表示“金额”，实际币种由当前数据集决定（A 股人民币、美股美元、日本日元、韩国韩元）。
   跨市场组合（MIXED / 原币）各公司币种不同：前端只写“原币”，具体币种见结果说明与公司代码后缀。 */
const CURRENCY_WORD: Record<string, string> = { USD: '美元', JPY: '日元', KRW: '韩元', GBP: '英镑', MIXED: '原币', 原币: '原币' };
let currencyName = '元';

export function setCurrency(datasetUnit?: string | null): void {
  currencyName = (datasetUnit && CURRENCY_WORD[datasetUnit]) || '元';
}

export function currencyLabel(): string {
  return currencyName;
}

/** 币种代码对应的中文词；用于跨市场数据集中单家公司的结果（未知时返回 undefined，沿用数据集币种）。 */
export function currencyWord(code?: string | null): string | undefined {
  return code ? CURRENCY_WORD[code] || (code === 'CNY' ? '元' : undefined) : undefined;
}

export function isMoneyUnit(unit?: string | null): boolean {
  return unit === '元' || unit === '万元' || unit === 'USD' || unit === 'JPY' || unit === 'KRW';
}

export function fmtMoney(v: unknown, unit: string | null = '元', cur?: string): string {
  if (!isNum(v)) return '—';
  const word = cur || currencyName;
  const base = unit === '万元' ? v * 1e4 : v;
  const abs = Math.abs(base);
  if (abs >= 1e8) return `${fmtNum(base / 1e8, 2)} 亿${word}`;
  if (abs >= 1e4) return `${fmtNum(base / 1e4, 2)} 万${word}`;
  return `${fmtNum(base, 0)} ${word}`;
}

/** Format a metric value with its dictionary unit. */
export function fmtValue(v: unknown, unit?: string | null, digits = 2, cur?: string): string {
  if (!isNum(v)) return '—';
  switch (unit) {
    case '%':
      return `${fmtNum(v, digits)}%`;
    case 'percentage_point':
      return `${fmtSigned(v, digits)} 个百分点`;
    case '次':
      return `${fmtNum(v, 3)} 次`;
    case '天':
      return `${fmtNum(v, 1)} 天`;
    case 'ratio':
      return fmtNum(v, digits);
    case '元':
    case '万元':
    case 'USD':
    case 'JPY':
    case 'KRW':
      return fmtMoney(v, unit, cur);
    default:
      return fmtNum(v, digits);
  }
}

export function fmtDelta(v: unknown, unit?: string | null, digits = 2, cur?: string): string {
  if (!isNum(v)) return '—';
  if (unit === '%' || unit === 'percentage_point') return `${fmtSigned(v, digits)} 个百分点`;
  if (isMoneyUnit(unit)) return `${v > 0 ? '+' : v < 0 ? '−' : ''}${fmtMoney(Math.abs(v), unit, cur)}`;
  return fmtSigned(v, unit === '次' ? 3 : digits);
}

export function unitSuffix(unit?: string | null): string {
  if (unit === '%') return '%';
  if (unit === 'percentage_point') return ' 个百分点';
  if (unit === '天') return ' 天';
  if (unit === '次') return ' 次';
  return '';
}

/** 用户设定的门槛：金额换算到亿/万并带币种，但不四舍五入，确认的数字必须与执行的一致；其余单位保留原值。 */
export function fmtThreshold(v: unknown, unit?: string | null, cur?: string): string {
  if (!isNum(v)) return '—';
  if (!isMoneyUnit(unit)) return `${v}${unitSuffix(unit)}`;
  const base = unit === '万元' ? v * 1e4 : v;
  const abs = Math.abs(base);
  const [div, scale] = abs >= 1e8 ? [1e8, '亿'] : abs >= 1e4 ? [1e4, '万'] : [1, ''];
  return `${(base / div).toLocaleString('zh-CN', { maximumFractionDigits: 10 }).replace('-', '−')} ${scale}${cur || currencyName}`;
}

/** 差值的符号：四舍五入后为 0 时不带符号。 */
export function signOf(v: unknown, digits = 2): string {
  if (!isNum(v) || Math.abs(v) < 0.5 * 10 ** -digits) return '';
  return v > 0 ? '+' : '−';
}

/** 差值保留的小数位，与 fmtValue 对同一单位的位数一致。 */
export function gapDigits(unit?: string | null): number {
  return unit === '次' ? 3 : unit === '天' ? 1 : 2;
}

/** 两个数之间差多少（不带正负号），单位随指标：百分比的差是百分点，金额换算到亿/万。 */
export function fmtGap(v: unknown, unit?: string | null, cur?: string): string {
  if (!isNum(v)) return '—';
  const a = Math.abs(v);
  if (isMoneyUnit(unit)) return fmtMoney(a, unit, cur);
  return `${fmtNum(a, gapDigits(unit))}${unit === '%' ? ' 个百分点' : unitSuffix(unit)}`;
}

export function fmtPct(rate: unknown, digits = 1): string {
  if (!isNum(rate)) return '—';
  return `${fmtNum(rate * 100, digits)}%`;
}

export function fmtP(p: unknown): string {
  if (!isNum(p)) return '—';
  if (p < 0.001) return '< 0.001';
  return p.toFixed(3);
}

export function pReading(p: unknown): string {
  if (!isNum(p)) return '';
  if (p < 0.01) return '差异很难用偶然解释';
  if (p < 0.05) return '差异较明显';
  if (p < 0.1) return '差异有一定迹象，但证据偏弱';
  return '差异可能只是偶然，不足以下结论';
}

export function clsx(...xs: Array<string | false | null | undefined>): string {
  return xs.filter(Boolean).join(' ');
}

const group3 = (digits: string) => digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');

/** 溯源页的原始数值：整数加千分位，分数换成小数（最多 4 位），原值放进 title 供核对。 */
export function fmtExact(v: unknown): string {
  if (v === null || v === undefined || v === '') return '缺失';
  const s = String(v).trim();
  let m = /^(-?)(\d+)$/.exec(s);
  if (m) return m[1] + group3(m[2]);
  m = /^(-?)(\d+)\/(\d+)$/.exec(s);
  if (m) {
    try {
      const a = BigInt(m[2]);
      const b = BigInt(m[3]);
      if (b === 0n) return s;
      const scaled = (a * 10000n + b / 2n) / b;
      const int = group3((scaled / 10000n).toString());
      const frac = (scaled % 10000n).toString().padStart(4, '0').replace(/0+$/, '');
      return `${m[1]}${int}${frac ? '.' + frac : ''}`;
    } catch {
      return s;
    }
  }
  m = /^(-?)(\d+)\.(\d+)$/.exec(s);
  if (m) return `${m[1]}${group3(m[2])}.${m[3].length > 4 ? m[3].slice(0, 4) : m[3]}`;
  return s;
}
