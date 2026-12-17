/* Types mirror the FastAPI adapter (finance_lab/api.py) over StudyService v1. */

export type Dict = Record<string, any>;

export type Market = 'us' | 'cn' | 'jp' | 'kr' | 'uk' | 'xm';

export interface SampleInfo {
  key: string;
  title: string;
  description: string;
  market?: Market;
  built_at?: string;
  custom?: boolean;
  /** 退役的开发数据集：不进选择列表，旧研究仍可按它打开 */
  retired?: boolean;
  /** 不在列表和下拉框显示，仍可通过旧研究、搜索或行业页打开 */
  hidden?: boolean;
  replaced_by?: string;
}

export interface DatasetStorage {
  key: string;
  title?: string;
  market?: Market;
  built_at?: string;
  sample_bytes: number;
  cache_bytes: number;
  exclusive_cache_bytes: number;
  /** 另有季度数据；年度数值变化后需要重建 */
  has_periods: boolean;
  hidden?: boolean;
  deletable: boolean;
  delete_note: string | null;
}

/** 可按行业导入的非美股市场 */
export type ImportMarket = 'cn' | 'jp' | 'kr';

export interface MarketIndustry {
  key: string;
  sample: string;
  market: ImportMarket;
  zh: string;
  source_code: string;
  built: boolean;
  storage?: DatasetStorage | null;
  estimate: { companies: number; minutes: number; mb: number; confirm: boolean };
}

export interface ImportPreflight {
  ready: boolean;
  problems: Array<{ code: string; message: string }>;
  notes: string[];
}

export interface IndustryOption {
  sic: string;
  label: string;
  zh: string;
  template: 'general' | 'bank' | 'insurance';
  storage?: DatasetStorage | null;
  sample: string;
  built: boolean;
}

export interface BuildJob {
  sic: string;
  sample: string;
  label: string;
  state: 'running' | 'done' | 'failed' | 'cancelled';
  cancelling?: boolean;
  stage: string;
  done: number;
  total: number;
  message: string;
  error: { code: string; message: string } | null;
  result: { members: number; low_coverage?: Array<{ field: string; zh: string; pct: number }> } | null;
}

export interface MetricInfo {
  metric_id: string;
  zh_name: string;
  unit: string;
  category: string;
  formula: string;
  kind: string;
  available: boolean;
  missing_fields: string[];
  direction?: 'higher_better' | 'lower_better' | 'neutral';
  dimension?: string;
  dimension_zh?: string;
  applicable?: boolean;
  not_applicable_reason?: string | null;
}

export interface TaskInfo {
  task: TaskId;
  title: string;
  tagline: string;
  description: string;
  available: boolean;
}

export interface CompanyInfo {
  code: string;
  name: string;
  sub_industry: string | null;
  years: number[];
  /** 跨市场数据集中该公司的币种（USD、CNY、JPY、KRW）；单一币种数据集不返回 */
  currency?: string;
}

export interface Catalog {
  sample: string;
  title: string;
  description: string;
  coverage: {
    quarter_years?: number[];
    quarter_company_count?: number;
    quarter_note?: string;
    quarter_example?: string;
    years: number[];
    adjacent_years: number[];
    company_count: number;
    industries: string[];
    unit: string | null;
    scope: string | null;
    industry_standard: string | null;
    source_summary: string | null;
    field_count: number;
  };
  companies: CompanyInfo[];
  metrics: MetricInfo[];
  fields: Record<string, string>;
  tasks: TaskInfo[];
  examples: Array<{ task: TaskId; question: string }>;
  boundaries: string[];
  market?: Market;
  statement_template?: 'general' | 'bank' | 'insurance';
  selection?: {
    available: boolean;
    initial?: number;
    initial_zh?: string;
    stages?: Array<{ code: string; zh: string; count_in: number; excluded: number; count_out: number }>;
    final?: number;
    reconciled?: boolean;
    uses_later_info?: boolean;
    notes: string[];
  };
  model: { configured: boolean; model: string | null; source?: 'env' | 'custom' };
}

export interface ModelPreset {
  id: string;
  label: string;
  base_url: string;
  docs_url?: string;
}

export interface ModelConfigStatus {
  source: 'env' | 'custom';
  configured: boolean;
  model: string | null;
  base_url: string | null;
  env_configured: boolean;
  env_model: string | null;
  custom_configured: boolean;
  remembered: boolean;
  custom_model: string | null;
  custom_base_url: string | null;
  presets: ModelPreset[];
}

export interface ModelTestResponse {
  ok: boolean;
  code: string;
  message: string;
  latency_ms: number | null;
  final_url: string;
  model: string | null;
}

export type TaskId = 'compare' | 'peer_compare' | 'screen' | 'dupont' | 'company_lookup';

export type CandidateStatus =
  | 'executable'
  | 'executable_with_defaults'
  | 'clarify'
  | 'missing_data'
  | 'rejected'
  | 'invalid_plan'
  | 'backend_error'
  | string;

export interface ClarificationInfo {
  kind?: string;
  question: string;
  options?: string[];
  original_question?: string;
}

export interface DiffItem {
  field: string;
  old: unknown;
  new: unknown;
}

export interface Candidate {
  status: CandidateStatus;
  mode: string;
  summary_zh: string;
  explanation?: {
    formulas?: Record<string, string>;
    defaults_used?: string[];
    editable_fields?: string[];
    field_sources?: Record<string, string>;
  };
  plan?: Dict | null;
  diff?: DiffItem[];
  clarification?: ClarificationInfo | null;
  missing?: {
    reason: string;
    kind?: 'not_applicable';
    template_zh?: string;
    alternatives_zh?: string[];
    not_applicable?: Array<{ metric_id: string; zh_name: string; reason: string }>;
    missing_fields?: string[];
    missing_years?: number[];
    available_years?: number[];
  } | null;
  rejection?: { code?: string; reason: string } | null;
  error?: string;
  requires_confirmation: boolean;
  validation?: { ok: boolean; status: string; error?: string };
  model_version?: string | null;
}

export interface ParseResponse {
  study_id: string | null;
  revision: number;
  expected_revision: number;
  candidate_digest: string | null;
  operation_id: string | null;
  candidate: Candidate;
  pending_clarification: ClarificationInfo | null;
  parent_result_id?: string | null;
  question_id?: string | null;
  project_id?: string | null;
  entry_id?: string | null;
  scope_advice?: ScopeAdvice | null;
}

/** 问题超出当前数据集时的诊断与建议（/api/v1/scope-advice） */
export interface ScopeIssue {
  kind: 'company_elsewhere' | 'year_out_of_range' | 'metric_unavailable' | string;
  message: string;
  [k: string]: unknown;
}
export interface ScopeAction {
  type: 'switch_sample' | 'ask' | 'import' | string;
  label: string;
  sample?: string;
  question?: string;
  reason?: string;
  market?: string;
}
export interface ScopeAdvice {
  issues: ScopeIssue[];
  actions: ScopeAction[];
  current?: { title: string; years: number[]; company_count: number };
}

export type QuestionStatus =
  | 'submitted' | 'awaiting_confirmation' | 'needs_clarification' | 'needs_model'
  | 'out_of_scope' | 'done' | 'failed' | 'cancelled';
export interface QuestionLogItem {
  question_id: string;
  created_at: string;
  updated_at: string;
  mode: 'quick' | 'research' | 'followup' | string;
  engine: string | null;
  sample: string | null;
  sample_title: string | null;
  question: string;
  status: QuestionStatus;
  detail: string | null;
  study_id: string | null;
  result_id: string | null;
  run_id: string | null;
  operation_id: string | null;
  /** G4-1/G4.1：原样本/快照状态。非 current/snapshot_kept 时可查看历史结果，按原输入复算需当时版本。 */
  input_state?: 'current' | 'sample_changed' | 'metadata_changed' | 'quarter_changed' | 'entities_changed'
    | 'snapshot_kept' | 'sample_deleted' | 'unreadable' | 'unknown' | null;
  /** 研究记录保留的旧数据集版本标识（DV-...）。 */
  dataset_version?: string | null;
}

export interface StatTest {
  method: 'fisher_exact' | 'permutation_mean_diff' | string;
  suppressed?: boolean;
  p_suppressed_reason?: string | null;
  p_value?: number | null;
  p_value_fraction?: string | null;
  disclaimer?: string;
  n_permutations?: number;
  permutation_seed?: number;
}

export interface Execution {
  plan: Dict;
  mode: string;
  origin: 'user' | 'check';
  summary_zh: string;
  parent_plan_id: string | null;
  diff: DiffItem[];
  snapshot_id: string;
  result: Dict;
  moved_companies?: Array<{ code: string; name: string; from_observed?: boolean; to_observed?: boolean }>;
  universe_changes?: { added: string[]; removed: string[] };
  group_diff_pp?: number | null;
  display_stat_test?: StatTest;
  step_comparison?: StepComparison | null;
  e1: { study_id: string; plan_id: string; call_id?: string; result_id: string; member_count?: number };
}

export interface MandatoryCheck {
  check_id: string;
  task_id: string;
  check_type?: string;
  status: 'completed' | 'skipped' | 'failed' | string;
  ref_result_id: string;
  result_id?: string | null;
  reason?: string;
  reason_code?: string;
  summary_zh?: string;
  details?: Dict;
}

export interface MandatoryBatch {
  run_id: string;
  batch_no: number;
  checks_version?: string;
  primary_result_id: string;
  completed_count: number;
  skipped_count: number;
  failed_count: number;
  checks: MandatoryCheck[];
}

export interface AgentRun {
  run_id?: string;
  primary_result_id?: string;
  run_mode: string;
  degraded_mode?: boolean;
  stop_reason: string;
  stop_explanation: string;
  steps?: Dict[];
  supporting_evidence?: Dict[];
  contrary_evidence?: Dict[];
  alternative_perspective_evidence?: Dict[];
  inconclusive_evidence?: Dict[];
  mandatory_checks?: MandatoryBatch;
  budget?: { used_calls: number; max_calls: number; remaining_calls?: number };
  run_metrics?: {
    model_requests?: number;
    valid_proposals?: number;
    rejected_requests?: number;
    skipped_requests?: number;
    executed_checks?: number;
    completed_comparisons?: number;
  };
  open_questions?: Array<string | Dict>;
  created_at?: string;
}

export interface Workspace {
  study_id: string | null;
  snapshot_id: string;
  sample: string;
  revision: number;
  last_result_id: string | null;
  executions: Execution[];
  parent_execution?: Execution | null;
  pending_clarification?: ClarificationInfo | null;
  mandatory_checks: MandatoryBatch[];
  latest_agent_run: AgentRun | null;
  export_sig: unknown[];
}

export interface ConfirmResponse {
  status: string;
  study_id: string;
  revision: number;
  execution: Execution;
  executions: Execution[];
  export_sig: unknown[];
  project_id?: string;
  entry_id?: string;
}

export interface ExportResponse {
  study_id: string;
  snapshot_id: string;
  export_sig: unknown[];
  report_md: string;
  shareable: boolean;
  /** 来源转发授权未确认时为 missing_inputs：复算包只含来源清单与补齐说明 */
  replay_status?: 'missing_inputs';
  denied_sources?: string[];
  provenance_company_count: number;
  mandatory_checks_version?: string | null;
  download_zip_url: string;
  download_md_url: string;
}

export interface ComparisonItem {
  label: string;
  unit: string;
  kind: 'number' | 'rank' | 'count' | string;
  base: number | null;
  base_fraction: string | null;
  target: number | null;
  target_fraction: string | null;
  delta: number | null;
  delta_fraction: string | null;
  base_total?: number;
  target_total?: number;
}

export interface StepComparison {
  version: string;
  task: TaskId;
  changed_fields: string[];
  base_label: string;
  target_label: string;
  base_result_id: string;
  target_result_id: string;
  snapshot_id: string;
  summary_zh: string;
  items: ComparisonItem[];
  method: string;
}

// ---------------- G1-D 研究循环 ----------------
export interface ResearchStep {
  op: string;
  args: Record<string, unknown>;
  reason?: string;
  actor: 'rule' | 'model' | 'guard' | 'user';
  round: number;
  sub_question?: string | null;
}

export interface ResearchSignal {
  code: string;
  message: string;
  metric?: string;
}

export interface ResearchResult {
  result_id: string;
  op: string;
  args: Record<string, unknown>;
  reason?: string | null;
  output: Record<string, unknown>;
  signals: ResearchSignal[];
  digest: string;
  summary: string[];
}

export interface ResearchAction {
  actor: string;
  action: string;
  round: number;
  at: string;
  reason: string;
  steps?: string[];
  notes?: string[];
  clarification?: { question?: string; options?: string[] } | null;
}

export interface FilingReport {
  name: string;
  code: string;
  year: number;
  accession: string;
  filed: string;
  period_end: string;
  url: string;
  facts: Array<{ ref: string; metric: string; label: string; display: string }>;
  passages: Array<{
    kind: 'management' | 'segment' | 'risk' | 'policy';
    section: string;
    reading: string;
    excerpt: string;
    anchor: string;
  }>;
}

export interface ResearchProgress {stage: string; completed: number; total: number; cancelling: boolean;
  /** 研究进行中模型流式返回的思考内容（只用于等待界面展示，不保存、不作为证据） */
  thinking?: string; model_calls?: number; model_active?: boolean; run_id?: string; status?: string}
export interface EvidenceDetail {
  summary: string[]; snapshot: string; currency: string; operation: string | null;
  /** 快速回答：编译成操作程序的情况（replayable / not_compiled / not_equivalent）。 */
  ops_status?: string; ops_reason?: string | null; ops_version?: string;
  entries: Array<{ ref: string; label: string; display: string; exact: string; company?: string;
    formula?: string; definition?: string; period?: {filed?: string; period_end?: string; accn?: string};
    inputs: Array<{field: string; year: number; value: string | null}> }>;
}

export interface UpdateValue {
  id: string;
  value: { value: number; fraction: string } | null;
  missing_reason?: string | null;
  available_on?: string | null;
  evidence?: string[];
  [key: string]: unknown;
}

export interface UpdateComparisonEntry {
  year: number;
  previous: UpdateValue | null;
  current: UpdateValue;
  delta: { value: number; fraction: string } | null;
  kind?: 'restatement' | 'adjustment';
  reason?: string;
  incomparable?: string | null;
  value_changed?: boolean;
  evidence_changed?: boolean;
}

export interface ResearchUpdateComparison {
  version: string;
  previous_run_id: string;
  current_run_id: string;
  metric_name: string;
  unit: string;
  currency: string;
  rolling: boolean;
  added_years: number[];
  removed_years: number[];
  withdrawn_years?: number[];
  latest: (UpdateComparisonEntry & { previous_year: number }) | null;
  adjustments: UpdateComparisonEntry[];
  incomparable: UpdateComparisonEntry[];
  summary: string[];
  changed: boolean;
}

export interface ResearchRecord {
  project_id?: string;
  entry_id?: string;
  update_capability?: { supported: boolean; fixed_period?: boolean; note?: string; reason?: string };
  update_notice?: { status: 'latest' | 'unchanged'; text: string };
  update_of?: { run_id: string; revision: number; snapshot_id: string; plan_digest: string; version: string };
  update_comparison?: ResearchUpdateComparison;
  source_quick?: {study_id: string; result_id: string; question_id: string};
  scope_advice?: ScopeAdvice | null;
  parent_run_id?: string;
  followup?: string;
  reused?: Array<{result_id: string; parent_result_id: string}>;
  /** G2-13 A6：连续研究的上下文；沿用 / 改变的条件，总结的跨轮来源与只作历史记录的轮次 */
  continuation?: Continuation;
  filing_evidence?: { version: string; reports: FilingReport[] };
  run_id: string;
  version: string;
  question: string;
  sample: string;
  snapshot?: { id?: string; sample_title?: string; [k: string]: unknown } | null;
  mode: 'confirm' | 'auto';
  engine: 'rule' | 'model';
  status:
    | 'awaiting_confirmation'
    | 'done'
    | 'cancelled'
    | 'budget_exhausted'
    | 'needs_clarification'
    | 'needs_model'
    | 'missing_data'
    | 'rejected'
    | 'failed'
    | 'new';
  revision: number;
  /** 仅在读取时附带：这项研究正在执行（重新打开页面后据此接上进度），不属于研究记录。 */
  running?: { token: string; elapsed: number };
  /** 仅在读取时附带：上次执行时服务中断，结果没有保存，可重新确认。 */
  interrupted?: boolean;
  budget: { model_calls: number; op_steps: number; review_rounds: number | null };
  usage: { model_calls: number; extra_calls?: number; successes?: number; failures?: number; latency_ms?: number; prompt_tokens?: number; completion_tokens?: number; tokens_known?: boolean };
  understanding: {
    source?: string;
    intent?: string;
    reason?: string | null;
    rule_confidence?: string;
    topic?: string;
    defaults_used?: string[];
    clarification?: { question?: string; options?: string[] } | null;
    model_error?: string;
    model_notes?: string[];
    errors?: string[];
  } | null;
  sub_questions: Array<{ id: string; text: string; why?: string }>;
  hypotheses?: ResearchHypothesis[];
  steps: ResearchStep[];
  results: ResearchResult[];
  pending: { kind: 'plan' | 'review'; steps: ResearchStep[]; reason?: string } | null;
  actions: ResearchAction[];
  limitations: Array<{ result_id: string | null; code: string; text: string; addressed?: boolean; addressed_by?: string; also?: string[] }>;
  unfinished: string[];
  guards: Array<{ step: string; covers: string; reason: string }>;
  conclusion?: ResearchConclusion | null;
  /** 模型选出的关键图（G2-12）。后端尚未提供；缺省时前端按结论引用自动挑选。 */
  view_plan?: { featured?: Array<{ data: string; component?: string; metric?: string; sub_question?: string }> } | null;
}

export interface ResearchConclusion {
  version: string;
  source: 'model' | 'rule';
  facts: Array<{ id: string; text: string; refs: string[]; values?: Record<string, string> }>;
  interpretations: Array<{ id: string; text: string; based_on: string[] }>;
  answers: Array<{ sub_question: string; facts: string[]; interpretations: string[]; plain?: { text: string; based_on: string[] };
    /** G2-13 A4：模型为该子问题指定的图（结果或发现编号），由程序核对后采用 */
    figure?: string }>;
  plain?: Record<string, { text: string; based_on: string[] }>;
  takeaway?: { text: string; based_on: string[] } | null;
  dropped: Array<{ id: string; text?: string; errors: string[]; layer: string }>;
  attempts: Array<{ attempt: number; facts: number; interpretations: number }>;
  model_error?: string;
  /** G2-13 A3：由已核对结论排好的内容块；没有时按旧写法渲染。 */
  blocks?: ContentBlocks;
  /** G2-13 A4：撰写阶段的提示词与写作指南版本、请求数、耗时与用量 */
  writer?: { prompt_version: string; guide_version: string; calls: number; latency_ms: number;
    prompt_tokens: number; completion_tokens: number };
  /** G2-13 A2：程序提取的发现；数值编号 Xk:名称 按公式可还原到计算结果。 */
  findings?: { version: string; items: Array<{ id: string; values: Record<string, { formula: FindingFormula }> }> };
}

export type FindingFormula =
  | { op: 'pick'; src: string; path: Array<string | number> }
  | { op: string; args: string[] };

/** 内容块协议（版本见 version）。块里只有编号与结构参数，数字来自已核对的事实与计算结果。 */
export interface ContentBlocks {
  version: string;
  items: ContentBlock[];
}

export type ContentBlock =
  | { id: string; type: 'answer'; source: 'takeaway' | 'plain' | 'fact'; text: string; based_on: string[]; sub_question?: string }
  | { id: string; type: 'notice'; kind: string; text: string; finding?: string }
  | { id: string; type: 'section'; sub_question: string | null; title: string }
  | { id: string; type: 'paragraph'; kind: 'plain' | 'interpretation'; sub_question: string | null; text: string; based_on: string[] }
  | {
      id: string;
      type: 'figure';
      sub_question: string | null;
      result: string;
      component: string;
      metric?: string;
      /** 模型指定、程序核对通过的图 */
      chosen_by?: 'model';
      mark?: { years: number[]; label?: string };
      finding?: string;
      fact?: string | null;
    }
  | { id: string; type: 'evidence'; sub_question: string | null; facts: string[]; interpretations: string[] }
  | { id: string; type: 'limits'; items: Array<{ text: string; finding?: string; kind?: string }> };

export interface ResearchProjectItem {
  project_id: string;
  title: string;
  title_source: 'auto' | 'user';
  head_entry_id: string | null;
  sample: string | null;
  subtitle: string | null;
  status: string;
  archived: boolean;
  created_at: string;
  activity_at: string;
  revision: number;
  running?: boolean;
  head?: { kind: string; result_id: string | null; run_id: string | null; study_id: string | null } | null;
}

export interface ResearchEntry {
  entry_id: string;
  project_id: string;
  parent_entry_id: string | null;
  source_entry_id: string | null;
  kind: string;
  question_id: string | null;
  study_id: string | null;
  result_id: string | null;
  run_id: string | null;
  request_id: string | null;
  question: string | null;
  summary: string | null;
  status: string;
  created_at: string;
}

export interface ResearchProjectDetail {
  project: ResearchProjectItem;
  entries: ResearchEntry[];
  history_total: number;
  history_limit: number;
  history_offset: number;
  selected_entry_id: string | null;
  selected_entry: ResearchEntry | null;
  outcomes: ResearchOutcome[];
  attempts: Array<Pick<ResearchEntry, 'entry_id' | 'kind' | 'created_at' | 'question' | 'status'>>;
}

/** 折叠后的一次有效成果：待确认、澄清、重试都已并入。 */
export interface ResearchOutcome {
  entry_id: string;
  parent_entry_id: string | null;
  kind: string;
  label: string;
  question: string | null;
  created_at: string;
  latest: boolean;
}

export interface HypothesisEvidence {
  check_id: string;
  role: 'support' | 'refute';
  kind: string;
  desc: string;
  outcome: 'holds' | 'fails' | 'missing';
  refs: string[];
  values: Record<string, string>;
  reason?: string;
}

export interface ResearchHypothesis {
  id: string;
  text: string;
  scope: 'in_data' | 'out_of_data';
  premise?: boolean;
  guide?: string | null;
  requires?: string[];
  next_step?: string | null;
  status?: 'supported' | 'contradicted' | 'insufficient' | 'out_of_scope';
  note?: string;
  supporting?: HypothesisEvidence[];
  contradicting?: HypothesisEvidence[];
  missing?: HypothesisEvidence[];
}

export interface SourceKeyStatus {
  market: 'jp' | 'kr';
  configured: boolean;
  /** panel：界面填写；env：环境变量或 .env */
  source: 'panel' | 'env' | null;
  env_name: string;
}

export interface SecContactStatus {
  configured: boolean;
  /** panel：界面填写；env：环境变量或 .env */
  source: 'panel' | 'env' | null;
  name: string | null;
  email_masked: string | null;
  env_preview?: string;
}

/** /api/v1/search：按公司或行业找数据集 */
export interface SearchResult {
  companies: Array<{ code: string; name: string; ticker: string | null; sample: string; sample_title: string; years: number[] }>;
  samples: Array<{ sample: string; title: string }>;
}

/** G2-13 A5：快速回答的已核验回答（来自 /studies/{id}/answer/{rid}） */
export interface QuickAnswer {
  status: 'replayable' | 'not_compiled' | 'not_equivalent' | 'unchecked' | string;
  reason?: string | null;
  lead: string | null;
  /** 一句话回答比页面原有标题多出信息（开头来自拐点、拆解等发现）；只是复述单值、排名或筛选名单时为 false */
  adds_to_page: boolean;
  answer: (Pick<ResearchConclusion, 'facts' | 'interpretations' | 'blocks'> & { format: string; currency: string }) | null;
}

export interface Continuation {
  version: string;
  kind: 'condition' | 'followup' | 'summary';
  state: { companies: string[]; years: number[]; metrics: string[] };
  changes: Array<{ item: string; key: string; before: string; after: string; status: 'kept' | 'changed' | 'switched' }>;
  chain: string[];
  sources?: Array<{ result_id: string; digest: string; matches?: boolean;
    same_as?: { run_id: string; round: number; result_id: string; digest: string } }>;
  history?: Array<{ run_id: string; round: number; reason: string }>;
}
