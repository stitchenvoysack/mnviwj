import type { ScopeAction, ScopeAdvice as Advice } from '../types';

/**
 * 问题超出当前数据集时，告诉用户“为什么不行、下一步点哪里”。
 * 只显示后端诊断出的具体问题（公司不在、年份超出、指标缺字段），并给出一键操作。
 */
export function ScopeAdvice({
  advice,
  onSwitch,
  onAsk,
  onImport,
  compact,
}: {
  advice: Advice | null | undefined;
  onSwitch: (sample: string, question: string) => void;
  onAsk: (question: string) => void;
  onImport: () => void;
  compact?: boolean;
}) {
  if (!advice || advice.issues.length === 0) return null;
  const run = (a: ScopeAction) => {
    if (a.type === 'switch_sample' && a.sample) onSwitch(a.sample, a.question || '');
    else if (a.type === 'ask' && a.question) onAsk(a.question);
    else if (a.type === 'import') onImport();
  };
  const primary = advice.actions.filter((a) => a.type !== 'import');
  const importAct = advice.actions.find((a) => a.type === 'import');
  return (
    <div className={`scope-advice${compact ? ' compact' : ''}`} role="note" aria-label="怎么办">
      <div className="scope-head">为什么算不了</div>
      <ul className="scope-issues">
        {advice.issues.map((i, n) => (
          <li key={n}>{i.message}</li>
        ))}
      </ul>
      {(primary.length > 0 || importAct) && (
        <>
          <div className="scope-head">你可以这样做</div>
          <div className="scope-actions">
            {primary.map((a, n) => (
              <button key={n} type="button" className={`scope-btn${n === 0 ? ' primary' : ''}`} onClick={() => run(a)}>
                <span className="scope-btn-label">{a.label}</span>
                {a.type === 'ask' && a.question && <span className="scope-btn-sub">“{a.question}”</span>}
                {a.type === 'switch_sample' && <span className="scope-btn-sub">切换后会把问题填回输入框，你确认后再提交</span>}
              </button>
            ))}
            {importAct && (
              <button type="button" className="scope-btn ghost" onClick={() => run(importAct)}>
                <span className="scope-btn-label">{importAct.label}</span>
                <span className="scope-btn-sub">从 SEC EDGAR 或 A 股数据源导入需要的公司与年份</span>
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
