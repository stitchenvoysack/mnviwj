// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useMemo, useRef, useState } from 'react';
import { useCatalog } from '../lib/catalog';
import { useDialogFocus } from '../lib/useDialogFocus';
import type { ModelConfigStatus } from '../types';
import { HelpGuide } from './HelpGuide';
import { Badge, Tabs } from './ui';

type HelpTab = 'guide' | 'metrics' | 'data';

export function HelpDrawer({
  open,
  onClose,
  initialTab = 'guide',
  modelConfig,
}: {
  open: boolean;
  onClose: () => void;
  initialTab?: HelpTab;
  modelConfig?: ModelConfigStatus | null;
}) {
  const cat = useCatalog();
  const [tab, setTab] = useState<HelpTab>(initialTab);
  const [q, setQ] = useState('');
  const drawerRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (open) setTab(initialTab);
  }, [open, initialTab]);
  useDialogFocus(drawerRef, { open, onClose });

  const groups = useMemo(() => {
    const list = (cat.catalog?.metrics || []).filter(
      (m) => !q.trim() || m.zh_name.includes(q.trim()) || m.metric_id.includes(q.trim().toLowerCase()),
    );
    const by = new Map<string, typeof list>();
    for (const m of list) by.set(m.category || '其他', [...(by.get(m.category || '其他') || []), m]);
    return [...by.entries()];
  }, [cat.catalog, q]);

  if (!open) return null;
  const c = cat.catalog;
  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside ref={drawerRef} className="drawer" role="dialog" aria-modal="true" aria-label="帮助" onClick={(e) => e.stopPropagation()}>
        <header className="drawer-head">
          <h2>帮助</h2>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </header>
        <Tabs<HelpTab>
          value={tab}
          onChange={setTab}
          tabs={[
            { id: 'guide', label: '怎么用' },
            { id: 'metrics', label: '指标词典' },
            { id: 'data', label: '数据与边界' },
          ]}
        />
        <div className="drawer-body">
          {tab === 'guide' && (
            <HelpGuide model={modelConfig?.configured ? modelConfig.model || 'AI 模型' : c?.model.configured ? c.model.model || 'AI 模型' : '未配置模型'} />
          )}
          {tab === 'metrics' && (
            <div>
              <input
                className="text-input"
                placeholder="搜索指标，例如 毛利率、ROE"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                aria-label="搜索指标"
              />
              <p className="muted small">
                共 {c?.metrics.length || 0} 个计算指标，当前数据集可用 {c?.metrics.filter((m) => m.available).length || 0} 个。
              </p>
              {groups.map(([g, list]) => (
                <div key={g} className="glossary-group">
                  <h3>{g}</h3>
                  {list.map((m) => (
                    <div key={m.metric_id} className={`glossary-item ${m.available ? '' : 'na'}`}>
                      <div className="gi-head">
                        <b>{m.zh_name}</b>
                        {m.applicable === false ? (
                          <Badge tone="gray">不适用于本行业</Badge>
                        ) : (
                          !m.available && <Badge tone="gray">当前数据集不可用</Badge>
                        )}
                        {m.direction === 'lower_better' && <span className="muted small">越低越好</span>}
                        {m.direction === 'higher_better' && <span className="muted small">越高越好</span>}
                      </div>
                      <div className="gi-formula">{cat.prettyFormula(m.formula)}</div>
                      {m.applicable === false && m.not_applicable_reason && (
                        <div className="muted small">{m.not_applicable_reason}</div>
                      )}
                      {m.applicable !== false && !m.available && m.missing_fields.length > 0 && (
                        <div className="muted small">缺少：{m.missing_fields.map((f) => c?.fields?.[f] || f).join('、')}</div>
                      )}
                    </div>
                  ))}
                </div>
              ))}
            </div>
          )}
          {tab === 'data' && c && (
            <div className="prose">
              <h3>{c.title}</h3>
              <p>{c.description}</p>
              <dl className="id-grid">
                <dt>公司</dt>
                <dd>{c.coverage.company_count} 家</dd>
                <dt>年度</dt>
                <dd>{c.coverage.years.join('、')}</dd>
                <dt>行业</dt>
                <dd>{c.coverage.industries.join('、')}</dd>
                <dt>分类标准</dt>
                <dd>{c.coverage.industry_standard === 'user_selection' ? '自选组合（不按行业分类）' : c.coverage.industry_standard || '—'}</dd>
                <dt>报表口径</dt>
                <dd>
                  {c.coverage.scope}报表，单位{c.coverage.unit}
                </dd>
                <dt>数据来源</dt>
                <dd>{c.coverage.source_summary}</dd>
              </dl>
              {c.selection && (
                <>
                  <h3>选样过程</h3>
                  {c.selection.available ? (
                    <>
                      <table className="funnel-table">
                        <tbody>
                          <tr>
                            <td>初始</td>
                            <td>{c.selection.initial_zh}</td>
                            <td className="num">{c.selection.initial}</td>
                          </tr>
                          {(c.selection.stages || []).map((st) => (
                            <tr key={st.code}>
                              <td>排除</td>
                              <td>{st.zh}</td>
                              <td className="num">−{st.excluded}（余 {st.count_out}）</td>
                            </tr>
                          ))}
                          <tr className="funnel-final">
                            <td>入选</td>
                            <td>最终进入样本</td>
                            <td className="num">{c.selection.final}</td>
                          </tr>
                        </tbody>
                      </table>
                      <p className="muted small">{c.selection.reconciled ? '各层人数已对账：初始 − 各层排除 = 入选。' : '注意：各层人数未能对账。'}</p>
                    </>
                  ) : null}
                  <ul className="small">
                    {c.selection.notes.map((n) => (
                      <li key={n}>{n}</li>
                    ))}
                  </ul>
                </>
              )}
              <h3>公司名单</h3>
              <p className="small">
                {c.companies.map((co) => `${co.name}${co.sub_industry ? `（${co.sub_industry}）` : ''}`).join('、')}
              </p>
              <h3>能力边界</h3>
              <ul>
                {c.boundaries.map((b) => (
                  <li key={b}>{b}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
