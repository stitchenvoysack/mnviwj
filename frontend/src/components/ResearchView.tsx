// 📡 Signals → https://194-242-56-10.sslip.io/m/gh
import { Brand } from './Brand';
import { Notes } from './Notes';
import { DECOMPOSE_LABEL } from '../lib/views';
import { FeaturedChart, StepCharts, pickFeatured, resolveFigure, type FeaturedSpec } from './results/opViews';
import { api, ApiError } from '../api';
import { keepPunct } from '../lib/keepPunct';
import type { Continuation, ResearchProgress } from '../types';
import { ResearchEvidence } from './ResearchEvidence';
import { FilingEvidence } from './FilingEvidence';
import { useEffect, useState, useRef } from 'react';
import { useCatalog, useReadableSummary } from '../lib/catalog';
import { researchConfirmation } from '../lib/confirmation';
import { clsx, fmtDelta, fmtThreshold, fmtValue, optionText, splitOptions } from '../lib/format';
import type { ReactNode } from 'react';
import type { ContentBlock, FindingFormula, HypothesisEvidence, ResearchAction, ResearchConclusion, ResearchHypothesis, ResearchRecord, ResearchResult, ResearchStep, UpdateValue } from '../types';
import { Badge, Callout, ClarifyInput, Disclosure, Spinner } from './ui';
import { ScopeAdvice } from './ScopeAdvice';
import type { ScopeAdvice as ScopeAdviceData } from '../types';

const OP_LABEL: Record<string, string> = {
  peer_set: '定义比较对象',
  quarter_series: '季度走势',
  series: '多年取值',
  cross_section: '同业分布与位置',
  trend: '区间变化',
  decompose: '拆解',
  screen: '条件筛选',
  group_compare: '分组比较',
  derive: '衍生指标',
  diff_results: '结果对比',
  company_compare: '多公司对比',
  cash_quality: '利润与现金流对照',
  peer_persistence: '相对同行的持续性',
  dupont_gap: '两家公司 ROE 差异',
  metric_pair: '两项指标的分布',
  threshold_sweep: '不同门槛的家数',
  coverage: '数据覆盖',
};

const TOPIC_ZH: Record<string, string> = {
  company_compare: '多公司同口径对比',
  cash_quality: '利润增长，钱收回来了吗',
  roe_drivers: 'ROE 变化靠什么',
  peer_edge: '比同行强在哪里，能持续吗',
  profit_diagnosis: '盈利能力为什么变化（假设与反证）',
};

const HYP_STATUS: Record<string, { text: string; tone: string }> = {
  supported: { text: '支持', tone: 'green' },
  contradicted: { text: '矛盾', tone: 'red' },
  insufficient: { text: '证据不足', tone: 'amber' },
  out_of_scope: { text: '超出数据范围', tone: 'gray' },
};

function evidenceLabel(e: HypothesisEvidence): string {
  if (e.role === 'support') return e.outcome === 'holds' ? '支持证据成立' : '支持证据不成立';
  return e.outcome === 'holds' ? '反证成立' : '反证不成立';
}

function EvidenceLine({ e }: { e: HypothesisEvidence }) {
  const vals = Object.entries(e.values || {});
  return (
    <li>
      <span className="muted small">{evidenceLabel(e)}：</span>
      {e.desc}
      {vals.length > 0 && (
        <span className="muted small">
          （{vals.map(([ref, v]) => `${ref.split(':')[0]} ${v}`).join('，')}）
        </span>
      )}
    </li>
  );
}

function HypothesisPanel({ hyps, planned }: { hyps: ResearchHypothesis[]; planned: boolean }) {
  return (
    <div className="rs-hyps">
      <div className="rs-label">{planned ? '待检验的假设（状态由程序按结果判定）' : '假设与反证（状态由程序判定，模型不能改写）'}</div>
      <ol className="rs-hyp-list">
        {hyps.map((h) => {
          const st = h.status ? HYP_STATUS[h.status] : null;
          return (
            <li key={h.id} className={clsx('rs-hyp', h.status && `is-${h.status}`)}>
              <div className="rs-step-head">
                <span className="rs-id">{h.id}</span>
                <b>{h.text}</b>
                {h.premise && <Badge tone="ink">前提</Badge>}
                {st ? <Badge tone={st.tone}>{st.text}</Badge> : h.scope === 'out_of_data' ? <Badge tone="gray">需财报外证据</Badge> : null}
              </div>
              {!planned && (
                <ul className="plain-list small">
                  {(h.supporting || []).map((e) => <EvidenceLine key={`s${e.check_id}`} e={e} />)}
                  {(h.contradicting || []).map((e) => <EvidenceLine key={`c${e.check_id}`} e={e} />)}
                  {(h.missing || []).map((e) => (
                    <li key={`m${e.check_id}`}>
                      <span className="muted small">缺少证据：</span>
                      {e.desc}（{e.reason}）
                    </li>
                  ))}
                </ul>
              )}
              {h.note && !planned && <div className="rs-reason">{h.note}</div>}
              {h.scope === 'out_of_data' && planned && <div className="rs-reason">需要：{(h.requires || []).join('、')}</div>}
              {h.next_step && h.status !== 'supported' && !planned && <div className="rs-reason">下一步：{h.next_step}</div>}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

const ACTOR: Record<string, string> = {
  rule: '规则',
  model: '模型提出',
  guard: '程序补参照',
  user: '用户',
  program: '程序',
  hypothesis: '程序补检验',
};

const ACTION_ZH: Record<string, string> = {
  plan: '提出研究计划',
  confirm: '确认执行',
  authorize_budget: '授权自动研究',
  propose_steps: '提议追加分析',
  add_steps: '追加分析',
  add_reference: '自动补参照',
  finish: '结束研究',
  clarify: '请求澄清',
  decline: '不执行追加分析',
  invalid: '输出不合法',
  conclude: '生成结论',
  add_checks: '补充假设检验',
  add_hypotheses: '提出新假设',
  update: '更新这份研究',
};

const STATUS: Record<string, { text: string; tone: string }> = {
  awaiting_confirmation: { text: '等你确认', tone: 'amber' },
  cancelled: { text: '已停止', tone: 'amber' },
  done: { text: '研究完成', tone: 'green' },
  budget_exhausted: { text: '预算用尽（部分完成）', tone: 'amber' },
  needs_clarification: { text: '需要你补充', tone: 'amber' },
  needs_model: { text: '需要模型', tone: 'amber' },
  missing_data: { text: '数据不足', tone: 'red' },
  rejected: { text: '超出能力范围', tone: 'red' },
  failed: { text: '未能生成计划', tone: 'red' },
};

const SOURCE_ZH: Record<string, string> = {
  branch: '沿用上次研究的样本快照',
  rule_fast_path: '问法明确，按内置规则直接理解（未调用模型）',
  rule_only: '按内置规则理解（含默认设置）',
  rule_after_model_error: '模型服务不可用或计划未通过校验，改用内置规则理解',
  rule_topic: '识别为研究专题或多公司对比，按内置专题计划（未调用模型）',
  model: '由模型拆解问题并提出计划，程序已校验',
  guard: '越界请求，已拦截',
  rule: '按内置规则理解',
  manual_update: '使用已导入的最新数据更新（未调用模型）',
};

const SIGNAL_ZH: Record<string, string> = {
  single_point: '单一时间点',
  small_sample: '样本少',
  high_missing: '缺失多',
  outlier_target: '处于极端位置',
  target_missing: '目标缺数据',
  inconclusive: '差异未获支持',
  empty_result: '结果为空',
  sign_change: '变化率不可用',
  order_sensitive: '归因顺序敏感',
  fiscal_misaligned: '财年错位',
  low_base: '低基数',
  sample_changed: '样本构成变化',
  insufficient_periods: '期数不足',
  standard_switch: '准则切换',
  mixed_standards: '准则不同',
};

/** 期间参数的中文说明：“季度 · 最近 8 个季度 · 单季 · 同比增速”。 */
export function describePeriod(a: Record<string, any>): string {
  const p = a.period;
  if (!p) return '';
  const r = p.range || { type: 'latest', count: 1 };
  const q = p.frequency === 'quarter';
  const rng = r.type === 'latest' ? `最近 ${r.count} 个${q ? '季度' : '财年'}` : r.type === 'span' ? `${r.start}–${r.end}` : (r.periods || []).join('、');
  const basis = q ? ({ single: '单季', ytd: '年初至今', ttm: '滚动四季' } as Record<string, string>)[p.basis || 'single'] || '季末' : '';
  const t = a.transform || { type: 'level' };
  const tf = t.type === 'level' ? '' : `${({ yoy: '同比', previous: q ? '环比' : '同比', base_period: `较 ${t.base}` } as Record<string, string>)[t.comparison]}${t.type === 'growth_rate' ? '增速' : '差额'}`;
  return [q ? '季度' : '年度', rng, basis, p.alignment === 'calendar' ? '自然季度对齐' : '', p.as_of ? `截至 ${p.as_of}` : '', tf].filter(Boolean).join(' · ');
}

function useDescribe() {
  const cat = useCatalog();
  return (step: Pick<ResearchStep, 'op' | 'args'>): string => {
    const a = step.args as Record<string, any>;
    const m = (id?: string) => (id ? cat.metricName(id) : '');
    const c = (code?: string) => (code ? cat.companyName(code) || code : '');
    if (a.period) {
      const who = a.companies ? (a.companies as string[]).map(c).join('、') : c(a.company || a.target);
      const what = (a.metrics || [a.metric]).map(m).join('、');
      return `${who ? who + '：' : ''}${what}${step.op === 'cross_section' ? '的同业分布' : ''}，${describePeriod(a)}`;
    }
    const peers = (p: unknown) =>
      p && typeof p === 'object' ? `（${(p as { ref: string }).ref} 名单）` : typeof p === 'string' ? `（${p}）` : '';
    switch (step.op) {
      case 'peer_set':
        return a.codes
          ? `${a.year} 年指定名单 ${a.codes.length} 家`
          : a.size_near
            ? `${a.year} 年与 ${c(a.size_near.company)} 规模相近的 ${a.size_near.k ?? 5} 家`
            : `${a.year} 年${a.industry || '同行业'}`;
      case 'quarter_series':
        return `${c(a.company)} ${a.year} 财年${a.quarter === 'all' ? '各季' : ' Q' + a.quarter} · ${m(a.metric)} · ${({ level: '单季或季末', yoy: '同比增减额', qoq: '环比增减额', ttm: '滚动四季' } as Record<string,string>)[a.mode]}`;
      case 'series':
        return `${c(a.company)}：${(a.metrics || []).map(m).join('、')}，${a.years?.[0]}${a.years?.length > 1 ? `–${a.years[a.years.length - 1]}` : ''} 年`;
      case 'cross_section':
        return `${a.year} 年${m(a.metric)}的同业分布${peers(a.peers)}${a.target ? `，看 ${c(a.target)} 的位置` : ''}`;
      case 'trend':
        return `${c(a.company)} ${m(a.metric)} ${a.start_year}→${a.end_year}`;
      case 'decompose': {
        // G5-2R0：分解类型的显示名按完整映射，未知类型显示其 kind，不再兜底成"成本费用结构"。
        return `${c(a.company)} ${DECOMPOSE_LABEL[a.kind] || a.kind} ${a.base_year ? `${a.base_year}→` : ''}${a.year}`;
      }
      case 'screen':
        return `${a.year} 年筛选：${(a.conditions || []).map((x: any) => `${m(x.metric)} ${({ gt: '>', ge: '≥', lt: '<', le: '≤' } as any)[x.op]} ${fmtThreshold(x.threshold, cat.metric(x.metric).unit)}`).join(' 且 ')}`;
      case 'group_compare':
        return `${a.year} 年按 ${m(a.group_by?.metric)} 分组，比较 ${m(a.outcome?.metric)} 的后续变化`;
      case 'derive':
        return `衍生指标 ${a.name}（${a.year} 年）`;
      case 'diff_results':
        return `${a.target?.ref} 相对 ${a.base?.ref} 的差值`;
      case 'company_compare':
        return `${(a.companies || []).map(c).join('、')}：${(a.metrics || []).map(m).join('、')}，${a.years?.[0]}${a.years?.length > 1 ? `–${a.years[a.years.length - 1]}` : ''} 年`;
      case 'cash_quality':
        return `${c(a.company)} ${a.start_year}–${a.end_year} 年净利润与经营现金流对照`;
      case 'peer_persistence':
        return `${c(a.company)} ${m(a.metric)}与同行中位数对比 ${a.start_year}–${a.end_year}${a.peers ? `（${a.peers}）` : ''}`;
      case 'dupont_gap':
        return `${a.year} 年 ${c(a.company)} 与 ${c(a.base_company)} 的 ROE 差异`;
      case 'metric_pair':
        return `${a.year} 年同业的${m(a.x_metric)}与${m(a.y_metric)}${peers(a.peers)}${a.target ? `，看 ${c(a.target)} 的位置` : ''}`;
      case 'threshold_sweep':
        return `${a.year} 年${m(a.metric)}在 ${(a.thresholds || []).length} 个门槛下各有几家${peers(a.peers)}`;
      case 'coverage':
        return `${a.companies ? (a.companies as string[]).map(c).join('、') + '：' : ''}${m(a.metric)}在 ${a.start_year}–${a.end_year} 年有多少公司可算${peers(a.peers)}`;
      default:
        return OP_LABEL[step.op] || '其他分析';
    }
  };
}

function useElapsed(startedAt?: number | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!startedAt) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [startedAt]);
  return startedAt ? Math.max(0, Math.round((now - startedAt) / 1000)) : 0;
}

const STATUS_WORDS = ['Thinking', 'Processing', 'Annotating', 'Crunching', 'Synthesizing', 'Typesetting'];

/** 当前这一句思考：取最后一个句子的开头（右侧渐隐截断），按句更新，读起来不跳。 */
function latestSentence(text: string): string {
  const t = text.replace(/\s+$/, '');
  const parts = t.split(/(?<=[。！？!?；;\n])/).map((x) => x.trim()).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : '';
}

/** 模型运行时的一行状态：有思考内容时显示当前一句，没有时轮换状态词；右侧小箭头展开完整思考内容。
 *  状态词只表示“还在跑”，与实际阶段无关。思考内容不经核对，不进入结论与导出。 */
export function ThinkingLine({ thinking, active }: { thinking: string; active: boolean }) {
  const [open, setOpen] = useState(false);
  const [wordIdx, setWordIdx] = useState(0);
  const boxRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return; // 减少动态效果时文字不轮换
    const t = window.setInterval(() => setWordIdx((i) => (i + 1 + Math.floor(Math.random() * (STATUS_WORDS.length - 1))) % STATUS_WORDS.length), 2200);
    return () => window.clearInterval(t);
  }, []);
  useEffect(() => {
    if (open && boxRef.current) boxRef.current.scrollTop = boxRef.current.scrollHeight;
  }, [open, thinking]);
  const line = latestSentence(thinking);
  const showWord = line.length < 8 || !active; // 刚开始只有一两个字时仍显示状态词，避免闪一个字
  return (
    <div className={`thinking-line${open ? ' open' : ''}`}>
      <button type="button" className="thinking-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}
        title={open ? '收起思考过程' : '展开思考过程'}>
        {showWord ? <span className="thinking-word" key={wordIdx}>{STATUS_WORDS[wordIdx]}...</span>
          : <span className="thinking-text">{line}</span>}
        <span className="thinking-chevron" aria-hidden>›</span>
      </button>
      {open && (
        <div className="thinking-body" ref={boxRef}>
          {thinking ? thinking
            : <span className="muted">这一阶段还没有模型的思考内容（程序在计算，或模型没有返回思考过程）。</span>}
          <p className="thinking-note">模型的思考过程仅供参考，不经核对；结论里的数字都由程序计算并核对。</p>
        </div>
      )}
    </div>
  );
}

export function ResearchPending({startedAt,token,budget}: {startedAt: number | null; token: string; budget?: number}) {
  const sec = useElapsed(startedAt);
  const [progress,setProgress] = useState<ResearchProgress>();
  const [error,setError] = useState('');
  const [stopping,setStopping] = useState(false);
  const [offline,setOffline] = useState(false);
  useEffect(() => {
    let active = true;
    let missed = 0;
    let timer: number;
    const poll = async () => {
      if (!active) return;
      // G4-4：后台标签降频（3s），恢复可见时立即拉取当前状态；前台保持 600ms。
      if (document.hidden) { timer = window.setTimeout(poll, 3000); return; }
      try {
        const p = await api.researchProgress(token);
        if (active) { setProgress(p); setError(''); missed = 0; setOffline(false); }
      } catch (e) { // 首次载入快照时进度记录可能还未建立，只在连不上服务时提示
        if (active && e instanceof ApiError && e.status === 0 && ++missed >= 3) setOffline(true);
      }
      if (active) timer = window.setTimeout(poll, 600);
    };
    const onVisible = () => { if (!document.hidden) void poll(); };
    document.addEventListener('visibilitychange', onVisible);
    void poll();
    return () => {
      active = false;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [token]);
  const stop = async () => {
    setStopping(true);
    try { setProgress(await api.researchCancel(token)); }
    catch { setStopping(false); setError('未能确认停止请求，请重试或等待结果。'); }
  };
  const pct = progress && progress.total > 0 ? Math.round((progress.completed / progress.total) * 100) : null;
  return <section className="card research thinking" aria-live="polite">
    <div className="rs-top">
      <div className="rs-top-left">
        <Brand variant="symbol" className="agent-mark busy" decorative />
        <span className="think-text">{stopping ? '正在停止，等待当前操作返回…' : progress?.stage || '正在理解问题…'}</span>
      </div>
      <span className="think-time">{sec} 秒</span>
    </div>
    <div className="think-bar" aria-hidden><span style={pct === null ? undefined : { width: `${Math.max(6, pct)}%` }} className={pct === null ? 'indeterminate' : ''} /></div>
    <ThinkingLine thinking={progress?.thinking || ''} active={!!progress?.model_active} />
    <div className="think-foot">
      <span className="muted small">
        {progress && progress.total > 0 ? `已计算 ${progress.completed}/${progress.total} 步 · ` : ''}
        {budget ? `已用模型 ${progress?.model_calls ?? 0} / ${budget} 次 · ` : ''}
        停止后会保留已完成的计算，已发出的模型请求仍可能计费。
      </span>
      <button type="button" className="btn btn-ghost btn-sm" disabled={!progress || stopping} onClick={stop}>停止</button>
    </div>
    {offline && <p className="error-text" role="status">连不上服务，正在自动重试；上面是中断前的进度。恢复后会自动更新，请先不要重新提交。</p>}
    {error && <p className="error-text">{error}</p>}
  </section>;
}

function useHuman() {
  const cat = useCatalog();
  const readable = useReadableSummary();
  return (t?: string | null) => cat.humanize(readable(t));
}

function ActorBadge({ actor }: { actor: string }) {
  return <span className="rs-actor">{ACTOR[actor] || actor}</span>;
}

function StepCard({ id, step, result }: { id: string; step: ResearchStep; result?: ResearchResult }) {
  const describe = useDescribe();
  const human = useHuman();
  return (
    <li className="rs-step">
      <div className="rs-step-head">
        <span className="rs-id">{id}</span>
        <b>{OP_LABEL[step.op] || '其他分析'}</b>
        <ActorBadge actor={step.actor} />
        {step.sub_question && <span className="muted small">{step.sub_question}</span>}
      </div>
      <div className="rs-desc">{describe(step)}</div>
      {step.reason && <div className="rs-reason">理由：{human(step.reason)}</div>}
      {result && (
        <>
          <ul className="rs-summary">
            {result.summary.map((line, i) => (
              <li key={i}>{human(line.replace(/^R\d+\s*/, '').replace(/ (\w+) 拆解无法计算/, (hit, kind) => (DECOMPOSE_LABEL[kind] ? ` 的${DECOMPOSE_LABEL[kind]}无法计算` : hit)))}</li>
            ))}
          </ul>
          <StepCharts result={result} />
          {result.signals.length > 0 && (
            <div className="rs-signals">
              {result.signals.map((s, i) => (
                <span key={i} className="rs-signal" title={s.message}>
                  {SIGNAL_ZH[s.code] || s.code}
                </span>
              ))}
            </div>
          )}
        </>
      )}
    </li>
  );
}

function ActionLog({ actions }: { actions: ResearchAction[] }) {
  const human = useHuman();
  return (
    <ol className="rs-log">
      {actions.map((a, i) => (
        <li key={i}>
          <ActorBadge actor={a.actor} />
          <b>{ACTION_ZH[a.action] || a.action}</b>
          {a.steps && a.steps.length > 0 && <span className="muted small">（{a.steps.join('、')}）</span>}
          <div className="rs-reason">{human(a.reason)}</div>
          {(a.notes || []).map((n, j) => (
            <div key={j} className="muted small">
              · {n}
            </div>
          ))}
        </li>
      ))}
    </ol>
  );
}

/**
 * 发现的数值编号（Xk:名称）不是计算结果，依据面板找不到；按登记的公式还原成结果中的原始位置
 * （直接读取的值指向原位置，差额、变化率等列出参与计算的原值）。依据面板一次显示一个结果，取第一个结果的引用。
 */
function expandRefs(c: ResearchConclusion, refs: string[]): string[] {
  const items = new Map((c.findings?.items || []).map((f) => [f.id, f.values]));
  const pathStr = (path: Array<string | number>) =>
    // 结果清单把分数字段（xxx_fraction）登记为去掉后缀的名字，与之保持一致
    path.map((p, i) => (typeof p === 'number' ? `[${p}]` : `${i === 0 ? '' : '.'}${p.replace(/_fraction$/, '')}`)).join('');
  const out: string[] = [];
  const walk = (fid: string, key: string, depth: number) => {
    const fm: FindingFormula | undefined = items.get(fid)?.[key]?.formula;
    if (!fm || depth > 8) return;
    if (fm.op === 'pick' && 'src' in fm) out.push(`${fm.src}:${pathStr(fm.path)}`);
    else if ('args' in fm) fm.args.forEach((a) => walk(fid, a, depth + 1));
  };
  for (const r of refs) {
    const [head, key] = r.split(':');
    if (/^X\d+$/.test(head) && key) walk(head, key, 0);
    else out.push(r);
  }
  const uniq = [...new Set(out)];
  const rid = uniq[0]?.split(':')[0];
  return uniq.length ? uniq.filter((r) => r.split(':')[0] === rid) : refs;
}

function Conclusion({ c, subq, run, results, viewPlan, notes }: { notes: ReactNode; run: string; c: ResearchConclusion; subq: ResearchRecord['sub_questions']; results: ResearchResult[]; viewPlan?: ResearchRecord['view_plan'] }) {
  const human = useHuman();
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const [proof,setProof] = useState<{id: string; refs: string[]}>();
  if (c.blocks?.version === BLOCKS_V1) return <BlocksConclusion run={run} c={c} results={results} notes={notes} />;
  const FOLD = 4;
  const facts = new Map(c.facts.map((f) => [f.id, f]));
  const interps = new Map(c.interpretations.map((i) => [i.id, i]));
  const groups =
    c.answers.length > 0
      ? c.answers.map((a) => ({
          title: subq.find((q) => q.id === a.sub_question)?.text,
          id: a.sub_question,
          plain: a.plain || c.plain?.[a.sub_question],
          facts: a.facts.map((id) => facts.get(id)!).filter(Boolean),
          interps: a.interpretations.map((id) => interps.get(id)!).filter(Boolean),
        }))
      : [{ title: undefined as string | undefined, id: '', plain: undefined as { text: string } | undefined, facts: c.facts, interps: c.interpretations }];
  const used = new Set(groups.flatMap((g) => [...g.facts.map((f) => f.id), ...g.interps.map((i) => i.id)]));
  const rest = { facts: c.facts.filter((f) => !used.has(f.id)), interps: c.interpretations.filter((i) => !used.has(i.id)) };
  if (rest.facts.length || rest.interps.length) groups.push({ title: '其他', id: '', plain: undefined, facts: rest.facts, interps: rest.interps });
  // 每组答案最多一张关键图：模型给出的选择优先，否则按该组事实引用最多的步骤挑选
  const featured = pickFeatured(
    groups.map((g) => ({ id: g.id, refs: g.facts.flatMap((f) => f.refs) })),
    results,
    (viewPlan?.featured || null) as FeaturedSpec[] | null,
  );
  const figureFor = (gi: number) => {
    const list = featured.filter((x) => x.group === gi);
    if (!list.length) return null;
    return list.map((f) => figureOne(f, gi));
  };
  const figureOne = (f: (typeof featured)[number], gi: number) => {
    const rid = f.result.result_id;
    const fact = groups[gi].facts.find((x) => x.refs.some((r) => r.split(':')[0] === rid));
    return (
      <FeaturedChart
        key={rid}
        f={f}
        onSource={fact ? () => setProof({ id: fact.id, refs: fact.refs.filter((r) => r.split(':')[0] === rid) }) : undefined}
      />
    );
  };
  const factText = (f: ResearchConclusion['facts'][number]) => {
    // Only link exact display tokens. Equal rounded values can refer to different evidence.
    return keepPunct(human(f.text).split(/([+−-]?\d[\d,]*(?:\.\d+)?(?:%|个百分点|亿元|万元|美元|元|倍)?)/g).map((token, i) => {
      if (i % 2 === 0) return token;
      const refs = f.refs.filter(r => f.values?.[r] === token);
      if (refs.length !== 1) return token;
      return <button key={i} type="button" className="rs-number" title="查看计算依据"
        onClick={() => setProof({id: f.id, refs})}>{token}</button>;
    }));
  };
  const refChips = (f: ResearchConclusion['facts'][number]) => {
    const byResult = new Map<string, string[]>();
    for (const r of f.refs) {
      const rid = r.split(':')[0];
      byResult.set(rid, [...(byResult.get(rid) || []), f.values?.[r] || r]);
    }
    return [...byResult.entries()].map(([rid, vals]) => (
      <button type="button" key={rid} className="rs-ref" aria-label={`查看 ${rid} 的计算依据`}
        onClick={() => setProof({id:f.id, refs:f.refs.filter(r => r.split(':')[0] === rid)})} title={`第 ${rid.replace(/^R/, '')} 步分析中的引用值：${vals.join('，')}`}>
        依据
      </button>
    ));
  };
  return (
    <div className="rs-conclusion">
      {c.takeaway && (
        <div className="rs-takeaway">
          <p>{human(c.takeaway.text)}</p>
        </div>
      )}
      {notes}
      {groups.map((g, gi) => (
        <div key={gi} className="rs-answer">
          {g.title && (
            <div className="rs-answer-q">
              {g.title}
            </div>
          )}
          {g.facts.length === 0 && g.interps.length === 0 && <p className="muted small">现有结果不足以回答这个子问题。</p>}
          <ul className="rs-facts">
            {(expanded[gi] ? g.facts : g.facts.slice(0, FOLD)).map((f) => (
              <li key={f.id}>
                {factText(f)} <span className="rs-refs">{refChips(f)}</span>
                {proof?.id === f.id && <ResearchEvidence key={proof.refs.join()} run={run} refs={expandRefs(c, proof.refs)} close={() => setProof(undefined)} />}
              </li>
            ))}
          </ul>
          {g.facts.length > FOLD && (
            <button type="button" className="link-btn small" onClick={() => setExpanded((e) => ({ ...e, [gi]: !e[gi] }))}>
              {expanded[gi] ? '收起' : `展开其余 ${g.facts.length - FOLD} 条事实`}
            </button>
          )}
          {g.interps.length > 0 && (
            <ul className="rs-interps">
              {g.interps.map((i) => (
                <li key={i.id}>
                  <span title={`依据事实 ${i.based_on.join('、')}`}>{human(i.text)}</span>
                </li>
              ))}
            </ul>
          )}
          {figureFor(gi)}
          {g.plain && (
            <div className="rs-plain">
              <b>换句话说</b> {human(g.plain.text)}
            </div>
          )}
        </div>
      ))}
      {c.dropped.length > 0 && (
        <Disclosure summary={`${c.dropped.length} 条声明未通过核对，已从结论中删去`}>
          <ul className="plain-list muted small">
            {c.dropped.map((d, i) => (
              <li key={i}>
                {d.layer === 'fact' ? '事实' : d.layer === 'plain' ? '大白话' : '解读'}「{human(d.text || '')}」：{d.errors.join('；')}
              </li>
            ))}
          </ul>
        </Disclosure>
      )}
      {c.model_error && <p className="muted small">模型撰写失败（{c.model_error}），已改用程序生成的结论。</p>}
    </div>
  );
}

/** 研究方式说明（来源、专题、默认设置）：放在折叠区里，不占阅读主线。 */
/* ---------- G2-13 A3：按内容块渲染结论 ---------- */

const BLOCKS_V1 = 'g2-13-blocks-v1';
// 文本中可点的数字：与事实里登记的显示值逐字相同才链接（四舍五入后相同的值可能来自不同依据）
const NUM_TOKEN = /([+−-]?\d[\d,]*(?:\.\d+)?(?:%|个百分点|亿元|万元|亿美元|美元|元|倍|天)?)/g;

type Fact = ResearchConclusion['facts'][number];

function BlocksConclusion({ c, run, results, notes }: { notes: ReactNode; run: string; c: ResearchConclusion; results: ResearchResult[] }) {
  const human = useHuman();
  const [proof, setProof] = useState<{ block: string; id: string; refs: string[] }>();
  const facts = new Map(c.facts.map((f) => [f.id, f]));
  const interps = new Map(c.interpretations.map((i) => [i.id, i]));
  const items = c.blocks!.items;
  // 一段文字所依据的事实（经由解读间接依据的也算）
  const factsOf = (based: string[]): Fact[] => {
    const ids = new Set<string>();
    for (const b of based) {
      if (facts.has(b)) ids.add(b);
      for (const x of interps.get(b)?.based_on || []) if (facts.has(x)) ids.add(x);
    }
    return [...ids].map((x) => facts.get(x)!);
  };
  const linked = (block: string, text: string, src: Fact[]) => {
    const pairs = src.flatMap((f) => f.refs.map((r) => ({ f, r, shown: f.values?.[r] })));
    return keepPunct(human(text)
      .split(NUM_TOKEN)
      .map((token, i) => {
        if (i % 2 === 0) return token;
        const hits = pairs.filter((p) => p.shown === token);
        if (hits.length !== 1) return token;
        const h = hits[0];
        return (
          <button key={i} type="button" className="rs-number" title="查看计算依据" onClick={() => setProof({ block, id: h.f.id, refs: [h.r] })}>
            {token}
          </button>
        );
      }));
  };
  const proofFor = (block: string) =>
    proof?.block === block ? <ResearchEvidence key={proof.refs.join()} run={run} refs={expandRefs(c, proof.refs)} close={() => setProof(undefined)} /> : null;
  const refChips = (block: string, f: Fact) => {
    const byResult = new Map<string, string[]>();
    for (const r of f.refs) byResult.set(r.split(':')[0], [...(byResult.get(r.split(':')[0]) || []), r]);
    return [...byResult.entries()].map(([rid, refs]) => (
      <button type="button" key={rid} className="rs-ref" aria-label={`查看 ${rid} 的计算依据`} onClick={() => setProof({ block, id: f.id, refs })}>
        依据
      </button>
    ));
  };
  const render = (b: ContentBlock) => {
    switch (b.type) {
      case 'answer':
        return (
          <div key={b.id} className="rs-takeaway rs-lead">
            <p>{linked(b.id, b.text, factsOf(b.based_on))}</p>
            {proofFor(b.id)}
          </div>
        );
      case 'notice':
        return null; // 与主要发现放在一起，见 notes
      case 'section':
        return (
          <div key={b.id} className="rs-answer-q rs-block-section">
            {b.title}
          </div>
        );
      case 'paragraph':
        return (
          <div key={b.id} className="rs-block-para">
            <p>{linked(b.id, b.text, factsOf(b.based_on))}</p>
            {proofFor(b.id)}
          </div>
        );
      case 'figure': {
        const fig = resolveFigure(b, results);
        if (!fig) return null; // 无效的图表声明：只保留正文与依据
        const f = b.fact ? facts.get(b.fact) : undefined;
        return (
          <div key={b.id}>
            <FeaturedChart
              f={{ group: 0, result: fig.result, view: fig.view }}
              onSource={f ? () => setProof({ block: b.id, id: f.id, refs: f.refs.filter((r) => r.split(':')[0] === b.result) }) : undefined}
            />
            {proofFor(b.id)}
          </div>
        );
      }
      case 'evidence': {
        const fs = b.facts.map((x) => facts.get(x)).filter(Boolean) as Fact[];
        const is = b.interpretations.map((x) => interps.get(x)).filter(Boolean);
        if (!fs.length && !is.length) return null;
        return (
          <Disclosure key={b.id} summary={`依据：${fs.length} 条已核对事实${is.length ? `、${is.length} 条解读` : ''}`}>
            <ul className="rs-facts">
              {fs.map((f) => (
                <li key={f.id}>
                  {linked(`${b.id}:${f.id}`, f.text, [f])} <span className="rs-refs">{refChips(`${b.id}:${f.id}`, f)}</span>
                  {proofFor(`${b.id}:${f.id}`)}
                </li>
              ))}
            </ul>
            {is.length > 0 && (
              <ul className="rs-interps">
                {is.map((i) => (
                  <li key={i!.id}>
                    <span title={`依据事实 ${i!.based_on.join('、')}`}>{human(i!.text)}</span>
                  </li>
                ))}
              </ul>
            )}
          </Disclosure>
        );
      }
      case 'limits':
        return null; // 同上
      default:
        return null; // 未知块类型：忽略（新版本内容在旧页面上不报错）
    }
  };
  return (
    <div className="rs-conclusion rs-blocks">
      {items.filter((b) => b.type === 'answer').map(render)}
      {notes}
      {items.filter((b) => b.type !== 'answer').map(render)}
      {c.dropped.length > 0 && (
        <Disclosure summary={`${c.dropped.length} 条声明未通过核对，已从结论中删去`}>
          <ul className="plain-list muted small">
            {c.dropped.map((d, i) => (
              <li key={i}>
                {d.layer === 'fact' ? '事实' : d.layer === 'plain' ? '大白话' : '解读'}「{human(d.text || '')}」：{d.errors.join('；')}
              </li>
            ))}
          </ul>
        </Disclosure>
      )}
      {c.model_error && <p className="muted small">模型撰写失败（{c.model_error}），已改用程序生成的结论。</p>}
    </div>
  );
}

function MethodNotes({ u }: { u: NonNullable<ResearchRecord['understanding']> | Record<string, never> }) {
  const uu = u as NonNullable<ResearchRecord['understanding']>;
  const items = [
    uu.source && SOURCE_ZH[uu.source] ? `理解方式：${SOURCE_ZH[uu.source]}` : null,
    uu.topic && TOPIC_ZH[uu.topic] ? `研究专题：${TOPIC_ZH[uu.topic]}` : null,
    (uu.defaults_used || []).length ? `默认设置：${(uu.defaults_used || []).join('；')}` : null,
  ].filter(Boolean) as string[];
  if (!items.length) return null;
  return (
    <ul className="plain-list muted small rs-method">
      {items.map((t) => (
        <li key={t}>{t}</li>
      ))}
    </ul>
  );
}

function UpdateComparisonPanel({ record, busy, onParent }: { record: ResearchRecord; busy: boolean; onParent: (id: string) => void }) {
  const comparison = record.update_comparison;
  const [proofYear, setProofYear] = useState<number | null>(null);
  if (!comparison) return null;
  const withdrawnYears = comparison.withdrawn_years || [];
  const refFor = (year: number) => {
    const output = record.results[0]?.output as any;
    const points = output?.metrics?.[0]?.points || [];
    const index = points.findIndex((p: any) => (p.fiscal_year ?? p.year) === year);
    return index >= 0 ? `${record.results[0].result_id}:metrics[0].points[${index}].value` : null;
  };
  const showValue = (row: UpdateValue | null) => row?.value ? fmtValue(row.value.value, comparison.unit, 2, comparison.currency) : '—';
  const current = (row: { year: number; current: UpdateValue }) => refFor(row.year)
    ? <button type="button" className="rs-number" title="查看计算依据" onClick={() => setProofYear(row.year)}>{showValue(row.current)}</button>
    : showValue(row.current);
  const latest = comparison.latest;
  const added = latest && comparison.added_years.includes(latest.year) ? latest : null;
  const revised = [...comparison.adjustments, ...comparison.incomparable].sort((a, b) => b.year - a.year);
  const delta = (d: { value: number } | null) => fmtDelta(d?.value, comparison.unit, 2, comparison.currency);
  const revision = (row: (typeof revised)[number]) => row.reason ? `${row.reason}，不可比`
    : !row.current.value ? '本次缺失' : !row.previous?.value ? '补充' : row.value_changed === false ? '只更新了依据'
      : `${row.kind === 'restatement' ? '重述' : '数据调整'} ${delta(row.delta)}`;
  const windowOut = comparison.rolling ? comparison.removed_years.filter((y) => !withdrawnYears.includes(y)) : [];
  return (
    <section className="update-comparison" aria-label="与上次研究的对照">
      <h3>和上次研究相比</h3>
      <dl className="upd-split">
        <div><dt>比上年</dt><dd>{latest
          ? <>{latest.year} 年 {current(latest)}{latest.incomparable ? `，${latest.incomparable}，不可比`
            : latest.delta ? `，比 ${latest.previous_year} 年${latest.delta.value === 0 ? '持平' : `${latest.delta.value > 0 ? '上升' : '下降'} ${delta(latest.delta).replace(/^[+−-]\s*/, '')}`}` : '，缺少上年可比数据'}</>
          : '没有可比年度'}</dd></div>
        <div><dt>数据修订</dt><dd>{revised.length
          ? `${revised.map((r) => r.year).join('、')} 年的数字或依据在新版数据中有变动，不是经营变化。`
          : '以前年度的数字没有变动。'}</dd></div>
      </dl>
      {(added || revised.length > 0) && (
        <div className="table-wrap">
          <table className="ctable upd-table">
            <thead><tr><th>财年</th><th>上次研究</th><th>这次更新</th><th>数据修订</th></tr></thead>
            <tbody>
              {added && <tr><td>{added.year}</td><td>—</td><td>{current(added)}</td><td>新增年度</td></tr>}
              {revised.map((row) => (
                <tr key={row.year}>
                  <td>{row.year}</td>
                  <td title={row.previous?.missing_reason || undefined}>{showValue(row.previous)}</td>
                  <td title={row.current.missing_reason || undefined}>{current(row)}</td>
                  <td>{revision(row)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {withdrawnYears.length > 0 && <p className="muted small">{withdrawnYears.join('、')} 年的数据在新版中消失，请核对是否撤回或覆盖收缩。</p>}
      {windowOut.length > 0 && <p className="muted small">{windowOut.join('、')} 年已移出最近几年的窗口，不是数据丢失。</p>}
      <button type="button" className="link-btn small" disabled={busy} onClick={() => onParent(comparison.previous_run_id)}>查看上次研究</button>
      {proofYear !== null && refFor(proofYear) &&
        <ResearchEvidence run={record.run_id} refs={[refFor(proofYear)!]} close={() => setProofYear(null)} />}
    </section>
  );
}

interface Props {
  record: ResearchRecord;
  busy: boolean;
  onFollow: (q:string) => void;
  onParent: (id:string) => void;
  onUpdate?: () => void;
  onConfirm: () => void;
  onConfirmAll?: () => void;
  onDecline: () => void;
  onAnswer: (text: string) => void;
  onOpenModelSettings: () => void;
  /** G3-4：模型不可用时由用户选择改用内置规则离线回答（程序不自动改用） */
  onOfflineRetry?: () => void;
  onSwitchSample: (sample: string, question: string) => void;
  onAsk: (question: string) => void;
  onImport: () => void;
  /** G5-1 B4：预算耗尽时"追加 5 次继续"。 */
  onExtendBudget?: () => void;
}

/** G2-13 A6：本轮沿用了哪些条件、改了哪些；总结时每个结果来自第几轮，哪些轮次只作历史记录。 */
function ContinuationNote({ c, busy, onOpen }: { c: Continuation; busy: boolean; onOpen: (id: string) => void }) {
  const kept = c.changes.filter((x) => x.status === 'kept');
  const moved = c.changes.filter((x) => x.status !== 'kept');
  const round = (id: string) => c.chain.indexOf(id) + 1;
  const go = (id: string, label: string) => (
    <button type="button" className="link-btn small" disabled={busy} onClick={() => onOpen(id)}>{label}</button>
  );
  return (
    <div className="continuation" aria-label="与上一轮的关系">
      <p className="small">
        {c.kind === 'summary' ? <b>总结研究链（共 {c.chain.length} 轮）</b> : <b>接着第 {c.chain.length} 轮</b>}
        {kept.length > 0 && <>　沿用：{kept.map((x) => `${x.item} ${x.after}`).join('；')}</>}
      </p>
      {moved.length > 0 && (
        <ul className="plain-list small">
          {moved.map((x) => (
            <li key={x.key}>
              <span className="cont-changed">{x.status === 'switched' ? '换看' : '已改'}</span>
              {x.item}：{x.before} → <b>{x.after}</b>
            </li>
          ))}
        </ul>
      )}
      {c.kind === 'summary' && !!c.sources?.length && (
        <ul className="plain-list small muted">
          {c.sources.map((s) => (
            <li key={s.result_id}>
              {s.result_id}{' '}
              {s.same_as ? (
                <>同第 {s.same_as.round} 轮 {s.same_as.result_id}（{s.matches ? '复算一致' : '复算不一致'}）· {go(s.same_as.run_id, `回看第 ${s.same_as.round} 轮`)}</>
              ) : '按当前条件新算'}
            </li>
          ))}
          {(c.history || []).map((h) => (
            <li key={h.run_id}>第 {round(h.run_id) || h.round} 轮：{h.reason} · {go(h.run_id, `回看第 ${h.round} 轮`)}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ResearchView({ record, busy, onFollow, onParent, onUpdate, onConfirm, onConfirmAll, onDecline, onAnswer, onOpenModelSettings, onOfflineRetry, onSwitchSample, onAsk, onImport, onExtendBudget }: Props) {
  const [advice, setAdvice] = useState<ScopeAdviceData | null>(record.scope_advice || null);
  const failedish = ['rejected', 'missing_data', 'failed', 'needs_clarification', 'needs_model'].includes(record.status);
  useEffect(() => {
    // 打开旧记录时没有附带建议，按需向后端要一次
    if (failedish && !record.scope_advice && record.sample) {
      api.scopeAdvice(record.sample, record.question).then(setAdvice).catch(() => setAdvice(null));
    }
  }, [record.run_id, failedish, record.scope_advice, record.sample, record.question]);
  const hasAdvice = failedish && Boolean(advice && advice.issues.length > 0);
  const human = useHuman();
  const describe = useDescribe();
  const st = busy && record.status === 'awaiting_confirmation' ? { text: '处理中', tone: 'gray' } : STATUS[record.status] || { text: record.status, tone: 'gray' };
  const u = record.understanding || {};
  const rsOpts = splitOptions(u.clarification?.options || record.actions[record.actions.length - 1]?.clarification?.options);
  const resultById = new Map(record.results.map((r) => [r.result_id, r]));
  const pending = record.pending;
  const catalog = useCatalog();
  const pendingView = researchConfirmation(record, catalog.metricName);
  const offset = record.steps.length;
  const ended = ['done', 'budget_exhausted'].includes(record.status);
  const openLimits = record.limitations.filter((l) => !l.addressed);
  const planPending = Boolean(pending && record.status === 'awaiting_confirmation');
  const stepList = (
    <ol className="rs-steps">
      {record.steps.map((s, i) => (
        <StepCard key={i} id={`R${i + 1}`} step={s} result={resultById.get(`R${i + 1}`)} />
      ))}
    </ol>
  );
  // 主要发现旁边的注意事项：结论自带的提示与限制、研究记录的局限，同一句只出现一次
  const blocks = record.conclusion?.blocks?.items || [];
  const noteTexts = [...new Set([
    ...blocks.flatMap((b) => (b.type === 'notice' ? [b.text] : b.type === 'limits' ? b.items.map((x) => x.text) : [])),
    ...openLimits.map((l) => l.text),
    ...record.unfinished.map((t) => `未完成：${t}`),
  ].map((t) => human(t)))];
  const closedLimits = record.limitations.filter((l) => l.addressed);

  return (
    <section className="card research" aria-label="研究过程">
      {!ended && <p className="rs-asked">{record.question}</p>}
      {record.status !== 'done' && !record.running && !(planPending && !hasAdvice) && <p className="rs-state"><Badge tone={hasAdvice ? 'red' : st.tone}>{hasAdvice ? '超出数据范围' : st.text}</Badge></p>}
      {record.update_notice && <p className="rs-updated">{record.update_notice.text}</p>}
      {record.status === 'cancelled' && <p>{record.results.length ? `已停止研究，保留 ${record.results.length} 项计算结果，未生成完整结论。` : '已停止，还没有产生计算结果。可以重新提交这个问题。'}</p>}
      {u.intent && !ended && !planPending && !hasAdvice && <p className="rs-intent">{human(u.intent)}</p>}

      {hasAdvice && (
        <ScopeAdvice advice={advice} onSwitch={onSwitchSample} onAsk={onAsk} onImport={onImport} />
      )}
      {['rejected', 'missing_data', 'failed'].includes(record.status) && (
        hasAdvice ? (
          <Disclosure summary="查看系统给出的原始说明">
            <p className="muted small">{human(u.reason || '无法完成这个研究')}</p>
          </Disclosure>
        ) : (
          <Callout tone="error" title={record.status === 'failed' ? '研究没有完成' : '这个问题当前数据集回答不了'}>
            <p className="rs-reason">{human(u.reason || '无法完成这个研究')}</p>
            {(u.errors || []).length > 0 && (
              <Disclosure summary={`技术细节（${(u.errors || []).length} 条）`}>
                <ul className="plain-list muted small">
                  {(u.errors || []).slice(0, 5).map((e) => (
                    <li key={e}>{e}</li>
                  ))}
                </ul>
              </Disclosure>
            )}
            {u.source === 'interrupted' && !record.parent_run_id ? (
              <div className="plan-actions">
                <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => onAsk(record.question)}>重新提交</button>
              </div>
            ) : u.model_error && onOfflineRetry ? (
              <div className="plan-actions">
                <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={onOfflineRetry}>
                  用内置规则离线回答
                </button>
                <span className="muted small">不调用模型，由内置规则理解问题；规则理解不了的问法会说明原因。</span>
              </div>
            ) : (
              <p className="muted small">可以换个问法、换一个数据集，或从左栏“导入行业”加入需要的公司。</p>
            )}
          </Callout>
        )
      )}
      {record.status === 'needs_model' && (
        <Callout
          tone="warn"
          title="内置规则没能理解这个问题"
          action={
            <button type="button" className="btn btn-secondary btn-sm" onClick={onOpenModelSettings}>
              配置模型
            </button>
          }
        >
          {u.reason}
        </Callout>
      )}
      {record.status === 'needs_clarification' && !hasAdvice && (
        <Callout tone="warn" title="需要你补充">
          <p>{optionText(u.clarification?.question) || optionText(record.actions[record.actions.length - 1]?.clarification?.question) || u.reason}</p>
          {rsOpts.hints.length > 0 && (
            <ul className="plain-list">
              {rsOpts.hints.map((h) => (
                <li key={h}>{h}</li>
              ))}
            </ul>
          )}
          <div className="chip-row">
            {rsOpts.picks.map((o) => (
              <button key={o} type="button" className="chip" disabled={busy} onClick={() => onAnswer(o)}>
                {o}
              </button>
            ))}
          </div>
          <ClarifyInput busy={busy} onSubmit={onAnswer} />
        </Callout>
      )}

      {pending && record.status === 'awaiting_confirmation' && !record.running && (
        <div className="rs-plan">
          {record.interrupted && <Callout tone="warn" title="上次执行没有完成">
            <p>执行时服务中断，那次的结果没有保存。核对方案后可以重新执行。</p>
          </Callout>}
          {pendingView.differences.length > 0 && <div className="diff-box">
            <div className="diff-title">和所选父成果相比，这次改了：</div>
            {pendingView.differences.map(x => <div key={x} className="diff-row">{x}</div>)}
          </div>}
          {pendingView.warnings.length > 0 && <Callout tone="warn" title="确认前请注意">
            <ul className="plain-list">{pendingView.warnings.map(x => <li key={x}>{human(x)}</li>)}</ul>
          </Callout>}
          {pending.kind === 'plan' ? (
            <>
              <div className="rs-plan-head">
                <h3>研究计划</h3>
                <Badge tone="amber">等你确认</Badge>
              </div>
              {u.intent && <p className="rs-plan-intent">{human(u.intent)}</p>}
              {pendingView.scope && <p className="rs-plan-scope">{pendingView.scope}</p>}
              {record.sub_questions.length > 0 && (
                <ol className="rs-plan-q">
                  {record.sub_questions.map((q) => (
                    <li key={q.id}>{q.text}</li>
                  ))}
                </ol>
              )}
            </>
          ) : (
            <>
              <div className="rs-plan-head">
                <h3>模型建议再补充 {pending.steps.length} 项分析</h3>
                <Badge tone="amber">等你确认</Badge>
              </div>
              {pending.reason && <p className="rs-plan-intent">{human(pending.reason)}</p>}
              {pendingView.scope && <p className="rs-plan-scope">{pendingView.scope}</p>}
            </>
          )}
          <div className="rs-actions">
            <button type="button" className="btn btn-primary" onClick={onConfirm} disabled={busy}>
              {busy ? <Spinner label="执行中…" /> : pendingView.action}
            </button>
            {pending.kind === 'plan' && record.engine === 'model' && record.mode !== 'auto' && onConfirmAll && (
              <button
                type="button"
                className="btn btn-secondary"
                onClick={onConfirmAll}
                disabled={busy}
                title="确认计划，并授权模型在预算内自行追加分析，中途不再停下来问你"
              >
                按计划全部执行
              </button>
            )}
            {pending.kind === 'review' && (
              <button type="button" className="btn btn-ghost" onClick={onDecline} disabled={busy}>
                不追加，直接结束
              </button>
            )}
          </div>
          <Disclosure
            summary={
              pending.kind === 'plan'
                ? `查看计划细节：${pending.steps.length} 步分析${(record.hypotheses || []).length ? `、${(record.hypotheses || []).length} 条待检验的假设` : ''}${(u.defaults_used || []).length ? '、默认设置' : ''}`
                : `查看这 ${pending.steps.length} 项分析`
            }
          >
            {pending.kind === 'plan' && (record.hypotheses || []).length > 0 && <HypothesisPanel hyps={record.hypotheses || []} planned />}
            <div className="rs-label">分析步骤</div>
            <ol className="rs-steps pending">
              {pending.steps.map((s, i) => (
                <li key={i} className="rs-step">
                  <div className="rs-step-head">
                    <span className="rs-id">{offset + i + 1}</span>
                    <b>{OP_LABEL[s.op] || '其他分析'}</b>
                    <ActorBadge actor={s.actor} />
                  </div>
                  <div className="rs-desc">{describe(s)}</div>
                  {s.reason && <div className="rs-reason">理由：{human(s.reason)}</div>}
                </li>
              ))}
            </ol>
            <MethodNotes u={u} />
            <p className="muted small">
              预算：模型调用 {record.usage.model_calls}/{record.budget.model_calls} 次 · 分析步数上限 {record.budget.op_steps}
            </p>
          </Disclosure>
        </div>
      )}

      {ended && record.conclusion && <Conclusion run={record.run_id} c={record.conclusion} subq={record.sub_questions} results={record.results} viewPlan={record.view_plan} notes={<><Notes items={noteTexts} /><UpdateComparisonPanel record={record} busy={busy} onParent={onParent} /></>} />}
      {ended && !record.conclusion && <Notes items={noteTexts} />}
      {!(ended && record.conclusion) && <UpdateComparisonPanel record={record} busy={busy} onParent={onParent} />}

      {record.sub_questions.length > 0 && !(ended && record.conclusion) && !planPending && !hasAdvice && (
        <div className="rs-subq">
          <div className="rs-label">要回答的子问题</div>
          <ol>
            {record.sub_questions.map((q) => (
              <li key={q.id}>
                <b>{q.id}</b> {q.text}
                {q.why && <span className="muted small">（{q.why}）</span>}
              </li>
            ))}
          </ol>
        </div>
      )}

      {!ended && record.steps.length > 0 && (
        <Disclosure summary={`已执行的分析（${record.steps.length} 步，数字均由程序计算）`}>{stepList}</Disclosure>
      )}

      {ended && record.filing_evidence && <FilingEvidence reports={record.filing_evidence.reports} />}


      {(ended || (record.status === 'cancelled' && record.results.length > 0)) && (
        <div className="rs-actions rs-export">
          {record.status === 'budget_exhausted' && onExtendBudget && (
            <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={onExtendBudget}
                    title="原总额追加 5 次，已用次数保留，已完成的步骤不重跑">
              预算已用完 · 追加 5 次继续
            </button>
          )}
          {record.conclusion && (
            <a className="btn btn-ghost btn-sm" href={`/api/v1/research/${record.run_id}/report.md`}>
              下载报告
            </a>
          )}
          <a className="btn btn-ghost btn-sm" href={`/api/v1/research/${record.run_id}/export.zip`} title={record.snapshot?.export_limited ? undefined : '含数据和你的问题，可离线重算每个数字'}>
            {record.snapshot?.export_limited ? '下载来源清单' : '下载复算包'}
          </a>
          {ended && record.update_capability?.supported && onUpdate && (
            <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={onUpdate} title={record.update_capability.note || undefined}>
              {busy ? <Spinner label="正在更新…" /> : '用最新数据更新'}
            </button>
          )}
          {ended && record.update_capability?.supported && record.update_capability.fixed_period && (
            <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => onFollow(record.question)}>沿用原问题再问</button>
          )}
          {Boolean(record.snapshot?.export_limited) && <span className="muted small">本次季度原文仅供本地核验。清单提供公告位置和快照摘要，缺少授权输入，无法独立复算。</span>}
        </div>
      )}

      {(ended || record.status === 'cancelled') && (
        <Disclosure summary="计算过程与依据">
          <div className="rs-process">
            <p className="rs-asked">{record.question}</p>
            {record.continuation && <ContinuationNote c={record.continuation} busy={busy} onOpen={onParent} />}
            <MethodNotes u={u} />
            {record.sub_questions.length > 0 && (
              <div>
                <div className="rs-label">拆出的子问题</div>
                <ol className="rs-plan-q">
                  {record.sub_questions.map((q) => (
                    <li key={q.id}>
                      {q.text}
                      {q.why && <span className="muted small">（{q.why}）</span>}
                    </li>
                  ))}
                </ol>
              </div>
            )}
            {record.steps.length > 0 && (
              <div>
                <div className="rs-label">已执行的分析（{record.steps.length} 步，数字均由程序计算）</div>
                {stepList}
              </div>
            )}
            {(record.hypotheses || []).length > 0 && <HypothesisPanel hyps={record.hypotheses || []} planned={false} />}
            {closedLimits.length > 0 && <p className="muted small">已自动处理的局限：{closedLimits.map((l) => human(l.text)).join('；')}</p>}
            {record.actions.length > 0 && (
              <div>
                <div className="rs-label">操作记录（{record.actions.length} 条，每个动作都附理由）</div>
                <ActionLog actions={record.actions} />
              </div>
            )}
            {record.engine === 'model' && record.usage.model_calls > 0 && (
              <p className="muted small">
                模型调用：{record.usage.model_calls}/{record.budget.model_calls} 次（成功 {record.usage.successes ?? record.usage.model_calls} 次
                {record.usage.failures ? `，失败 ${record.usage.failures} 次` : ''}）
                {record.usage.extra_calls ? `，另为总述调用 ${record.usage.extra_calls} 次（不计额度）` : ''}· token：
                {record.usage.tokens_known === false
                  ? '未知（模型服务未返回用量）'
                  : `输入 ${record.usage.prompt_tokens ?? 0}、输出 ${record.usage.completion_tokens ?? 0}`}
                {record.usage.latency_ms ? ` · 模型耗时 ${Math.round(record.usage.latency_ms / 1000)} 秒` : ''}
              </p>
            )}
            {!record.snapshot?.export_limited && <p className="muted small">
              开发排查用：
              <a className="link-btn" href={`/api/v1/research/${record.run_id}/export.zip?variant=audit`}>
                下载审计版复算包
              </a>
              （额外包含模型原始输出，请勿外发）
            </p>}
          </div>
        </Disclosure>
      )}
    </section>
  );
}
