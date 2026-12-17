// free signals: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api';
import { useDialogFocus } from '../lib/useDialogFocus';
import type { ModelConfigStatus, ModelTestResponse } from '../types';
import { Callout, Spinner } from './ui';

function normalizeBaseUrl(raw: string): string {
  let s = raw.trim();
  while (s.endsWith('/')) s = s.slice(0, -1);
  while (s.toLowerCase().endsWith('/chat/completions')) {
    s = s.slice(0, -'/chat/completions'.length);
    while (s.endsWith('/')) s = s.slice(0, -1);
  }
  return s;
}

const hostOf = (url: string) => { try { return new URL(url.trim()).host; } catch { return ''; } };

export function ModelSettingsModal({
  open,
  config,
  onClose,
  onSaved,
}: {
  open: boolean;
  config: ModelConfigStatus | null;
  onClose: () => void;
  onSaved: (next: ModelConfigStatus) => void;
}) {
  const presets = useMemo(() => config?.presets || [], [config]);
  const [source, setSource] = useState<'env' | 'custom'>('env');
  const [provider, setProvider] = useState<string>('deepseek');
  const [baseUrl, setBaseUrl] = useState<string>('https://api.deepseek.com');
  const [modelName, setModelName] = useState<string>('');
  const [apiKey, setApiKey] = useState<string>('');
  const [remember, setRemember] = useState(true);
  const [showKey, setShowKey] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testResult, setTestResult] = useState<ModelTestResponse | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const dialogRef = useRef<HTMLElement>(null);
  const testSeq = useRef(0);
  /** 填写密钥时的服务主机 */
  const keyHost = useRef('');
  const busyRef = useRef(false);
  busyRef.current = testing || saving;
  // 保存或测试进行中不允许关闭，避免用户以为已取消而实际已切换。
  const requestClose = () => {
    if (busyRef.current) return;
    onClose();
  };
  // 草稿任何改动都会作废进行中的测试结果。
  const invalidateTest = () => {
    testSeq.current += 1;
    setTesting(false);
    setTestResult(null);
    setFormError(null);
  };
  const firstInputRef = useRef<HTMLSelectElement | HTMLInputElement | null>(null);

  // 在绘制前填好表单，打开时才能聚焦到第一个输入项
  useLayoutEffect(() => {
    if (!open) {
      setApiKey('');
      return;
    }
    setRemember(config?.custom_configured ? config.remembered : true);
    const initSource = config?.configured ? config.source : 'custom';
    setSource(initSource);
    const initialUrl = config?.custom_base_url || presets[0]?.base_url || 'https://api.deepseek.com';
    const matched = presets.find((p) => normalizeBaseUrl(p.base_url) === normalizeBaseUrl(initialUrl));
    setProvider(matched ? matched.id : 'custom');
    setBaseUrl(initialUrl);
    setModelName(config?.custom_model || '');
    setApiKey('');
    setShowKey(false);
    setTestResult(null);
    setFormError(null);
  }, [open, config, presets]);

  // 焦点管理由公共 hook 统一处理；从 EngineMenu 打开时菜单会先将焦点归还到 .model-chip，
  // 若原入口已卸载则回退到输入框或模型芯片，避免焦点落回文档顶部。
  useDialogFocus(dialogRef, {
    open,
    onClose: requestClose,
    initialFocus: () => firstInputRef.current,
    restoreFallback: () =>
      document.querySelector<HTMLElement>('.composer-box textarea') ||
      document.querySelector<HTMLElement>('.model-chip'),
  });

  // 测试或保存期间控件不可用，焦点会丢；结束后还给刚才操作的控件
  const lastFocus = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (open && !testing && !saving && (!document.activeElement || document.activeElement === document.body)) lastFocus.current?.focus();
  }, [open, testing, saving]);

  if (!open) return null;

  const normPreview = normalizeBaseUrl(baseUrl);
  const finalPreview = normPreview ? `${normPreview}/chat/completions` : '—';
  const sameSavedUrl = Boolean(config?.custom_configured && config.custom_base_url && normalizeBaseUrl(config.custom_base_url) === normPreview);
  const selectedPreset = presets.find((p) => p.id === provider);

  const activeDesc = config?.configured
    ? config.source === 'custom'
      ? `${config.remembered ? '已在本机保存' : '仅本次会话'} · ${config.model}`
      : `正在使用环境变量 · ${config.model}`
    : '当前未配置模型，内置规则始终可用';

  const onProviderChange = (nextId: string) => {
    setProvider(nextId);
    setApiKey('');
    invalidateTest();
    const p = presets.find((x) => x.id === nextId);
    if (p) setBaseUrl(p.base_url);
  };

  const onBaseUrlChange = (nextUrl: string) => {
    setBaseUrl(nextUrl);
    // 只改路径时保留已填的密钥；换了主机才清空，避免把密钥发给另一家服务
    if (hostOf(nextUrl) !== keyHost.current) setApiKey('');
    invalidateTest();
    const matched = presets.find((p) => normalizeBaseUrl(p.base_url) === normalizeBaseUrl(nextUrl));
    setProvider(matched ? matched.id : 'custom');
  };

  const runTest = async () => {
    const seq = ++testSeq.current;
    setFormError(null);
    setTestResult(null);
    setTesting(true);
    try {
      const res = await api.testModelConfig({ base_url: baseUrl, model: modelName, api_key: apiKey });
      if (seq === testSeq.current) setTestResult(res);
    } catch (e) {
      if (seq === testSeq.current) setFormError(e instanceof Error ? e.message : '连接测试失败');
    } finally {
      if (seq === testSeq.current) setTesting(false);
    }
  };

  const save = async () => {
    setFormError(null);
    setTestResult(null);
    if (source === 'custom' && !modelName.trim()) {
      setFormError('请填写模型名称');
      return;
    }
    if (source === 'custom' && !sameSavedUrl && !apiKey.trim()) {
      setFormError('首次使用或更换地址时，请填写 API Key');
      return;
    }
    setSaving(true);
    try {
      const next = await api.saveModelConfig(source === 'custom'
        ? { source, base_url: baseUrl, model: modelName, api_key: apiKey, remember }
        : { source, base_url: '', model: '', api_key: '', remember: false });
      onSaved(next);
      onClose();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : '保存模型设置失败');
    } finally {
      setSaving(false);
    }
  };

  const busy = testing || saving;

  return (
    <div className="drawer-backdrop modal-backdrop" onClick={requestClose}>
      <section
        ref={dialogRef}
        onFocusCapture={(e) => { lastFocus.current = e.target as HTMLElement; }}
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="model-modal-title"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="drawer-head">
          <div>
            <h2 id="model-modal-title">模型设置</h2>
            <p className="muted small">{activeDesc}</p>
          </div>
          <button type="button" className="icon-btn" onClick={requestClose} aria-label="关闭" disabled={busy}>
            ×
          </button>
        </header>

        <div className="modal-body">
          <div className="field-group">
            <span className="field-label">配置来源</span>
            <div className="seg" role="radiogroup" aria-label="配置来源">
              <button
                type="button"
                role="radio"
                aria-checked={source === 'env'}
                className={`seg-btn${source === 'env' ? ' on' : ''}`}
                disabled={busy}
                onClick={() => {
                  setSource('env');
                  invalidateTest();
                }}
              >
                使用环境变量
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={source === 'custom'}
                className={`seg-btn${source === 'custom' ? ' on' : ''}`}
                disabled={busy}
                onClick={() => {
                  setSource('custom');
                  invalidateTest();
                }}
              >
                自定义模型
              </button>
            </div>
          </div>

          {source === 'env' ? (
            <Callout tone={config?.env_configured ? 'info' : 'warn'}>
              {config?.env_configured
                ? `已读取服务端环境变量（当前模型：${config.env_model}）。选择“保存并使用”将恢复环境变量配置并清除已保存的自定义模型。`
                : '未配置环境变量。保存后将清除自定义模型，使用内置规则。'}
            </Callout>
          ) : (
            <>
              <label className="field-group">
                <span className="field-label">服务商</span>
                <select
                  ref={(el) => {
                    firstInputRef.current = el;
                  }}
                  className="select"
                  value={provider}
                  onChange={(e) => onProviderChange(e.target.value)}
                  disabled={busy}
                >
                  {presets.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.label} — {p.base_url}
                    </option>
                  ))}
                  <option value="custom">自定义 URL</option>
                </select>
                {selectedPreset?.docs_url && (
                  <span className="muted small">
                    接口说明：
                    <a className="link-btn" href={selectedPreset.docs_url} target="_blank" rel="noreferrer">
                      {selectedPreset.label} 文档
                    </a>
                  </span>
                )}
              </label>

              <label className="field-group">
                <span className="field-label">API 基础地址</span>
                <input
                  type="url"
                  className="text-input"
                  value={baseUrl}
                  onChange={(e) => onBaseUrlChange(e.target.value)}
                  placeholder="https://api.deepseek.com"
                  disabled={busy}
                />
                <span className="muted small">
                  最终请求地址：<code>{finalPreview}</code>
                </span>
              </label>

              <label className="field-group">
                <span className="field-label">模型名称</span>
                <input
                  type="text"
                  className="text-input"
                  value={modelName}
                  onChange={(e) => {
                    setModelName(e.target.value);
                    invalidateTest();
                  }}
                  placeholder="填写服务商提供的模型名称"
                  disabled={busy}
                />
              </label>

              <div className="field-group">
                <label className="field-label" htmlFor="custom-api-key">
                  API Key
                </label>
                <div className="key-row">
                  <input
                    id="custom-api-key"
                    type={showKey ? 'text' : 'password'}
                    className="text-input"
                    value={apiKey}
                    onChange={(e) => {
                      setApiKey(e.target.value);
                      keyHost.current = hostOf(baseUrl);
                      invalidateTest();
                    }}
                    placeholder={sameSavedUrl ? '已配置（留空则沿用当前密钥）' : '输入服务商提供的 API Key'}
                    autoComplete="off"
                    disabled={busy}
                  />
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() => setShowKey(!showKey)}
                    disabled={busy}
                  >
                    {showKey ? '隐藏' : '显示'}
                  </button>
                </div>
                <label className="remember-model">
                  <input type="checkbox" checked={remember} disabled={busy} onChange={(e) => setRemember(e.target.checked)} />
                  在这台电脑上记住模型和密钥
                </label>
                <span className="muted small">
                  {remember ? '密钥以明文保存在本机设置文件中，同一浏览器下次自动使用。共享电脑请取消勾选。' : '保存后仅本次会话有效，并删除之前保存的模型配置。'}
                  测试连接可能产生少量费用。
                </span>
              </div>
            </>
          )}

          <div className="modal-live" aria-live="polite">
            {testResult && (
              <Callout tone={testResult.ok ? 'ok' : 'error'}>
                {testResult.ok ? testResult.message : `连接失败：${testResult.message}`}
              </Callout>
            )}
            {formError && <Callout tone="error">{formError}</Callout>}
          </div>
        </div>

        <footer className="modal-foot">
          <div className="modal-foot-left">
            {source === 'custom' && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={runTest} disabled={busy}>
                {testing ? <Spinner label="测试中…" /> : '测试连接'}
              </button>
            )}
          </div>
          <div className="modal-foot-right">
            <button type="button" className="btn btn-ghost btn-sm" onClick={requestClose} disabled={busy}>
              取消
            </button>
            <button type="button" className="btn btn-primary btn-sm" onClick={save} disabled={busy}>
              {saving ? <Spinner label="保存中…" /> : source === 'env' && config?.custom_configured ? '清除自定义并切换' : '保存并使用'}
            </button>
          </div>
        </footer>
      </section>
    </div>
  );
}
