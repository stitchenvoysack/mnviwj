# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B5-2：A 股合并三表按报告期取数（一季报、中报、三季报、年报），规范成与 SEC 相同的披露记录。

- 来源：东方财富数据中心按报告期三表（``em_report``），经 AKShare 读取。值为累计数（流量）或期末余额。
- 每条记录保留证券代码、报告期、报表、原列名、原值（元）、公告日、来源更新日。
- 营业收入只取 OPERATE_INCOME，不用营业总收入替代；净利润与归母净利润分开登记。
- 缺公告日、币种不符、同一报告期多条不同值的记录不进入计算，只进入缺口台账。
- 单季值由累计数差分得到（见 quarters.single_quarter）；东方财富的单季表只用于对账，不作为独立披露。
"""
from __future__ import annotations

import time
import threading
from typing import Any, Callable, Iterable

from ..base import CompanyPeriod, Disclosure, SourceError, _dec as _d
from ..vcache import VersionedCache, fetch_versioned

ADAPTER = 'finance_lab.sources.cn.quarters@1'
FIELD_MAP_VERSION = 'cn-quarter-fields-v1'

REPORT_FUNCS = {'profit': 'stock_profit_sheet_by_report_em', 'balance': 'stock_balance_sheet_by_report_em',
                'cashflow': 'stock_cash_flow_sheet_by_report_em'}
QUARTERLY_FUNCS = {'profit': 'stock_profit_sheet_by_quarterly_em', 'cashflow': 'stock_cash_flow_sheet_by_quarterly_em'}

# field -> (报表, 原列名, flow|instant, 原表行名)
FIELD_MAP: dict[str, tuple[str, str, str, str]] = {
    'revenue': ('profit', 'OPERATE_INCOME', 'flow', '营业收入'),
    'cost_of_revenue': ('profit', 'OPERATE_COST', 'flow', '营业成本'),
    'profit': ('profit', 'NETPROFIT', 'flow', '净利润'),
    'parent_profit': ('profit', 'PARENT_NETPROFIT', 'flow', '归属于母公司股东的净利润'),
    'operating_cash_flow': ('cashflow', 'NETCASH_OPERATE', 'flow', '经营活动产生的现金流量净额'),
    'assets': ('balance', 'TOTAL_ASSETS', 'instant', '资产总计'),
    'total_liabilities': ('balance', 'TOTAL_LIABILITIES', 'instant', '负债合计'),
}
META_COLS = {'SECUCODE', 'REPORT_DATE', 'REPORT_TYPE', 'NOTICE_DATE', 'UPDATE_DATE', 'CURRENCY'}
REQUIRED = {sh: META_COLS | {c for s, c, _, _ in FIELD_MAP.values() if s == sh} for sh in REPORT_FUNCS}
QUARTER_OF = {'03-31': (1, '一季报'), '06-30': (2, '中报'), '09-30': (3, '三季报'), '12-31': (4, '年报')}

GAP_ZH = {
    'not_fetched': '未获取',
    'report_missing': '来源中没有该期报告',
    'not_disclosed': '该期报告未单独披露此项',
    'date_unknown': '公告日期未知',
    'currency_mismatch': '币种不是人民币',
    'conflict': '同一报告期有多条不同数值',
    'bad_date': '公告日早于报告期末',
    'format': '报告类型与报告期不符',
}


def em_symbol(code: str) -> str:
    from .client import em_symbol as f
    return f(code)


def company_id(symbol: str) -> str:
    return f'CN:{symbol}'


class EmFetcher:
    """真实取数（仅在取数环境调用）：限速、把 DataFrame 转成记录。"""

    def __init__(self, min_interval_s: float = 0.6):
        self.min_interval_s = min_interval_s
        self._lock = threading.Lock()
        self._last = 0.0

    def __call__(self, func: str, symbol: str) -> list[dict[str, Any]]:
        import json
        try:
            import akshare as ak
        except ImportError as exc:  # pragma: no cover
            raise SourceError('missing_dependency', '未安装 akshare') from exc
        with self._lock:
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                df = getattr(ak, func)(symbol=symbol)
            except KeyError as exc:  # 接口返回结构变化
                raise SourceError('format_changed', f'{func} 返回结构变化：{exc}') from exc
            except Exception as exc:  # 网络、限流
                raise SourceError('network_error', f'{func}({symbol}) 失败：{type(exc).__name__}') from exc
            finally:
                self._last = time.monotonic()
        if df is None or df.empty:
            return []
        return json.loads(df.to_json(orient='records', date_format='iso', force_ascii=False))


def fetch_company(symbol: str, cache: VersionedCache, fetcher: Callable[[str, str], list[dict]] | None = None, *,
                  refresh: bool = False, offline: bool = False, log: list | None = None,
                  quarterly: bool = True) -> dict[str, Any]:
    """读取一家公司的按报告期三表（和用于对账的单季表）。返回 {'report': {sheet: rows|None}, 'quarterly': {...}}。"""
    fetcher = fetcher or EmFetcher()
    out: dict[str, Any] = {'report': {}, 'quarterly': {}, 'versions': {}}
    for sheet, func in REPORT_FUNCS.items():
        rows, entry = fetch_versioned(cache, 'em_report', (symbol, sheet), lambda f=func: fetcher(f, symbol),
                                      required=REQUIRED[sheet], refresh=refresh, offline=offline, log=log)
        out['report'][sheet] = rows
        out['versions'][f'em_report/{sheet}'] = entry
    if quarterly:
        for sheet, func in QUARTERLY_FUNCS.items():
            need = META_COLS | {c for s, c, k, _ in FIELD_MAP.values() if s == sheet}
            rows, entry = fetch_versioned(cache, 'em_quarterly', (symbol, sheet), lambda f=func: fetcher(f, symbol),
                                          required=need, refresh=refresh, offline=offline, log=log)
            out['quarterly'][sheet] = rows
            out['versions'][f'em_quarterly/{sheet}'] = entry
    return out


def _day(v: Any) -> str | None:
    s = str(v or '')[:10]
    return s if len(s) == 10 and s[4] == '-' else None


def _by_period(rows: Iterable[dict], symbol: str, years: set[int], gaps: list, sheet: str) -> dict[str, dict]:
    """按报告期去重。同一报告期多条：数值完全相同取一条，否则整期标为冲突。"""
    want = symbol[2:] + '.' + symbol[:2]
    out: dict[str, dict] = {}
    bad: set[str] = set()
    for r in rows or []:
        end = _day(r.get('REPORT_DATE'))
        if not end or int(end[:4]) not in years or end[5:] not in QUARTER_OF:
            continue
        if str(r.get('SECUCODE') or want) != want:
            raise SourceError('entity_mismatch', f'{symbol} 的返回中出现其他证券 {r.get("SECUCODE")}')
        if end in out:
            keep = {c: out[end].get(c) for c in REQUIRED[sheet]}
            if keep != {c: r.get(c) for c in REQUIRED[sheet]}:
                bad.add(end)
            continue
        out[end] = r
    for end in bad:
        out.pop(end)
        fy, (q, _) = int(end[:4]), QUARTER_OF[end[5:]]
        for fld, (sh, *_rest) in FIELD_MAP.items():
            if sh == sheet:
                gaps.append({'field': fld, 'fiscal_year': fy, 'quarter': q, 'state': 'conflict'})
    return out


def report_disclosures(symbol: str, report: dict[str, list[dict] | None], years: Iterable[int]
                       ) -> tuple[list[Disclosure], list[dict]]:
    """把按报告期三表转成披露记录；无法使用的值逐项记入缺口。"""
    years = set(years)
    cid = company_id(symbol)
    facts: list[Disclosure] = []
    gaps: list[dict] = []
    for sheet in REPORT_FUNCS:
        rows = report.get(sheet)
        fields = [f for f, (sh, *_r) in FIELD_MAP.items() if sh == sheet]
        if rows is None:
            gaps += [{'field': f, 'fiscal_year': y, 'quarter': q, 'state': 'not_fetched'}
                     for f in fields for y in sorted(years) for q in range(1, 5)]
            continue
        by = _by_period(rows, symbol, years, gaps, sheet)
        for y in sorted(years):
            for md, (q, rtype) in QUARTER_OF.items():
                end = f'{y}-{md}'
                r = by.get(end)
                if r is None:
                    if not any(g['fiscal_year'] == y and g['quarter'] == q and g['state'] == 'conflict'
                               and g['field'] in fields for g in gaps):
                        gaps += [{'field': f, 'fiscal_year': y, 'quarter': q, 'state': 'report_missing'} for f in fields]
                    continue
                notice, update = _day(r.get('NOTICE_DATE')), _day(r.get('UPDATE_DATE'))
                problem = None
                if str(r.get('REPORT_TYPE') or '') != rtype:
                    problem = 'format'
                elif (r.get('CURRENCY') or 'CNY') != 'CNY':
                    problem = 'currency_mismatch'
                elif not notice:
                    problem = 'date_unknown'
                elif notice < end:
                    problem = 'bad_date'
                for f in fields:
                    _, col, kind, _zh = FIELD_MAP[f]
                    v = _d(r.get(col))
                    if problem or v is None:
                        gaps.append({'field': f, 'fiscal_year': y, 'quarter': q, 'state': problem or 'not_disclosed',
                                     **({'notice_date': notice} if notice else {})})
                        continue
                    if kind == 'instant':
                        per = CompanyPeriod(cid, y, None if q == 4 else q, 'FY' if q == 4 else 'Q', None, end)
                    else:
                        per = CompanyPeriod(cid, y, None if q == 4 else q, 'FY' if q == 4 else 'YTD', f'{y}-01-01', end)
                    facts.append(Disclosure(per, f, kind, v, 'em_report', f'{symbol}:{end}', notice,
                                            f'em@{update or notice}', 'CNY', 'CNY', col, 'reported', rtype))
    return facts, gaps


def quarterly_values(symbol: str, quarterly: dict[str, list[dict] | None], years: Iterable[int]) -> dict[tuple, dict]:
    """东方财富单季表：{(field, fy, q): {'value', 'update'}}，只用于对账。"""
    years = set(years)
    out: dict[tuple, dict] = {}
    for sheet, rows in (quarterly or {}).items():
        for r in rows or []:
            end = _day(r.get('REPORT_DATE'))
            if not end or int(end[:4]) not in years or end[5:] not in QUARTER_OF:
                continue
            q = QUARTER_OF[end[5:]][0]
            for f, (sh, col, kind, _zh) in FIELD_MAP.items():
                if sh == sheet and kind == 'flow':
                    v = _d(r.get(col))
                    if v is not None:
                        out.setdefault((f, int(end[:4]), q), {'value': v, 'update': _day(r.get('UPDATE_DATE'))})
    return out
