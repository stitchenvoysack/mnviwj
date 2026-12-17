# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""AKShare（东方财富数据中心）年报三大表读取：限速、按股票缓存、离线只读缓存。

只使用数据中心的报表接口（``stock_*_sheet_by_yearly_em``），不使用容易被限流的 push2 行情接口。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ..base import SourceError
from ..sample_files import atomic_write

CACHE_DIR = ROOT / 'data/cache/cn'
SHEETS = {
    'balance': 'stock_balance_sheet_by_yearly_em',
    'profit': 'stock_profit_sheet_by_yearly_em',
    'cashflow': 'stock_cash_flow_sheet_by_yearly_em',
}


def em_symbol(code: str) -> str:
    """600519 → SH600519；000858 → SZ000858；北交所 8/4/92 开头 → BJ。"""
    c = code.strip().upper().removeprefix('SH').removeprefix('SZ').removeprefix('BJ').split('.')[0]
    if len(c) != 6 or not c.isdigit():
        raise SourceError('bad_code', f'不是有效的 A 股代码：{code}')
    if c[0] == '6':
        return 'SH' + c
    if c[0] in '03':
        return 'SZ' + c
    if c[0] in '48' or c.startswith('92'):
        return 'BJ' + c
    raise SourceError('bad_code', f'无法识别交易所：{code}')


class AkClient:
    def __init__(self, cache_dir: Path | None = None, *, offline: bool | None = None,
                 fetcher: Callable[[str, str], list[dict[str, Any]]] | None = None, min_interval_s: float = 0.6):
        self.cache_dir = Path(cache_dir or CACHE_DIR)
        self.offline = (os.getenv('FINANCE_LAB_CN_OFFLINE') == '1') if offline is None else offline
        self._fetcher = fetcher
        self._lock = threading.Lock()
        self._last = 0.0
        self.min_interval_s = min_interval_s

    def cache_path(self, sheet: str, symbol: str) -> Path:
        return self.cache_dir / f'{sheet}_{symbol}.json'

    def _fetch(self, sheet: str, symbol: str) -> list[dict[str, Any]]:
        if self._fetcher is not None:
            return self._fetcher(sheet, symbol)
        try:
            import akshare as ak
        except ImportError as exc:  # pragma: no cover
            raise SourceError('missing_dependency', '未安装 akshare，无法拉取 A 股数据') from exc
        with self._lock:
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                df = getattr(ak, SHEETS[sheet])(symbol=symbol)
            except Exception as exc:  # 网络、限流或代码不存在
                raise SourceError('network_error', f'读取 {symbol} {sheet} 失败：{type(exc).__name__}') from exc
            finally:
                self._last = time.monotonic()
        if df is None or df.empty:
            return []
        return json.loads(df.to_json(orient='records', date_format='iso', force_ascii=False))

    def sheet(self, sheet: str, symbol: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        p = self.cache_path(sheet, symbol)
        if p.is_file():
            body = p.read_bytes()
            meta = json.loads(p.with_suffix('.meta.json').read_text(encoding='utf-8'))
            return json.loads(body), meta
        if self.offline:
            raise SourceError('offline_cache_miss', f'离线模式下缓存中没有 {symbol} 的{sheet}')
        rows = self._fetch(sheet, symbol)
        body = json.dumps(rows, ensure_ascii=False).encode('utf-8')
        meta = {'source': f'akshare.{SHEETS[sheet]}', 'symbol': symbol,
                'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'sha256': hashlib.sha256(body).hexdigest(), 'rows': len(rows), 'cache_file': p.name}
        atomic_write(p.with_suffix('.meta.json'), json.dumps(meta, ensure_ascii=False).encode('utf-8'))
        atomic_write(p, body)  # 正文最后写：正文存在即表示元数据已写好
        return rows, meta
