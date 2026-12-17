# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Single-process research progress. No keys or results in polling responses.

模型思考链（thinking）只在研究进行中按会话与令牌读取，用于等待界面展示；不写入研究记录、不进入导出，也不作为证据。
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Event, Lock
from time import monotonic


class Cancelled(Exception):
    pass


class AlreadyRunning(ValueError):
    """同一项研究正在执行；在开始计算和调用模型之前拒绝。"""


@dataclass
class Progress:
    stage: str = '准备研究'
    completed: int = 0
    total: int = 0
    cancel: Event = field(default_factory=Event)
    thinking: str = ''
    model_calls: int = 0
    model_active: bool = False
    off_budget: bool = False  # 正在进行不计额度的调用（单独写总述），不计入页面的“已用 N / M 次”
    started: float = field(default_factory=monotonic)

    def public(self):
        return dict(stage=self.stage, completed=self.completed, total=self.total, cancelling=self.cancel.is_set(),
                    thinking=self.thinking, model_calls=self.model_calls, model_active=self.model_active)


THINKING_MAX = 6000  # 只保留最近的思考内容，避免轮询响应过大


current: ContextVar[Progress | None] = ContextVar('research_progress', default=None)


def checkpoint(stage: str = ''):
    p = current.get()
    if p:
        if p.cancel.is_set():
            raise Cancelled()
        if stage:
            p.stage = stage


def model_started() -> bool:
    """一次模型请求开始；返回是否处在可展示进度的研究里（是则以流式接收思考内容）。"""
    p = current.get()
    if not p:
        return False
    p.model_calls += not p.off_budget
    p.model_active = True
    if p.thinking:
        p.thinking = (p.thinking + '\n\n')[-THINKING_MAX:]
    return True


def model_finished() -> None:
    p = current.get()
    if p:
        p.model_active = False


def think(delta: str) -> None:
    """追加模型的思考内容（流式收到的 reasoning_content 片段）。"""
    p = current.get()
    if p and delta:
        p.thinking = (p.thinking + delta)[-THINKING_MAX:]


class ProgressRegistry:
    def __init__(self):
        self.lock = Lock()
        self.running = {}
        self.runs = {}  # (会话, 研究编号) → (令牌, 进度)：重新打开页面时据此接上

    @contextmanager
    def track(self, session, token, run_id=None):
        p = Progress()
        key, run_key = (session, token), (session, run_id)
        with self.lock:
            if run_id and run_key in self.runs:
                raise AlreadyRunning('这项研究正在执行，请等它完成')
            if token and key in self.running:
                raise ValueError('该研究请求已在执行')
            if token:
                self.running[key] = p
            if run_id:
                self.runs[run_key] = (token, p)
        reset = current.set(p)
        try:
            yield p
        finally:
            current.reset(reset)
            with self.lock:
                self.running.pop(key, None)
                if run_id:
                    self.runs.pop(run_key, None)

    def running_ids(self, session):
        """当前会话正在执行的研究编号；调用方据目录批量归属到项目。"""
        with self.lock:
            return {run_id for sid, run_id in self.runs if sid == session}

    def active(self, session, run_id):
        """这项研究正在执行时返回令牌与已用秒数，否则返回 None。"""
        with self.lock:
            hit = self.runs.get((session, run_id))
        return {'token': hit[0] or '', 'elapsed': round(monotonic() - hit[1].started, 1)} if hit else None

    def read(self, session, token, *, cancel=False):
        with self.lock:
            p = self.running.get((session, token))
            if not p:
                raise KeyError('没有正在运行的对应研究')
            if cancel:
                p.cancel.set()
            return p.public()
