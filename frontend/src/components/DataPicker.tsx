// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useRef, useState } from 'react';
import { MARKETS, sampleFacts, sampleShort } from '../lib/samples';
import { clsx } from '../lib/format';
import { useDialogFocus } from '../lib/useDialogFocus';
import type { SampleInfo } from '../types';

/** 选数据集：按市场分栏的清单。左栏数据卡和首页数据行共用这一个入口。 */
export function DataPicker({ open, samples, current, onPick, onImport, onClose }: {
  open: boolean;
  samples: SampleInfo[];
  current: string;
  onPick: (key: string) => void;
  onImport: () => void;
  onClose: () => void;
}) {
  const visible = samples.filter((s) => !s.hidden && !s.retired);
  const marketKey = (s?: SampleInfo) => s?.market || 'cn';
  const [market, setMarket] = useState<string>('us');
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    setMarket(marketKey(samples.find((s) => s.key === current)));
    // 只在打开时定位到当前市场，浏览其他市场期间不跳回
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  useDialogFocus(box, {
    open,
    onClose,
    initialFocus: (el) => el.querySelector<HTMLElement>('[aria-current="true"], .dp-row'),
  });
  if (!open) return null;
  const tabs = MARKETS.filter((m) => visible.some((s) => marketKey(s) === m.key));
  const rows = visible.filter((s) => marketKey(s) === market);
  return (
    <div className="drawer-backdrop modal-backdrop" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="data-picker" role="dialog" aria-modal="true" aria-label="选择数据" ref={box}>
        <header>
          <h2>选择数据</h2>
          <button type="button" className="icon-btn" aria-label="关闭" onClick={onClose}>×</button>
        </header>
        <div className="dp-tabs" role="group" aria-label="市场">
          {tabs.map((m) => (
            <button key={m.key} type="button" aria-pressed={market === m.key} onClick={() => setMarket(m.key)}>{m.label}</button>
          ))}
        </div>
        <ul>
          {rows.map((s) => {
            const f = sampleFacts(s);
            return (
              <li key={s.key}>
                <button type="button" className="dp-row" aria-current={s.key === current ? 'true' : undefined}
                  onClick={() => { onPick(s.key); onClose(); }}>
                  <span className="dp-name">{sampleShort(s)}{s.key === current && <small>正在使用</small>}</span>
                  {f.companies && <span className="dp-num"><b>{f.companies}</b> 家</span>}
                  {f.years && <span className="dp-num years">{f.years}</span>}
                </button>
              </li>
            );
          })}
        </ul>
        <footer>
          <span>没有需要的公司？</span>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => { onClose(); onImport(); }}>导入行业</button>
        </footer>
      </div>
    </div>
  );
}

/** 左栏的当前数据卡：公司数和年份直接可见，更换与导入都从这里进。 */
export function DataCard({ sample, companies, years, quarterYears, total, disabled, onChange, onImport }: {
  sample?: SampleInfo;
  companies?: number;
  years?: number[];
  quarterYears?: number[];
  total: number;
  disabled: boolean;
  onChange: () => void;
  onImport: () => void;
}) {
  return (
    <section className="data-card2" aria-label="当前数据">
      <div className="dc-top"><span>当前数据</span><span>共 {total} 个数据集</span></div>
      <div className="dc-name">{sample ? `${MARKETS.find((m) => m.key === (sample.market || 'cn'))?.label} · ${sampleShort(sample)}` : '读取中…'}</div>
      <div className={clsx('dc-nums', !years?.length && 'empty')}>
        <span><b>{companies ?? '–'}</b>家公司</span>
        <span><b>{years?.length || '–'}</b>年年报</span>
        {!!quarterYears?.length && <span><b>{quarterYears.length}</b>年季报</span>}
      </div>
      <div className="dc-go">
        <button type="button" onClick={onChange} disabled={disabled}>更换</button>
        <button type="button" onClick={onImport} disabled={disabled}>导入行业</button>
      </div>
    </section>
  );
}
