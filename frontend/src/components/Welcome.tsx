// 📡 Signals → https://194-242-56-10.sslip.io/m/gh
import type { ReactNode } from 'react';
import { useCatalog } from '../lib/catalog';
import { researchExamplePlan } from '../lib/researchExamples';
import { sampleFull, span } from '../lib/samples';
import type { SampleInfo } from '../types';

const KIND: Record<string, string> = {
  peer_compare: '排名', company_lookup: '走势', dupont: '拆解', screen: '筛选', compare: '分组',
};

/** 首页：刊头、一个问题、一行数据说明、输入框；第一次使用时在下面列三个能直接算的问题。 */
export function Welcome({ composer, showExamples, onPick, onPickResearch, modelConfigured, mode = 'rule', sample, onPickData, busy }: {
  composer: ReactNode;
  showExamples: boolean;
  onPick: (q: string) => void;
  onPickResearch?: (q: string, engine: 'auto' | 'rule') => void;
  modelConfigured?: boolean;
  mode?: 'rule' | 'model';
  sample?: SampleInfo;
  onPickData: () => void;
  busy: boolean;
}) {
  const { catalog } = useCatalog();
  if (!catalog) return null;
  const cov = catalog.coverage;
  const plan = researchExamplePlan(mode, Boolean(modelConfigured), catalog.companies.map((c) => c.name), cov.years[cov.years.length - 1], catalog.statement_template);
  // 只放 3 个：两个不同类型的快速回答 + 一个深入研究；全部由数据集实际覆盖拼出，保证能算
  const seen = new Set<string>();
  const quick = catalog.examples.filter((e) => (seen.has(e.task) ? false : (seen.add(e.task), true))).slice(0, 2);
  const items = [
    ...quick.map((e) => ({ q: e.question, kind: KIND[e.task] || '查询', research: false })),
    ...(plan.questions[0] ? [{ q: plan.questions[0], kind: '深入研究', research: true }] : []),
  ];
  return (
    <div className="front">
      <div className="front-head">
        <p className="front-motto" lang="en">Every number has a story.</p>
        <h1>你想从财报中了解什么？</h1>
        <button type="button" className="front-data" onClick={onPickData} disabled={busy} aria-label="更换数据">
          <span>{sampleFull(sample) || cov.industries.join('、')}</span>
          <span><b>{cov.company_count}</b> 家公司</span>
          <span><b>{span(cov.years)}</b> 年报</span>
          <u>更换</u>
        </button>
      </div>
      {composer}
      {showExamples && items.length > 0 && (
        <section className="front-index" aria-label="可以这样问">
          {items.map((c) => (
            <button key={c.q} type="button" disabled={busy} onClick={() => (c.research ? onPickResearch?.(c.q, plan.engine) : onPick(c.q))}>
              <small>{c.kind}</small>
              <span>{c.q.replace(/（[A-Za-z .&'-]+）/g, '')}</span>
            </button>
          ))}
        </section>
      )}
    </div>
  );
}
