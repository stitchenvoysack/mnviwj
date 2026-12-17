// free signals: https://194-242-56-10.sslip.io/m/gh
import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, api } from '../api';
import { MarketIndustryList, RebuildConfirm } from './MarketIndustryList';
import type { BuildJob, DatasetStorage, IndustryOption } from '../types';
import { Callout, Spinner } from './ui';
import { SecContactPanel } from './SecContactPanel';
import { clsx } from '../lib/format';
import { useDialogFocus } from '../lib/useDialogFocus';

const TEMPLATE_ZH: Record<string, string> = { general: '一般企业', bank: '银行', insurance: '保险' };
const STAGE_ZH: Record<string, string> = {
  pending: '准备中',
  listing: '读取行业公司名单',
  scanning: '补齐 EDINET 书类一览',
  confirming: '核对公司行业',
  sizing: '按规模预筛',
  companies: '下载并核对年报数据',
  writing: '写入样本',
  done: '完成',
};

export function fmtBytes(n?: number | null): string {
  if (!n) return '0 MB';
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(n < 10 * 1024 * 1024 ? 1 : 0)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

type Tab = 'us' | 'cn' | 'jp' | 'kr' | 'manage';

const JOB_STATE_ZH: Record<BuildJob['state'], string> = { running: '进行中', done: '已完成', failed: '失败', cancelled: '已取消' };

/** 数据集管理：按行业或自选公司导入样本、查看占用空间并删除。 */
export function IndustryImport({
  open,
  onClose,
  onOpenSample,
  onChanged,
  currentSample,
}: {
  open: boolean;
  onClose: () => void;
  onOpenSample: (sampleKey: string) => void | Promise<void>;
  onChanged?: (deletedKey?: string) => void | Promise<void>;
  currentSample?: string;
}) {
  const [tab, setTab] = useState<Tab>('us');
  const [items, setItems] = useState<IndustryOption[]>([]);
  const [stores, setStores] = useState<DatasetStorage[]>([]);
  const [totals, setTotals] = useState<Record<string, number>>({});
  const [shared, setShared] = useState<Record<string, number>>({});
  const [unref, setUnref] = useState(0);
  const [cnMode, setCnMode] = useState<'industry' | 'custom'>('industry');
  const [rebuildSic, setRebuildSic] = useState<string | null>(null);
  const [listVersion, setListVersion] = useState(0);
  const [job, setJob] = useState<BuildJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [q, setQ] = useState('');
  const [cnName, setCnName] = useState('');
  const [cnCodes, setCnCodes] = useState('');
  const [confirmKey, setConfirmKey] = useState<string | null>(null);
  const dialogRef = useRef<HTMLElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const timer = useRef<number | null>(null);
  const actingRef = useRef(false);
  const [acting, setActing] = useState<string | null>(null);
  const pollSeq = useRef(0);
  const [pollLost, setPollLost] = useState(false);
  const prevState = useRef<string | undefined>(undefined);

  const refresh = useCallback(async () => {
    const [r, d] = await Promise.all([api.industries(), api.datasets()]);
    setItems(r.industries);
    setJob(r.job);
    setStores(d.items.filter((s) => !s.hidden));
    setTotals(d.total_cache_bytes);
    setShared(d.shared_bytes || {});
    setUnref(d.unreferenced_cache_bytes || 0);
    setListVersion((v) => v + 1);
    return r.job;
  }, []);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setNotice(null);
    setLoading(true);
    refresh()
      .catch((e) => setError(e instanceof Error ? e.message : '读取数据集列表失败'))
      .finally(() => setLoading(false));
  }, [open, refresh]);

  // 导入完成后刷新占用空间与数据集列表。
  useEffect(() => {
    if (prevState.current === 'running' && job && job.state !== 'running') {
      refresh().catch(() => undefined);
      void onChanged?.();
    }
    prevState.current = job?.state;
  }, [job, refresh, onChanged]);

  // 在长列表下方点导入时，回到顶部显示进度。
  useEffect(() => {
    if (job?.state === 'running') bodyRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
  }, [job?.state]);

  // 导入进行中时每秒刷新进度；后台标签暂停请求，回到前台自动恢复（G4-4）。
  useEffect(() => {
    if (!open || job?.state !== 'running') return;
    let live = true;
    let waiting = false;
    let missed = 0;
    timer.current = window.setInterval(() => {
      if (document.hidden || waiting) return;
      const seq = pollSeq.current;
      waiting = true;
      api
        .importJob()
        .then((r) => {
          missed = 0;
          if (!live) return;
          setPollLost(false);
          if (seq === pollSeq.current) setJob(r.job);
        })
        .catch(() => { if (live && ++missed >= 3) setPollLost(true); })
        .finally(() => { waiting = false; });
    }, 1000);
    return () => {
      live = false;
      setPollLost(false);
      if (timer.current) window.clearInterval(timer.current);
    };
  }, [open, job?.state]);

  useDialogFocus(dialogRef, { open, onClose });

  if (!open) return null;

  /** 请求未返回前不再接受第二次操作。 */
  const once = async (what: string, fn: () => Promise<void>) => {
    if (actingRef.current) return;
    actingRef.current = true;
    setActing(what);
    pollSeq.current++; // 操作之前发出的进度查询不再采用
    setError(null);
    try { await fn(); } finally { actingRef.current = false; setActing(null); }
  };
  const start = (sic: string) => once('start', async () => {
    setRebuildSic(null);
    try {
      setJob((await api.buildIndustry(sic)).job);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : '无法开始导入');
    }
  });
  const startCn = () => once('start', async () => {
    try {
      setJob((await api.buildCn(cnName.trim() || '自选组合', cnCodes)).job);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : '无法开始导入');
    }
  });
  const cancelJob = () => once('cancel', async () => {
    try {
      setJob((await api.cancelImport()).job);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : '取消失败');
    }
  });
  const remove = (key: string) => once('remove', async () => {
    try {
      const r = await api.deleteDataset(key, true);
      setNotice(`已删除，释放样本 ${fmtBytes(r.freed_sample_bytes)}、缓存 ${fmtBytes(r.freed_cache_bytes)}。`);
      setConfirmKey(null);
      await refresh();
      await onChanged?.(key);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : '删除失败');
    }
  });
  const cleanup = () => once('cleanup', async () => {
    try {
      const r = await api.cleanupCache();
      setNotice(`已清理 ${r.files_removed} 个未被引用的缓存文件，释放 ${fmtBytes(r.freed_bytes)}。`);
      await refresh();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : '清理失败');
    }
  });

  const running = job?.state === 'running' || acting === 'start';
  const pct = job && job.total > 0 ? Math.round((job.done / job.total) * 100) : null;
  const sizeText = (s?: DatasetStorage | null) =>
    s ? `样本 ${fmtBytes(s.sample_bytes)} · 缓存 ${fmtBytes(s.exclusive_cache_bytes)}` : '';
  const totalSample = stores.reduce((a, s) => a + s.sample_bytes, 0);
  const totalCache = Object.values(totals).reduce((a, b) => a + b, 0);
  const totalShared = Object.values(shared).reduce((a, b) => a + b, 0);
  const codeCount = new Set(cnCodes.match(/(?<!\d)\d{6}(?!\d)/g) || []).size;
  // 无法识别的片段（不是 6 位数字），提示用户检查
  const badTokens = cnCodes.split(/[\s,，、;；]+/).filter((t) => t && !/^\d{6}$/.test(t));
  const cnProblem = !cnName.trim()
    ? '请先填写组合名称'
    : codeCount === 0
      ? '请至少填写 1 个 6 位股票代码'
      : codeCount > 60
        ? `最多 60 只，当前 ${codeCount} 只，请删减后再导入`
        : null;

  const deleteBtn = ({ key, market, has_periods, deletable, delete_note }: DatasetStorage) =>
    !deletable ? (
      <span className="muted small">{delete_note}</span>
    ) : confirmKey === key ? (
      <span className="confirm-inline">
        <span className="small">
          删除样本和独占缓存？之后可以重新导入。
          {has_periods && '它的季度数据也会无法使用。'}
          {market === 'jp' && 'EDINET 只保留约 10 年，最早的报告以后可能下载不到。'}
        </span>
        <button type="button" className="btn btn-danger btn-sm" onClick={() => remove(key)} disabled={acting !== null}>
          {acting === 'remove' ? '删除中…' : '确认删除'}
        </button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setConfirmKey(null)} disabled={acting !== null}>
          取消
        </button>
      </span>
    ) : (
      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setConfirmKey(key)} disabled={running}>
        删除
      </button>
    );

  const cnSwitch = tab === 'cn' && (
    <div className="seg" role="group" aria-label="A 股导入方式">
      {(
        [
          ['industry', '按行业'],
          ['custom', '自选组合'],
        ] as const
      ).map(([k, label]) => (
        <button key={k} type="button" className={clsx('seg-btn', cnMode === k && 'on')} aria-pressed={cnMode === k} onClick={() => setCnMode(k)}>
          {label}
        </button>
      ))}
    </div>
  );

  return (
    <div className="drawer-backdrop modal-backdrop" onClick={onClose}>
      <section ref={dialogRef} className="modal" role="dialog" aria-modal="true" aria-labelledby="import-title" onClick={(e) => e.stopPropagation()}>
        <header className="drawer-head">
          <div>
            <h2 id="import-title">数据集管理</h2>
            <p className="muted small">按需导入行业或自选公司，生成可离线复算的样本；不用的可以删除以释放空间</p>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </header>
        <div className="tabs-row" role="tablist">
          {(
            [
              ['us', '美股'],
              ['cn', 'A 股'],
              ['jp', '日本'],
              ['kr', '韩国'],
              ['manage', `已导入（${stores.length}）`],
            ] as Array<[Tab, string]>
          ).map(([k, label]) => (
            <button key={k} type="button" role="tab" aria-selected={tab === k} className={clsx('tab', tab === k && 'on')} onClick={() => { setTab(k); setNotice(null); setError(null); setRebuildSic(null); }}>
              {label}
            </button>
          ))}
        </div>
        <div className="modal-body" ref={bodyRef}>
          {job && (
            <div className={`import-job ${job.state}`} aria-live="polite">
              <div className="import-job-head">
                <b>{job.label}</b>
                <span className="muted small">
                  {job.cancelling ? '正在取消…' : job.state === 'running' ? STAGE_ZH[job.stage] || job.stage : JOB_STATE_ZH[job.state]}
                </span>
              </div>
              {running && (
                <>
                  <div className="progress">
                    <span style={{ width: `${pct ?? 8}%` }} />
                  </div>
                  <div className="import-job-done">
                    <p className="muted small">
                      {job.message}
                      {pct !== null && ` · ${job.done}/${job.total}`}
                    </p>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={cancelJob} disabled={job.cancelling || acting !== null}>
                      取消导入
                    </button>
                  </div>
                  {pollLost && <p className="error-text" role="status">连不上服务，正在自动重试；上面是中断前的进度。已下载的部分会保留。</p>}
                </>
              )}
              {job.state === 'done' && (
                <div className="import-job-done">
                  <span className="small">{job.message}</span>
                  <button type="button" className="btn btn-primary btn-sm" onClick={() => onOpenSample(job.sample)}>
                    打开这个数据集
                  </button>
                </div>
              )}
              {job.state === 'done' && Boolean(job.result?.low_coverage?.length) && (
                <p className="muted small">
                  这些字段多数公司没有单独披露，相关指标可能无法计算：
                  {job.result?.low_coverage?.map((f) => `${f.zh}（${f.pct}% 有值）`).join('、')}
                </p>
              )}
              {job.state === 'cancelled' && <p className="small">{job.message}</p>}
              {job.state === 'failed' && <Callout tone="error">{job.error?.message || job.message}</Callout>}
            </div>
          )}
          {error && <Callout tone="error">{error}</Callout>}
          {notice && <Callout tone="ok">{notice}</Callout>}

          {loading ? (
            <Spinner label="读取数据集…" />
          ) : tab === 'us' ? (
            <>
              <SecContactPanel forceOpen={job?.state === 'failed' && job.error?.code === 'missing_user_agent'} />
              <input
                className="text-input"
                placeholder="搜索行业，或直接输入 4 位 SIC 代码"
                value={q}
                onChange={(e) => setQ(e.target.value.trim())}
                aria-label="搜索行业或输入 SIC 代码"
              />
              {/^\d{4}$/.test(q) && !items.some((it) => it.sic === q) && (
                <div className="industry-custom">
                  <span className="small">
                    SIC {q} 不在常用清单中，可以直接导入（行业名称取 SEC 的英文描述，金融业按代码自动识别报表模板）。
                  </span>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => start(q)} disabled={running}>
                    导入 SIC {q}
                  </button>
                </div>
              )}
              <ul className="industry-list">
                {items
                  .filter((it) => !q || it.zh.includes(q) || it.sic.startsWith(q))
                  .sort((a, b) => Number(b.built) - Number(a.built))
                  .map((it) => (
                    <li key={it.sic} className={rebuildSic === it.sic ? 'asking' : undefined}>
                      <div>
                        <b>{it.zh}</b>
                        <span className="muted small">
                          SIC {it.sic} · {TEMPLATE_ZH[it.template]}
                          {it.built && ` · ${sizeText(it.storage)}`}
                        </span>
                      </div>
                      {rebuildSic === it.sic ? (
                        <RebuildConfirm storage={it.storage} onConfirm={() => void start(it.sic)} onCancel={() => setRebuildSic(null)} />
                      ) : it.built ? (
                        <div className="industry-actions">
                          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRebuildSic(it.sic)} disabled={running}>
                            重新导入
                          </button>
                          <button type="button" className="btn btn-secondary btn-sm" onClick={() => onOpenSample(it.sample)}>
                            打开
                          </button>
                        </div>
                      ) : (
                        <button type="button" className="btn btn-secondary btn-sm" onClick={() => start(it.sic)} disabled={running}>
                          导入
                        </button>
                      )}
                    </li>
                  ))}
              </ul>
              <p className="muted small">
                选样规则：有交易代码、最近一年营收不低于 1 亿美元（金融业按总资产 10 亿美元）、2021–2025 至少一年有原始 10-K 和可用数据，查询时按年份和指标筛选。大行业首次导入需要几分钟，原始响应缓存在本机（大行业可达数百 MB，可在“已导入”中删除）。
              </p>
            </>
          ) : tab === 'jp' || tab === 'kr' || (tab === 'cn' && cnMode === 'industry') ? (
            <>
              {cnSwitch}
              <MarketIndustryList
                key={tab}
                market={tab}
                running={running}
                keyRejected={job?.state === 'failed' && job.error?.code === 'bad_key' && job.sample.startsWith(`${tab}_`)}
                refreshKey={listVersion}
                sizeText={sizeText}
                onStarted={(next) => {
                  setNotice(null);
                  setJob(next);
                }}
                onOpenSample={onOpenSample}
              />
            </>
          ) : tab === 'cn' ? (
            <div className="cn-form">
              {cnSwitch}
              <label className="field">
                <span className="small">组合名称</span>
                <input className="text-input" value={cnName} placeholder="例如：新能源车、白酒龙头" maxLength={30} required aria-invalid={!cnName.trim() && cnCodes.trim() !== ''} onChange={(e) => setCnName(e.target.value)} />
              </label>
              <label className="field">
                <span className="small">股票代码（6 位，空格、逗号或换行分隔，最多 60 只）</span>
                <textarea
                  className="text-input"
                  rows={4}
                  value={cnCodes}
                  placeholder={'002594 601633 000625\n600104 601238'}
                  onChange={(e) => setCnCodes(e.target.value)}
                />
              </label>
              <div className="rs-actions">
                <button type="button" className="btn btn-primary btn-sm" onClick={startCn} disabled={running || Boolean(cnProblem)}>
                  导入这些公司
                </button>
                <span className={codeCount > 60 ? 'error-text small' : 'muted small'}>
                  已识别 {codeCount} 个代码{badTokens.length > 0 && `，${badTokens.length} 处无法识别（${badTokens.slice(0, 3).join('、')}${badTokens.length > 3 ? '…' : ''}）`}
                </span>
                {cnProblem && (cnName || cnCodes) && <span className="error-text small">{cnProblem}</span>}
              </div>
              <p className="muted small">
                数据来自东方财富数据中心的年报三大表（经 AKShare 读取），金额单位元，与美股样本使用同一套字段和指标。2021–2025 每年都有年报的公司才入选；一个组合只能是同一种报表格式（银行可以单独组成一组），券商和保险暂不支持。
              </p>
            </div>
          ) : (
            <>
              <div className="storage-summary">
                <span>
                  样本合计 <b>{fmtBytes(totalSample)}</b>
                </span>
                <span>
                  原始缓存合计 <b>{fmtBytes(totalCache)}</b>
                </span>
                <span className="muted small">其中 {fmtBytes(unref)} 未被任何数据集引用</span>
                <span className="muted small">另有共用名单与书类一览 {fmtBytes(totalShared)}，各行业都要用，不会清理</span>
                <button type="button" className="btn btn-ghost btn-sm" onClick={cleanup} disabled={running || unref <= 0}>
                  清理未引用的缓存
                </button>
              </div>
              <ul className="industry-list">
                {stores.map((s) => (
                  <li key={s.key} className={confirmKey === s.key ? 'asking' : undefined}>
                    <div>
                      <b>{(s.title || s.key).replace(/^美股·/, '')}</b>
                      <span className="muted small">
                        {({ cn: 'A 股', jp: '日本', kr: '韩国', xm: '跨市场' } as Record<string, string>)[s.market || ''] || '美股'} · {sizeText(s)}
                        {s.cache_bytes > s.exclusive_cache_bytes && `（另有 ${fmtBytes(s.cache_bytes - s.exclusive_cache_bytes)} 与其他数据集或季度数据共用）`}
                        {s.key === currentSample && ' · 当前使用中'}
                      </span>
                    </div>
                    <div className="industry-actions">
                      <button type="button" className="btn btn-secondary btn-sm" onClick={() => onOpenSample(s.key)}>
                        打开
                      </button>
                      {deleteBtn(s)}
                    </div>
                  </li>
                ))}
              </ul>
              <p className="muted small">
                删除会移除样本文件和只属于它的原始缓存，之后需要重新联网导入；已导出的复算包自带数据，不受影响。“清理未引用的缓存”会删掉导入时被排除公司的原始响应，之后重新导入这些行业需要联网。跨市场组合由脚本生成，不能在这里删除。
              </p>
            </>
          )}
        </div>
      </section>
    </div>
  );
}
