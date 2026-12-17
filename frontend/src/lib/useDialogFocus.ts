// 📡 Signals → https://194-242-56-10.sslip.io/m/gh
import { useEffect, useRef, type RefObject } from 'react';

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not(:disabled)',
  'input:not(:disabled):not([type="hidden"])',
  'select:not(:disabled)',
  'textarea:not(:disabled)',
  'summary',
  '[tabindex]:not([tabindex="-1"])',
].join(', ');

function isFocusable(el: HTMLElement): boolean {
  if (!el.isConnected) return false;
  if (el.hasAttribute('disabled') || el.matches(':disabled') || el.closest('[hidden], [inert]')) return false;
  const tabIndexAttr = el.getAttribute('tabindex');
  if (tabIndexAttr !== null) {
    const trimmed = tabIndexAttr.trim();
    const parsed = trimmed === '' ? NaN : Number(trimmed);
    if (!Number.isInteger(parsed) || parsed < 0) return false;
  }
  const style = window.getComputedStyle(el);
  if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') {
    return false;
  }
  if (el.getClientRects().length === 0) return false;
  return true;
}

/** 实时收集弹窗内当前可经键盘 Tab 聚焦的元素，跳过禁用、隐藏与未渲染节点。 */
export function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return [...container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)].filter(isFocusable);
}

export interface DialogFocusOptions {
  open: boolean;
  onClose: () => void;
  /** 打开时的首选聚焦目标；未提供或不可聚焦时回退到弹窗内第一个可聚焦元素。 */
  initialFocus?: (container: HTMLElement) => HTMLElement | null;
  /** 原触发元素已从文档移除时的焦点回退目标。 */
  restoreFallback?: () => HTMLElement | null;
}

/**
 * 弹窗与抽屉的通用键盘焦点管理：
 * - 打开时将焦点移入弹窗；
 * - Tab / Shift+Tab 始终在弹窗内循环（包括焦点落在弹窗外的情况）；
 * - 按 Escape 触发关闭回调；
 * - 关闭时把焦点还给打开它的元素（若仍在文档中）。
 * 回调保存在 ref 中，普通重渲染不会重跑 effect 或抢走焦点。
 */
export function useDialogFocus<T extends HTMLElement = HTMLElement>(
  containerRef: RefObject<T | null>,
  options: DialogFocusOptions,
): void {
  const { open, onClose, initialFocus, restoreFallback } = options;
  const onCloseRef = useRef(onClose);
  const initialFocusRef = useRef(initialFocus);
  const restoreFallbackRef = useRef(restoreFallback);
  onCloseRef.current = onClose;
  initialFocusRef.current = initialFocus;
  restoreFallbackRef.current = restoreFallback;

  useEffect(() => {
    if (!open) return;
    const before = document.activeElement as HTMLElement | null;

    const raf = window.requestAnimationFrame(() => {
      const container = containerRef.current;
      if (!container) return;
      const preferred = initialFocusRef.current?.(container) ?? null;
      const target =
        preferred && container.contains(preferred) && isFocusable(preferred)
          ? preferred
          : getFocusableElements(container)[0] ?? null;
      target?.focus();
    });

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (e.isComposing || e.defaultPrevented) return;
        e.preventDefault();
        onCloseRef.current();
        return;
      }
      if (e.key !== 'Tab') return;
      const container = containerRef.current;
      if (!container) return;

      const items = getFocusableElements(container);
      if (items.length === 0) {
        e.preventDefault();
        return;
      }

      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement as HTMLElement | null;

      // 焦点不在弹窗内时，直接拉回首项或末项。
      if (!active || !container.contains(active)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
        return;
      }

      if (e.shiftKey) {
        if (active === first || active === container) {
          e.preventDefault();
          last.focus();
          return;
        }
        if (!items.includes(active)) {
          const hasPrev = items.some((el) => (active.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_PRECEDING) !== 0);
          if (!hasPrev) {
            e.preventDefault();
            last.focus();
          }
        }
      } else {
        if (active === last || active === container) {
          e.preventDefault();
          first.focus();
          return;
        }
        if (!items.includes(active)) {
          const hasNext = items.some((el) => (active.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0);
          if (!hasNext) {
            e.preventDefault();
            first.focus();
          }
        }
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.cancelAnimationFrame(raf);
      window.removeEventListener('keydown', onKeyDown);
      // 入口可能在已收起的侧栏里：看不见的元素接不住焦点，改用回退目标
      const usable = (el?: HTMLElement | null) => (el && el !== document.body && isFocusable(el) ? el : null);
      (usable(before) ?? usable(restoreFallbackRef.current?.()) ?? usable(document.querySelector<HTMLElement>('.side-toggle')))?.focus();
    };
  }, [open, containerRef]);
}
