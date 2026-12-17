// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useRef, type ReactNode } from 'react';
import { Brand } from './Brand';
import { clsx } from '../lib/format';
import { sampleShort } from '../lib/samples';
import { useDialogFocus } from '../lib/useDialogFocus';
import type { ResearchOutcome, ResearchProjectDetail, ResearchProjectItem, SampleInfo } from '../types';

interface Props {
  /** 窄屏抽屉是否打开；宽屏侧栏常驻，始终为 false */
  drawerOpen: boolean;
  onCloseDrawer: () => void;
  samples: SampleInfo[];
  dataCard: ReactNode;
  projects: ResearchProjectItem[];
  total: number;
  allTotal: number;
  archivedTotal: number;
  projectsLoaded: boolean;
  failed: boolean;
  /** 列表还属于上一个搜索或筛选 */
  stale: boolean;
  hasMore: boolean;
  moreReady: boolean;
  more: 'idle' | 'loading' | 'error';
  onRetry: () => void;
  activeProjectId?: string | null;
  detail: ResearchProjectDetail | null;
  viewedEntryId?: string | null;
  query: string;
  onQuery: (value: string) => void;
  archived: boolean;
  onArchived: (value: boolean) => void;
  onOpenProject: (projectId: string, entryId?: string) => void;
  onShowHistory: () => void;
  onNewStudy: () => void;
  onMore: () => void;
  onHelp: () => void;
  busy: boolean;
}

const STATUS: Record<string, string> = {
  awaiting_confirmation: '待确认', needs_clarification: '待补充', needs_model: '需要模型', submitted: '处理中',
};
const DEAD = ['failed', 'cancelled', 'out_of_scope', 'rejected', 'missing_data', 'new'];
const KEEP = 4;

const day = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')}`;
};

/** 同名同期的研究靠时间区分，当天的写到分钟。 */
const stamp = (iso: string) => {
  const d = new Date(iso);
  return new Date().toDateString() === d.toDateString()
    ? `今天 ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}` : day(iso);
};

/** 展开的研究下最多 5 行：最近几次，加上正在看的那次。 */
function visibleOutcomes(all: ResearchOutcome[], viewed?: string | null): ResearchOutcome[] {
  if (all.length <= KEEP + 1) return all;
  const head = all.slice(0, KEEP);
  const cur = all.find((o) => o.entry_id === viewed);
  return cur && !head.includes(cur) ? [...head.slice(0, KEEP - 1), cur] : head;
}

export function Sidebar({ drawerOpen, onCloseDrawer, samples, dataCard, projects, total, allTotal, archivedTotal, projectsLoaded, failed, stale, hasMore, moreReady, more, onRetry, activeProjectId,
  detail, viewedEntryId, query, onQuery, archived, onArchived, onOpenProject, onShowHistory, onNewStudy, onMore, onHelp, busy }: Props) {
  const sampleTitle = (key?: string | null) => sampleShort(samples.find((x) => x.key === key)) || '';
  // 已有有效成果的研究，后来一次追问失败也仍是正常研究
  const unfinished = projects.filter((p) => !p.running && !p.head_entry_id && DEAD.includes(p.status));
  const active = projects.filter((p) => !unfinished.includes(p));
  const meta = (p: ResearchProjectItem) => [sampleTitle(p.sample), p.subtitle].filter(Boolean).join(' · ');
  const seen = new Map<string, number>();
  projects.forEach((p) => { const k = `${p.title}|${meta(p)}`; seen.set(k, (seen.get(k) || 0) + 1); });

  const row = (p: ResearchProjectItem) => {
    const on = p.project_id === activeProjectId;
    const outcomes = on && detail?.project.project_id === p.project_id ? detail.outcomes : [];
    const shown = outcomes.length > 1 ? visibleOutcomes(outcomes, viewedEntryId) : []; // 只有一次结果时，研究本身就是那一行
    const twin = (seen.get(`${p.title}|${meta(p)}`) || 0) > 1;
    const state = p.running ? '执行中' : p.head_entry_id ? '' : STATUS[p.status];
    return (
      <li key={p.project_id}>
        <button type="button" className={clsx('pj', on && 'on', on && !shown.length && 'solo')} aria-expanded={on} aria-current={on ? 'true' : undefined}
          onClick={() => onOpenProject(p.project_id)} disabled={busy} title={p.title}>
          <span className="pj-caret" aria-hidden>›</span>
          <span className="pj-title">{p.title}</span>
          <span className="pj-meta">
            {[meta(p), twin && stamp(p.activity_at)].filter(Boolean).join(' · ')}
            {state && <em>{meta(p) ? ' · ' : ''}{state}</em>}
          </span>
        </button>
        {shown.length > 0 && (
          <ul className="pj-kids" aria-label={`${p.title}的历次结果`}>
            {shown.map((o) => (
              <li key={o.entry_id}>
                <button type="button" className={clsx('kid', o.entry_id === viewedEntryId && 'on')} disabled={busy}
                  aria-current={o.entry_id === viewedEntryId ? 'page' : undefined} title={o.question || o.label}
                  onClick={() => onOpenProject(p.project_id, o.entry_id)}>
                  <span>{o.label}</span><small>{o.latest ? '最新' : day(o.created_at)}</small>
                </button>
              </li>
            ))}
            {outcomes.length > shown.length && (
              <li><button type="button" className="kid more" onClick={onShowHistory}>全部 {outcomes.length} 次</button></li>
            )}
          </ul>
        )}
      </li>
    );
  };

  /** 搜索时当前页签显示匹配数，另一个仍是总数。 */
  const count = (side: boolean) => (side === archived ? (stale ? '' : total || '') : (side ? archivedTotal : allTotal - archivedTotal) || '');
  const empty = () => {
    if (query) return <>没有匹配「{query}」的研究。<button type="button" className="link-btn" onClick={() => onQuery('')}>清除搜索</button></>;
    if (archived) return '还没有归档的研究。';
    return allTotal > 0 ? '研究都已归档，可从上方“已归档”恢复。' : '提交第一个问题后，研究会留在这里。';
  };

  // 窄屏抽屉：焦点进入并留在抽屉内，Esc 关闭后回到入口按钮
  const drawer = useRef<HTMLElement>(null);
  useDialogFocus(drawer, { open: drawerOpen, onClose: onCloseDrawer });

  return (
    <aside ref={drawer} className="sidebar g6-side" aria-label="研究目录" role={drawerOpen ? 'dialog' : undefined} aria-modal={drawerOpen || undefined}>
      <div className="g6-brand"><Brand variant="lockup" /></div>
      <button type="button" className="side-act strong" onClick={onNewStudy} disabled={busy}>
        <svg viewBox="0 0 18 18" aria-hidden><path d="M9 3.5v11M3.5 9h11" /></svg>新研究
      </button>
      <label className="side-act search">
        <svg viewBox="0 0 18 18" aria-hidden><circle cx="8" cy="8" r="4.6" /><path d="M11.5 11.5 15 15" /></svg>
        <span className="sr-only">搜索研究</span>
        <input type="search" value={query} onChange={(e) => onQuery(e.target.value)} placeholder="搜索研究" />
      </label>
      {dataCard}
      <div className="g6-head">
        <button type="button" aria-pressed={!archived} onClick={() => onArchived(false)}>研究<small>{count(false)}</small></button>
        {(archived || archivedTotal > 0) && (
          <button type="button" aria-pressed={archived} onClick={() => onArchived(true)}>已归档<small>{count(true)}</small></button>
        )}
      </div>
      {failed && (
        <p className="g6-empty" role="alert">目录没有读出来，研究内容不受影响。<button type="button" className="link-btn" onClick={onRetry}>重试</button></p>
      )}
      {failed && (stale || projects.length === 0) ? null : !projectsLoaded ? <div className="side-skeleton" aria-hidden><i /><i /><i /></div> : (
        <nav className="g6-list" aria-label={archived ? '已归档的研究' : '研究'} aria-busy={stale}>
          {projects.length === 0 && !stale && <p className="g6-empty">{empty()}</p>}
          <ul>{active.map(row)}</ul>
          {unfinished.length > 0 && (
            <details className="g6-undone" open={Boolean(query) || unfinished.some((p) => p.project_id === activeProjectId) || undefined}>
              <summary>未完成 {unfinished.length}</summary>
              <ul>{unfinished.map(row)}</ul>
            </details>
          )}
          {hasMore && !stale && (
            <div className="g6-more" aria-live="polite">
              {more === 'error' && <span>后面的研究没有读出来。</span>}
              <button type="button" className="btn btn-ghost btn-sm" onClick={onMore} disabled={!moreReady || more === 'loading'}>
                {more === 'loading' ? '加载中…' : more === 'error' ? '重试' : '加载更多'}
              </button>
            </div>
          )}
        </nav>
      )}
      <div className="g6-foot">
        <button type="button" className="side-act" onClick={onHelp}>
          <svg viewBox="0 0 18 18" aria-hidden><circle cx="9" cy="9" r="6.2" /><path d="M7.2 7.3a1.8 1.8 0 1 1 2.6 1.6c-.5.3-.8.6-.8 1.2M9 12.4v.1" /></svg>帮助
        </button>
      </div>
    </aside>
  );
}
