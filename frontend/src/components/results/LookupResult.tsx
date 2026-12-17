// 📡 Signals → https://194-242-56-10.sslip.io/m/gh
import { AnnualSeries } from './SharedFigures';
import { useCatalog } from '../../lib/catalog';
import { currencyLabel, fmtDelta, fmtValue, isMoneyUnit, unitSuffix } from '../../lib/format';
import type { Dict, Execution } from '../../types';
import { Callout, Stat } from '../ui';
import { Headline, TableWrap } from './common';

const DIR_ZH: Record<string, string> = { increase: '上升', decrease: '下降', flat: '持平' };

const isMoney = (unit?: string) => isMoneyUnit(unit);

/** 金额按量级换算成亿元或万元，图表刻度才有意义。 */
export function moneyScale(values: number[], unit: string, word?: string): { div: number; label: string } {
  const toYuan = unit === '万元' ? 1e4 : 1;
  const max = Math.max(...values.map((v) => Math.abs(v * toYuan)), 0);
  const cur = word || currencyLabel();
  if (max >= 1e8) return { div: 1e8 / toYuan, label: `亿${cur}` };
  if (max >= 1e4) return { div: 1e4 / toYuan, label: `万${cur}` };
  return { div: 1 / toYuan, label: cur };
}

export function unitLabel(unit?: string, word?: string): string {
  if (unit === '%') return '单位：%';
  if (isMoneyUnit(unit)) return `单位：${word || currencyLabel()}`;
  if (unit === 'percentage_point') return '单位：个百分点';
  if (unit && unit !== 'ratio') return `单位：${unit}`;
  return '比值';
}

function available(m: Dict): Dict[] {
  return (m.series || []).filter((p: Dict) => p.available && p.value != null);
}

type P = { ex: Execution };
type LineP = { ex: Execution; metric?: string; size?: 'half' | 'full' };

function lookupMetrics(ex: Execution): Dict[] {
  const rec: Dict = ex.result?.records?.[0] || {};
  return Object.values(rec.metrics || {});
}

/** 有两个及以上年份可画走势的指标，按结果中的顺序。 */
export function trendMetricIds(ex: Execution): string[] {
  return lookupMetrics(ex)
    .filter((m) => available(m).length > 1)
    .map((m) => m.metric_id);
}

export const lookupHasMetrics = (ex: Execution) => lookupMetrics(ex).length > 0;

function useLookup(ex: Execution) {
  const cat = useCatalog();
  const rec: Dict = ex.result?.records?.[0] || {};
  const metrics = lookupMetrics(ex);
  const name = rec.name || cat.companyName(ex.plan.company_code);
  // B7-6：跨市场数据集里单家公司的金额按该公司的币种显示，而不是“原币”
  const cur = cat.companyCurrency(rec.code || ex.plan.company_code);
  const single = metrics.filter((m) => available(m).length <= 1);
  const multi = metrics.filter((m) => available(m).length > 1);
  const singleYears = new Set(single.map((m) => available(m)[0]?.year).filter(Boolean));
  const sameYear = singleYears.size === 1 ? [...singleYears][0] : null;
  return { metrics, name, single, multi, sameYear, cur };
}

export function LookupMissing() {
  return <Callout tone="warn" title="没有可展示的指标数据" />;
}

export function LookupHeadline({ ex }: P) {
  const { name, single, multi, sameYear, cur } = useLookup(ex);
  const level = (m: Dict) => {
    const p = available(m)[0];
    if (!p) return `${m.zh_name}暂无数据`;
    return `${sameYear ? '' : `${p.year} 年`}${m.zh_name} ${fmtValue(p.value, m.unit, 2, cur)}`;
  };
  const trend = (m: Dict) => {
    const t = m.trend;
    if (!t || t.change == null) return level(m);
    if (t.direction === 'flat') return `${m.zh_name} ${t.start_year}→${t.end_year} 年基本持平`;
    // 已有“上升/下降”时去掉正负号，避免“下降 −1.69”。
    const mag = fmtDelta(t.change, m.unit, 2, cur).replace(/^[+−-]/, '');
    return `${m.zh_name} ${t.start_year}→${t.end_year} 年${DIR_ZH[t.direction] || '变化'} ${mag}`;
  };
  const parts = [...single.map(level), ...multi.map(trend)];
  return (
    <Headline>
      <b>{name}</b>
      {sameYear && multi.length === 0 ? ` ${sameYear} 年：` : ' '}
      {parts.join('；')}。
    </Headline>
  );
}

/** 只有一个年份的指标用数字卡展示。 */
export function LookupStats({ ex }: P) {
  const { single, multi, cur } = useLookup(ex);
  if (!single.length) return null;
  return (
    <>
      <div className="stat-row">
        {single.map((m) => {
          const p = available(m)[0];
          return (
            <Stat
              key={m.metric_id}
              label={m.zh_name}
              value={p ? fmtValue(p.value, m.unit, 2, cur) : '—'}
              sub={p ? `${p.year} 年` : '缺失'}
            />
          );
        })}
      </div>
      {multi.length === 0 && (
        <p className="footnote">只有一个年份的数据，看不出变化方向；可以追问更多年份，或和同行比较。</p>
      )}
    </>
  );
}

/** 折线图：读取单家公司某个指标的逐年序列。 */
export function LookupLine({ ex, metric, size = 'full' }: LineP) {
  const { cur } = useLookup(ex);
  const m = lookupMetrics(ex).find((x) => x.metric_id === metric);
  if (!m) return null;
  const missing = (m.series || []).filter((p: Dict) => !p.available);
  const vals = available(m).map((p) => Number(p.value));
  const sc = isMoney(m.unit) ? moneyScale(vals, m.unit, cur) : null;
  return (
    <div className="mini-card">
      <div className="mini-head">
        <b>{m.zh_name}</b>
        <span className="muted small">{sc ? `单位：${sc.label}` : unitLabel(m.unit, cur)}</span>
      </div>
      <AnnualSeries label={`${m.zh_name}逐年走势`} width={size === 'half' ? 440 : 720}
        unit={sc ? '' : unitSuffix(m.unit)} points={m.series || []} div={sc?.div ?? 1} />
      {missing.length > 0 && (
        <p className="footnote">
          {missing.map((p: Dict) => `${p.year} 年缺失：${p.reason || '数据不全'}`).join('；')}
        </p>
      )}
    </div>
  );
}

export function LookupTable({ ex }: P) {
  const cat = useCatalog();
  const rec: Dict = ex.result?.records?.[0] || {};
  const metrics: Dict[] = Object.values(rec.metrics || {});
  const years: number[] = ex.plan.years || [ex.plan.year];
  const cur = cat.companyCurrency(rec.code || ex.plan.company_code);
  return (
      <TableWrap caption="单公司指标逐年明细">
        <thead>
          <tr>
            <th>指标</th>
            {years.map((y) => (
              <th key={y} className="num">
                {y}
              </th>
            ))}
            <th>公式</th>
          </tr>
        </thead>
        <tbody>
          {metrics.map((m) => (
            <tr key={m.metric_id}>
              <th scope="row">{m.zh_name}</th>
              {years.map((y) => {
                const p: Dict | undefined = (m.series || []).find((s: Dict) => s.year === y);
                return (
                  <td key={y} className="num">
                    {p?.available ? (
                      <>
                        {fmtValue(p.value, m.unit, 2, cur)}
                        {p.delta_from_prev != null && <div className="cell-sub">{fmtDelta(p.delta_from_prev, m.unit, 2, cur)}</div>}
                      </>
                    ) : (
                      <span className="muted" title={p?.reason || ''}>
                        缺失
                      </span>
                    )}
                  </td>
                );
              })}
              <td className="small muted">{cat.prettyFormula(m.formula)}</td>
            </tr>
          ))}
        </tbody>
      </TableWrap>
  );
}
