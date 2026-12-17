// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import type { QuickAnswer,
  SearchResult,
  QuestionLogItem,
  ScopeAdvice,
  Catalog,
  ConfirmResponse,
  ExportResponse,
  MandatoryBatch,
  ModelConfigStatus,
  ModelTestResponse,
  BuildJob,
  ImportMarket,
  ImportPreflight,
  MarketIndustry,
  SourceKeyStatus,
  DatasetStorage,
  IndustryOption,
  ParseResponse,
  ResearchRecord,
  ResearchProgress, EvidenceDetail, ResearchProjectItem, ResearchProjectDetail,
  SampleInfo, SecContactStatus,
  Workspace,
} from './types';

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(url, {
      credentials: 'include',
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    });
  } catch {
    throw new ApiError(0, 'network', '无法连接到服务。请确认 Line Item 仍在运行，然后重试。');
  }
  let data: any = {};
  try {
    data = await res.json();
  } catch {
    if (res.ok) throw new ApiError(0, 'invalid_response', '服务返回了不完整或无效的响应，请先核对原操作状态后再重试。');
  }
  if (!res.ok) {
    const detail = (data && data.detail) || {};
    const msg =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? '请求参数不合法'
          : String(detail.message || `服务没有完成这次操作（${res.status}），请重试。`);
    throw new ApiError(res.status, String(detail.code || 'http_error'), msg);
  }
  return data as T;
}

const post = <T>(url: string, body: unknown) => request<T>(url, { method: 'POST', body: JSON.stringify(body) });

export const api = {
  samples: () => request<{ default_sample: string; samples: SampleInfo[] }>('/api/v1/samples'),

  catalog: (sample: string) => request<Catalog>(`/api/v1/catalog?sample=${encodeURIComponent(sample)}`),

  workspace: (sample: string, studyId?: string | null) => {
    const qs = new URLSearchParams({ sample });
    if (studyId) qs.set('study_id', studyId);
    return request<Workspace>(`/api/v1/workspace?${qs}`);
  },

  reset: (sample: string) => post<Workspace>('/api/v1/workspace/reset', { sample }),

  parse: (p: { sample: string; question: string; mode: string; study_id?: string | null; project_id?: string | null; parent_entry_id?: string | null }) =>
    post<ParseResponse>('/api/v1/parse', p),

  confirm: (p: {
    sample: string;
    study_id?: string | null;
    candidate_digest: string;
    operation_id: string;
    expected_revision: number;
    project_id?: string | null;
    parent_entry_id?: string | null;
  }) => post<ConfirmResponse>('/api/v1/confirm', p),

  mandatory: (p: { sample: string; study_id: string; target_result_id?: string | null }) =>
    post<{ run: MandatoryBatch; mandatory_checks: MandatoryBatch[]; export_sig: unknown[] }>('/api/v1/mandatory-checks', p),

  exportStudy: (p: { sample: string; study_id: string }) => post<ExportResponse>('/api/v1/export', p),

  secContact: () => request<SecContactStatus>('/api/v1/sec-contact'),
  saveSecContact: (p: { name: string; email: string }) =>
    request<SecContactStatus>('/api/v1/sec-contact', { method: 'PUT', body: JSON.stringify(p) }),
  clearSecContact: () => request<SecContactStatus>('/api/v1/sec-contact', { method: 'DELETE' }),
  sourceKey: (market: 'jp' | 'kr') => request<SourceKeyStatus>(`/api/v1/source-keys/${market}`),
  saveSourceKey: (market: 'jp' | 'kr', key: string) =>
    request<SourceKeyStatus>(`/api/v1/source-keys/${market}`, { method: 'PUT', body: JSON.stringify({ key }) }),
  clearSourceKey: (market: 'jp' | 'kr') => request<SourceKeyStatus>(`/api/v1/source-keys/${market}`, { method: 'DELETE' }),
  industries: () => request<{ industries: IndustryOption[]; job: BuildJob | null }>('/api/v1/industries'),

  marketIndustries: (market: ImportMarket) =>
    request<{ industries: MarketIndustry[]; preflight: ImportPreflight; job: BuildJob | null }>(`/api/v1/industries?market=${market}`),

  buildMarketIndustry: (market: ImportMarket, key: string) => post<{ job: BuildJob }>('/api/v1/industries/build', { market, key }),

  importJob: () => request<{ job: BuildJob | null }>('/api/v1/industries/job'),

  cancelImport: () => post<{ job: BuildJob }>('/api/v1/industries/cancel', {}),

  buildIndustry: (sic: string) => post<{ job: BuildJob }>('/api/v1/industries/build', { sic }),

  buildCn: (name: string, codes: string) => post<{ job: BuildJob }>('/api/v1/cn/build', { name, codes }),

  datasets: () =>
    request<{ items: DatasetStorage[]; total_cache_bytes: Record<string, number>; shared_bytes: Record<string, number>; unreferenced_cache_bytes: number; note: string }>('/api/v1/datasets'),

  deleteDataset: (key: string, purgeCache = true) =>
    request<{ key: string; freed_sample_bytes: number; freed_cache_bytes: number }>(
      `/api/v1/datasets/${encodeURIComponent(key)}?purge_cache=${purgeCache ? 'true' : 'false'}`,
      { method: 'DELETE' },
    ),

  cleanupCache: () => post<{ freed_bytes: number; files_removed: number }>('/api/v1/datasets/cache/cleanup', {}),

  modelConfig: () => request<ModelConfigStatus>('/api/v1/model-config'),

  testModelConfig: (p: { base_url: string; model: string; api_key: string }) =>
    post<ModelTestResponse>('/api/v1/model-config/test', p),

  saveModelConfig: (p: { source: 'env' | 'custom'; remember: boolean; base_url: string; model: string; api_key: string }) =>
    request<ModelConfigStatus>('/api/v1/model-config', { method: 'PUT', body: JSON.stringify(p) }),

  researchProgress: (token: string) => request<ResearchProgress>(`/api/v1/research/progress/${token}`),
  researchCancel: (token: string) => post<ResearchProgress>(`/api/v1/research/progress/${token}/cancel`, {}),
  /** G2-13 A5：快速回答的一句话回答（按操作程序结果生成并核对，与导出报告同源） */
  studyAnswer: (study: string, rid: string, sample: string) => request<QuickAnswer>(`/api/v1/studies/${encodeURIComponent(study)}/answer/${encodeURIComponent(rid)}?sample=${encodeURIComponent(sample)}`),
  studyEvidence: (study: string, rid: string, sample: string) => request<EvidenceDetail>(`/api/v1/studies/${encodeURIComponent(study)}/evidence/${encodeURIComponent(rid)}?sample=${encodeURIComponent(sample)}`),
  researchEvidence: (run: string, rid: string) => request<EvidenceDetail>(`/api/v1/research/${encodeURIComponent(run)}/evidence/${encodeURIComponent(rid)}`),
  record: (id: string) => request<QuestionLogItem & { project_id?: string | null; entry_id?: string | null }>(`/api/v1/records/${encodeURIComponent(id)}`),
  fromQuick: (id: string, entryId: string | null) => post<ResearchRecord>(`/api/v1/records/${encodeURIComponent(id)}/research`, { entry_id: entryId }),
  researchStart: (body: { token: string; parent_run_id?: string; project_id?: string | null; parent_entry_id?: string | null; sample: string; question: string; mode: 'confirm' | 'auto'; engine: 'auto' | 'rule'; budget?: { model_calls: number } }) =>
    post<ResearchRecord>('/api/v1/research/start', body),

  search: (q: string) => request<SearchResult>(`/api/v1/search?q=${encodeURIComponent(q)}`),
  scopeAdvice: (sample: string, question: string) => post<ScopeAdvice>('/api/v1/scope-advice', { sample, question }),

  researchGet: (runId: string) => request<ResearchRecord>(`/api/v1/research/${encodeURIComponent(runId)}`),

  researchUpdate: (runId: string, expectedRevision: number) =>
    post<ResearchRecord>(`/api/v1/research/${encodeURIComponent(runId)}/update`, { expected_revision: expectedRevision }),

  researchConfirm: (runId: string, revision: number, token: string, auto = false) =>
    post<ResearchRecord>(`/api/v1/research/${encodeURIComponent(runId)}/confirm`, { expected_revision: revision, token, auto }),

  researchDecline: (runId: string, revision: number, token: string) =>
    post<ResearchRecord>(`/api/v1/research/${encodeURIComponent(runId)}/decline`, { expected_revision: revision, token }),

  /** G5-1 B4：预算耗尽后追加 N 次（原总额加 N，不重置用量）；token 为幂等请求号。 */
  extendBudget: (p: { run_id: string; additional_calls: number; expected_revision: number; token: string }) =>
    post<ResearchRecord>(`/api/v1/research/${encodeURIComponent(p.run_id)}/extend-budget`, {
      additional_calls: p.additional_calls, expected_revision: p.expected_revision, token: p.token }),

  researchProjects: (p: { query?: string; archived?: boolean; limit?: number; offset?: number; signal?: AbortSignal } = {}) => {
    const qs = new URLSearchParams();
    if (p.query) qs.set('q', p.query);
    if (p.archived) qs.set('archived', 'true');
    qs.set('limit', String(p.limit ?? 30));
    qs.set('offset', String(p.offset ?? 0));
    return request<{ items: ResearchProjectItem[]; total: number; limit: number; offset: number; all_total: number; archived_total: number }>(`/api/v1/research-projects?${qs}`, { signal: p.signal });
  },
  researchProject: (projectId: string, entryId?: string | null, historyOffset = 0) =>
    request<ResearchProjectDetail>(`/api/v1/research-projects/${encodeURIComponent(projectId)}?${new URLSearchParams({
      ...(entryId ? { entry_id: entryId } : {}), history_offset: String(historyOffset) })}`),
  renameResearchProject: (projectId: string, title: string, expectedRevision: number) =>
    request<ResearchProjectDetail>(`/api/v1/research-projects/${encodeURIComponent(projectId)}`, {
      method: 'PATCH', body: JSON.stringify({ title, expected_revision: expectedRevision }) }),
  archiveResearchProject: (projectId: string, archived: boolean, expectedRevision: number) =>
    request<ResearchProjectDetail>(`/api/v1/research-projects/${encodeURIComponent(projectId)}`, {
      method: 'PATCH', body: JSON.stringify({ archived, expected_revision: expectedRevision }) }),
  saveResearchAs: (projectId: string, entryId: string) =>
    post<ResearchProjectDetail>(`/api/v1/research-projects/${encodeURIComponent(projectId)}/save-as`, { entry_id: entryId }),
};
