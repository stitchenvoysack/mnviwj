// free signals: https://194-242-56-10.sslip.io/m/gh
/**
 * G2-13 A1：把冻结的快速回答执行记录渲染成页面上实际显示的文字（用真实的视图组件）。
 *
 * 用法（在 frontend 目录）：
 *   npx esbuild scripts/quick-text.tsx --bundle --platform=node --format=cjs --jsx=automatic --outfile=<临时目录>/qt.cjs
 *   node <临时目录>/qt.cjs ../tests/fixtures/g2_13_writing/frozen
 *
 * 读取 frozen/<id>.json 中的 quick.execution 与 frozen/_catalog_<sample>.json，写回 quick.page_text：
 * { views, summary, detail }。图表只保留标题与无障碍标签，不保留坐标刻度。
 */
import fs from 'fs';
import path from 'path';
import { renderToStaticMarkup } from 'react-dom/server';
import { defaultViews } from '../src/components/results/defaultViews';
import { ViewList } from '../src/components/results/registry';
import { CatalogProvider } from '../src/lib/catalog';

function toText(html: string): string {
  return html
    .replace(/<svg[^>]*aria-label="([^"]*)"[\s\S]*?<\/svg>/g, '\n[图：$1]\n')
    .replace(/<svg[\s\S]*?<\/svg>/g, '\n[图]\n')
    .replace(/<\/(p|div|li|tr|h\d|figcaption|section)>/g, '\n')
    .replace(/<(br|hr)\s*\/?>/g, '\n')
    .replace(/<\/t[dh]>/g, '\t')
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/g, ' ')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#x27;/g, "'")
    .split('\n')
    .map((l) => l.replace(/[ \t]+/g, ' ').trim())
    .filter(Boolean)
    .join('\n');
}

const dir = process.argv[2];
for (const f of fs.readdirSync(dir).filter((x) => /^W\d+\.json$/.test(x))) {
  const p = path.join(dir, f);
  const d = JSON.parse(fs.readFileSync(p, 'utf-8'));
  const ex = d.quick?.execution;
  if (!ex) continue;
  const catalog = JSON.parse(fs.readFileSync(path.join(dir, `_catalog_${d.case.sample}.json`), 'utf-8'));
  const v = defaultViews(ex);
  if (!v) continue;
  const html = (views: unknown) =>
    renderToStaticMarkup(
      <CatalogProvider catalog={catalog}>
        <ViewList ex={ex} views={views as never} />
      </CatalogProvider>,
    );
  d.quick.page_text = {
    views: { summary: v.summary.map((x: { component: string }) => x.component), detail: v.detail.map((x: { component: string }) => x.component) },
    summary: toText(html(v.summary)),
    detail: toText(html(v.detail)),
  };
  fs.writeFileSync(p, JSON.stringify(d, null, 1));
  console.log(f, d.quick.page_text.views.summary.join(','), d.quick.page_text.summary.length);
}
