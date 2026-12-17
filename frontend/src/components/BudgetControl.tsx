// free signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { clsx } from '../lib/format';

const BASE_MAX = 20;

/** 刻度：常用范围标 1、5、10、15、20；上限更高时取整齐的间隔，首尾总是标出。 */
function ticksFor(max: number): number[] {
  if (max <= BASE_MAX) return [1, 5, 10, 15, 20];
  let step = 10;
  for (let i = 0; max / step > 5; i++) step *= [2, 2.5, 2][i % 3];
  const mid: number[] = [];
  for (let t = step; t < max - step * 0.45; t += step) mid.push(t);
  return [1, ...mid, max];
}

/**
 * G5-1 B2：深入研究"最多调用模型 N 次"控件。
 * 紧凑芯片 → 展开为整数滑块 + 可编辑数字；滑轨随输入向上扩展；
 * 选定的次数由调用方自动记住，下次沿用。纯规则模式由调用方隐藏。
 * 造型取自 Line Item 标志：两条横线为滑轨，衬线字母 I 为滑块。
 */
export function BudgetControl({
  value,
  onChange,
  disabled = false,
}: {
  value: number;
  onChange: (n: number) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(String(value));
  const [error, setError] = useState('');
  // 操作滑块期间保持滑轨长度：否则从 30 往回拖时上限跟着变小，滑块会一直停在最右端
  const [heldMax, setHeldMax] = useState(BASE_MAX);
  const box = useRef<HTMLDivElement | null>(null);

  useEffect(() => { setDraft(String(value)); setError(''); }, [value]);
  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const toggle = () => {
    setDraft(String(value));
    setError('');
    setHeldMax(BASE_MAX);
    setOpen((v) => !v);
  };
  const pick = (n: number) => {
    setError('');
    setDraft(String(n));
    onChange(n);
  };
  const type = (raw: string) => {
    setDraft(raw);
    setError('');
    setHeldMax(BASE_MAX);
    const n = Number(raw);
    if (raw.trim() && Number.isInteger(n) && n >= 1) onChange(n); // 有效即生效，点到别处也不会丢
  };
  const check = () => {
    const n = Number(draft);
    if (!draft.trim() || !Number.isInteger(n) || n < 1) setError('请输入不小于 1 的整数');
    else setDraft(String(n));
  };
  const max = Math.max(heldMax, value);
  const at = (n: number) => ({ '--at': (n - 1) / (max - 1) }) as CSSProperties;

  return (
    <div className="budget-control" ref={box}>
      <button
        type="button"
        className="engine-chip"
        aria-expanded={open}
        aria-label={`最多调用模型 ${value} 次，点击修改`}
        title="规划、审视和撰写共用的调用上限；证据充分会提前结束"
        disabled={disabled}
        onClick={toggle}
      >
        最多 {value} 次<span aria-hidden className="engine-caret" />
      </button>
      {open && (
        <div className="budget-pop" role="group" aria-label="模型调用次数设置">
          <div className="budget-scale" style={at(value)}>
            <input
              type="range"
              className="budget-range"
              min={1}
              max={max}
              value={value}
              aria-label="调用次数滑块"
              aria-valuetext={`${value} 次`}
              onPointerDown={() => setHeldMax(max)}
              onKeyDown={() => setHeldMax(max)}
              onChange={(e) => pick(Number(e.target.value))}
            />
            <div className="budget-ticks" aria-hidden>
              {ticksFor(max).map((t) => (
                <button
                  key={t}
                  type="button"
                  tabIndex={-1}
                  className={clsx(t === value && 'cur')}
                  style={at(t)}
                  onClick={() => { setHeldMax(max); pick(t); }}
                >
                  {t}
                </button>
              ))}
            </div>
          </div>
          <label className={clsx('budget-figure', error && 'bad')}>
            <input
              className="budget-num"
              inputMode="numeric"
              aria-label="调用次数"
              aria-invalid={Boolean(error)}
              style={{ width: `${Math.max(1, draft.length) + 0.7}ch` }}
              maxLength={5}
              value={draft}
              onFocus={(e) => e.target.select()}
              onChange={(e) => type(e.target.value)}
              onBlur={check}
              onKeyDown={(e) => e.key === 'Enter' && check()}
            />
            <span aria-hidden>次</span>
          </label>
          {error && <p className="error-text small" role="alert">{error}</p>}
        </div>
      )}
    </div>
  );
}
