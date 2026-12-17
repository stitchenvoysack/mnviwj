// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { Children, cloneElement, createContext, isValidElement, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { useCatalog } from '../../lib/catalog';
import { keepPunct } from '../../lib/keepPunct';
import type { Execution } from '../../types';
import { QuickEvidence } from '../ResearchEvidence';
import { Disclosure } from '../ui';

/** 当前快答：主要发现里的数字据此打开计算依据。 */
export const ExecutionContext = createContext<Execution | null>(null);

const NUMBER = /([+−-]?\d[\d,]*(?:\.\d+)?(?:%| ?个百分点| ?(?:万)?亿(?:美元|日元|韩元|元)| ?万(?:美元|日元|韩元|元)| ?倍))/g;

/** 主要发现：带单位的数字可以点开，在正文下方展示它的计算依据，收起后焦点回到该数字。 */
export function Headline({ children }: { children: ReactNode }) {
  const ex = useContext(ExecutionContext);
  const [open, setOpen] = useState<string | null>(null);
  const from = useRef<HTMLElement | null>(null);
  const shut = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (open) shut.current?.focus({ preventScroll: true }); }, [open]);
  const leave = () => { setOpen(null); from.current?.focus({ preventScroll: true }); };
  // 正文只写中文公司名；英文名在明细表里
  const names = useCatalog().catalog?.companies || [];
  const tidy = (t: string) => names.reduce((s, co) => {
    const short = co.name.replace(/（[A-Za-z][^（）]*）$/, '');
    return short !== co.name ? s.split(co.name).join(short) : s;
  }, t);
  const link = (node: ReactNode): ReactNode => {
    // 相邻的文字片段先接起来，“6.84” 和 “%” 分两段写时也能认出
    const parts: ReactNode[] = [];
    Children.toArray(node).forEach((c) => {
      const t = typeof c === 'string' || typeof c === 'number';
      const last = parts[parts.length - 1];
      if (t && typeof last === 'string') parts[parts.length - 1] = last + String(c);
      else parts.push(t ? String(c) : c);
    });
    return parts.map((c, k) => {
      if (typeof c === 'string') {
        return keepPunct(tidy(c).split(NUMBER).map((t, i) => (i % 2 && ex ? (
          <button key={`${k}-${i}`} type="button" className="rs-number" title="查看计算依据" aria-expanded={open === t}
            onClick={(e) => { from.current = e.currentTarget; setOpen(t); }}>{t}</button>
        ) : t)));
      }
      // 强调的纯数字（如名次）同样可以点开
      if (isValidElement<{ children?: ReactNode }>(c) && ex && /^\d+$/.test(Children.toArray(c.props.children).join(''))) {
        const t = Children.toArray(c.props.children).join('');
        return (
          <button key={k} type="button" className="rs-number" title="查看计算依据" aria-expanded={open === t}
            onClick={(e) => { from.current = e.currentTarget; setOpen(t); }}>{t}</button>
        );
      }
      return isValidElement<{ children?: ReactNode }>(c) ? cloneElement(c, { key: k }, link(c.props.children)) : c;
    });
  };
  return (
    <>
      <p className="headline">{link(children)}</p>
      {open && ex && (
        <div role="group" aria-label={`${open} 的计算依据`} onKeyDown={(e) => { if (e.key === 'Escape') leave(); }}>
          <div className="rs-proof-top"><b>{open} 的计算依据</b><button type="button" className="link-btn" ref={shut} onClick={leave}>收起</button></div>
          <QuickEvidence key={open} ex={ex} match={open} />
        </div>
      )}
    </>
  );
}

export function Excluded({ excluded }: { excluded?: Record<string, string> }) {
  const { companyLabel } = useCatalog();
  const entries = Object.entries(excluded || {});
  if (!entries.length) return null;
  return (
    <Disclosure summary={`有 ${entries.length} 家公司未纳入计算（查看原因）`}>
      <ul className="excluded-list">
        {entries.map(([code, why]) => (
          <li key={code}>
            <b>{companyLabel(code)}</b>
            <span>{why}</span>
          </li>
        ))}
      </ul>
    </Disclosure>
  );
}

export function TableWrap({ caption, children }: { caption: string; children: ReactNode }) {
  return (
    <div className="table-wrap" role="region" aria-label={caption} tabIndex={0}>
      <table className="dtable">
        <caption className="sr-only">{caption}</caption>
        {children}
      </table>
    </div>
  );
}

export function YesNo({ v, yes = '是', no = '否' }: { v: boolean; yes?: string; no?: string }) {
  return <span className={v ? 'yn yes' : 'yn no'}>{v ? yes : no}</span>;
}
