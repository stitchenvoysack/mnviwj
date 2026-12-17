// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useCatalog } from '../../lib/catalog';
import { compareSentence } from '../../lib/compareText';
import { fmtValue } from '../../lib/format';
import type { Dict, Execution } from '../../types';
import { Headline, TableWrap } from './common';
import { shortName } from './opViews';

/**
 * G2-12 阶段 2：多家公司对比（company_lookup 带 company_codes）的快速回答视图。
 * 图表直接复用深入研究的 company_compare 组件：先把任务结果换成同样的数据形状。
 */

type P = { ex: Execution };

const records = (ex: Execution): Dict[] => ex.result?.records || [];

export const isMultiCompany = (ex: Execution) =>
  ex.plan.task === 'company_lookup' && Array.isArray(ex.plan.company_codes) && ex.plan.company_codes.length > 1;

function metricIds(ex: Execution): string[] {
  const ids: string[] = [];
  for (const r of records(ex)) for (const id of Object.keys(r.metrics || {})) if (!ids.includes(id)) ids.push(id);
  return ids;
}

/** 任务结果 → company_compare 输出的形状（companies / years / metrics[].by_year[].rows）。 */
export function lookupAsCompare(ex: Execution, direction: (id: string) => string | undefined): Dict {
  const recs = records(ex);
  const years: number[] = ex.plan.years || [ex.plan.year];
  return {
    companies: recs.map((r) => ({ code: r.code, name: r.name })),
    years,
    metrics: metricIds(ex).map((id) => {
      const first = recs.find((r) => r.metrics?.[id])?.metrics[id] || {};
      return {
        metric_id: id,
        zh_name: first.zh_name,
        unit: first.unit,
        direction: direction(id),
        by_year: years.map((y) => ({
          year: y,
          rows: recs.map((r) => {
            const p = (r.metrics?.[id]?.series || []).find((s: Dict) => s.year === y);
            return { code: r.code, name: r.name, value: p?.available && p.value != null ? p.value : null };
          }),
        })),
      };
    }),
  };
}

export function useLookupCompare(ex: Execution): Dict {
  const cat = useCatalog();
  return lookupAsCompare(ex, (id) => cat.metric(id).direction);
}

/** 各指标的趋势图数量（≥2 个年份时画折线，否则画条形）。 */
export function compareMetricIds(ex: Execution): string[] {
  return metricIds(ex);
}

export function LookupCompareHeadline({ ex }: P) {
  const out = useLookupCompare(ex);
  const names = (out.companies as Dict[]).map((c) => shortName(c.name)).join('、');
  const years: number[] = out.years;
  const span = years.length > 1 ? `${years[0]}–${years[years.length - 1]} 年` : `${years[0]} 年`;
  const parts: string[] = [];
  for (const m of (out.metrics as Dict[]).slice(0, 3)) {
    // 取最近一个至少两家有数的年份
    const by = [...m.by_year].reverse().find((b: Dict) => b.rows.filter((r: Dict) => r.value != null).length >= 2);
    if (!by) {
      parts.push(`${m.zh_name}可比数据不足`);
      continue;
    }
    const text = compareSentence(by.rows.map((r: Dict) => ({ name: shortName(r.name), value: r.value })), m.unit, { lowerBetter: m.direction === 'lower_better' });
    parts.push(`${years.length > 1 ? `${by.year} 年` : ''}${m.zh_name}${text}`);
  }
  return (
    <Headline>
      <b>{names}</b> {span}：{parts.join('；')}。
    </Headline>
  );
}

export function LookupCompareTable({ ex }: P) {
  const cat = useCatalog();
  const out = useLookupCompare(ex);
  const years: number[] = out.years;
  const recs = records(ex);
  return (
    <TableWrap caption="多家公司指标逐年明细">
      <thead>
        <tr>
          <th>指标</th>
          <th>公司</th>
          {years.map((y) => (
            <th key={y} className="num">
              {y}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {(out.metrics as Dict[]).map((m) =>
          recs.map((r, i) => {
            const series: Dict[] = r.metrics?.[m.metric_id]?.series || [];
            return (
              <tr key={`${m.metric_id}-${r.code}`}>
                {i === 0 && (
                  <th scope="rowgroup" rowSpan={recs.length} title={cat.prettyFormula(cat.metric(m.metric_id).formula)}>
                    {m.zh_name}
                  </th>
                )}
                <td>{r.name}</td>
                {years.map((y) => {
                  const p = series.find((s) => s.year === y);
                  return (
                    <td key={y} className="num">
                      {p?.available ? (
                        fmtValue(p.value, m.unit)
                      ) : (
                        <span className="muted" title={p?.reason || ''}>
                          缺失
                        </span>
                      )}
                    </td>
                  );
                })}
              </tr>
            );
          }),
        )}
      </tbody>
    </TableWrap>
  );
}
