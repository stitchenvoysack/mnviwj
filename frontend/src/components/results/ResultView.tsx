import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useCatalog } from '../../lib/catalog';
import { diffText, planRows } from '../../lib/plan';
import type { Dict, Execution, QuickAnswer as QuickAnswerResp, TaskId } from '../../types';
import { Disclosure } from '../ui';
import { ExecutionContext } from './common';
import { QuickEvidence } from '../ResearchEvidence';
import { api } from '../../api';
import { Comparison, ComparisonTrace } from './Comparison';
import { defaultViews } from './defaultViews';
import { shortName } from './opViews';
import { ViewList } from './registry';

function planMetricIds(plan: Dict): string[] {
  const ids = new Set<string>();
  if (plan.group_by?.metric) ids.add(plan.group_by.metric);
  if (plan.outcome?.metric) ids.add(plan.outcome.metric);
  if (plan.metric) ids.add(plan.metric);
  (plan.metrics || []).forEach((m: string) => ids.add(m));
  (plan.conditions || []).forEach((c: Dict) => ids.add(c.metric));
  if (plan.sort_by?.metric) ids.add(plan.sort_by.metric);
  (plan.chain_order || []).forEach((m: string) => ids.add(m));
  return [...ids];
}

/** Follow-up phrasings that the offline rule parser is known to handle. */
export function followUps(ex: Execution, years: number[], adjacent: number[], companies: Array<{ code: string; name: string }>, sample: string): string[] {
  const p = ex.plan;
  const out: string[] = [];
  const otherYear = (pool: number[]) => pool.filter((y) => y !== Number(p.year)).sort((a, b) => b - a)[0];
  switch (p.task as TaskId) {
    case 'compare': {
      out.push(Number(p.group_by?.threshold_pp) === 10 ? '门槛改成20个百分点' : '把阈值改成10个百分点');
      if (p.outcome?.metric !== 'roe') out.push('结果指标换成ROE');
      if (p.summary !== 'mean_diff') out.push('改成比较平均变化');
      const y = otherYear(adjacent);
      if (y) out.push(`换成${y}年`);
      break;
    }
    case 'peer_compare': {
      out.push(p.metric === 'roe' ? '改成资产负债率' : '换成ROE');
      const y = otherYear(years);
      if (y) out.push(`换成${y}年`);
      break;
    }
    case 'screen': {
      if (p.top_n !== 5) out.push('只看前5名');
      const y = otherYear(years);
      if (y) out.push(`换成${y}年`);
      break;
    }
    case 'dupont': {
      if ((p.chain_order || [])[0] !== 'equity_multiplier') out.push('用逆序替代');
      const by = Number(p.base_year ?? Number(p.year) - 1);
      if (years.includes(by - 1)) out.push(`改成${by - 1}到${by}年`);
      break;
    }
    case 'company_lookup': {
      if (!(p.metrics || []).includes('roe')) out.push('再加上ROE');
      const codes: string[] = Array.isArray(p.company_codes) ? p.company_codes : [];
      if (codes.length > 1) {
        // 多家公司对比：追加一家（最多 5 家），或收回到第一家
        const more = companies.find((c) => !codes.includes(c.code));
        if (more && codes.length < 5 && sample !== 'demo') out.push(`再加上${shortName(more.name)}`);
        const first = companies.find((c) => c.code === codes[0]);
        if (first) out.push(`只看${shortName(first.name)}`);
        break;
      }
      const other = companies.find((c) => c.code !== p.company_code);
      if (other && sample !== 'demo') out.push(`换成${other.name}`);
      break;
    }
  }
  return out;
}

/** G2-13 A5：先用一句话回答（程序按同一结果生成并逐条核对，导出报告开头是同一句）；取不到时不显示。 */
function QuickAnswer({ ex }: { ex: Execution }) {
  const [ans, setAns] = useState<QuickAnswerResp>();
  const study = ex.e1?.study_id, rid = ex.e1?.result_id, sample = String(ex.plan?.sample || '');
  useEffect(() => {
    if (!study || !rid || !sample) return;
    let alive = true;
    setAns(undefined);
    api.studyAnswer(study, rid, sample).then((d) => { if (alive) setAns(d); }).catch(() => { if (alive) setAns(undefined); });
    return () => { alive = false; };
  }, [study, rid, sample]);
  if (!ans?.lead || !ans.adds_to_page) return null; // 只是复述标题时不重复显示（导出报告里仍有这句回答）
  return (
    <div className="quick-answer">
      <p>{ans.lead}</p>
    </div>
  );
}

export function ResultView({ ex, followUpList, onFollowUp, more }: {
  ex: Execution;
  followUpList: string[];
  onFollowUp: (q: string) => void;
  /** 稳健性检查、报告等折叠行 */
  more?: ReactNode;
}) {
  const cat = useCatalog();
  const task = ex.plan.task as TaskId;
  const views = useMemo(() => defaultViews(ex), [ex]);
  const diffs = (ex.diff || []).map((d) => diffText(d, cat));
  if (!views) return <p className="muted">暂不支持展示该任务类型：{task}</p>;
  // 主要发现与注意事项在前，补充说明随后，再到图
  const at = views.summary.findIndex((v) => !/headline|notes|missing|empty/.test(v.component));
  const lead = at < 0 ? views.summary.length : at;
  return (
    <ExecutionContext.Provider value={ex}>
      <section className="result" id="result" aria-label="结果" key={ex.e1?.result_id}>
        <ViewList ex={ex} views={views.summary.slice(0, lead)} />
        <QuickAnswer ex={ex} />
        <ViewList ex={ex} views={views.summary.slice(lead)} />
        {ex.step_comparison && <Comparison cmp={ex.step_comparison} />}

        <div className="folds">
          <Disclosure summary={DETAIL[task] || '逐项数值'}><ViewList ex={ex} views={views.detail} /></Disclosure>
          <Disclosure summary="计算口径与依据">
            <div className="result-body">
              <dl className="plan-grid compact">
                {planRows(ex.plan, cat).map((r) => (
                  <div key={r.label} className="plan-row"><dt>{r.label}</dt><dd>{r.value}</dd></div>
                ))}
              </dl>
              {diffs.length > 0 && <p className="small">这次改动：{diffs.map((d) => `${d.field} ${d.from} → ${d.to}`).join('；')}</p>}
              <h3 className="sub-title">指标定义</h3>
              <ul className="formula-list">
                {planMetricIds(ex.plan).map((id) => {
                  const m = cat.metric(id);
                  return <li key={id}><b>{m.zh_name}</b><span>= {cat.prettyFormula(m.formula) || '—'}</span></li>;
                })}
              </ul>
              <h3 className="sub-title">每个数字的来源</h3>
              <QuickEvidence ex={ex} />
              {ex.step_comparison && <ComparisonTrace cmp={ex.step_comparison} />}
              <h3 className="sub-title">溯源编号</h3>
              <p className="small muted">问题由{ex.mode === 'model' ? ' AI 模型' : '内置规则'}理解，数字由程序计算；导出的复算包可以按这些编号离线重算并核对。</p>
              <dl className="id-grid">
                <dt>研究</dt><dd><code>{ex.e1?.study_id}</code></dd>
                <dt>方案</dt><dd><code>{ex.e1?.plan_id}</code></dd>
                <dt>结果</dt><dd><code>{ex.e1?.result_id}</code></dd>
                <dt>数据快照</dt><dd><code>{ex.snapshot_id}</code></dd>
                <dt>计算规则</dt><dd><code>v{ex.result?.version}</code></dd>
                <dt>样本公司</dt><dd>{ex.e1?.member_count ?? '—'} 家</dd>
              </dl>
            </div>
          </Disclosure>
          {more}
        </div>

        {followUpList.length > 0 && (
          <div className="followups" aria-label="接着问">
            {followUpList.map((q) => <button key={q} type="button" className="chip-btn" onClick={() => onFollowUp(q)}>{q}</button>)}
          </div>
        )}
      </section>
    </ExecutionContext.Provider>
  );
}

const DETAIL: Partial<Record<TaskId, string>> = {
  peer_compare: '全部公司的数值与排名', screen: '通过与未通过的公司', compare: '每家公司的数值与分组', dupont: '各因子的数值与贡献',
};
