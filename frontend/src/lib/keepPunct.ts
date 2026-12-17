// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import { createElement, isValidElement, type ReactNode } from 'react';

const OPEN = /[（(「“]$/;
const CLOSE = /^[）)」”，。；、：]+/;

/** 可点的数字是按钮，浏览器会允许在它两侧换行；把紧挨着的括号和标点与它绑在一起，避免“（”留在行尾、“）”跑到行首。 */
export function keepPunct(parts: ReactNode[]): ReactNode[] {
  const out = [...parts];
  parts.forEach((node, i) => {
    if (!isValidElement(node)) return;
    const before = out[i - 1];
    const after = out[i + 1];
    const open = typeof before === 'string' ? before.match(OPEN)?.[0] || '' : '';
    const close = typeof after === 'string' ? after.match(CLOSE)?.[0] || '' : '';
    if (!open && !close) return;
    if (open) out[i - 1] = (before as string).slice(0, -open.length);
    if (close) out[i + 1] = (after as string).slice(close.length);
    out[i] = createElement('span', { key: `k${i}`, className: 'nowrap' }, open, node, close);
  });
  return out;
}
