// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import type { FilingReport } from '../types';

const labels = {
  management: '管理层解释',
  segment: '分部口径',
  risk: '风险因素',
  policy: '报表附注',
};

export function FilingEvidence({ reports }: { reports: FilingReport[] }) {
  if (!reports.length) return null;
  return (
    <section className="rs-filings" aria-label="年报原文">
      <h3>年报原文</h3>
      <p className="muted small">
        按计算结果关联同一财年的披露。分部解释只适用于该业务，不能据此认定集团利润变化的原因。下方中文为摘述。
      </p>
      {reports.map((report) => (
        <details key={report.accession}>
          <summary>{report.name} · {report.year} 财年 · {report.passages.length} 处摘录</summary>
          <p className="small muted">10-K · 期末 {report.period_end} · 披露 {report.filed} · {report.accession}</p>
          <strong>关联的合并口径计算</strong>
          <ul>
            {report.facts.map((fact) => (
              <li key={fact.ref} title={fact.ref}>{fact.label} · {fact.display} <small>{fact.ref.split(':')[0]}</small></li>
            ))}
          </ul>
          {report.passages.map((p) => (
            <article key={p.section}>
              <strong>{labels[p.kind]}</strong> · {p.section}
              <p>{p.reading}</p>
              <blockquote lang="en">{p.excerpt}</blockquote>
              <a href={report.url + p.anchor} target="_blank" rel="noopener noreferrer">在 SEC 年报中定位原文 ↗</a>
            </article>
          ))}
          <p className="muted small">若浏览器未自动定位，可在年报内搜索上方英文短句，并核对章节。</p>
        </details>
      ))}
    </section>
  );
}
