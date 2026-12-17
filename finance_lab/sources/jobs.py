"""后台导入任务：一次只跑一个，页面轮询状态。

美股行业、A 股自选组合与日、韩、A 股按行业导入共用这一套流程。任何异常都会结束任务，
返回页面的错误文字先脱敏（EDINET 与 OpenDART 的密钥在网址里）。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any, Callable

from ..core import ROOT
from .. import diagnostics as diag
from .. import task_store
from ..llm_client import _read_dotenv
from . import industries
from .base import BuildCancelled, SourceError
from .credentials import KEY_ENV, MissingKey, api_key, redact_text

Report = Callable[[str, int, int, str], None]


def _secrets() -> list[str]:
    out = []
    env = _read_dotenv(ROOT / '.env')
    for sid, name in KEY_ENV.items():
        try:
            out.append(api_key(sid))
        except MissingKey:
            pass
        out += [v for v in (os.getenv(name), env.get(name)) if v]  # 界面填写的优先时，另一份也要遮住
    return out


def safe_error(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, SourceError):
        err = exc.to_dict()
    elif isinstance(exc, MissingKey):
        err = {'code': 'missing_key', 'message': str(exc)}
    else:
        err = {'code': 'internal_error', 'message': f'{type(exc).__name__}：{exc}'}
    secrets = _secrets()

    def clean(v: Any) -> Any:
        if isinstance(v, str):
            return redact_text(v, secrets)
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        return v
    return clean(json.loads(json.dumps(err, ensure_ascii=False, default=str)))


class BuildManager:
    """One background build at a time; status is polled by the UI."""

    def __init__(self, db_path=None) -> None:
        self._lock = threading.Lock()
        self._job: dict[str, Any] | None = None
        self._cancel = threading.Event()
        # G4-1：任务持久化到研究库，重启后可识别中断的导入；None 时只保留内存状态（测试/旧用法）
        self.db_path = db_path

    def status(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._job) if self._job else None

    def cancel(self) -> dict[str, Any] | None:
        """请求取消：在两次请求之间停止，已下载的缓存保留，原样本不变。"""
        with self._lock:
            if not self._job or self._job['state'] != 'running':
                raise SourceError('no_running_job', '当前没有正在进行的导入')
            self._cancel.set()
            self._job.update(cancelling=True)
            return dict(self._job)

    def _launch(self, info: dict[str, Any], build: Callable[[Report], dict[str, Any]]) -> dict[str, Any]:
        job_id = uuid.uuid4().hex
        with self._lock:
            if self._job and self._job['state'] == 'running':
                raise SourceError('build_busy', f"正在导入 {self._job['label']}，请等待完成")
            cancel = self._cancel = threading.Event()
            self._job = {'id': job_id, 'state': 'running', 'stage': 'pending', 'done': 0, 'total': 0, 'message': '准备中',
                         'started_at': time.time(), 'result': None, 'error': None, 'cancelling': False, **info}
            job = dict(self._job)
        if self.db_path is not None:
            task_store.begin(self.db_path, 'import', job_id, ref_id=info.get('sample'),
                             input_version=str(info.get('sic') or info.get('key') or info.get('sample') or ''))

        def update(**kw: Any) -> None:
            with self._lock:
                if self._job and self._job['id'] == job_id:
                    self._job.update(kw)

        def report(stage: str, done: int = 0, total: int = 0, message: str = '') -> None:
            # 在每次请求前检查；文件开始替换后不再中断
            if cancel.is_set() and stage != 'done':
                raise BuildCancelled
            update(stage=stage, done=done, total=total, message=message)
            diag.event('build_progress', stage=stage, samples_done=done, samples_total=total)
            if self.db_path is not None:
                try:
                    task_store.heartbeat(self.db_path, job_id, stage=stage, done=done, total=total)
                except Exception:  # noqa: BLE001 - 检查点写入失败不阻断导入
                    diag.event('task_checkpoint_failed', error_type='heartbeat')

        def run() -> None:
            diag.bind(request_id=f'build-{job_id[:12]}', job_id=job_id)
            started = time.perf_counter_ns()
            try:
                res = build(report)
                left = res.get('excluded')
                n = sum(left.values()) if isinstance(left, dict) else len(left or [])
                upd = {'state': 'done', 'result': res, 'sample': res.get('sample') or info['sample'],
                       'message': f"完成：{res['members']} 家公司" + (f'，按规则排除 {n} 家' if n else '')}
            except BuildCancelled:
                upd = {'state': 'cancelled', 'message': '已取消。下载过的数据保留在本机，再次导入时会继续使用；原样本未改动。'}
            except BaseException as exc:  # noqa: BLE001 - 线程内任何退出都要结束任务，否则后续导入会一直被挡住
                err = safe_error(exc)
                upd = {'state': 'failed', 'error': err, 'message': err['message']}
            # 先落库再公布内存终态：外部看到终态时任务表已一致，落库期间仍拒绝并发导入
            try:
                if self.db_path is not None:
                    try:
                        task_store.finish(self.db_path, job_id, upd['state'],
                                          error=(upd.get('error') or {}).get('message'))
                    except Exception:  # noqa: BLE001
                        diag.event('task_checkpoint_failed', error_type='finish')
            finally:
                update(**upd, finished_at=time.time(), cancelling=False)
            diag.span_duration('build_job', started, sample=info.get('sample'), status=upd['state'],
                               error_type=(upd.get('error') or {}).get('code'))

        threading.Thread(target=run, name=f"build-{info['sample']}", daemon=True).start()
        return job

    def start(self, sic: str) -> dict[str, Any]:
        from .edgar.build import BuildProgress, build_industry_sample, sample_key
        from .edgar.industry import industry_label

        def build(report: Report) -> dict[str, Any]:
            return build_industry_sample(sic, progress=BuildProgress(
                callback=lambda p: report(p.stage, p.done, p.total, p.message)))
        return self._launch({'sic': sic, 'kind': 'us', 'sample': sample_key(sic), 'label': industry_label(sic)}, build)

    def start_cn(self, name: str, codes: list[str]) -> dict[str, Any]:
        """A 股自选组合导入。"""
        from .cn.build import build_cn_sample, sample_key as cn_key

        self._require_ready('cn')
        key = cn_key(name, codes)
        return self._launch({'sic': f'cn:{key}', 'kind': 'cn', 'sample': key, 'total': len(codes),
                             'label': f'A股·{(name or "自选组合").strip()[:30]}'},
                            lambda report: build_cn_sample(name, codes, progress=report))

    def start_industry(self, market: str, key: str) -> dict[str, Any]:
        """日本、韩国、A 股按行业导入。前置条件不满足时不启动。"""
        label = industries.label(market, key)
        self._require_ready(market)
        return self._launch({'sic': key, 'kind': f'{market}_industry', 'market': market, 'sample': key, 'label': label},
                            lambda report: industries.build(market, key, progress=report))

    @staticmethod
    def _require_ready(market: str) -> None:
        check = industries.preflight(market)
        if not check['ready']:
            p = check['problems'][0]
            raise SourceError(p['code'], p['message'], {'problems': check['problems']})
