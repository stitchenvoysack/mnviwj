// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useState } from 'react';
import { api } from '../api';
import type { SourceKeyStatus } from '../types';
import { Callout } from './ui';

const SOURCE = {
  jp: { name: 'EDINET', full: '日本金融厅 EDINET', apply: 'https://disclosure2dl.edinet-fsa.go.jp/guide/static/disclosure/WEEK0060.html' },
  kr: { name: 'OpenDART', full: '韩国金融监督院 OpenDART', apply: 'https://opendart.fss.or.kr' },
} as const;

/** 日本、韩国来源的 API 密钥。保存在本机，保存后不再显示。 */
export function SourceKeyPanel({
  market,
  forceOpen,
  disabled,
  onChanged,
}: {
  market: 'jp' | 'kr';
  forceOpen: boolean;
  disabled: boolean;
  onChanged: () => void;
}) {
  const [st, setSt] = useState<SourceKeyStatus>();
  const [editing, setEditing] = useState(false);
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const src = SOURCE[market];

  useEffect(() => {
    api
      .sourceKey(market)
      .then((s) => {
        setSt(s);
        if (!s.configured) setEditing(true);
      })
      .catch((e) => setError((e as Error).message));
  }, [market]);
  useEffect(() => {
    if (forceOpen) setEditing(true);
  }, [forceOpen]);

  const apply = async (action: () => Promise<SourceKeyStatus>) => {
    setBusy(true);
    setError('');
    try {
      const s = await action();
      setSt(s);
      setEditing(!s.configured);
      setKey('');
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!st) return error ? <Callout tone="error">{error}</Callout> : null;
  return (
    <section className="sec-contact" aria-label={`${src.name} API 密钥`}>
      <div className="sec-contact-head">
        <b>{src.name} API 密钥</b>
        {st.configured ? (
          <span className="small">{st.source === 'panel' ? '已保存，下次自动使用' : `已配置，来自环境变量 ${st.env_name}`}</span>
        ) : (
          <span className="small warn-text">未填写，暂时不能导入</span>
        )}
        {!editing && (
          <span className="sec-contact-actions">
            <button type="button" className="link-btn" onClick={() => setEditing(true)} disabled={disabled}>
              {st.source === 'panel' ? '更换' : '在此填写'}
            </button>
            {st.source === 'panel' && (
              <button type="button" className="link-btn" onClick={() => void apply(() => api.clearSourceKey(market))} disabled={busy || disabled}>
                清除
              </button>
            )}
          </span>
        )}
      </div>
      {editing && (
        <form
          className="sec-contact-form"
          onSubmit={(e) => {
            e.preventDefault();
            void apply(() => api.saveSourceKey(market, key));
          }}
        >
          <p className="muted small">
            可以免费申请，见{' '}
            <a href={src.apply} target="_blank" rel="noreferrer">
              {src.full}
            </a>
            。保存后自动沿用。密钥以明文保存在本机 data/settings，可随时更换或清除。
          </p>
          <label className="field">
            <span>API 密钥</span>
            <input
              className="text-input"
              type="password"
              name={`${market}-source-key`}
              value={key}
              placeholder={st.source === 'panel' ? '已保存，请输入新密钥以更换' : '输入 API 密钥'}
              maxLength={128}
              onChange={(e) => setKey(e.target.value.trim())}
              autoComplete="off"
              spellCheck={false}
            />
          </label>
          <div className="sec-contact-actions">
            <button type="submit" className="btn btn-primary btn-sm" disabled={busy || disabled || !key}>
              保存
            </button>
            {st.configured && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => {
                  setEditing(false);
                  setKey('');
                }}
              >
                取消
              </button>
            )}
          </div>
        </form>
      )}
      {error && <Callout tone="error">{error}</Callout>}
    </section>
  );
}
