"""G3-1：财务数值记录与可比性判断（财务领域层）。

操作层每算出一个值，都在这里登记成一条数值记录，把值和它的含义绑在一起：
指标、精确值、单位、币种、公司、期间起止、口径、可得日期、会计准则和证据编号；
没有值时写明原因。比较、排名、求差、走势共用 ``comparability_error`` 判断能否放在一起算。

只在操作集 g3-ops-v6 起写入结果；旧版本的结果按原样复算，不补写（见 ops.engine.VALUE_VERSIONS）。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from .dictionary import canonical_metric_id, get_metric

VALUE_CONTRACT = 'fin-value-v1'
MONEY_UNIT = '元'  # 指标字典里的金额单位：1 个货币单位（原币），不是人民币
# 样本没有逐年登记会计准则时，按市场默认（日本样本逐年读取 EDINET 的 AccountingStandardsDEI）
_STANDARD_BY_CURRENCY = {'CNY': '中国企业会计准则', 'USD': 'US GAAP', 'KRW': 'K-IFRS'}
_STANDARD_BY_KIND = {'edgar': 'US GAAP', 'opendart': 'K-IFRS', 'akshare_em': '中国企业会计准则'}


def is_money(unit: str | None) -> bool:
    return unit == MONEY_UNIT


def basis_of(args: dict, mid: str | None = None) -> dict[str, Any]:
    """一步操作的口径：频率、季度口径、对齐方式、变换与截止日。年度按年份参数的旧写法视为年报口径。"""
    from .periods import normalize_period, normalize_transform
    from .period_values import metric_kind
    if 'period' not in args:
        return {'frequency': 'annual', 'basis': 'reported', 'alignment': 'fiscal', 'transform': 'level', 'as_of': None}
    unit = get_metric(canonical_metric_id(mid))['unit'] if mid else MONEY_UNIT
    try:
        p = normalize_period(args['period'], kinds={metric_kind(mid, args['period'].get('frequency'))} if mid else {'flow'})
        t = normalize_transform(args.get('transform'), period=p, unit=unit)
    except Exception:  # 口径非法时由校验报告，这里只做记录
        p, t = dict(args['period']), dict(args.get('transform') or {})
    tr = t.get('type', 'level')
    if tr != 'level':
        tr += ':' + str(t.get('comparison')) + (f":{t['base']}" if t.get('base') else '')
    return {'frequency': p.get('frequency'), 'basis': p.get('basis', 'reported'), 'alignment': p.get('alignment', 'fiscal'),
            'transform': tr, 'as_of': p.get('as_of')}


def standard_of(panel, code: str, fiscal_year: int | None) -> str | None:
    per = panel.period(code, fiscal_year) if fiscal_year is not None else None
    if per and per.get('accounting_standard'):
        return str(per['accounting_standard'])
    std = getattr(panel, 'accounting_standard', None)
    if std:
        return std
    cur = currency_of(panel, code)
    return _STANDARD_BY_CURRENCY.get(cur or '')


def currency_of(panel, code: str) -> str | None:
    return panel.currencies.get(code) or getattr(panel, 'currency', None)


def value_id(code: str, mid: str, key: str, basis: dict) -> str:
    raw = json.dumps([code, mid, key, basis], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return 'V' + hashlib.sha256(raw.encode()).hexdigest()[:12]


def record(panel, *, code: str, mid: str, unit: str, value: dict | None, reason: str | None, key: str,
           label: str | None, fiscal_year: int | None, quarter: int | None = None, start: str | None = None,
           end: str | None = None, filed: str | None = None, basis: dict, evidence: Iterable[Any] = ()) -> dict:
    """一条数值记录。value 是操作层的 {'value','fraction'}；没有值时 reason 必须写明原因。"""
    per = (panel.period(code, fiscal_year) or {}) if fiscal_year is not None else {}
    ev = []
    for e in evidence:
        if isinstance(e, dict):
            ev += [str(f) for f in e.get('filings') or [] if f]
        elif e:
            ev.append(str(e))
    if not ev and value is not None and basis['frequency'] == 'annual' and fiscal_year is not None:
        ev = [str(per['accn'])] if per.get('accn') else [f'row:{code}:{fiscal_year}']  # 冻结样本中的该行
    rec = {
        'id': value_id(code, mid, key, basis), 'company': code, 'metric_id': mid, 'unit': unit,
        'currency': currency_of(panel, code) if is_money(unit) else None,
        'value': value, 'missing_reason': None if value is not None else (reason or '缺少数据'),
        'period': {'key': key, 'label': label, 'fiscal_year': fiscal_year, **({'quarter': quarter} if quarter else {}),
                   'start': start or per.get('period_start'), 'end': end or per.get('period_end')},
        'basis': basis, 'available_on': filed or per.get('filed'),
        'accounting_standard': standard_of(panel, code, fiscal_year),
        'evidence': list(dict.fromkeys(ev)),
    }
    return rec


# ---------------------------------------------------------------- 可比性
def money_conflict_message(names: Iterable[str], currencies: Iterable[str], *, what: str = '比较大小、排名、筛选或合计') -> str:
    names = list(dict.fromkeys(n for n in names if n))
    kinds = sorted(set(currencies))
    return (f'{"、".join(names) or "所选指标"}是金额，所涉公司币种不同（{"、".join(kinds)}），不做汇率换算，'
            f'不能跨币种{what}。可改问比率（如营业利润率、净利率）或增速。')


def comparability_error(values: list[dict], purpose: str) -> dict | None:
    """一组要放在一起算的数值能否比较。purpose：rank（排名/比较）、diff（求差）、trend（走势）。

    只看有值的记录：同一单位、同一口径；金额还须同一币种。不可比时返回 {'code','message'}。"""
    vals = [v for v in values if v.get('value') is not None]
    if len(vals) < 2:
        return None
    units = sorted({v['unit'] for v in vals})
    if len(units) > 1:
        return {'code': 'unit_mismatch', 'message': f'单位不同（{"、".join(units)}），不能放在一起{_PURPOSE[purpose]}'}
    sigs = {json.dumps({k: x for k, x in v['basis'].items() if k != 'as_of'}, sort_keys=True) for v in vals}
    if len(sigs) > 1:
        return {'code': 'basis_mismatch', 'message': f'期间口径不同，不能放在一起{_PURPOSE[purpose]}'}
    if is_money(units[0]):
        curs = {v.get('currency') or '?' for v in vals}
        if len(curs) > 1:
            names = [get_metric(v['metric_id'])['zh_name'] for v in vals]
            return {'code': 'mixed_currency', 'currencies': sorted(curs),
                    'message': money_conflict_message(names, curs, what=_PURPOSE[purpose])}
    return None


_PURPOSE = {'rank': '比较大小、排名、筛选或合计', 'diff': '相减', 'trend': '看走势'}


def summary(values: list[dict]) -> dict[str, Any]:
    """结果级的口径摘要（写进结果并计入结果摘要）：币种、单位、口径、会计准则。"""
    avail = [v for v in values if v.get('value') is not None] or values
    curs = sorted({v['currency'] for v in avail if v.get('currency')})
    stds = sorted({v['accounting_standard'] for v in avail if v.get('accounting_standard')})
    bases = []
    for v in avail:
        if v['basis'] not in bases:
            bases.append(v['basis'])
    return {'contract': VALUE_CONTRACT, 'units': sorted({v['unit'] for v in avail}),
            'currency': curs[0] if len(curs) == 1 else ('MIXED' if curs else None),
            'basis': bases[0] if len(bases) == 1 else bases, 'accounting_standards': stds,
            'n_values': len(values), 'n_missing': sum(v.get('value') is None for v in values)}
