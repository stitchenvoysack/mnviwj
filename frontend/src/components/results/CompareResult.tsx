// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { ComparisonBars } from './SharedFigures';
import { useMemo } from 'react';
import { useCatalog } from '../../lib/catalog';
import { EVENT_ZH, OP_ZH, fmtNum, fmtP, fmtPct, fmtSigned, fmtValue, isNum, pReading, unitSuffix } from '../../lib/format';
import type { Dict, Execution } from '../../types';
import { Callout, Stat, Term } from '../ui';
import { Notes } from '../Notes';
import { Headline, TableWrap, YesNo } from './common';

function useCompare(ex: Execution) {
  const cat = useCatalog();
  const plan = ex.plan;
  const res = ex.result || {};
  const gb = plan.group_by || {};
  const out = plan.outcome || {};
  const gm = cat.metric(gb.metric);
  const om = cat.metric(out.metric);
  const eventZh = EVENT_ZH[out.event] || '变化';
  const nextYear = Number(plan.year) + Number(out.horizon || 1);
  const isMean = plan.summary === 'mean_diff';
  const groups: Dict[] = res.groups || [];
  const g0 = groups[0] || {};
  const g1 = groups[1] || {};
  const stat = (res.stat_test || ex.display_stat_test) as Dict | undefined;
  const cond = `${gm.zh_name}${OP_ZH[gb.op] || gb.op} ${gb.threshold_pp}${unitSuffix(gm.unit)}`;
  return { cat, plan, res, gm, om, eventZh, nextYear, isMean, g0, g1, stat, cond };
}

const count = (g: Dict) => Number(g.event_count ?? g.down ?? g.up ?? 0);

type P = { ex: Execution };

export const compareEmpty = (ex: Execution) => {
  const g = ex.result?.groups || [];
  return !g[0]?.n || !g[1]?.n;
};

export function CompareEmpty({ ex }: P) {
  const { g0 } = useCompare(ex);
  return (
    <Callout tone="warn" title="有一组没有公司，无法比较">
      当前条件下{!g0.n ? '观察组' : '对照组'}为空。可以放宽或收紧门槛后再试。
    </Callout>
  );
}

export function CompareHeadline({ ex }: P) {
  const { om, eventZh, nextYear, isMean, g0, g1, cond, plan } = useCompare(ex);
  const diff = ex.group_diff_pp;
  return isMean ? (
    <Headline>
      {plan.year} 年<b>{cond}</b>的 {g0.n} 家公司，{nextYear} 年{om.zh_name}平均变化 <b>{fmtSigned(g0.mean_change)}</b>；其余 {g1.n}{' '}
      家平均变化 <b>{fmtSigned(g1.mean_change)}</b>，两组相差 <b className="txt-accent">{fmtSigned(diff)}</b>。
    </Headline>
  ) : (
    <Headline>
      {plan.year} 年<b>{cond}</b>的 {g0.n} 家公司中，有 <b>{count(g0)}</b> 家 {nextYear} 年{om.zh_name}
      {eventZh}（{fmtPct(g0.rate)}）；其余 {g1.n} 家中有 <b>{count(g1)}</b> 家（{fmtPct(g1.rate)}）。观察组比对照组
      {isNum(diff) && diff >= 0 ? '高' : '低'} <b className="txt-accent">{fmtNum(Math.abs(diff ?? NaN))} 个百分点</b>。
    </Headline>
  );
}

export function CompareStats({ ex }: P) {
  const { eventZh, isMean, g0, g1, stat } = useCompare(ex);
  const diff = ex.group_diff_pp;
  return (
    <div className="stat-row">
      <Stat
        label={isMean ? '观察组平均变化' : `观察组${eventZh}比例`}
        value={isMean ? fmtSigned(g0.mean_change) : fmtPct(g0.rate)}
        sub={isMean ? `${g0.n} 家` : `${count(g0)} / ${g0.n} 家`}
        tone="accent"
      />
      <Stat
        label={isMean ? '对照组平均变化' : `对照组${eventZh}比例`}
        value={isMean ? fmtSigned(g1.mean_change) : fmtPct(g1.rate)}
        sub={isMean ? `${g1.n} 家` : `${count(g1)} / ${g1.n} 家`}
      />
      <Stat label="组间差" value={isNum(diff) ? `${fmtSigned(diff)} 个百分点` : '不可估计'} sub="观察组 − 对照组" />
      <Stat
        label={
          <Term tip="p 值衡量“两组其实没差别、只是碰巧”这种可能有多大。越小说明差异越难用偶然解释。样本不是随机抽样，仅作参考。">
            {stat?.method === 'permutation_mean_diff' ? '置换检验 p 值' : 'Fisher 精确检验 p 值'}
          </Term>
        }
        value={stat?.suppressed ? '不展示' : fmtP(stat?.p_value)}
        sub={stat?.suppressed ? stat?.p_suppressed_reason : pReading(stat?.p_value)}
      />
    </div>
  );
}

/** 分组柱状图：读取分组比较结果（两组的比例或平均变化）。 */
export function CompareGroupBars({ ex }: P) {
  const { isMean, g0, g1, cond } = useCompare(ex);
  return (
    <ComparisonBars groups={[g0,g1]} mean={isMean} condition={cond} />
  );
}

export function CompareNotes({ ex }: P) {
  const { g0, g1, stat } = useCompare(ex);
  const small = Number(g0.n || 0) < 5 || Number(g1.n || 0) < 5;
  const empty = compareEmpty(ex);
  const moved = ex.moved_companies || [];
  return (
    <>
      {small && !empty && <Notes items={['至少一组不足 5 家公司，比例会因为一两家公司而大幅波动，结论只作描述参考。']} />}
      {moved.length > 0 && (
        <Callout tone="info" title={`与上一次相比，有 ${moved.length} 家公司换了组`}>
          {moved.map((m) => `${m.name}（${m.code}）`).join('、')}
        </Callout>
      )}
      <p className="footnote">{stat?.disclaimer || '样本不是随机抽样，p 值仅作描述参考，不构成因果或总体推断。'}</p>
    </>
  );
}

export function CompareTable({ ex }: P) {
  const { gm, om, eventZh, nextYear, plan, res } = useCompare(ex);
  const rows = useMemo(() => {
    const recs: Dict[] = [...(res.records || [])];
    return recs.sort((a, b) =>
      a.observed === b.observed
        ? (b.gap_pp ?? b.metric_value ?? 0) - (a.gap_pp ?? a.metric_value ?? 0)
        : a.observed
          ? -1
          : 1,
    );
  }, [res.records]);
  return (
      <TableWrap caption="逐家公司明细">
        <thead>
          <tr>
            <th>公司</th>
            <th>组别</th>
            <th className="num">
              {gm.zh_name}（{plan.year}）
            </th>
            <th className="num">
              {om.zh_name}（{plan.year}）
            </th>
            <th className="num">
              {om.zh_name}（{nextYear}）
            </th>
            <th className="num">变化</th>
            <th>是否{eventZh}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const now = r.roa_pct ?? r.outcome_pct;
            const next = r.next_roa_pct ?? r.next_outcome_pct;
            const chg = r.change_pct ?? null;
            return (
              <tr key={r.code} className={r.observed ? 'row-accent' : ''}>
                <th scope="row">
                  {r.name}
                  <span className="code">{r.code}</span>
                </th>
                <td>{r.observed ? <span className="pill pill-accent">观察组</span> : <span className="pill">对照组</span>}</td>
                <td className="num">{fmtValue(r.gap_pp ?? r.metric_value, gm.unit)}</td>
                <td className="num">{fmtValue(now, om.unit)}</td>
                <td className="num">{fmtValue(next, om.unit)}</td>
                <td className={`num ${isNum(chg) ? (chg < 0 ? 'tone-down' : 'tone-up') : ''}`}>{fmtSigned(chg)}</td>
                <td>
                  <YesNo v={Boolean(r.event_hit ?? r.down)} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </TableWrap>
  );
}
