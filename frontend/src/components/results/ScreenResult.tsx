import { useState } from 'react';
import { useCatalog } from '../../lib/catalog';
import { OP_ZH, fmtGap, fmtThreshold, fmtValue } from '../../lib/format';
import type { Dict, Execution } from '../../types';
import { Disclosure } from '../ui';
import { shortName } from './opViews';
import { Headline, TableWrap } from './common';

type P = { ex: Execution };

function useScreen(ex: Execution) {
  const res = ex.result || {};
  const g: Dict = res.groups?.[0] || {};
  const funnel: Dict[] = g.funnel || [];
  const records: Dict[] = res.records || [];
  const total = funnel[0]?.input_count ?? records.length;
  const matched: Dict[] = records.filter((r) => r.matched).sort((a, b) => (a.rank ?? 1e9) - (b.rank ?? 1e9));
  const nCond = g.condition_count ?? funnel.length;
  return { g, funnel, total, matched, nCond };
}

export function ScreenHeadline({ ex }: P) {
  const cat = useCatalog();
  const { g, funnel, total, matched, nCond } = useScreen(ex);
  const kept: number = g.matched ?? matched.length;
  // 带“取前 N 名”时，满足条件的家数（漏斗最后一步）多于保留的家数，两者分开写
  const passed: number = funnel.length ? funnel[funnel.length - 1].passed_count ?? kept : kept;
  const truncated = passed > kept;
  return (
      <Headline>
        {ex.plan.year} 年 {total} 家公司中，<b className="txt-accent">{truncated ? passed : kept}</b> 家
        {nCond > 1 ? `同时满足全部 ${nCond} 个条件` : '满足条件'}
        {truncated && (
          <>
            ，按{g.sort_by?.metric ? cat.metricName(g.sort_by.metric) : '排序指标'}
            {g.sort_by?.order === 'asc' ? '从低到高' : '从高到低'}保留前 <b className="txt-accent">{kept}</b> 家
          </>
        )}
        {matched.length > 0 && (
          <>
            ：{matched
              .slice(0, 8)
              .map((r) => r.name)
              .join('、')}
            {matched.length > 8 ? ` 等` : ''}
          </>
        )}
        。
      </Headline>
  );
}

/** 筛选漏斗：读取筛选结果的逐条件人数、贴近门槛的公司和被筛掉的公司。 */
export function ScreenFunnel({ ex }: P) {
  const cat = useCatalog();
  const { funnel, total } = useScreen(ex);
  return (
      <div className="funnel">
        <div className="funnel-step start">
          <div className="funnel-bar" style={{ width: '100%' }}>
            <span>全部样本</span>
            <b>{total} 家</b>
          </div>
        </div>
        {funnel.map((s) => {
          const unit = s.unit || cat.metric(s.metric).unit;
          return (
            <div key={s.step} className="funnel-step">
              <div className="funnel-cond">
                条件 {s.step}：{s.zh_name || cat.metricName(s.metric)} {OP_ZH[s.op] || s.op} {fmtThreshold(Number(s.threshold), unit)}
                <span className="muted"> · 筛掉 {s.filtered_out_count} 家</span>
              </div>
              <div className="funnel-track">
                <div className="funnel-bar" style={{ width: `${Math.max(4, (s.passed_count / (total || 1)) * 100)}%` }}>
                  <b>{s.passed_count} 家</b>
                </div>
              </div>
              {(s.boundary_companies?.length || 0) > 0 && (
                <div className="boundary">
                  <span className="muted small">贴近门槛：</span>
                  {s.boundary_companies.map((b: Dict) => (
                    <span key={b.code} className={`chip ${b.passed ? 'chip-pass' : 'chip-fail'}`} title={`距门槛 ${fmtGap(b.distance, unit)}`}>
                      {shortName(b.name)} {fmtValue(b.value, unit, 1)}
                    </span>
                  ))}
                </div>
              )}
              {(s.filtered_out_names?.length || 0) > 0 && (
                <Disclosure summary={`查看被这一条筛掉的 ${s.filtered_out_count} 家`}>
                  <p className="small">{s.filtered_out_names.join('、')}</p>
                </Disclosure>
              )}
            </div>
          );
        })}
      </div>
  );
}

export function ScreenNotes({ ex }: P) {
  const { g } = useScreen(ex);
  return g.top_n ? <p className="footnote">只保留排序后的前 {g.top_n} 家{g.cutoff_tie_extended ? '（因并列而多保留）' : ''}。</p> : null;
}

export function ScreenTable({ ex }: P) {
  const cat = useCatalog();
  const res = ex.result || {};
  const plan = ex.plan;
  const [showAll, setShowAll] = useState(false);
  const conds: Dict[] = plan.conditions || [];
  const sortMetric = plan.sort_by?.metric;
  const cols: string[] = Array.from(new Set([...(sortMetric ? [sortMetric] : []), ...conds.map((c) => c.metric)]));
  const records: Dict[] = [...(res.records || [])]
    .filter((r) => showAll || r.matched)
    .sort((a, b) => (a.matched === b.matched ? (a.rank ?? 1e9) - (b.rank ?? 1e9) : a.matched ? -1 : 1));
  return (
    <>
      <label className="check-inline">
        <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />
        同时显示未通过筛选的公司
      </label>
      <TableWrap caption="筛选结果明细">
        <thead>
          <tr>
            <th className="num">排序</th>
            <th>公司</th>
            {cols.map((m) => (
              <th key={m} className="num">
                {cat.metricName(m)}
              </th>
            ))}
            <th>结果</th>
          </tr>
        </thead>
        <tbody>
          {records.map((r) => (
            <tr key={r.code} className={r.matched ? '' : 'row-dim'}>
              <td className="num">{r.matched ? r.rank : '—'}</td>
              <th scope="row">
                {r.name}
                <span className="code">{r.code}</span>
              </th>
              {cols.map((m) => {
                const v = r.condition_values?.[m]?.value ?? (m === sortMetric ? r.metric_value : undefined);
                return (
                  <td key={m} className="num">
                    {fmtValue(v, cat.metric(m).unit)}
                  </td>
                );
              })}
              <td>{r.matched ? <span className="pill pill-accent">通过</span> : <span className="pill">未通过</span>}</td>
            </tr>
          ))}
          {!records.length && (
            <tr>
              <td colSpan={cols.length + 3} className="empty-cell">
                没有公司满足全部条件
              </td>
            </tr>
          )}
        </tbody>
      </TableWrap>
    </>
  );
}
