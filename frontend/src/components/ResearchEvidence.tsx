// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useRef, useState } from 'react';
import { useCatalog, useFriendlyText } from '../lib/catalog';
import { fmtExact } from '../lib/format';
import { api } from '../api';
import type { EvidenceDetail, Execution } from '../types';

type Entry = EvidenceDetail['entries'][number];
const digits = (s: string) => s.replace(/[^\d.]/g, '').replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');

/** 一条数字的计算依据：口径、公式、原始字段、精确值。深入研究与快速回答共用。 */
export function EvidenceEntry({e}: {e: Entry}) {
  const cat = useCatalog();
  return <article>
    <strong>{e.label} · {e.display}</strong>
    {e.definition && <p>{e.definition}</p>}
    {e.formula && <code title={e.formula}>{cat.prettyFormula(e.formula)}</code>}
    {e.inputs.length > 0 && <ul>{e.inputs.map(x =>
      <li key={x.field+x.year} title={`${x.field} = ${x.value ?? '缺失'}`}>{x.year} · {cat.prettyFormula(x.field)} = {fmtExact(x.value)}</li>)}</ul>}
    {e.exact && <div title={`精确值 ${e.exact}`}>精确值 ≈ {fmtExact(e.exact)}</div>}
    {e.period && <p>期末 {e.period.period_end} · 披露 {e.period.filed || '未知'} {e.period.accn}</p>}
  </article>;
}

export function ResearchEvidence({run, refs, close}: {run: string; refs: string[]; close: () => void}) {
  const [detail,setDetail] = useState<EvidenceDetail>();
  const [error,setError] = useState('');
  const rid = refs[0].split(':')[0];
  // 打开时把焦点移进依据，收起后回到刚才点的数字
  const from = useRef<HTMLElement | null>(null);
  const shut = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    from.current = document.activeElement as HTMLElement | null;
    shut.current?.focus({ preventScroll: true });
  }, []);
  const leave = () => { close(); from.current?.focus({ preventScroll: true }); };
  useEffect(() => {
    let alive = true;
    api.researchEvidence(run, rid).then(data => { if (alive) setDetail(data); })
      .catch(e => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [run, rid]);
  return <div className="rs-proof" role="group" aria-label="计算依据" onKeyDown={e => { if (e.key === 'Escape') leave(); }}>
    <div className="rs-proof-top"><b>计算依据</b><button type="button" className="link-btn" ref={shut} onClick={leave}>收起</button></div>
    {error || (!detail && '正在读取研究快照…')}
    {detail && <>
      {detail.entries.filter(e => refs.includes(e.ref)).map(e => <EvidenceEntry key={e.ref} e={e} />)}
      <details><summary>原始结果与来源</summary>
        {detail.summary.map((s,i) => <p key={i}>{s}</p>)}
        <p>金额币种 {detail.currency} · 快照 {detail.snapshot}</p>
      </details>
    </>}
  </div>;
}

/** 快速回答的计算依据：后端把方案编译成操作程序，按深入研究的证据接口返回。 */
export function QuickEvidence({ex, match}: {ex: Execution; match?: string}) {
  const [detail,setDetail] = useState<EvidenceDetail>();
  const [error,setError] = useState('');
  const [all,setAll] = useState(false);
  const friendly = useFriendlyText();
  const study = ex.e1?.study_id, rid = ex.e1?.result_id, sample = String(ex.plan?.sample || '');
  useEffect(() => {
    if (!study || !rid || !sample) return;
    let alive = true;
    setDetail(undefined); setError('');
    api.studyEvidence(study, rid, sample).then(data => { if (alive) setDetail(data); })
      .catch(e => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [study, rid, sample]);
  if (!study || !rid) return null;
  if (error) return <p className="small muted">{error}</p>;
  if (!detail) return <p className="small muted">正在读取计算依据…</p>;
  if (detail.ops_status !== 'replayable')
    return <p className="small muted">这个结果暂时无法逐项展示计算依据{detail.ops_reason ? `（${friendly(detail.ops_reason)}）` : ''}。结论和明细不受影响。</p>;
  // 先列出有原始字段的数字（单家公司的指标值），其余为统计量
  const hit = (e: Entry) => match != null && digits(e.display) === digits(match);
  const ordered = [...detail.entries].sort((a, b) => Number(hit(b)) - Number(hit(a)) || Number(b.inputs.length > 0) - Number(a.inputs.length > 0));
  const shown = all ? ordered : ordered.slice(0, ordered.some(hit) ? ordered.filter(hit).length : 4);
  return <div className="rs-proof quick-proof">
    {shown.map(e => <EvidenceEntry key={e.ref} e={e} />)}
    {ordered.length > shown.length &&
      <button type="button" className="link-btn" onClick={() => setAll(true)}>展开全部 {ordered.length} 个数字</button>}
    <details><summary>操作程序结果与来源</summary>
      {detail.summary.map((s,i) => <p key={i}>{s}</p>)}
      <p>操作 {detail.operation} · 操作集 {detail.ops_version} · 金额币种 {detail.currency} · 快照 {detail.snapshot}</p>
    </details>
  </div>;
}
