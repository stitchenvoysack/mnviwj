// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import { useCatalog, useFriendlyText, useReadableSummary } from '../lib/catalog';
import { SOURCE_LABEL, STATUS_META, optionText, splitOptions, taskLabelOf } from '../lib/format';
import { quickConfirmation } from '../lib/confirmation';
import type { ParseResponse, TaskId } from '../types';
import { Badge, Callout, ClarifyInput, Disclosure, Spinner } from './ui';
import { ScopeAdvice } from './ScopeAdvice';

interface Props {
  parsed: ParseResponse | null;
  question: string;
  stale: string | null;
  confirming: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onDiscard: () => void;
  onAnswer: (text: string) => void;
  onEdit: () => void;
  onAskAsNew?: () => void;
  onSwitchSample: (sample: string, question: string) => void;
  onAsk: (question: string) => void;
  onImport: () => void;
}

export function PlanReview({ parsed, question, stale, confirming, busy = false, onConfirm, onDiscard, onAnswer, onEdit, onAskAsNew, onSwitchSample, onAsk, onImport }: Props) {
  const cat = useCatalog();
  const readable = useReadableSummary();
  const friendly = useFriendlyText();

  if (stale && !parsed) {
    return (
      <section className="card plan-card">
        <Callout
          tone="warn"
          title="这个方案已经过期"
          action={
            <button type="button" className="btn btn-secondary btn-sm" onClick={onEdit}>
              重新生成方案
            </button>
          }
        >
          {stale}
        </Callout>
      </section>
    );
  }
  if (!parsed) return null;

  const cand = parsed.candidate;
  const meta =
    cand.status === 'missing_data' && cand.missing?.kind === 'not_applicable'
      ? { text: '指标不适用', tone: 'amber' as const }
      : STATUS_META[cand.status] || { text: cand.status, tone: 'red' as const };
  const executable =
    (cand.status === 'executable' || cand.status === 'executable_with_defaults') &&
    cand.validation?.ok === true &&
    Boolean(parsed.candidate_digest && parsed.operation_id);
  const task = cand.plan?.task as TaskId | undefined;
  const view = quickConfirmation(parsed, cat);
  const rows = view.rows;
  const defaults = view.warnings;
  const formulas = view.formulas;
  const diffs = view.differences;
  const opts = splitOptions(cand.clarification?.options);
  const advice = !executable && parsed.scope_advice && parsed.scope_advice.issues.length > 0 ? parsed.scope_advice : null;

  return (
    <section className="card plan-card" aria-labelledby="plan-title" id="plan">
      <header className="card-head">
        <div>
          <div className="eyebrow">核对方案 · 确认后才计算</div>
          <h2 className="card-title" id="plan-title">
            {executable
              ? '我是这样理解你的问题的'
              : advice
                ? '当前数据集回答不了这个问题'
                : cand.status === 'clarify'
                ? '有一处说法需要你确认'
                : '这个问题暂时不能直接计算'}
          </h2>
          <p className="card-desc question-echo" title={question}>“{question}”</p>
        </div>
        <div className="card-aside">
          {task && !advice && <Badge tone="ink">{taskLabelOf(cand.plan) || task}</Badge>}
          <Badge tone={advice ? 'red' : meta.tone}>{advice ? '超出数据范围' : meta.text}</Badge>
        </div>
      </header>

      {advice && <ScopeAdvice advice={advice} onSwitch={onSwitchSample} onAsk={onAsk} onImport={onImport} />}

      {executable && (
        <>
          <p className="plan-summary">{readable(cand.summary_zh)}</p>

          {diffs.length > 0 && (
            <div className="diff-box">
              <div className="diff-title">和刚才的结果相比，这次只改了：</div>
              {diffs.map((d) => (
                <div key={d.field} className="diff-row">
                  <span className="diff-field">{d.field}</span>
                  <span className="diff-old">{d.from}</span>
                  <span aria-hidden>→</span>
                  <span className="diff-new">{d.to}</span>
                </div>
              ))}
            </div>
          )}

          <dl className="plan-grid">
            {rows.map((r) => {
              const s = r.source ? SOURCE_LABEL[r.source] : undefined;
              return (
                <div key={r.label} className={`plan-row ${r.source === 'default' ? 'is-default' : ''}`}>
                  <dt>{r.label}</dt>
                  <dd>
                    <span>{r.value}</span>
                    {s && <span className={`src src-${s.tone}`}>{s.text}</span>}
                  </dd>
                </div>
              );
            })}
          </dl>

          {defaults.length > 0 && (
            <Callout tone="warn" title="以下设置是系统替你补上的，请确认是否符合你的本意">
              <ul className="plain-list">
                {defaults.map((d) => (
                  <li key={d}>{d}</li>
                ))}
              </ul>
              <span className="muted">不符合的话，在问题里写明（例如“门槛 10 个百分点”“2022 年”）再解析一次即可。</span>
            </Callout>
          )}

          {formulas.length > 0 && (
            <Disclosure summary={`用到的指标怎么算（${formulas.length} 个）`}>
              <ul className="formula-list">
                {formulas.map((f) => (
                  <li key={f.id}>
                    <b>{f.name}</b>
                    <span>= {cat.prettyFormula(f.formula)}</span>
                  </li>
                ))}
              </ul>
            </Disclosure>
          )}

          <div className="plan-actions">
            <button type="button" className="btn btn-primary btn-lg" onClick={onConfirm} disabled={confirming}>
              {confirming ? <Spinner label="正在计算…" /> : '确认方案，开始计算'}
            </button>
            <button type="button" className="btn btn-ghost" onClick={onEdit} disabled={confirming}>
              修改问题
            </button>
            <span className="muted small">确认前不会执行任何计算；方案由程序校验，不会让模型直接算数。</span>
          </div>
        </>
      )}

      {cand.status === 'clarify' && !advice && (
        <div className="clarify">
          <Callout tone="warn" title={friendly(optionText(cand.clarification?.question) || cand.summary_zh)}>
            {opts.hints.length > 0 && (
              <ul className="plain-list">
                {opts.hints.map((h) => (
                  <li key={h}>{h}</li>
                ))}
              </ul>
            )}
          </Callout>
          {opts.picks.length > 0 && (
            <div className="option-list" aria-busy={busy}>
              <div className="muted small">选一个最接近你意思的说法，或在下面用自己的话补充：</div>
              {opts.picks.map((opt) => (
                <button key={opt} type="button" className="option-btn" disabled={busy} onClick={() => onAnswer(opt)}>
                  {opt}
                  <span aria-hidden>→</span>
                </button>
              ))}
            </div>
          )}
          <ClarifyInput busy={busy} onSubmit={onAnswer} />
        </div>
      )}

      {!advice && cand.status === 'missing_data' && cand.missing?.kind === 'not_applicable' && (
        <Callout
          tone="warn"
          title={`这个指标不适用于${cand.missing.template_zh || '当前行业'}`}
        >
          {(cand.missing.not_applicable || []).map((n) => (
            <p key={n.metric_id}>
              <b>{n.zh_name}</b>：{n.reason}。
            </p>
          ))}
          {(cand.missing.alternatives_zh?.length || 0) > 0 && (
            <p>可以改看：{cand.missing.alternatives_zh?.join('、')}。</p>
          )}
          <p className="muted small">
            {cand.missing.template_zh}的报表结构与一般企业不同，这类指标即使能凑出数字也没有可比意义，因此不计算。
          </p>
        </Callout>
      )}

      {!advice && cand.status === 'missing_data' && cand.missing?.kind !== 'not_applicable' && (
        <Callout
          tone="error"
          title="当前数据集缺少计算所需的数据"
        >
          <p>{friendly(cand.missing?.reason || cand.summary_zh)}</p>
          {(cand.missing?.missing_years?.length || 0) > 0 && (cand.missing?.available_years?.length || 0) > 0 && (
            <p>当前数据集可用年份：{cand.missing?.available_years?.join('、')}</p>
          )}
          {(cand.missing?.missing_fields?.length || 0) > 0 && (
            <p>缺少字段：{cand.missing?.missing_fields?.map((f) => cat.catalog?.fields?.[f] || f).join('、')}</p>
          )}
          <p className="muted small">系统不会把缺失数据当成 0 来算。可以换一个年份或指标，或切换到字段更全的数据集。</p>
        </Callout>
      )}

      {!advice && cand.status === 'rejected' && (
        <Callout tone="error" title="这个请求超出了本工具的能力范围">
          <p>{friendly(cand.rejection?.reason || cand.summary_zh)}</p>
          <ul className="plain-list muted">
            {(cat.catalog?.boundaries || []).map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
        </Callout>
      )}

      {!advice && !executable && !['clarify', 'missing_data', 'rejected'].includes(cand.status) && (
        <Callout
          tone="error"
          title={cand.status === 'backend_error' ? '解析服务出错' : '方案没有通过校验'}
        >
          {friendly(cand.validation?.error || cand.error || cand.summary_zh) || '请调整问法后重试。'}
          {cand.mode === 'model' && <p className="muted small">可以在输入框旁的模型菜单里改用“内置规则”，再试一次。</p>}
        </Callout>
      )}

      {!executable && onAskAsNew && (
        <Callout
          tone="info"
          title="这是一个新问题吗？"
          action={
            <button type="button" className="btn btn-primary btn-sm" onClick={onAskAsNew}>
              作为新问题提问
            </button>
          }
        >
          刚才是按“接着上一个问题改”来理解的。如果你想做另一类分析（比如从分组比较换成同业排名），请作为新问题提问。
        </Callout>
      )}

      {!executable && (
        <div className="plan-actions end">
          <button type="button" className="btn btn-ghost btn-sm" onClick={onEdit}>
            修改问题
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onDiscard}>
            关闭
          </button>
        </div>
      )}
    </section>
  );
}
