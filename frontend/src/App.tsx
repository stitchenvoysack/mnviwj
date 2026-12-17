// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useSampleSwitch, useProjectHistory, useRecordUrl } from './lib/useRecords';
import { useResearchProgress } from './lib/useResearchProgress';
import { Brand } from './components/Brand';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api } from './api';
import { Composer, type FollowTarget } from './components/Composer';
import { DataCard, DataPicker } from './components/DataPicker';
import { EngineMenu } from './components/EngineMenu';
import { ProjectHeader } from './components/ProjectHeader';
import { QuickResult } from './components/QuickResult';
import { HelpDrawer } from './components/HelpDrawer';
import { ModelSettingsModal } from './components/ModelSettingsModal';
import { PlanReview } from './components/PlanReview';
import { Q_STATUS } from './lib/questionStatus';
import { ScopeAdvice } from './components/ScopeAdvice';
import { ResearchPending, ResearchView } from './components/ResearchView';
import { followUps } from './components/results/ResultView';
import { Sidebar } from './components/Sidebar';
import { Welcome } from './components/Welcome';
import { Callout, Spinner } from './components/ui';
import { CatalogProvider } from './lib/catalog';
import { confirmationChanges, quarterlyTarget, sameConfirmation, type ConfirmationContext } from './lib/confirmation';
import { setCurrency } from './lib/format';
import { periodOf, sampleFull, sampleShort } from './lib/samples';
import { recoveryNotice } from './lib/recovery';
import { IndustryImport } from './components/IndustryImport';
import type { QuestionLogItem, ScopeAdvice as ScopeAdviceData, AgentRun, Catalog, Execution, ExportResponse, MandatoryBatch, ModelConfigStatus, ParseResponse, ResearchProjectDetail, ResearchRecord, SampleInfo, Workspace } from './types';

const errMsg = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback);

function scrollToId(id: string) {
  window.requestAnimationFrame(() => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
}

/** 点过的按钮随方案一起消失时，焦点会掉回页面开头；改放到正文，键盘用户接着读结果。 */
function keepFocusInMain() {
  window.setTimeout(() => {
    if (document.activeElement === document.body) document.querySelector<HTMLElement>('main')?.focus({ preventScroll: true });
  }, 50);
}

/** 方案卡片出现后，确保“确认方案”按钮不被吸底输入框挡住。 */
function revealPlanActions() {
  window.setTimeout(() => {
    const actions = document.querySelector('#plan .plan-actions');
    if (!actions) return;
    const docked = document.querySelector('.composer.docked');
    const limit = window.innerHeight - (docked?.getBoundingClientRect().height || 0) - 12;
    const r = actions.getBoundingClientRect();
    if (r.bottom > limit) window.scrollBy({ top: r.bottom - limit, behavior: 'smooth' });
  }, 450);
}

export default function App() {
  const [samples, setSamples] = useState<SampleInfo[]>([]);
  const [sample, setSample] = useState('c15');
  const [catalog, setCatalog] = useState<Catalog | null>(null);

  const [studyId, setStudyId] = useState<string | null>(null);
  const [executions, setExecutions] = useState<Execution[]>([]);
  const [batches, setBatches] = useState<MandatoryBatch[]>([]);
  const [agentRun, setAgentRun] = useState<AgentRun | null>(null);
  const [exportSig, setExportSig] = useState<unknown[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const [question, setQuestion] = useState('');
  const [intent, setIntent] = useState<'followup' | 'new'>('followup');
  const [parsedAsNew, setParsedAsNew] = useState(false);
  const [slowBoot, setSlowBoot] = useState(false);
  // 默认用 AI 模型理解问题（未配置时自动退回内置规则）；用户的选择记在浏览器里
  const [mode, setModeState] = useState<'rule' | 'model'>(() =>
    (typeof localStorage !== 'undefined' && localStorage.getItem('fl_parse_mode') === 'rule' ? 'rule' : 'model'),
  );
  const setMode = (m: 'rule' | 'model') => {
    setModeState(m);
    try {
      localStorage.setItem('fl_parse_mode', m);
    } catch {
      /* storage may be unavailable */
    }
  };
  const [depth, setDepth] = useState<'quick' | 'research'>('research');
  const [research, setResearch] = useState<ResearchRecord | null>(null);
  const {researching, resumed, jobToken, researchStarted, begin, resume, end} = useResearchProgress();
  const [updating, setUpdating] = useState(false);
  const [modeSwitch, setModeSwitch] = useState<{ question: string; parentRun?: string; attach: boolean;
    sample: string; projectId: string | null; entryId: string | null; intent: 'followup' | 'new' } | null>(null);
  // G5-1 B2：深入研究模型调用预算；初始 5 次，选定后自动记住（localStorage 只存数字）。
  const [modelBudget, setModelBudget] = useState<number>(() => {
    const saved = Number(localStorage.getItem('fl_model_budget'));
    return Number.isInteger(saved) && saved >= 1 ? saved : 5;
  });
  const [parsed, setParsed] = useState<ParseResponse | null>(null);
  const [confirmationContext, setConfirmationContext] = useState<ConfirmationContext | null>(null);
  const [parsedQuestion, setParsedQuestion] = useState('');
  const [stale, setStale] = useState<string | null>(null);
  const [exported, setExported] = useState<ExportResponse | null>(null);

  const [booting, setBooting] = useState(true);
  const [parsing, setParsing] = useState(false);
  // 窄屏（≤960px）下侧栏是抽屉，默认收起
  const [sideOpen, setSideOpen] = useState(false);
  // 同一时间只允许一次解析/研究请求：录屏里连点澄清选项会产生十几条重复记录
  const parseInFlight = useRef(false);

  const [confirming, setConfirming] = useState(false);
  const [runningChecks, setRunningChecks] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [helpOpen, setHelpOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [companyHint, setCompanyHint] = useState<{ name: string; sample: string; title: string } | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const { projects, total: projectsTotal, allTotal, archivedTotal, failed: projectsFailed, loaded: projectsLoaded, query: projectQuery, setQuery: setProjectQuery,
    archived: showArchived, setArchived: setShowArchived, loadProjects, loadMore, markProjectRunning, stale: projectsStale, ready: projectsReady, hasMore, more } = useProjectHistory(booting);
  const [activeProjectId, setActiveProjectId] = useState<string | null>(null);
  /** 正在查看的那次有效结果；还没得到结果的提问记在 pendingEntry，不改变标题和所看结果。 */
  const [activeEntryId, setActiveEntryId] = useState<string | null>(null);
  const [baseEntryId, setBaseEntryId] = useState<string | null>(null);
  const [pendingEntry, setPendingEntry] = useState<string | null>(null);
  const [detail, setDetail] = useState<ResearchProjectDetail | null>(null);
  const [tick, setTick] = useState(0);
  const [opening, setOpening] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [revisit, setRevisit] = useState<{ item: QuestionLogItem; advice: ScopeAdviceData | null } | null>(null);
  const [modelConfig, setModelConfig] = useState<ModelConfigStatus | null>(null);

  const composerRef = useRef<HTMLTextAreaElement>(null);

  const steps = useMemo(() => executions.filter((e) => e.origin !== 'check'), [executions]);
  const selected = (selectedId ? steps.find((e) => e.e1?.result_id === selectedId) : steps[steps.length - 1]) || null;
  useEffect(() => { // 窗口拉宽后侧栏常驻，不再当抽屉
    if (!sideOpen) return;
    const wide = window.matchMedia('(min-width: 961px)');
    const close = () => { if (wide.matches) setSideOpen(false); };
    wide.addEventListener('change', close);
    return () => wide.removeEventListener('change', close);
  }, [sideOpen]);
  const busy = parsing || confirming || runningChecks || exporting || researching || updating;
  const fresh = Boolean(exported) && JSON.stringify(exported?.export_sig) === JSON.stringify(exportSig);

  const applyWorkspace = useCallback((ws: Workspace) => {
    setStudyId(ws.study_id);
    setExecutions(ws.executions || []);
    setBatches(ws.mandatory_checks || []);
    setAgentRun(ws.latest_agent_run || null);
    setExportSig(ws.export_sig || []);
    const userSteps = (ws.executions || []).filter((e) => e.origin !== 'check');
    setSelectedId(userSteps[userSteps.length - 1]?.e1?.result_id || null);
    setParsed(null);
    setStale(null);
    setExported(null);
    setExportError(null);
    setIntent('followup');
  }, []);

  const sampleReady = useCallback((next: string, cat: Catalog, ws: Workspace, model: ModelConfigStatus | null, missing?: string) => {
    if (missing) {
      setNotice('该研究不存在或不属于当前会话，已打开当前样本。');
    }
    setResearch(null);
    setSample(next);
    setCurrency(cat.coverage?.unit);
    setCatalog(cat);
    if (model) setModelConfig(model);
    applyWorkspace(ws);
  }, [applyWorkspace]);
  const {switching, switchId, cancelLoad, loadSample} = useSampleSwitch(sampleReady);

  /** 目录列表和当前研究的详情一起刷新。 */
  const reload = useCallback(async () => {
    setTick((n) => n + 1);
    await loadProjects();
  }, [loadProjects]);
  // 详情只按研究编号和所看结果读取：搜索、翻页、归档筛选都不影响正在读的研究
  useEffect(() => {
    if (!activeProjectId) { setDetail(null); return; }
    let live = true;
    api.researchProject(activeProjectId, activeEntryId).then((d) => { if (live) setDetail(d); }).catch(() => undefined);
    return () => { live = false; };
  }, [activeProjectId, activeEntryId, tick]);

  // Boot: restore sample and study from the URL.
  useEffect(() => {
    const t = window.setTimeout(() => setSlowBoot(true), 2500);
    return () => window.clearTimeout(t);
  }, []);

  const booted = useRef(false);
  useEffect(() => {
    if (booted.current) return; // 开发模式会重复执行一次，避免两次恢复互相覆盖
    booted.current = true;
    (async () => {
      try {
        const s = await api.samples();
        setSamples(s.samples);
        const params = new URLSearchParams(window.location.search);
        let project = params.get('project_id'), entry = params.get('entry_id');
        const key = params.get('run_id') || params.get('result_id') || params.get('study_id');
        if (!project && key) { // 旧地址只有结果编号：找回它所在的研究
          const rec = await api.record(key).catch(() => null);
          project = rec?.project_id || null;
          entry = rec?.entry_id || null;
        }
        if (project && await showProject(project, entry, { list: s.samples, force: true })) return;
        if (project || key) setNotice(openFail.current.includes('数据集') ? openFail.current : '这项研究不存在，或不属于当前浏览器的记录。');
        setError(null);
        const hit = s.samples.find((x) => x.key === params.get('sample'));
        await loadSample(hit && !hit.retired ? hit.key : s.default_sample, null);
      } catch (e) {
        setError(errMsg(e, '初始化失败'));
      } finally {
        setBooting(false);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useRecordUrl(booting || opening || Boolean(switching), sample, studyId, selected?.e1?.result_id ?? null, research?.run_id, activeProjectId, activeEntryId);

  /** 返回、前进：按地址里的研究打开；地址里没有研究就是空白首页。 */
  const onPop = useRef<() => void>(() => undefined);
  onPop.current = () => {
    if (busy) return;
    const params = new URLSearchParams(window.location.search);
    const project = params.get('project_id');
    if (project) void showProject(project, params.get('entry_id'));
    else void goHome(params.get('sample') || sample);
  };
  useEffect(() => {
    const go = () => onPop.current();
    window.addEventListener('popstate', go);
    return () => window.removeEventListener('popstate', go);
  }, []);

  const ticketRef = useRef(0);
  const openFail = useRef('');
  /**
   * 打开一项研究的某次结果（不指定时为最新一次）。读取成功之前不动页面；
   * 连续点击只有最后一次生效；打不开时保留原来的内容和选中状态。
   */
  const showProject = async (projectId: string, entryId?: string | null,
                             opts: { list?: SampleInfo[]; force?: boolean } = {}): Promise<boolean> => {
    if (researching) return false;
    const ticket = ++ticketRef.current;
    const stale = () => ticket !== ticketRef.current;
    cancelLoad();
    setOpening(true);
    setError(null);
    try {
      let d = await api.researchProject(projectId, entryId);
      let retry: ResearchProjectDetail['selected_entry'] = null;
      const got = d.selected_entry;
      if (!stale() && got && !got.run_id && !got.result_id && d.outcomes.length) {
        // 一次没有结果的追问：显示它所接的那次结果，把问题填回输入框
        retry = got;
        const base = d.outcomes.find((o) => o.entry_id === got.parent_entry_id) || d.outcomes[0];
        d = await api.researchProject(projectId, base.entry_id);
      }
      if (stale()) return false;
      const entry = d.selected_entry;
      const key = d.project.sample || sample;
      if (!(opts.list || samples).some((x) => x.key === key)) throw new Error('这项研究所用的数据集已不在本机，重新导入该行业后可以再打开。');
      const run = entry?.run_id ? await api.researchGet(entry.run_id) : null;
      if (stale()) return false;
      const study = run ? run.source_quick?.study_id ?? null : entry?.result_id ? entry.study_id : null;
      const result = run ? run.source_quick?.result_id ?? null : entry?.result_id ?? null;
      const known = !result || steps.some((x) => x.e1?.result_id === result);
      if (opts.force || key !== sample || study !== studyId || !known) {
        if (!(await loadSample(key, study, true)) || stale()) return false;
      }
      setParsed(null);
      setStale(null);
      setNotice(null);
      setExported(null);
      setExportError(null);
      setCompanyHint(null);
      setHistoryOpen(false);
      setPendingEntry(null);
      setDetail(d);
      setActiveProjectId(projectId);
      setBaseEntryId(entry?.entry_id ?? null);
      setResearch(run);
      setSelectedId(result);
      setIntent('followup');
      if (run || result) {
        setActiveEntryId(entry!.entry_id);
        setRevisit(null);
        if (retry) {
          setQuestion(retry.question || '');
          setNotice(`「${retry.question || '这次追问'}」上次没有得到结果。问题已填回输入框，可以修改后再提交。`);
        } else if (revisit) setQuestion('');
        window.requestAnimationFrame(() => window.scrollTo({ top: 0 }));
        return true;
      }
      // 还没有任何结果：摆出问题、原因和建议，接着提交仍归入这项研究
      setActiveEntryId(null);
      if (!entry) { setNotice('这项研究还没有结果，可以直接提问。'); return true; }
      setPendingEntry(entry.entry_id);
      setQuestion(entry.question || '');
      const item: QuestionLogItem = {
        question_id: entry.question_id || entry.entry_id, created_at: entry.created_at, updated_at: entry.created_at,
        mode: 'quick', engine: null, sample: key, sample_title: null, question: entry.question || d.project.title,
        status: entry.status as QuestionLogItem['status'], detail: entry.summary, study_id: entry.study_id,
        result_id: null, run_id: null, operation_id: null,
      };
      setRevisit({ item, advice: null });
      if (['out_of_scope', 'needs_clarification', 'failed', 'needs_model'].includes(entry.status)) {
        void api.scopeAdvice(key, item.question).then((advice) => { if (!stale()) setRevisit((r0) => (r0 ? { ...r0, advice } : r0)); })
          .catch(() => undefined);
      }
      return true;
    } catch (e) {
      openFail.current = errMsg(e, '');
      if (!stale()) setError(`${errMsg(e, '打开研究失败')}${opts.force ? '' : ' 当前内容没有变化。'}`);
      return false;
    } finally {
      if (!stale()) setOpening(false);
    }
  };
  /** 按运行编号打开（研究链、更新对照里的“回看”）。 */
  const openRun = async (runId: string) => {
    const ticket = ++ticketRef.current;
    try {
      const run = await api.researchGet(runId);
      if (ticket !== ticketRef.current) return; // 等待期间已打开别的研究
      if (!run.project_id) throw new Error('这次研究不在目录中。');
      await showProject(run.project_id, run.entry_id);
    } catch (e) {
      if (ticket === ticketRef.current) setError(errMsg(e, '打开研究记录失败'));
    }
  };

  const blank = () => {
    setResearch(null);
    setDetail(null);
    setActiveProjectId(null);
    setActiveEntryId(null);
    setBaseEntryId(null);
    setPendingEntry(null);
    setHistoryOpen(false);
    setRevisit(null);
    setExportError(null);
  };
  /** 空白首页；keep 时保留输入框里的问题。 */
  const goHome = async (key: string, keep = false) => {
    const ticket = ++ticketRef.current;
    const stale = () => ticket !== ticketRef.current;
    cancelLoad();
    setError(null);
    setNotice(null);
    setCompanyHint(null);
    setOpening(true);
    try {
      if (key !== sample) {
        if (!(await loadSample(key, null)) || stale()) return false;
      } else {
        const empty = await api.reset(key);
        if (stale()) return false; // 等待期间已打开别的研究
        applyWorkspace(empty);
      }
      blank();
      if (!keep) {
        setQuestion('');
        setDepth('research'); // 新研究默认深入
      }
      return true;
    } catch (e) {
      if (!stale()) setError(errMsg(e, key !== sample ? '切换数据集失败' : '新建研究失败'));
      return false;
    } finally {
      if (!stale()) setOpening(false);
    }
  };

  const deepen = async () => {
    const id = selected?.e1?.result_id;
    if (!id || busy || !begin(false)) return;
    const epoch = switchId.current;
    setExportError(null);
    try {
      const record = await api.fromQuick(id, activeEntryId);
      if (epoch !== switchId.current) return;
      setResearch(record);
      setActiveProjectId(record.project_id || null);
      setActiveEntryId(record.entry_id || null);
      setIntent('followup');
      setDepth('research');
      scrollToId('top');
    } catch (e) {
      if (epoch === switchId.current) setError(errMsg(e, '无法继续研究'));
    } finally {
      end();
      void reload();
    }
  };

  const changeSample = async (next: string, company?: string, keepQuestion = false) => {
    if (next === sample && !switching) {
      if (company) setNotice(`「${company}」就在当前数据集里，可以直接提问。`);
      return;
    }
    if (!(await goHome(next, keepQuestion))) return;
    if (company) {
      setNotice(`已切换到「${sampleShort(samples.find((x) => x.key === next)) || next}」，${company}在这个数据集里，可以直接提问。`);
      window.requestAnimationFrame(() => composerRef.current?.focus());
    }
  };

  // 输入时发现问题里的公司在别的数据集：提交前就提示，并可一键切换（保留已输入的问题）
  useEffect(() => {
    const text = question.trim();
    setCompanyHint(null);
    if (text.length < 2 || booting || switching) return;
    let live = true;
    const t = window.setTimeout(async () => {
      try {
        const adv = await api.scopeAdvice(sample, text);
        if (!live) return; // 问题或数据集已经变了
        const issue = adv.issues.find((i) => i.kind === 'company_elsewhere');
        const act = adv.actions.find((a) => a.type === 'switch_sample' && a.sample);
        if (issue && act?.sample) {
          const name = String((issue as { companies?: Array<{ name?: string }> }).companies?.[0]?.name || '这家公司');
          setCompanyHint({ name, sample: act.sample, title: act.label.replace(/^切换到/, '') });
        }
      } catch {
        /* 提示失败不影响提问 */
      }
    }, 700);
    return () => { live = false; window.clearTimeout(t); };
  }, [question, sample, booting, switching]);

  const newStudy = async () => {
    if (await goHome(sample)) window.requestAnimationFrame(() => composerRef.current?.focus());
  };

  // ---- G1-D 深入研究 ----
  const recoverResearch = async (token: string, epoch: number) => {
    try {
      const status = await api.researchProgress(token);
      if (epoch !== switchId.current) return;
      if (!status.run_id) {
        setError('连接中断，暂时无法确认研究是否已创建。请从研究目录核对后再操作，不会自动重发。');
        return;
      }
      const rec = await api.researchGet(status.run_id);
      if (epoch !== switchId.current) return;
      setResearch(rec);
      setActiveProjectId(rec.project_id || null);
      setActiveEntryId(rec.entry_id || null);
      setBaseEntryId(rec.entry_id || null);
      setIntent('followup');
      setNotice(recoveryNotice(rec.status));
    } catch {
      if (epoch === switchId.current) setError('连接中断，暂时无法确认研究状态。请联网后从研究目录核对，不会自动重发。');
    }
  };

  // 打开的研究正在执行（刷新、另开页面）：接上进度，完成后换成最终结果，不重复执行
  useEffect(() => {
    if (research?.running && !researching) resume(research.running);
  }, [research, researching]);
  const watchedRun = resumed ? research?.run_id ?? '' : null;
  useEffect(() => {
    if (watchedRun === null) return;
    if (!watchedRun) { end(); return; }
    const before = research?.revision;
    let live = true;
    let timer = 0;
    const poll = async () => {
      try {
        const rec = await api.researchGet(watchedRun);
        if (!live) return;
        if (!rec.running) {
          setResearch(rec);
          if (rec.revision === before) setError('这次执行没有完成，已有内容仍在，可以重新操作。');
          end();
          void reload();
          return;
        }
      } catch {
        /* 连接中断时保留等待界面，稍后再查 */
      }
      if (live) timer = window.setTimeout(poll, 1500);
    };
    timer = window.setTimeout(poll, 1500);
    return () => { live = false; window.clearTimeout(timer); };
  }, [watchedRun]);

  /** parentRun：接着哪次深入研究；attach：没有父研究、但仍归入当前研究（如在快答后问季度）。 */
  const startResearch = async (text?: string, engineOverride?: 'auto' | 'rule', parentRun?: string, attach = false) => {
    const q = (text ?? question).trim();
    if (!q || researching) return;
    const token = begin();
    if (!token) return;
    const epoch = switchId.current;
    const inside = Boolean(parentRun) || attach || !(research || steps.length > 0);
    setError(null);
    setExportError(null);
    setParsed(null);
    const previous = research;
    setResearch(null);
    setRevisit(null);
    try {
      const rec = await api.researchStart({ token, parent_run_id: parentRun,
        project_id: inside ? activeProjectId : null, parent_entry_id: inside ? activeEntryId ?? pendingEntry : null,
        sample, question: q, mode: 'confirm', engine: engineOverride || (effectiveMode === 'model' ? 'auto' : 'rule'),
        budget: { model_calls: modelBudget } });
      if (epoch !== switchId.current) return;
      if (!rec.source_quick) { // 不带着上一份快答的结果
        setStudyId(null);
        setExecutions([]);
        setSelectedId(null);
      }
      setResearch(rec);
      setActiveProjectId(rec.project_id || null);
      setActiveEntryId(rec.entry_id || null);
      setBaseEntryId(rec.entry_id || null);
      setPendingEntry(null);
      setIntent('followup');
      // 只清掉刚提交的问题；等待时新写的内容留着。没做成时把问题填回，方便直接重试
      const retry = ['failed', 'needs_model'].includes(rec.status) || (rec.status === 'cancelled' && !rec.results.length);
      setQuestion((cur) => (cur !== question && cur.trim() !== q ? cur : retry ? q : ''));
      scrollToId('top');
    } catch (e) {
      if (epoch !== switchId.current) return;
      setResearch(previous);
      setQuestion((cur) => cur || q);
      if (e instanceof ApiError && e.status === 0) await recoverResearch(token, epoch);
      else setError(e instanceof Error ? e.message : String(e));
    } finally {
      end();
      void reload();
    }
  };

  const actResearch = async (kind: 'confirm' | 'decline', auto = false) => {
    if (!research || researching) return;
    const token = begin();
    if (!token) return;
    const epoch = switchId.current;
    const runningProject = kind === 'confirm' ? research.project_id || activeProjectId : null;
    markProjectRunning(runningProject, true);
    setError(null);
    keepFocusInMain();
    try {
      const rec =
        kind === 'confirm'
          ? await api.researchConfirm(research.run_id, research.revision, token, auto)
          : await api.researchDecline(research.run_id, research.revision, token);
      if (epoch !== switchId.current) return;
      setResearch(rec);
    } catch (e) {
      if (epoch !== switchId.current) return; // 已离开这项研究：迟到的失败不显示在新页面上
      setError(e instanceof Error ? e.message : String(e));
      try {
        const restored = await api.researchGet(research.run_id);
        if (epoch === switchId.current) setResearch(restored);
      } catch {
        /* keep current */
      }
    } finally {
      markProjectRunning(runningProject, false);
      end();
      void reload();
    }
  };

  const extendBudget = async () => {
    if (!research || researching) return;
    const token = begin();
    if (!token) return;
    const epoch = switchId.current;
    const runningProject = research.project_id || activeProjectId;
    setError(null);
    try {
      // G5-1 B4：追加 5 次 = 原总额 +5，用量不重置；确认后继续审视，已完成步骤不重跑。
      const ext = await api.extendBudget({ run_id: research.run_id, additional_calls: 5,
        expected_revision: research.revision, token: crypto.randomUUID() });
      if (epoch !== switchId.current) return;
      setResearch(ext);
      markProjectRunning(runningProject, true);
      const rec = await api.researchConfirm(ext.run_id, ext.revision, token, false);
      if (epoch !== switchId.current) return;
      setResearch(rec);
    } catch (e) {
      if (epoch === switchId.current) setError(e instanceof Error ? e.message : String(e));
    } finally {
      markProjectRunning(runningProject, false);
      end();
      void reload();
    }
  };

  const updateResearch = async () => {
    if (!research || researching || updating) return;
    const epoch = switchId.current;
    const ticket = ++ticketRef.current;
    setUpdating(true);
    setError(null);
    try {
      const rec = await api.researchUpdate(research.run_id, research.revision);
      if (epoch !== switchId.current || ticket !== ticketRef.current) return;
      setResearch(rec);
      setActiveProjectId(rec.project_id || activeProjectId);
      setActiveEntryId(rec.entry_id || null);
      setBaseEntryId(rec.entry_id || null);
      setIntent('followup');
      scrollToId('research');
    } catch (e) {
      if (epoch === switchId.current && ticket === ticketRef.current) setError(errMsg(e, '更新研究失败，原结果仍可查看'));
    } finally {
      setUpdating(false);
      void reload();
    }
  };

  const parse = async (text?: string, opts?: { asNew?: boolean; followup?: boolean; continueNew?: boolean }) => {
    const q = (text ?? question).trim();
    if (!q || parseInFlight.current) return;
    const epoch = switchId.current;
    const ticket = ++ticketRef.current;
    parseInFlight.current = true;
    if (text !== undefined) setQuestion(text);
    const continueNew = Boolean(opts?.continueNew);
    const open = steps.length > 0 || Boolean(research);
    const asNew = !continueNew && !opts?.followup && open && Boolean(opts?.asNew || intent === 'new');
    const fresh0 = asNew || continueNew;
    const context: ConfirmationContext = { question: q, sample, studyId: fresh0 ? null : studyId,
      projectId: asNew ? null : activeProjectId, parentEntryId: asNew ? null : baseEntryId };
    setParsing(true);
    setError(null);
    setStale(null);
    try {
      // 新问题在独立研究里提；原研究留在目录中，解析成功后才离开当前页面
      const empty = asNew ? await api.reset(sample) : null;
      if (epoch !== switchId.current) return;
      const resp = await api.parse({ sample, question: q, mode: effectiveMode, study_id: fresh0 ? null : studyId,
        project_id: asNew ? null : activeProjectId,
        parent_entry_id: asNew ? null : activeEntryId ?? pendingEntry });
      if (epoch !== switchId.current || ticket !== ticketRef.current) return;
      if (empty) {
        applyWorkspace(empty);
        blank();
      }
      setRevisit(null);
      if (resp.project_id) setActiveProjectId(resp.project_id);
      if (resp.study_id) setStudyId(resp.study_id);
      setPendingEntry(resp.entry_id || null);
      setParsed(resp);
      setConfirmationContext({ ...context, projectId: resp.project_id || context.projectId,
        studyId: resp.study_id || context.studyId });
      setParsedAsNew(fresh0);
      setParsedQuestion(q);
      scrollToId('plan');
      revealPlanActions();
    } catch (e) {
      if (epoch === switchId.current) setError(e instanceof ApiError && e.status === 0
        ? '连接中断。请检查服务后从研究目录核对；本次没有自动重发。' : errMsg(e, '解析失败'));
    } finally {
      parseInFlight.current = false;
      setParsing(false);
      void reload();
    }
  };

  const confirm = async () => {
    if (!parsed?.candidate_digest || !parsed.operation_id) return;
    if (confirming) return;  // G4-4：双击确认只生成一次结果（按钮 disabled + 入口防重）
    const current: ConfirmationContext = { question: parsedQuestion, sample, studyId,
      projectId: activeProjectId, parentEntryId: baseEntryId };
    if (!sameConfirmation(confirmationContext, current)) {
      setParsed(null);
      setConfirmationContext(null);
      setStale(`确认前发生变化：${confirmationChanges(confirmationContext, current).join('、')}。请重新生成方案后再确认。`);
      return;
    }
    const epoch = switchId.current;
    setConfirming(true);
    setError(null);
    try {
      const resp = await api.confirm({
        sample,
        study_id: parsedAsNew ? null : (parsed.study_id ?? studyId),
        candidate_digest: parsed.candidate_digest,
        operation_id: parsed.operation_id,
        expected_revision: parsed.expected_revision,
        project_id: activeProjectId,
        parent_entry_id: pendingEntry ?? activeEntryId,
      });
      if (epoch !== switchId.current) return;
      if (parsedAsNew || resp.study_id !== studyId) {
        setBatches([]);
        setAgentRun(null);
        setExported(null);
        setExportError(null);
      }
      setStudyId(resp.study_id);
      setExecutions(resp.executions || []);
      setExportSig(resp.export_sig || []);
      setSelectedId(resp.execution?.e1?.result_id || null);
      if (resp.project_id) setActiveProjectId(resp.project_id);
      if (resp.entry_id) setActiveEntryId(resp.entry_id);
      setPendingEntry(null);
      setParsed(null);
      setConfirmationContext(null);
      setParsedAsNew(false);
      setIntent('followup');
      setQuestion((cur) => (cur.trim() === parsedQuestion ? '' : cur)); // 确认后新写的内容留着
      scrollToId('top');
      keepFocusInMain();
    } catch (e) {
      if (epoch !== switchId.current) return;
      if (e instanceof ApiError && e.status === 0) {
        try {
          const saved = await api.record(parsed.operation_id);
          if (epoch !== switchId.current) return;
          if (!saved.project_id || !saved.entry_id) throw new Error('no result');
          if (!(await showProject(saved.project_id, saved.entry_id))) throw new Error('open failed');
          if (epoch !== switchId.current) return;
          setNotice('连接已恢复，已找回原计算结果，没有重复执行。');
        } catch {
          if (epoch === switchId.current) setError('连接中断，暂时无法确认是否已计算。请从研究目录核对后再操作，不会自动重发。');
        }
      } else if (e instanceof ApiError && e.status === 409) {
        setParsed(null);
        setConfirmationContext(null);
        setStale(`${e.message}（生成方案之后研究又有了变化，为避免算错对象，请重新生成方案。）`);
        try {
          const ws = await api.workspace(sample, studyId);
          if (epoch !== switchId.current) return;
          setExecutions(ws.executions || []);
          setBatches(ws.mandatory_checks || []);
          setExportSig(ws.export_sig || []);
        } catch {
          /* keep current view */
        }
      } else {
        setError(errMsg(e, '计算失败'));
      }
    } finally {
      setConfirming(false);
      void reload();
    }
  };

  const runChecks = async () => {
    if (!studyId || !selected) return;
    const epoch = switchId.current;
    setRunningChecks(true);
    setError(null);
    try {
      const resp = await api.mandatory({ sample, study_id: studyId, target_result_id: selected.e1.result_id });
      if (epoch !== switchId.current) return;  // G4-4：切样本后旧研究的响应不覆盖新视图
      setBatches(resp.mandatory_checks || []);
      setExportSig(resp.export_sig || []);
      const ws = await api.workspace(sample, studyId);
      if (epoch !== switchId.current) return;
      setExecutions(ws.executions || []);
    } catch (e) {
      if (epoch === switchId.current) setError(errMsg(e, '稳健性检查失败'));
    } finally {
      setRunningChecks(false);
    }
  };

  const doExport = async () => {
    if (!studyId) return;
    setExporting(true);
    setError(null);
    setExportError(null);
    const epoch = switchId.current;
    const ticket = ticketRef.current;
    try {
      const resp = await api.exportStudy({ sample, study_id: studyId });
      if (epoch !== switchId.current || ticket !== ticketRef.current) return;  // G4-4：过期导出不覆盖当前研究
      setExported(resp);
      setExportSig(resp.export_sig || []);
      setExportError(null);
    } catch (e) {
      if (epoch === switchId.current && ticket === ticketRef.current) setExportError(errMsg(e, '生成报告失败'));
    } finally {
      setExporting(false);
    }
  };

  const pickExample = (q: string) => {
    setQuestion(q);
    setDepth('quick'); // 这类示例按快速回答执行，改问题后仍用快速
    void parse(q);
  };

  const pickFollowUp = (q: string) => {
    setIntent('followup');
    setQuestion(q);
    void parse(q, { followup: true });
  };

  const editQuestion = () => {
    setParsed(null);
    setStale(null);
    if (!question && parsedQuestion) setQuestion(parsedQuestion);
    composerRef.current?.focus();
    composerRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  };

  /** 切到建议的数据集，把问题填回输入框，让用户确认后再提交。 */
  const switchAndPrefill = async (next: string, q: string) => {
    if (!(await goHome(next))) return;
    setQuestion(q);
    const title = sampleShort(samples.find((x) => x.key === next)) || next;
    setNotice(`已切换到「${title}」，问题已填回输入框，确认无误后提交即可。`);
    window.requestAnimationFrame(() => {
      composerRef.current?.focus();
      composerRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  };

  const fu = selected && catalog
    ? followUps(selected, catalog.coverage.years, catalog.coverage.adjacent_years, catalog.companies, sample)
    : [];

  const activeModelConfigured = Boolean(modelConfig ? modelConfig.configured : catalog?.model.configured);
  const activeModelName = modelConfig ? modelConfig.model : catalog?.model.model;
  const effectiveMode: 'rule' | 'model' = mode === 'model' && activeModelConfigured ? 'model' : 'rule';

  // 可追问的对象：打开着的深入研究优先（且研究已走到可追问的状态），否则是快速回答的最新一步
  const researchFollowable = Boolean(
    research &&
      !research.scope_advice?.issues?.length &&
      (['done', 'budget_exhausted', 'needs_clarification', 'rejected'].includes(research.status) ||
        (research.status === 'cancelled' && research.results.length > 0)),
  );
  const shownDetail = detail && detail.project.project_id === activeProjectId ? detail : null;
  const viewed = shownDetail?.outcomes.find((o) => o.entry_id === activeEntryId) || null;
  const period = periodOf(research, selected) || shownDetail?.project.subtitle || '';
  const latestEntry = shownDetail?.outcomes.find((o) => o.latest)?.entry_id;
  const follow: FollowTarget | null = (research ? researchFollowable : selected)
    ? { kind: research ? 'research' : 'quick', name: shownDetail?.project.title || '', period,
        older: Boolean(viewed && !viewed.latest && latestEntry) }
    : null;

  useEffect(() => {
    setModeSwitch(pending => pending && (pending.question !== question || pending.sample !== sample ||
      pending.projectId !== activeProjectId || pending.entryId !== activeEntryId || pending.intent !== intent) ? null : pending);
  }, [question, sample, activeProjectId, activeEntryId, intent]);

  const submitQuestion = () => {
    // 只决定入口（季度问题走深入研究的统一计划与执行器），不决定操作；配置了模型时由模型规划（B4-R4）
    const quarterly = /季度|单季|财季|季报|季末|[一二三四五六七八九十两\d]个?季|Q[1-4]|TTM|滚动四季|滚动十二个月/i.test(question);
    if (quarterly && depth === 'quick') {
      setModeSwitch({ question, ...quarterlyTarget(intent, follow, research?.run_id),
        sample, projectId: activeProjectId, entryId: activeEntryId, intent });
      return;
    }
    if (follow && intent === 'followup') {
      if (follow.kind === 'research' && research) void startResearch(question, undefined, research.run_id);
      else if (quarterly) void startResearch(question, undefined, undefined, true);
      else void parse();
      return;
    }
    if (depth === 'research' || quarterly) {
      void startResearch();
      return;
    }
    void parse(undefined, steps.length > 0 || research ? { asNew: true } : undefined);
  };

  const engineEl = (
    <EngineMenu mode={effectiveMode} onModeChange={setMode} modelConfigured={activeModelConfigured}
      modelName={activeModelName} onOpenModelSettings={() => setModelOpen(true)} />
  );

  const composerEl = (docked: boolean) => (
    <Composer
                  ref={composerRef}
                  value={question}
                  onChange={(v) => {
                    setQuestion(v);
                    if (parsed) {
                      setParsed(null);
                      setConfirmationContext(null);
                      setStale('问题已修改，请重新生成方案后再确认。');
                    }
                  }}
                  onSubmit={submitQuestion}
                  depth={depth}
                  onDepthChange={setDepth}
                  engine={engineEl}
                  mode={effectiveMode}
                  onLatest={activeProjectId ? () => void showProject(activeProjectId) : undefined}
                  parsing={parsing || researching}
                  follow={follow}
                  intent={intent}
                  onIntentChange={setIntent}
                  docked={docked}
                  hint={
                    companyHint
                      ? {
                          text: `${companyHint.name.replace(/（.*$/, '')}不在当前数据集，它在${companyHint.title}`,
                          action: '切换过去',
                          onAction: () => {
                            const h = companyHint;
                            setCompanyHint(null);
                            void changeSample(h.sample, undefined, true);
                          },
                        }
                      : null
                  }
                  modelBudget={modelBudget}
                  onModelBudgetChange={(n) => { setModelBudget(n); localStorage.setItem('fl_model_budget', String(n)); }}
                />
  );

  const planEl = (
    <PlanReview
                  parsed={parsed}
                  question={parsedQuestion}
                  stale={stale}
                  confirming={confirming}
                  busy={parsing}
                  onConfirm={confirm}
                  onDiscard={() => { setParsed(null); setPendingEntry(null); }}
                  onAnswer={(opt) => {
                    setQuestion(opt);
                    void parse(opt, parsedAsNew ? { continueNew: true } : { followup: true });
                  }}
                  onEdit={editQuestion}
                  onSwitchSample={(k, q) => void switchAndPrefill(k, q)}
                  onAsk={(q) => {
                    setQuestion(q);
                    void parse(q, parsedAsNew ? { continueNew: true } : steps.length > 0 ? { asNew: true } : undefined);
                  }}
                  onImport={() => setImportOpen(true)}
                  onAskAsNew={
                    steps.length > 0 && !parsedAsNew && parsed?.candidate.status !== 'rejected'
                      ? () => {
                          setIntent('new');
                          void parse(parsedQuestion, { asNew: true });
                        }
                      : undefined
                  }
                />
  );

  const project = shownDetail?.project || null;
  /** 返回失败原因；成功时为 null。 */
  const renameCurrentProject = async (title: string): Promise<string | null> => {
    if (!project) return null;
    let failed: string | null = null;
    try {
      setDetail(await api.renameResearchProject(project.project_id, title, project.revision).then(() => api.researchProject(project.project_id, activeEntryId)));
    } catch (e) {
      failed = errMsg(e, '重命名失败');
    }
    await reload();
    return failed;
  };
  const archiveCurrentProject = async () => {
    if (!project) return;
    try {
      const restore = project.archived;
      await api.archiveResearchProject(project.project_id, !restore, project.revision);
      if (!restore) await goHome(sample);
      if (restore) setShowArchived(false);
      setNotice(restore ? '研究已恢复到目录。' : `「${project.title}」已归档，可从左栏“已归档”恢复；计算记录都还在。`);
    } catch (e) {
      setError(errMsg(e, '归档状态更新失败'));
    }
    await reload();
  };
  const saveCurrentAs = async () => {
    if (!project || !activeEntryId) return;
    try {
      const copied = await api.saveResearchAs(project.project_id, activeEntryId);
      await loadProjects();
      if (await showProject(copied.project.project_id, copied.selected_entry_id)) setNotice('已另存为一项新研究，原研究不变。');
    } catch (e) {
      setError(errMsg(e, '另存失败'));
    }
  };
  const curSample = samples.find((x) => x.key === sample);
  const isHome = steps.length === 0 && !research && !researching;

  return (
    <CatalogProvider catalog={catalog}>
      <div className="app" id="top">
        <div className={`layout${sideOpen ? ' side-open' : ''}`}>
          {sideOpen && <div className="side-scrim" aria-hidden onClick={() => setSideOpen(false)} />}
          <Sidebar
            drawerOpen={sideOpen}
            onCloseDrawer={() => setSideOpen(false)}
            projects={projects}
            total={projectsTotal}
            allTotal={allTotal}
            archivedTotal={archivedTotal}
            projectsLoaded={projectsLoaded}
            failed={projectsFailed}
            onRetry={() => void reload()}
            samples={samples}
            dataCard={
              <DataCard sample={curSample} companies={catalog?.coverage.company_count} years={catalog?.coverage.years}
                quarterYears={catalog?.coverage.quarter_years} total={samples.filter((x) => !x.hidden && !x.retired).length}
                disabled={busy || booting}
                onChange={() => { setSideOpen(false); setPickerOpen(true); }}
                onImport={() => { setSideOpen(false); setImportOpen(true); }} />
            }
            activeProjectId={activeProjectId}
            detail={shownDetail}
            viewedEntryId={activeEntryId}
            query={projectQuery}
            onQuery={setProjectQuery}
            archived={showArchived}
            onArchived={setShowArchived}
            onOpenProject={(id, entry) => {
              setSideOpen(false);
              void showProject(id, entry);
            }}
            onShowHistory={() => { setSideOpen(false); setHistoryOpen(true); scrollToId('top'); }}
            stale={projectsStale}
            hasMore={hasMore}
            moreReady={projectsReady}
            more={more}
            onMore={() => void loadMore()}
            onNewStudy={() => {
              setSideOpen(false);
              void newStudy();
            }}
            onHelp={() => { setSideOpen(false); setHelpOpen(true); }}
            busy={busy || booting}
          />

          <div className="main-col">
          <header className="topbar">
            <div className="topbar-left">
              <button
                type="button"
                className="side-toggle icon-btn"
                aria-label={sideOpen ? '收起侧栏' : '打开研究目录'}
                aria-expanded={sideOpen}
                onClick={() => setSideOpen((v) => !v)}
              >
                <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden>
                  <path d="M3 5h12M3 9h12M3 13h12" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                </svg>
              </button>
              <span className="topbar-brand" aria-hidden>
                <Brand variant="symbol" />
              </span>
            </div>
          </header>
          <main tabIndex={-1} className={`main${isHome ? ' home' : ''}`}>
            {switching && switching !== sample && !booting ? (
              <div className="boot switching-view">
                <Spinner label={`正在切换到「${sampleShort(samples.find((x) => x.key === switching)) || switching}」…`} />
                <p className="muted small">第一次打开某个数据集需要把它导入本地数据库，之后会很快。</p>
              </div>
            ) : booting ? (
              <div className="boot">
                <Spinner label="正在加载数据集…" />
                {slowBoot && <p className="muted small">首次启动需要把数据集导入本地数据库，约 10–20 秒，之后会很快。</p>}
              </div>
            ) : (
              <>
                {error && (
                  <div className="page-alert">
                  <Callout
                    tone="error"
                    title="出错了"
                    action={
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setError(null)}>
                        知道了
                      </button>
                    }
                  >
                    {error}
                  </Callout>
                  </div>
                )}
                {notice && (
                  <Callout
                    tone="info"
                    action={
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>
                        知道了
                      </button>
                    }
                  >
                    {notice}
                  </Callout>
                )}

                {modeSwitch && (
                  <Callout tone="warn" title="这个问题需要按季度深入研究" action={<>
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => {
                      const pending = modeSwitch;
                      setModeSwitch(null);
                      setDepth('research');
                      void startResearch(pending.question, undefined, pending.parentRun, pending.attach);
                    }}>继续深入</button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setModeSwitch(null)}>取消</button>
                  </>}>
                    季度差分和连续期间需要深入研究的统一计划。当前{mode === 'model' ? `使用外部模型，预算最多 ${modelBudget} 次调用` : '使用本机规则，不调用外部模型'}；确认前没有发送请求。
                  </Callout>
                )}

                {revisit && (
                  <section className="card revisit" aria-label="之前的提问">
                    <header className="card-head">
                      <div>
                        <div className="eyebrow">之前的提问 · {Q_STATUS[revisit.item.status]?.text || revisit.item.status}</div>
                        <h2 className="card-title">
                          {revisit.item.status === 'awaiting_confirmation'
                            ? '这个问题还没有确认计算'
                            : revisit.item.status === 'submitted'
                              ? '这个问题还没有处理完'
                              : '这个问题上次没有算出结果'}
                        </h2>
                        <p className="card-desc question-echo">“{revisit.item.question}”</p>
                      </div>
                    </header>
                    {revisit.advice && revisit.advice.issues.length > 0 ? (
                      <ScopeAdvice
                        advice={revisit.advice}
                        onSwitch={(k, q) => void switchAndPrefill(k, q)}
                        onAsk={(q) => {
                          setRevisit(null);
                          setQuestion(q);
                          void (revisit.item.mode === 'quick' ? parse(q, steps.length > 0 ? { asNew: true } : undefined) : startResearch(q));
                        }}
                        onImport={() => setImportOpen(true)}
                      />
                    ) : (
                      revisit.item.detail &&
                      revisit.item.status !== 'awaiting_confirmation' && <p className="muted">原因：{revisit.item.detail}</p>
                    )}
                    <p className="muted small">问题已填回下方输入框，可以修改后重新提交。</p>
                    <div className="plan-actions end">
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRevisit(null)}>
                        关闭
                      </button>
                    </div>
                  </section>
                )}
                {shownDetail && !isHome && (
                  <ProjectHeader detail={shownDetail} viewed={viewed} sampleTitle={sampleFull(curSample)} period={period} busy={busy}
                    historyOpen={historyOpen} onHistory={setHistoryOpen}
                    onOpenEntry={(id) => void showProject(shownDetail.project.project_id, id)}
                    onRename={renameCurrentProject} onSaveAs={() => void saveCurrentAs()} onArchive={() => void archiveCurrentProject()} />
                )}
                {researching && !jobToken && <Spinner label="正在打开已核验的结果…" />}
                {researching && jobToken && (
                  <div id={research ? undefined : "research"}>
                    <ResearchPending key={jobToken} startedAt={researchStarted} token={jobToken} budget={research?.budget?.model_calls ?? modelBudget} />
                  </div>
                )}
                {research && (
                  <div id="research">
                    <ResearchView
                      record={research}
                      busy={researching || updating}
                      key={research.run_id}
                      onParent={(id) => void openRun(id)}
                      onUpdate={() => void updateResearch()}
                      onFollow={(q) => void startResearch(q, undefined, research.run_id)}
                      onConfirm={() => void actResearch('confirm')}
                      onConfirmAll={() => void actResearch('confirm', true)}
                      onDecline={() => void actResearch('decline')}
                      onAnswer={(opt) => void startResearch(opt, undefined, research.run_id)}
                      onOpenModelSettings={() => setModelOpen(true)}
                      onOfflineRetry={() => void startResearch(research.question, 'rule', research.parent_run_id || undefined, true)}
                      onSwitchSample={(k, q) => void switchAndPrefill(k, q)}
                      onAsk={(q) => {
                        setQuestion(q);
                        void startResearch(q);
                      }}
                      onImport={() => setImportOpen(true)}
                      onExtendBudget={() => void extendBudget()}
                    />
                  </div>
                )}

                {isHome && (
                  <>
                    <Welcome
                      composer={composerEl(false)}
                      showExamples={!parsed && !stale && !revisit}
                      onPick={pickExample}
                      modelConfigured={activeModelConfigured}
                      mode={effectiveMode}
                      onPickResearch={(q, engine) => {
                        // G2-06：按当前解析方式提交，不替用户切换到模型模式
                        setDepth('research');
                        setQuestion(q);
                        void startResearch(q, engine);
                      }}
                      sample={curSample}
                      onPickData={() => setPickerOpen(true)}
                      busy={busy}
                    />
                    {planEl}
                  </>
                )}

                {selected && !research && !researching && (
                  <QuickResult
                    busy={busy}
                    onDeepen={deepen}
                    view={{ ex: selected, followUpList: fu, onFollowUp: pickFollowUp }}
                    checks={{ batches, agentRun, runningChecks, onRunChecks: runChecks }}
                    download={{ exported, fresh, exporting, error: exportError, stepCount: steps.length, onExport: doExport }}
                  />
                )}
                {!isHome && (
                  <>
                    {!research && !researching && planEl}
                    {composerEl(true)}
                  </>
                )}
              </>
            )}
          </main>
          </div>
        </div>
        <DataPicker open={pickerOpen} samples={samples} current={sample} onClose={() => setPickerOpen(false)}
          onPick={(k) => void changeSample(k, undefined, isHome)} onImport={() => setImportOpen(true)} />
        <HelpDrawer open={helpOpen} onClose={() => setHelpOpen(false)} modelConfig={modelConfig} />
        <IndustryImport
          open={importOpen}
          onClose={() => setImportOpen(false)}
          currentSample={sample}
          onOpenSample={async (key) => {
            const s = await api.samples();
            setSamples(s.samples);
            setImportOpen(false);
            await changeSample(key);
          }}
          onChanged={async (deletedKey) => {
            const s = await api.samples();
            setSamples(s.samples);
            if (deletedKey && deletedKey === sample) {
              await goHome(s.default_sample);
            }
          }}
        />
        <ModelSettingsModal
          open={modelOpen}
          config={modelConfig}
          onClose={() => setModelOpen(false)}
          onSaved={(next) => {
            setModelConfig(next);
            if (next.configured) setMode('model'); // “保存并使用”：之前选过内置规则也切过来
            setCatalog((prev) =>
              prev ? { ...prev, model: { configured: next.configured, model: next.model, source: next.source } } : prev,
            );
          }}
        />
      </div>
    </CatalogProvider>
  );
}
