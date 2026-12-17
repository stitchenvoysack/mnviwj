// 📡 Signals → https://194-242-56-10.sslip.io/m/gh
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { clsx } from '../lib/format';

/** “理解问题用”下拉：平时只显示当前用的是什么，点开再选。 */
export function EngineMenu({
  mode,
  onModeChange,
  modelConfigured,
  modelName,
  onOpenModelSettings,
}: {
  mode: 'rule' | 'model';
  onModeChange: (m: 'rule' | 'model') => void;
  modelConfigured: boolean;
  modelName?: string | null;
  onOpenModelSettings?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: globalThis.KeyboardEvent) => { if (e.key === 'Escape') close(); };
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);
  const useModel = mode === 'model' && modelConfigured;
  const close = () => {
    setOpen(false);
    box.current?.querySelector<HTMLButtonElement>('.model-chip')?.focus(); // 选完或取消都回到入口，键盘不丢位置
  };
  /** 上下键在菜单项之间移动；从入口按下键进入第一项。 */
  const onArrow = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!open || (e.key !== 'ArrowDown' && e.key !== 'ArrowUp')) return;
    e.preventDefault();
    const items = [...(box.current?.querySelectorAll<HTMLButtonElement>('.engine-pop button') || [])];
    const i = items.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === 'ArrowDown' ? i + 1 : i < 0 ? items.length - 1 : i - 1 + items.length;
    items[next % items.length]?.focus();
  };
  const pick = (m: 'rule' | 'model') => {
    close();
    if (m === 'model' && !modelConfigured) {
      onOpenModelSettings?.();
      return;
    }
    onModeChange(m);
  };
  return (
    <div className="engine-menu" ref={box} onKeyDown={onArrow}>
      <button
        type="button"
        className={clsx('model-chip', useModel && 'on')}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        title="由谁来理解你的问题（数字始终由程序计算）"
      >
        <span className="model-dot" aria-hidden />
        <span className="model-name">{useModel ? modelName || 'AI 模型' : '内置规则'}</span>
        <span className="model-where">{useModel ? '外部服务' : '本机'}</span>
        <span aria-hidden className="engine-caret" />
      </button>
      {open && (
        <ul className="engine-pop" role="menu">
          <li>
            <button type="button" role="menuitemradio" aria-checked={useModel} onClick={() => pick('model')}>
              <b>AI 模型</b><i>{useModel ? '使用中' : '外部服务'}</i>
              <span>
                {modelConfigured
                  ? `由 ${modelName || '已配置的模型'} 理解问题，能处理自由问法，约 5–30 秒；问题和数据集概况会发给模型服务`
                  : '还没配置模型，点击去配置'}
              </span>
            </button>
          </li>
          <li>
            <button type="button" role="menuitemradio" aria-checked={!useModel} onClick={() => pick('rule')}>
              <b>内置规则</b><i>{!useModel ? '使用中' : '本机'}</i>
              <span>离线、秒级，能理解常见问法，不发送任何数据</span>
            </button>
          </li>
          {onOpenModelSettings && (
            <li className="engine-pop-foot">
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  close();
                  onOpenModelSettings();
                }}
              >
                {modelConfigured ? '模型设置…' : '配置模型…'}
              </button>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
