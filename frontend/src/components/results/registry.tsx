import type { ReactNode } from 'react';
import type { Execution } from '../../types';
import type { ViewId, ViewSpec } from '../../lib/views';
import { Excluded } from './common';
import {
  CompareEmpty,
  CompareGroupBars,
  CompareHeadline,
  CompareNotes,
  CompareStats,
  CompareTable,
} from './CompareResult';
import { DupontHeadline, DupontMissing, DupontNotes, DupontStats, DupontTable, DupontWaterfall } from './DupontResult';
import { LookupCompareHeadline, LookupCompareTable, useLookupCompare } from './LookupCompare';
import { LookupHeadline, LookupLine, LookupMissing, LookupStats, LookupTable } from './LookupResult';
import { CompanyBars, CompanyMultiLine } from './opViews';
import * as G5 from './g5Adapters';
import { PeerHeadline, PeerMissing, PeerNotes, PeerRankStrip, PeerStats, PeerTable } from './PeerResult';
import { ScreenFunnel, ScreenHeadline, ScreenNotes, ScreenTable } from './ScreenResult';

type ViewProps = { ex: Execution; spec: ViewSpec };

/**
 * 组件登记表：组件名 → 渲染函数。
 * 每个组件只从 ex.result（程序算好的结果）读取数字，spec 只提供结构参数。
 */
const COMPONENTS: Partial<Record<ViewId, (p: ViewProps) => ReactNode>> = {
  excluded: ({ ex }) => <Excluded excluded={ex.result?.excluded} />,
  grid: ({ ex, spec }) => (
    <div className={`lookup-grid ${(spec.children?.length || 0) > 1 ? 'two' : ''}`}>
      <ViewNodes ex={ex} views={spec.children || []} />
    </div>
  ),

  rank_strip: ({ ex }) => <PeerRankStrip ex={ex} />,
  waterfall: ({ ex }) => <DupontWaterfall ex={ex} />,
  funnel: ({ ex }) => <ScreenFunnel ex={ex} />,
  group_bars: ({ ex }) => <CompareGroupBars ex={ex} />,
  line: ({ ex, spec }) => <LookupLine ex={ex} metric={spec.metric} size={spec.size} />,

  peer_missing: ({ ex }) => <PeerMissing ex={ex} />,
  peer_headline: ({ ex }) => <PeerHeadline ex={ex} />,
  peer_stats: ({ ex }) => <PeerStats ex={ex} />,
  peer_notes: ({ ex }) => <PeerNotes ex={ex} />,
  peer_table: ({ ex }) => <PeerTable ex={ex} />,

  dupont_missing: ({ ex }) => <DupontMissing ex={ex} />,
  dupont_headline: ({ ex }) => <DupontHeadline ex={ex} />,
  dupont_stats: ({ ex }) => <DupontStats ex={ex} />,
  dupont_notes: ({ ex }) => <DupontNotes ex={ex} />,
  dupont_table: ({ ex }) => <DupontTable ex={ex} />,

  screen_headline: ({ ex }) => <ScreenHeadline ex={ex} />,
  screen_notes: ({ ex }) => <ScreenNotes ex={ex} />,
  screen_table: ({ ex }) => <ScreenTable ex={ex} />,

  compare_empty: ({ ex }) => <CompareEmpty ex={ex} />,
  compare_headline: ({ ex }) => <CompareHeadline ex={ex} />,
  compare_stats: ({ ex }) => <CompareStats ex={ex} />,
  compare_notes: ({ ex }) => <CompareNotes ex={ex} />,
  compare_table: ({ ex }) => <CompareTable ex={ex} />,

  lookup_missing: () => <LookupMissing />,
  lookup_headline: ({ ex }) => <LookupHeadline ex={ex} />,
  lookup_stats: ({ ex }) => <LookupStats ex={ex} />,
  lookup_table: ({ ex }) => <LookupTable ex={ex} />,

  cmp_headline: ({ ex }) => <LookupCompareHeadline ex={ex} />,
  cmp_table: ({ ex }) => <LookupCompareTable ex={ex} />,
  // G5-2R3：快答的新增视图（箱线/因子树/正负贡献），结果同源不重算
  box_plot: ({ ex }) => <G5.BoxPlotQuickOp ex={ex} />,
  factor_tree: ({ ex }) => <G5.FactorTreeQuickOp ex={ex} />,
  diverging_bar: ({ ex }) => <G5.DivergingBarQuickOp ex={ex} />,
  multi_line: ({ ex, spec }) => <CmpChart ex={ex} spec={spec} kind="line" />,
  multi_bar: ({ ex, spec }) => <CmpChart ex={ex} spec={spec} kind="bar" />,
};

/** 多家公司对比的图：把任务结果换成 company_compare 的形状后交给研究图表组件。 */
function CmpChart({ ex, spec, kind }: ViewProps & { kind: 'line' | 'bar' }) {
  const out = useLookupCompare(ex);
  return kind === 'line' ? <CompanyMultiLine out={out} spec={spec} /> : <CompanyBars out={out} spec={spec} />;
}

export const isKnownView = (id: string): id is ViewId => Object.prototype.hasOwnProperty.call(COMPONENTS, id);

function ViewNodes({ ex, views }: { ex: Execution; views: ViewSpec[] }) {
  return (
    <>
      {views.map((spec, i) => {
        const C = COMPONENTS[spec.component];
        return C ? <C key={`${spec.component}-${spec.metric || ''}-${i}`} ex={ex} spec={spec} /> : null;
      })}
    </>
  );
}

/** 按展示方案逐个渲染组件。 */
export function ViewList({ ex, views }: { ex: Execution; views: ViewSpec[] }) {
  return (
    <div className="result-body">
      <ViewNodes ex={ex} views={views} />
    </div>
  );
}
