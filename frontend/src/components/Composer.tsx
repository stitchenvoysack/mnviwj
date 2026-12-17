import { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { useCatalog } from '../lib/catalog';
import { clsx } from '../lib/format';

import { Spinner } from './ui';
import { BudgetControl } from './BudgetControl';

interface Props {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  depth: 'quick' | 'research';
  onDepthChange: (d: 'quick' | 'research') => void;
  mode: 'rule' | 'model';
  /** 正在看较早的结果时，一键回到最新 */
  onLatest?: () => void;
  parsing: boolean;
  /** 可追问的对象：当前打开的深入研究，或快速回答的最新一步。没有时为 null。 */
  follow: FollowTarget | null;
  intent: 'followup' | 'new';
  onIntentChange: (v: 'followup' | 'new') => void;
  docked?: boolean;
  /** 提交前的提示（例如问题里的公司在别的数据集），带一个一键操作。 */
  hint?: { text: string; action: string; onAction: () => void } | null;
  /** G5-1 B2：深入研究的模型调用预算（仅模型模式下显示） */
  modelBudget?: number;
  onModelBudgetChange?: (n: number) => void;
  /** 模型选择，放在发送键左边 */
  engine?: ReactNode;
}

const NARROW_QUERY = '(max-width: 640px)';

function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(NARROW_QUERY).matches
      : false,
  );
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mql = window.matchMedia(NARROW_QUERY);
    setNarrow(mql.matches);
    const onChange = (e: MediaQueryListEvent) => setNarrow(e.matches);
    if (typeof mql.addEventListener === 'function') {
      mql.addEventListener('change', onChange);
      return () => mql.removeEventListener('change', onChange);
    }
    mql.addListener(onChange);
    return () => mql.removeListener(onChange);
  }, []);
  return narrow;
}

export interface FollowTarget {
  kind: 'quick' | 'research';
  /** 研究名称与期间，显示在“接着问”后面 */
  name: string;
  period: string;
  /** 正在看较早的结果：追问从这次结果出发 */
  older: boolean;
}

export const Composer = forwardRef<HTMLTextAreaElement, Props>(function Composer(
  { value, onChange, onSubmit, depth, onDepthChange, mode, onLatest, parsing, follow, intent, onIntentChange, docked, hint, modelBudget, onModelBudgetChange, engine },
  ref,
) {
  const cat = useCatalog();
  const narrow = useNarrow();
  const box = useRef<HTMLTextAreaElement | null>(null);
  useImperativeHandle(ref, () => box.current as HTMLTextAreaElement);
  // 追问时输入与控件同一行；开新研究需要选快速/深入，用两行
  const inline = Boolean(docked && follow && intent === 'followup');
  const rows = docked ? 1 : 2;
  useLayoutEffect(() => { // 高度随内容增长，上限由样式控制
    const el = box.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${el.scrollHeight}px`;
  }, [value, inline, rows, narrow]);
  const researchOn = depth === 'research' && (!follow || intent === 'new');
  const sendLabel = researchOn ? '开始研究' : inline ? '提交追问' : '生成计算方案';
  const submit = () => {
    if (value.trim() && !parsing) onSubmit();
  };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  };
  return (
    <section
      className={clsx('composer', docked && 'docked', inline && 'inline')}
      aria-label="提问"
    >
      {hint && (
        <div className="composer-note" role="status">
          <span>{hint.text}</span>
          <button type="button" className="link-btn small" onClick={hint.onAction}>
            {hint.action} →
          </button>
        </div>
      )}
      <div className="composer-box">
        {follow && (
          <div className="ask-target">
            {intent === 'followup' ? (
              <>
                <span className="at-what">接着问 · <b title={follow.name}>{follow.name || '当前研究'}{follow.period && !follow.name.includes(follow.period) ? `，${/^\d{4}(–\d{4})?$/.test(follow.period) ? `${follow.period} 年` : follow.period}` : ''}</b>
                  {follow.older && <em>从这次较早的结果出发</em>}</span>
                {follow.older && onLatest && <button type="button" onClick={onLatest} disabled={parsing}>回到最新再问</button>}
                <button type="button" onClick={() => { onIntentChange('new'); box.current?.focus(); }} disabled={parsing}>新研究</button>
              </>
            ) : (
              <>
                <span className="at-what"><b>新研究</b> · 当前研究保留在左栏</span>
                <button type="button" onClick={() => { onIntentChange('followup'); box.current?.focus(); }} disabled={parsing}>改为接着问</button>
              </>
            )}
          </div>
        )}
        <div className="ask-row">
        <label htmlFor="question" className="sr-only">
          研究问题
        </label>
        <textarea
          id="question"
          ref={box}
          rows={rows}
          value={value}
          placeholder={
            follow && intent === 'followup'
              ? narrow ? '例如：换一个年份' : '例如：换一个年份、再加一家公司，或者问“为什么”'
              : depth === 'research'
              ? narrow ? '例如：利润增长，钱收回来了吗？' : '适合问“为什么”“能不能持续”，例如：利润增长，钱收回来了吗？'
              : cat.catalog?.coverage.quarter_example?.replace(/（[A-Za-z][^（）]*）\s*/, '') || `例如：${cat.catalog?.examples?.find((e) => e.task === 'peer_compare')?.question || '2024 年毛利率在同业中排第几'}`
          }
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKey}
        />
        <div className="composer-bar">
          {(!follow || intent === 'new') && (
            <button
              type="button"
              role="switch"
              aria-checked={depth === 'research'}
              aria-label="回答方式：快速回答或深入研究"
              className={clsx('depth-switch', depth === 'research' && 'on')}
              onClick={() => onDepthChange(depth === 'quick' ? 'research' : 'quick')}
              title={depth === 'quick' ? '快速回答：给出计算方案，确认后算出结果' : '深入研究：拆成子问题、补往年和同行对照，给出带证据的结论（较慢）'}
            >
              <span className="depth-thumb" aria-hidden />
              <span className={clsx('depth-opt', depth === 'quick' && 'cur')}>快速</span>
              <span className={clsx('depth-opt', depth === 'research' && 'cur')}>深入</span>
            </button>
          )}
          {researchOn && mode === 'model' && modelBudget != null && onModelBudgetChange && (
            <BudgetControl
              value={modelBudget}
              onChange={onModelBudgetChange}
              disabled={parsing}
            />
          )}
          <div className="composer-end">
            {engine}
            <button
              type="button"
              className={clsx('composer-send', parsing && 'busy')}
              onClick={submit}
              disabled={!value.trim() || parsing}
              aria-label={sendLabel}
              title={`${sendLabel}（Enter；Shift+Enter 换行）`}
            >
              {parsing ? <Spinner label={researchOn ? '规划中…' : '理解中…'} />
                : <svg viewBox="0 0 16 16" aria-hidden><path d="M8 13V3.2M3.8 7.2 8 3l4.2 4.2" /></svg>}
            </button>
          </div>
        </div>
        </div>
      </div>
    </section>
  );
});
