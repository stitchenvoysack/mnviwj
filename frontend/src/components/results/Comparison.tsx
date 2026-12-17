// free signals: https://194-242-56-10.sslip.io/m/gh
import { useCatalog } from '../../lib/catalog';
import { fmtGap, fmtValue, gapDigits, isNum, signOf } from '../../lib/format';
import type { ComparisonItem, StepComparison } from '../../types';

function value(it: ComparisonItem, v: number | null, total?: number): string {
  if (!isNum(v)) return '—';
  switch (it.kind) {
    case 'rank':
      return total ? `${v} / ${total}` : String(v);
    case 'count':
      return `${v} 家`;
  }
  return fmtValue(v, it.unit);
}

function delta(it: ComparisonItem): { text: string; dir: 'up' | 'down' | 'flat' } {
  const d = it.delta;
  if (!isNum(d)) return { text: '—', dir: 'flat' };
  const sign = signOf(d, gapDigits(it.unit));
  if (!sign) return { text: '不变', dir: 'flat' };
  if (it.kind === 'rank') return d < 0 ? { text: `前进 ${-d} 位`, dir: 'up' } : { text: `后退 ${d} 位`, dir: 'down' };
  if (it.kind === 'count') return { text: `${d > 0 ? '+' : '−'}${Math.abs(d)} 家`, dir: 'flat' };
  return { text: `${sign}${fmtGap(d, it.unit)}`, dir: d > 0 ? 'up' : 'down' };
}

export function Comparison({
  cmp,
}: {
  cmp: StepComparison;
}) {
  const { humanize } = useCatalog();
  return (
    <div className="compare-block">
      <div className="block-label">和上一次结果相比</div>
      <p className="answer">{humanize(cmp.summary_zh)}</p>
      <div className="ctable-wrap">
        <table className="ctable">
          <thead>
            <tr>
              <th>指标</th>
              <th className="num">{cmp.base_label}</th>
              <th className="num">{cmp.target_label}</th>
              <th className="num">变化</th>
            </tr>
          </thead>
          <tbody>
            {cmp.items.map((it) => {
              const d = delta(it);
              return (
                <tr key={it.label}>
                  <th scope="row">{humanize(it.label)}</th>
                  <td className="num">{value(it, it.base, it.base_total)}</td>
                  <td className="num">{value(it, it.target, it.target_total)}</td>
                  <td className={`num delta-${d.dir}`}>{d.text}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="footnote">差值按两次结果的精确值计算，展示时才四舍五入。</p>
    </div>
  );
}

/** Evidence binding for the step comparison, shown under 口径与溯源. */
export function ComparisonTrace({ cmp }: { cmp: StepComparison }) {
  return (
    <>
      <h3 className="sub-title">和上一次结果相比的依据</h3>
      <p className="small muted">
        差值由服务端读取两次结果中保存的精确分数直接相减，不使用页面上四舍五入后的数字；导出报告和复算包会同时记录这段对比。
      </p>
      <dl className="id-grid">
        <dt>{cmp.base_label}</dt>
        <dd>
          <code>{cmp.base_result_id}</code>
        </dd>
        <dt>{cmp.target_label}</dt>
        <dd>
          <code>{cmp.target_result_id}</code>
        </dd>
        <dt>数据快照</dt>
        <dd>
          <code>{cmp.snapshot_id}</code>
        </dd>
      </dl>
    </>
  );
}
