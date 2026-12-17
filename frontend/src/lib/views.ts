/**
 * 展示方案（view spec）：一个结果“怎么展示”的声明。
 *
 * 结论页和明细页不再按任务类型写死，而是由一组组件声明按顺序渲染。
 * 声明里只有组件名、结果引用和少量展示参数，没有任何数值：
 * 数字一律由组件从程序算好的结果里读取。
 *
 * 阶段 0：每种任务由 defaultViews() 给出默认方案，页面与重构前一致。
 * 以后模型或规则模板可以给出自己的方案，经 validateViews() 校验后渲染。
 */

/** 已注册的组件名。新增组件时同步登记到 components/results/registry.tsx。 */
export type ViewId =
  // 通用
  | 'excluded'
  | 'grid'
  // 图表组件（名称与 G2-12 方案的组件目录一致）
  | 'rank_strip'
  | 'waterfall'
  | 'funnel'
  | 'group_bars'
  | 'line'
  // 阶段 1：研究步骤按操作结果形状选用
  | 'multi_line'
  | 'multi_bar'
  | 'cash_vs_profit'
  | 'peer_gap'
  | 'share_bars'
  // 阶段 3：新操作的图
  | 'diff_bridge'
  | 'scatter'
  | 'threshold_bars'
  | 'coverage'
  // 同业排名
  | 'peer_missing'
  | 'peer_headline'
  | 'peer_stats'
  | 'peer_notes'
  | 'peer_table'
  // 杜邦分解
  | 'dupont_missing'
  | 'dupont_headline'
  | 'dupont_stats'
  | 'dupont_notes'
  | 'dupont_table'
  // 条件筛选
  | 'screen_headline'
  | 'screen_notes'
  | 'screen_table'
  // 分组比较
  | 'compare_empty'
  | 'compare_headline'
  | 'compare_stats'
  | 'compare_notes'
  | 'compare_table'
  // 单公司查询
  | 'lookup_missing'
  | 'lookup_headline'
  | 'lookup_stats'
  | 'lookup_table'
  // 多家公司对比（company_lookup 带 company_codes；图表复用 multi_line / multi_bar）
  | 'cmp_headline'
  | 'cmp_table'
  // G5-2R3：新增通用可视化模块（第一批 6 + 第二批 6）
  | 'factor_tree'
  | 'dumbbell'
  | 'period_heatmap'
  | 'quantile_band'
  | 'rank_path'
  | 'small_multiples'
  | 'box_plot'
  | 'diverging_bar'
  | 'stacked_bar'
  | 'indexed_trend'
  | 'histogram'
  | 'slope_chart';

export interface ViewSpec {
  component: ViewId;
  /** 引用的结果：快速回答为 'result'；研究步骤为操作结果编号（如 'R3'）。 */
  data?: string;
  /** 指标编号，例如折线图画哪个指标。 */
  metric?: string;
  /** 'half' 用于并排的小图，'full' 占满一行。 */
  size?: 'half' | 'full';
  /** 布局组件（grid）的子组件。 */
  children?: ViewSpec[];
  /** 折线图上要标出的年份（如拐点所在年份）与标注文字。 */
  mark?: { years: number[]; label?: string };
}

export interface ViewSet {
  summary: ViewSpec[];
  detail: ViewSpec[];
}

export const VIEW_LABEL: Partial<Record<ViewId, string>> = {
  line: '走势', multi_line: '多家走势', multi_bar: '同期对比', rank_strip: '同业位置', waterfall: '变化拆解',
  share_bars: '占营收比例', factor_tree: '因子分解', dumbbell: '两家对比', period_heatmap: '各季热力图',
  quantile_band: '同业区间', rank_path: '名次变化', small_multiples: '逐家走势', box_plot: '分布范围',
  diverging_bar: '各项影响', stacked_bar: '内部构成', indexed_trend: '相对基期', histogram: '公司分布', slope_chart: '首末两年',
  cash_vs_profit: '利润与现金流', peer_gap: '与同行的差距', diff_bridge: '差异拆解', scatter: '两项指标分布', threshold_bars: '门槛与家数', coverage: '数据覆盖',
  funnel: '筛选漏斗', group_bars: '分组比较',
};

export const MAX_VIEW_DEPTH = 4;
export const MAX_VIEW_NODES = 32;

/** 分解类型的显示名；未知类型显示其 kind。 */
export const DECOMPOSE_LABEL: Record<string, string> = {
  dupont: '杜邦分解', profit: '净利润变化拆解', expense_structure: '成本费用结构',
  ccc: '现金转换周期分解', fcf_change: '自由现金流变化', roa_two_factor: 'ROA 两因素分解',
  gross_profit_change: '毛利额变化', nwc_change: '净营运资本变化', expense_change: '期间费用变化',
  asset_growth_structure: '资产增长结构', net_borrowings_change: '借款净额变化',
  inventory_days_change: '存货周转天数变化', ar_days_change: '应收周转天数变化', rd_change: '研发投入变化',
};
