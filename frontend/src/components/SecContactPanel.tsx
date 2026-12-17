// free signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useState } from 'react';
import { api } from '../api';
import type { SecContactStatus } from '../types';
import { Callout } from './ui';

/** SEC 联系方式：SEC 要求访问 EDGAR 的程序在 User-Agent 中写明名称和邮箱。保存在本机，邮箱打码显示。 */
export function SecContactPanel({ forceOpen }: { forceOpen?: boolean }) {
  const [st, setSt] = useState<SecContactStatus>();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    api.secContact().then((s) => { setSt(s); if (!s.configured) setEditing(true); }).catch((e) => setError(e.message));
  }, []);
  useEffect(() => { if (forceOpen) setEditing(true); }, [forceOpen]);

  // User-Agent 是 HTTP 请求头，只能是英文字符；邮箱先在前端做基本格式检查
  const nameProblem = name.trim() && !/^[\x20-\x7E]+$/.test(name.trim()) ? '名称只能用英文字母、数字和常见符号（会写进请求头），例如 Zhang San' : '';
  const emailProblem = email.trim() && !/^[^\s@]+@[^\s@]+\.[A-Za-z]{2,}$/.test(email.trim()) ? '邮箱格式不对，例如 name@example.com' : '';

  const save = async () => {
    if (nameProblem || emailProblem) return;
    setBusy(true); setError('');
    try {
      const s = await api.saveSecContact({ name, email });
      setSt(s); setEditing(false); setEmail('');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const clear = async () => {
    setBusy(true); setError('');
    try {
      const s = await api.clearSecContact();
      setSt(s); setEditing(!s.configured);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!st) return error ? <Callout tone="error">{error}</Callout> : null;
  return (
    <section className="sec-contact" aria-label="SEC 联系方式">
      <div className="sec-contact-head">
        <b>SEC 联系方式</b>
        {st.configured && !editing && (
          <span className="small">
            {st.source === 'panel'
              ? <>{st.name} · {st.email_masked}</>
              : <>来自环境变量 SEC_USER_AGENT（{st.env_preview}）</>}
          </span>
        )}
        {!st.configured && <span className="small warn-text">未填写，无法从 SEC 下载新数据（已缓存的行业仍可导入）</span>}
        {!editing && (
          <span className="sec-contact-actions">
            <button type="button" className="link-btn" onClick={() => { setName(st.name || ''); setEditing(true); }}>
              {st.source === 'panel' ? '修改' : '在此填写'}
            </button>
            {st.source === 'panel' && <button type="button" className="link-btn" onClick={clear} disabled={busy}>清除</button>}
          </span>
        )}
      </div>
      {editing && (
        <form className="sec-contact-form" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <p className="muted small">
            SEC 要求访问 EDGAR 的程序写明使用者名称和联系邮箱（放在请求头 User-Agent 中），只用于向 SEC 表明身份。
            保存在本机 data/settings，不写入缓存、日志或导出包。
          </p>
          <label className="field">
            <span>名称（英文）</span>
            <input className="text-input" value={name} maxLength={80} placeholder="例如：Zhang San 或 FinanceLab Course Project"
              onChange={(e) => setName(e.target.value)} autoComplete="name" aria-invalid={Boolean(nameProblem)} />
            {nameProblem && <span className="error-text small">{nameProblem}</span>}
          </label>
          <label className="field">
            <span>邮箱</span>
            <input className="text-input" type="email" value={email} maxLength={120} placeholder="name@example.com"
              onChange={(e) => setEmail(e.target.value)} autoComplete="email" aria-invalid={Boolean(emailProblem)} />
            {emailProblem && <span className="error-text small">{emailProblem}</span>}
          </label>
          <div className="sec-contact-actions">
            <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !name.trim() || !email.trim() || Boolean(nameProblem || emailProblem)}>保存</button>
            {st.configured && <button type="button" className="btn btn-secondary btn-sm" onClick={() => setEditing(false)}>取消</button>}
          </div>
        </form>
      )}
      {error && <Callout tone="error">{error}</Callout>}
    </section>
  );
}
