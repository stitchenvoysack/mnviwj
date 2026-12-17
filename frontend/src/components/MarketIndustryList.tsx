// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import { useCallback, useEffect, useState } from 'react';
import { ApiError, api } from '../api';
import type { BuildJob, DatasetStorage, ImportMarket, ImportPreflight, MarketIndustry } from '../types';
import { SourceKeyPanel } from './SourceKeyPanel';
import { Callout, Spinner } from './ui';

const RULES: Record<ImportMarket, string> = {
  cn: '选样规则：东方财富 2025 年报业绩表的细分行业，再用巨潮的证监会行业分类复核；只取沪深 A 股，剔除 ST、B 股和 2020 年以后上市的公司，2016–2025 至少 5 年有年报。新导入的样本只保存在本机。',
  jp: '选样规则：EDINET 名单中有合并报表的上市公司，按东证 33 业种划分，2016–2025 财年至少 5 年有有价证券报告书。金额为日元，多数公司 3 月期末。银行、证券、保险和其他金融暂不支持。',
  kr: '选样规则：KRX 名单中 KOSPI 与 KOSDAQ 的 12 月结算公司，2020 年底前上市，用 OpenDART 的行业代码复核，2016–2025 至少 5 年有合并事业报告。金额为韩元。',
};

/** 重新导入前的提示：说明旧回答与季度数据可能受的影响。 */
export function RebuildConfirm({ storage, onConfirm, onCancel }: { storage?: DatasetStorage | null; onConfirm: () => void; onCancel: () => void }) {
  return (
    <div className="import-confirm" role="group" aria-label="确认重新导入">
      <p className="small">
        如果来源数据有更新，旧的快速回答可能无法恢复
        {storage?.has_periods ? '，这个样本的季度数据也会停用，需要用脚本重建' : ''}。深入研究保存了当时的数据，不受影响。
      </p>
      <div className="industry-actions">
        <button type="button" className="btn btn-primary btn-sm" onClick={onConfirm}>
          确认重新导入
        </button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onCancel}>
          取消
        </button>
      </div>
    </div>
  );
}

/** 日本、韩国、A 股按行业导入的列表。 */
export function MarketIndustryList({
  market,
  running,
  keyRejected,
  refreshKey,
  sizeText,
  onStarted,
  onOpenSample,
}: {
  market: ImportMarket;
  running: boolean;
  /** 上次导入因密钥被来源拒绝而失败 */
  keyRejected: boolean;
  /** 变化时重新读取列表（导入结束、删除之后） */
  refreshKey: number;
  sizeText: (s?: DatasetStorage | null) => string;
  onStarted: (job: BuildJob) => void;
  onOpenSample: (key: string) => void | Promise<void>;
}) {
  const [items, setItems] = useState<MarketIndustry[] | null>(null);
  const [check, setCheck] = useState<ImportPreflight | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState('');
  const [asking, setAsking] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api.marketIndustries(market);
      setItems(r.industries);
      setCheck(r.preflight);
    } catch (e) {
      setError(e instanceof Error ? e.message : '读取行业列表失败');
    }
  }, [market]);

  useEffect(() => {
    void load();
  }, [load, refreshKey]);

  const start = async (key: string) => {
    if (starting) return; // 连点只提交一次
    setStarting(true);
    setError(null);
    setAsking(null);
    try {
      onStarted((await api.buildMarketIndustry(market, key)).job);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : '无法开始导入');
      void load();
    } finally {
      setStarting(false);
    }
  };

  if (!items) return error ? <Callout tone="error" action={<button type="button" className="btn btn-secondary btn-sm" onClick={() => void load()}>重试</button>}>{error}</Callout> : <Spinner label="读取行业列表…" />;
  const blocked = running || starting || !check?.ready;
  const shown = items
    .filter((it) => !q || it.zh.includes(q) || it.source_code.toLowerCase().includes(q.toLowerCase()))
    .sort((a, b) => Number(b.built) - Number(a.built));

  return (
    <>
      {market !== 'cn' && <SourceKeyPanel key={market} market={market} forceOpen={keyRejected} disabled={running} onChanged={() => void load()} />}
      {check && !check.ready && (
        <Callout
          tone="warn"
          title="现在还不能导入"
          action={
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => void load()}>
              重新检查
            </button>
          }
        >
          {check.problems.map((p) => (
            <p key={p.code}>{p.message}</p>
          ))}
        </Callout>
      )}
      {check?.ready && check.notes.length > 0 && <Callout>{check.notes.join(' ')}</Callout>}
      {error && <Callout tone="error">{error}</Callout>}
      <input className="text-input" placeholder="搜索行业" value={q} onChange={(e) => setQ(e.target.value.trim())} aria-label="搜索行业" />
      <ul className="industry-list">
        {shown.map((it) => (
          <li key={it.key} className={asking === it.key ? 'asking' : undefined}>
            <div>
              <b>{it.zh}</b>
              <span className="muted small">
                {it.source_code}
                {it.built ? ` · ${sizeText(it.storage)}` : ` · 约 ${it.estimate.companies} 家`}
              </span>
            </div>
            {asking === it.key ? (
              it.built ? (
                <RebuildConfirm storage={it.storage} onConfirm={() => void start(it.key)} onCancel={() => setAsking(null)} />
              ) : (
                <div className="import-confirm" role="group" aria-label="确认导入大行业">
                  <p className="small">
                    约 {it.estimate.companies} 家公司，预计 {it.estimate.minutes} 分钟、{it.estimate.mb} MB。导入期间可以取消，下次会接着用已下载的部分。
                  </p>
                  <div className="industry-actions">
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => void start(it.key)} disabled={blocked}>
                      开始导入
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAsking(null)}>
                      取消
                    </button>
                  </div>
                </div>
              )
            ) : (
              <div className="industry-actions">
                {it.built ? (
                  <>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAsking(it.key)} disabled={blocked}>
                      重新导入
                    </button>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => void onOpenSample(it.sample)}>
                      打开
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => (it.estimate.confirm ? setAsking(it.key) : void start(it.key))}
                    disabled={blocked}
                  >
                    导入
                  </button>
                )}
              </div>
            )}
          </li>
        ))}
      </ul>
      {shown.length === 0 && <p className="muted small">没有匹配的行业。</p>}
      <p className="muted small">{RULES[market]} 只导入年报，季度数据仍用脚本构建。</p>
      {market !== 'cn' && <p className="muted small">转发授权尚未核实，样本只保存在本机，导出时按授权规则不附原始数据。</p>}
    </>
  );
}
