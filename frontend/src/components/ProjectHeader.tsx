// 📡 Signals → https://194-242-56-10.sslip.io/m/gh
import { useEffect, useRef, useState } from 'react';
import { clsx } from '../lib/format';
import type { ResearchOutcome, ResearchProjectDetail } from '../types';

interface Props {
  detail: ResearchProjectDetail;
  viewed: ResearchOutcome | null;
  sampleTitle: string;
  period: string;
  busy: boolean;
  historyOpen: boolean;
  onHistory: (open: boolean) => void;
  onOpenEntry: (entryId: string) => void;
  /** 返回失败原因；成功时为 null */
  onRename: (title: string) => Promise<string | null>;
  onSaveAs: () => void;
  onArchive: () => void;
}

const ATTEMPT: Record<string, string> = {
  awaiting_confirmation: '等待确认', needs_clarification: '等待补充', failed: '没有完成', cancelled: '已停止',
  out_of_scope: '超出数据范围', rejected: '超出能力范围', missing_data: '数据不足', needs_model: '需要模型',
};
const day = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
};

/** 研究外壳：快答和深入研究共用同一套标题、期间、历程、改名、归档、另存。 */
export function ProjectHeader({ detail, viewed, sampleTitle, period, busy, historyOpen, onHistory, onOpenEntry, onRename, onSaveAs, onArchive }: Props) {
  const { project, outcomes } = detail;
  const [editing, setEditing] = useState(false);
  const [menu, setMenu] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const menuBtn = useRef<HTMLButtonElement>(null);
  const cancel = useRef(false);
  const byKeyRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const latest = outcomes.find((o) => o.latest);
  const older = Boolean(viewed && latest && !viewed.latest);
  useEffect(() => { setEditing(false); setMenu(false); setRenameError(null); setSaving(false); }, [project.project_id]);
  useEffect(() => {
    if (!menu) return;
    const away = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setMenu(false);
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') { setMenu(false); menuBtn.current?.focus(); } };
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', key);
    return () => { document.removeEventListener('mousedown', away); document.removeEventListener('keydown', key); };
  }, [menu]);
  /** 保存失败时留在编辑状态，写好的名称不丢；用键盘完成时焦点回到“更多”。 */
  const finish = async (input: HTMLInputElement, byKey: boolean) => {
    const back = () => { if (byKey) window.requestAnimationFrame(() => menuBtn.current?.focus()); };
    const next = input.value.trim();
    if (cancel.current || !next || next === project.title) { setEditing(false); setRenameError(null); back(); return; }
    setSaving(true);
    const failed = await onRename(next);
    setSaving(false);
    setRenameError(failed);
    if (failed) { if (byKey) input.focus(); return; }
    setEditing(false);
    back();
  };
  const act = (fn: () => void) => () => { setMenu(false); fn(); };
  return (
    <header className="pj-head" id="project-head">
      <div className="ph-row">
        {editing ? (
          <input className="ph-input" aria-label="研究名称" defaultValue={project.title} autoFocus maxLength={120} readOnly={saving}
            aria-invalid={Boolean(renameError)} aria-describedby={renameError ? 'rename-error' : undefined}
            onFocus={(e) => { cancel.current = false; if (!renameError) e.target.select(); }}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || saving) return;
              if (e.key === 'Enter') { byKeyRef.current = true; e.currentTarget.blur(); }
              if (e.key === 'Escape') { cancel.current = true; byKeyRef.current = true; e.currentTarget.blur(); }
            }}
            onBlur={(e) => { const byKey = byKeyRef.current; byKeyRef.current = false; if (!saving) void finish(e.currentTarget, byKey); }} />
        ) : <h1 title={project.title}>{project.title}</h1>}
        <div className="ph-act" ref={box}>
          {outcomes.length > 0 && (
            <button type="button" aria-expanded={historyOpen} onClick={() => onHistory(!historyOpen)}>研究历程 {outcomes.length}</button>
          )}
          <button type="button" ref={menuBtn} aria-haspopup="menu" aria-expanded={menu} onClick={() => setMenu(!menu)}>更多 <span aria-hidden>···</span></button>
          {menu && (
            <div className="ph-menu" role="menu">
              <button type="button" role="menuitem" onClick={act(() => setEditing(true))}>重命名</button>
              {viewed && <button type="button" role="menuitem" disabled={busy} onClick={act(onSaveAs)}>把这次结果另存为新研究</button>}
              <button type="button" role="menuitem" disabled={busy} onClick={act(onArchive)}>{project.archived ? '恢复到研究目录' : '归档'}</button>
            </div>
          )}
        </div>
      </div>
      {editing && renameError && <p className="error-text" id="rename-error" role="alert">没有改名：{renameError} 名称还在上面，按 Enter 重试，按 Esc 放弃。</p>}
      <p className="ph-meta">
        <span>{sampleTitle}</span>
        {period && <span>{/^\d{4}(–\d{4})?$/.test(period) ? `${period} 年` : period}</span>}
        {project.archived && <span className="ph-warn">已归档</span>}
        {older && latest && (
          <span><span className="ph-warn">较早的结果</span>
            <button type="button" className="ph-link" disabled={busy} onClick={() => onOpenEntry(latest.entry_id)}>回到最新</button></span>
        )}
      </p>
      {historyOpen && (
        <section className="ph-history" aria-label="研究历程">
          <div className="phh-top"><b>研究历程</b><button type="button" className="ph-link" onClick={() => onHistory(false)}>收起</button></div>
          <ol>
            {outcomes.map((o) => {
              const base = outcomes.find((x) => x.entry_id === o.parent_entry_id);
              const here = o.entry_id === viewed?.entry_id;
              return (
                <li key={o.entry_id} className={clsx(here && 'on')}>
                  <time dateTime={o.created_at}>{day(o.created_at)}</time>
                  <div>
                    <b>{o.label}</b>
                    <small>
                      {[base && `基于「${base.label}」`, o.latest && '最新', here && '正在查看'].filter(Boolean).join(' · ')}
                      {o.question && o.question !== o.label && <span className="phh-q">{o.question}</span>}
                    </small>
                  </div>
                  {!here && <button type="button" className="ph-link" disabled={busy} aria-label={`打开 ${o.label}`} onClick={() => onOpenEntry(o.entry_id)}>打开</button>}
                </li>
              );
            })}
          </ol>
          {detail.attempts.length > 0 && (
            <details>
              <summary>没有得到结果的提问 {detail.attempts.length}</summary>
              <ol>
                {detail.attempts.map((a) => (
                  <li key={a.entry_id}>
                    <time dateTime={a.created_at}>{day(a.created_at)}</time>
                    <div><b>{a.question || '未记录原问题'}</b><small>{ATTEMPT[a.status] || '没有完成'}</small></div>
                    <button type="button" className="ph-link" disabled={busy} onClick={() => onOpenEntry(a.entry_id)}>查看</button>
                  </li>
                ))}
              </ol>
            </details>
          )}
        </section>
      )}
    </header>
  );
}
