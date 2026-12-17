// free signals: https://194-242-56-10.sslip.io/m/gh
import { DupontBridge } from './SharedFigures';
import { useCatalog } from '../../lib/catalog';
import { fmtNum, fmtSigned, fmtValue } from '../../lib/format';
import type { Dict, Execution } from '../../types';
import { Callout, Stat, Term } from '../ui';
import { Notes } from '../Notes';
import { Frame } from './g5Views';
import { Headline, TableWrap } from './common';

type P = { ex: Execution };

const FACTOR_PLAIN: Record<string, string> = {
  net_profit_margin_parent: '盈利能力（每 100 元收入赚多少归母净利润）',
  asset_turnover: '运营效率（资产周转得快不快）',
  equity_multiplier: '财务杠杆（用了多少负债）',
};

function useDupont(ex: Execution) {
  const cat = useCatalog();
  const res = ex.result || {};
  const g: Dict = res.groups?.[0] || {};
  const r: Dict = res.records?.[0] || {};
  const name = g.target_name || r.name || cat.companyName(ex.plan.company_code);
  const order: string[] = r.chain_order || ex.plan.chain_order || [];
  const contrib: Record<string, number> = r.contributions_pp || {};
  const rev: Record<string, number> = r.reverse_contributions_pp || {};
  const dom: string[] = r.dominant_factors || [];
  const delta = Number(r.delta_roe_pp);
  return { cat, res, r, name, order, contrib, rev, dom, delta };
}

export const dupontAvailable = (ex: Execution) => Boolean(ex.result?.groups?.[0]?.available);

export function DupontMissing({ ex }: P) {
  const { res, name } = useDupont(ex);
  return (
    <Callout tone="warn" title={`${name} 缺少杜邦分解所需的数据`}>
      需要两年的营业收入、总资产、归母净利润和归母权益。{Object.values(res.excluded || {}).join('；')}
    </Callout>
  );
}

export function DupontHeadline({ ex }: P) {
  const { cat, r, name, contrib, dom, delta } = useDupont(ex);
  return (
    <Headline>
      <b>{name}</b> 的归母 ROE 从 {r.base_year} 年的 {fmtNum(r.roe_base_pct)}% 变为 {r.target_year} 年的{' '}
      {fmtNum(r.roe_curr_pct)}%，{delta >= 0 ? '上升' : '下降'} <b className="txt-accent">{fmtNum(Math.abs(delta))} 个百分点</b>。
      变化主要来自<b>{dom.map((f) => cat.metricName(f)).join('、')}</b>
      {dom.length === 1 && <>（{fmtSigned(contrib[dom[0]])} 个百分点），即{FACTOR_PLAIN[dom[0]] || ''}</>}。
    </Headline>
  );
}

export function DupontStats({ ex }: P) {
  const { r, delta } = useDupont(ex);
  return (
    <div className="stat-row">
      <Stat label={`${r.base_year} 年 ROE`} value={`${fmtNum(r.roe_base_pct)}%`} />
      <Stat label={`${r.target_year} 年 ROE`} value={`${fmtNum(r.roe_curr_pct)}%`} />
      <Stat label="变化" value={`${fmtSigned(delta)} 个百分点`} tone={delta >= 0 ? 'up' : 'down'} />
      <Stat
        label={<Term tip="连环替代法按顺序逐个替换因子，替换顺序可能影响各因子分到的贡献。系统也算了逆序结果作对照。">顺序敏感性</Term>}
        value={r.order_sensitive ? '有影响' : '无影响'}
        sub={r.order_sensitive ? '正序和逆序的主导因子不同' : '正序和逆序结论一致'}
      />
    </div>
  );
}

/** 瀑布图：读取拆解结果（起点、各因子贡献、终点）。 */
export function DupontWaterfall({ ex }: P) {
  const { r, order, contrib } = useDupont(ex);
  return (
    <Frame title="变化来自哪里" note="单位：个百分点"><DupontBridge data={r} order={order} contributions={contrib} /></Frame>
  );
}

export function DupontNotes({ ex }: P) {
  const { cat, r, rev } = useDupont(ex);
  return (
    <>
      {r.order_sensitive && (
        <Notes items={[`换一种替代顺序，主导因子会变成${(r.reverse_dominant_factors || []).map((f: string) => cat.metricName(f)).join('、')}，解读时请同时参考两种顺序。`]} />
      )}
      <p className="footnote">
        {r.identity_exact ? '三项贡献之和与 ROE 变化按精确分数核对完全相等。' : '注意：三项贡献之和与 ROE 变化未能精确对上。'}
        逆序贡献：{Object.entries(rev).map(([f, v]) => `${cat.metricName(f)} ${fmtSigned(v)}`).join('，')}。
      </p>
    </>
  );
}

export function DupontTable({ ex }: P) {
  const cat = useCatalog();
  const r: Dict = ex.result?.records?.[0] || {};
  const order: string[] = r.chain_order || [];
  if (!order.length) return <p className="muted">无可展示的分解数据。</p>;
  return (
    <TableWrap caption="杜邦因子明细">
      <thead>
        <tr>
          <th>因子</th>
          <th>含义</th>
          <th className="num">{r.base_year} 年</th>
          <th className="num">{r.target_year} 年</th>
          <th className="num">对 ROE 的贡献（正序）</th>
          <th className="num">贡献（逆序）</th>
        </tr>
      </thead>
      <tbody>
        {order.map((f) => {
          const m = cat.metric(f);
          return (
            <tr key={f}>
              <th scope="row">{m.zh_name}</th>
              <td className="muted small">{FACTOR_PLAIN[f]}</td>
              <td className="num">{fmtValue(r.base_factors?.[f], m.unit, 3)}</td>
              <td className="num">{fmtValue(r.curr_factors?.[f], m.unit, 3)}</td>
              <td className={`num ${Number(r.contributions_pp?.[f]) < 0 ? 'tone-down' : 'tone-up'}`}>
                {fmtSigned(r.contributions_pp?.[f], 3)} pp
              </td>
              <td className="num">{fmtSigned(r.reverse_contributions_pp?.[f], 3)} 个百分点</td>
            </tr>
          );
        })}
        <tr className="row-total">
          <th scope="row">归母 ROE</th>
          <td className="muted small">净利率 × 周转率 × 权益乘数</td>
          <td className="num">{fmtNum(r.roe_base_pct, 3)}%</td>
          <td className="num">{fmtNum(r.roe_curr_pct, 3)}%</td>
          <td className="num">{fmtSigned(r.delta_roe_pp, 3)} 个百分点</td>
          <td className="num">{fmtSigned(r.delta_roe_pp, 3)} 个百分点</td>
        </tr>
      </tbody>
    </TableWrap>
  );
}
