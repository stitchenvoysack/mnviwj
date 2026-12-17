// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import { useEffect, useRef } from 'react';
import type { ExportResponse } from '../types';
import { Markdown } from './Markdown';
import { Badge, Callout, Disclosure, Section, Spinner } from './ui';

const PREVIEW_CHARS = 9000;

function cutAtLine(text: string, n: number): string {
  if (text.length <= n) return text;
  const cut = text.lastIndexOf('\n', n);
  return text.slice(0, cut > 0 ? cut : n);
}

export function ExportPanel({
  exported,
  fresh,
  exporting,
  error,
  stepCount,
  onExport,
}: {
  exported: ExportResponse | null;
  fresh: boolean;
  exporting: boolean;
  error?: string | null;
  stepCount: number;
  onExport: () => void;
}) {
  const button = useRef<HTMLButtonElement>(null);
  const started = useRef(false);
  // 生成期间按钮不可用，浏览器会丢掉焦点；结束后若焦点没有移到别处就还回来
  useEffect(() => {
    if (exporting) started.current = true;
    else if (started.current) {
      started.current = false;
      if (!document.activeElement || document.activeElement === document.body) button.current?.focus({ preventScroll: true });
    }
  }, [exporting]);
  const truncated = exported ? exported.report_md.length > PREVIEW_CHARS : false;
  return (
    <Section
      id="export"
      title="报告与复算包"
      desc="报告里的每个数字都由程序回填；复算包可以离线重算并逐项核对。"
      aside={exported && (fresh ? <Badge tone="green">已是最新</Badge> : <Badge tone="amber">有新结果未打包</Badge>)}
    >
      {exported && !fresh && (
        <Callout tone="warn" title="研究有更新">
          上次打包之后又产生了新的结果或检查，请重新生成，避免分享过期报告。
        </Callout>
      )}

      <div className="robust-actions">
        <button ref={button} type="button" className="btn btn-primary" onClick={onExport} disabled={exporting}>
          {exporting ? <Spinner label="正在生成…" /> : exported && fresh ? '重新生成' : stepCount > 1 ? `生成报告（含本研究 ${stepCount} 次快速回答）` : '生成报告'}
        </button>
        {exported && fresh && (
          <>
            <a className="btn btn-secondary" href={exported.download_md_url} download>
              下载报告 .md
            </a>
            <a className="btn btn-secondary" href={exported.download_zip_url} download>
              {exported.replay_status === 'missing_inputs' ? '下载来源清单 .zip' : '下载复算包 .zip'}
            </a>
          </>
        )}
      </div>

      {error && (
        <div className="export-error">
          <Callout tone="error" title={error === '生成报告失败' ? undefined : '生成报告失败'}>
            {error}
          </Callout>
        </div>
      )}

      {exported && fresh && (
        <>
          <p className="muted small">
            {exported.replay_status === 'missing_inputs'
              ? '来源转发授权未确认：下载包只含来源、定位与补齐说明，不含数据和报告，不能离线复算；报告仅供本机查看'
              : exported.shareable
                ? '可分享：复算包内附带原始数据集'
                : '仅限本地：复算包不含私有原始数据'}{' '}
            · 溯源覆盖{' '}
            {exported.provenance_company_count} 家公司
            {exported.mandatory_checks_version ? ` · 检查清单版本 ${exported.mandatory_checks_version}` : ''}
          </p>
          <Disclosure summary="预览报告">
            <div className="report-preview">
              <Markdown source={cutAtLine(exported.report_md, PREVIEW_CHARS)} />
              {truncated && (
                <p className="preview-more">
                  预览只显示开头部分（完整报告约 {Math.round(exported.report_md.length / 1000)} 千字），请下载查看全文。
                </p>
              )}
            </div>
          </Disclosure>
        </>
      )}
    </Section>
  );
}
