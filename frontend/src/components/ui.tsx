// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useState, type ReactNode } from 'react';
import { clsx } from '../lib/format';

export function Badge({ tone = 'gray', children }: { tone?: string; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function Spinner({ label }: { label?: string }) {
  return (
    <span className="spinner-wrap" role="status">
      <span className="spinner" aria-hidden />
      {label && <span>{label}</span>}
    </span>
  );
}

export function Callout({
  tone = 'info',
  title,
  children,
  action,
}: {
  tone?: 'info' | 'warn' | 'error' | 'ok';
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
}) {
  const icon = { info: 'i', warn: '!', error: '×', ok: '✓' }[tone];
  return (
    <div className={`callout callout-${tone}`} role={tone === 'error' ? 'alert' : undefined}>
      <span className="callout-icon" aria-hidden>
        {icon}
      </span>
      <div className="callout-body">
        {title && <div className="callout-title">{title}</div>}
        {children && <div className="callout-text">{children}</div>}
      </div>
      {action && <div className="callout-action">{action}</div>}
    </div>
  );
}

export function Stat({
  label,
  value,
  sub,
  tone,
}: {
  label: ReactNode;
  value: ReactNode;
  sub?: ReactNode;
  tone?: 'accent' | 'up' | 'down';
}) {
  return (
    <div className="stat">
      <div className="stat-label">{label}</div>
      <div className={clsx('stat-value', tone && `tone-${tone}`)}>{value}</div>
      {sub && <div className="stat-sub">{sub}</div>}
    </div>
  );
}

export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
}: {
  tabs: Array<{ id: T; label: ReactNode }>;
  value: T;
  onChange: (v: T) => void;
}) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t) => (
        <button
          key={t.id}
          type="button"
          role="tab"
          aria-selected={value === t.id}
          className={clsx('tab', value === t.id && 'active')}
          onClick={() => onChange(t.id)}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

/** reveal 变为真时展开（例如里面出现了失败提示）；不重建内容，键盘焦点留在原处。 */
export function Disclosure({ summary, children, defaultOpen, reveal }: { summary: ReactNode; children: ReactNode; defaultOpen?: boolean; reveal?: boolean }) {
  const [open, setOpen] = useState(Boolean(defaultOpen));
  useEffect(() => {
    if (reveal) setOpen(true);
  }, [reveal]);
  return (
    <div className={clsx('disclosure', open && 'open')}>
      <button type="button" className="disclosure-btn" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="chev" aria-hidden>
          ›
        </span>
        {summary}
      </button>
      {open && <div className="disclosure-body">{children}</div>}
    </div>
  );
}

export function Term({ children, tip }: { children: ReactNode; tip: string }) {
  return (
    <span className="term" tabIndex={0} data-tip={tip}>
      {children}
    </span>
  );
}

export function Section({
  id,
  title,
  desc,
  aside,
  children,
}: {
  id?: string;
  title: ReactNode;
  desc?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="panel" id={id} aria-labelledby={id ? `${id}-title` : undefined}>
      <header className="card-head">
        <div>
          <h2 className="card-title" id={id ? `${id}-title` : undefined}>
            {title}
          </h2>
          {desc && <p className="card-desc">{desc}</p>}
        </div>
        {aside && <div className="card-aside">{aside}</div>}
      </header>
      {children}
    </section>
  );
}

/** 澄清卡片底部的自定义回答：选项都不合适时，直接用自己的话告诉系统。 */
export function ClarifyInput({ onSubmit, busy = false, placeholder }: { onSubmit: (text: string) => void; busy?: boolean; placeholder?: string }) {
  const [text, setText] = useState('');
  const send = () => {
    const t = text.trim();
    if (!t || busy) return;
    onSubmit(t);
    setText('');
  };
  return (
    <form
      className="clarify-input"
      onSubmit={(e) => {
        e.preventDefault();
        send();
      }}
    >
      <input
        className="text-input"
        value={text}
        maxLength={300}
        disabled={busy}
        aria-label="用自己的话补充"
        placeholder={placeholder || '都不合适？直接说你的意思，例如：比较 2025 年的经营现金流'}
        onChange={(e) => setText(e.target.value)}
      />
      <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !text.trim()}>
        发送
      </button>
    </form>
  );
}
