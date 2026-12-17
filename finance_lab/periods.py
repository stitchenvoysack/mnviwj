"""B1: immutable period ledger. Annual compatibility, version selection and reconciliation."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from fractions import Fraction

from .sources.base import CompanyPeriod, Disclosure

VERSION = 'company-period-v1'


def encode(fact: Disclosure) -> str:
    raw = asdict(fact)
    if raw.get('available_at') is None:
        raw.pop('available_at', None)
    return json.dumps(raw, ensure_ascii=False, default=str, sort_keys=True, separators=(',', ':'))


def decode(payload: str) -> Disclosure:
    raw = json.loads(payload)
    raw['period'] = CompanyPeriod(**raw['period'])
    raw['value'] = Decimal(raw['value'])
    return Disclosure(**raw)


def snapshot_id(payloads):
    digest = hashlib.sha256(VERSION.encode())
    for item in sorted(payloads):
        digest.update(b'\n')
        digest.update(item.encode())
    return digest.hexdigest()


def select_disclosures(facts, *, as_of: str, policy='latest'):
    """One source and scope per key. Unknown filing dates are never historical evidence."""
    from .disclosure import available_at
    cutoff = date.fromisoformat(as_of)
    if policy not in ('original', 'latest'):
        raise ValueError('未知披露版本选择方式')
    groups = {}
    for f in facts:
        available = available_at(f)
        if not available or date.fromisoformat(available) > cutoff:
            continue
        if policy == 'original' and f.basis in {'amendment', 'comparative'}:
            continue
        groups.setdefault(f.key, []).append(f)
    chosen = []
    for group in groups.values():
        when = (max if policy == 'latest' else min)(date.fromisoformat(available_at(f)) for f in group)
        same_day = [f for f in group if date.fromisoformat(available_at(f)) == when]
        if len({f.value for f in same_day}) != 1:
            raise ValueError('同日披露数值冲突，请核对申报版本')
        chosen.append(min(same_day, key=encode))
    return sorted(chosen, key=encode)


def annual_disclosures(panel, provenance):
    """Audit an EDGAR annual snapshot against field-level provenance, including later filings."""
    from .sources.edgar.concepts import CONCEPTS
    for code in panel.codes:
        cik = panel.edgar_ciks[code]
        for y in panel.year_map(code):
            period = panel.period(code, y)
            fields = provenance['values'][code + '.US'][str(y)]
            for field in panel.fields:
                data = fields[field]
                value = data.get('value')
                if panel.raw(code, field, y) != (None if value is None else Fraction(value)):
                    raise ValueError(f'{code} {y} {field} 报表和来源值不符')
                if value is None:
                    continue
                if data.get('period_end') != period['period_end']:
                    raise ValueError(f'{code} {y} {field} 来源期末不符')
                window = CompanyPeriod(f'SEC:{int(cik):010d}', y, None, 'FY',
                                       data.get('period_start'), period['period_end'])
                accn = data['accn']
                basis = 'comparative' if accn != period['accn'] else 'reported'
                yield Disclosure(window, field, CONCEPTS[field]['kind'], Decimal(value),
                                 'SEC', accn, data.get('filed'), accn, 'USD', 'USD',
                                 data['concept'], basis, data['form'])


# ---------------------------------------------------------------- B4-R1 期间契约
#
# 计划步骤里的期间参数。年度水平值仍走原有按年份的取数路径（旧计划、旧复算包不变）；
# 季度和带变换的计算走统一期间取值（period_values.py）。

PERIOD_CONTRACT = 'period-v1'
MAX_PERIOD_POINTS = 20
QUARTER_ZH = '一二三四'
BASIS_ZH = {'single': '单季', 'ytd': '年初至今', 'ttm': '滚动四季', 'reported': ''}
COMPARISON_ZH = {'previous': '环比', 'yoy': '同比', 'base_period': '较基期'}
LEGACY_QUARTER_MODES = {'level': '单季', 'ttm': '滚动四季', 'yoy': '比上年同季增减', 'qoq': '比上一季增减'}

_KEY_Q = __import__('re').compile(r'^(\d{4})Q([1-4])$')
_KEY_Y = __import__('re').compile(r'^(\d{4})$')


class PeriodError(ValueError):
    """期间或变换不合法。code 是稳定的错误码，path 指出出错的位置，options 给出合法取值。"""

    def __init__(self, code: str, message: str, path: str = 'period', options=None):
        super().__init__(message)
        self.code, self.message, self.path, self.options = code, message, path, options


# 错误码与含义（冻结，供模型修正和测试使用）
PERIOD_ERRORS = {
    'bad_period': '期间必须是对象，只能包含 frequency、basis、range、alignment、as_of',
    'bad_frequency': 'frequency 只能是 annual 或 quarter',
    'bad_basis': '该频率不支持所选取值口径',
    'basis_not_for_stock': '资产、负债等时点余额只能取期末值，不能做单季差分、累计或滚动四季',
    'mixed_kinds': '流量指标和时点余额不能放在同一个季度计算步骤里',
    'metric_not_quarterly': '该指标还不能按季度计算',
    'no_quarter_data': '当前快照没有季度数据',
    'bad_range': 'range 必须是 latest、span 或 list 之一',
    'bad_period_key': '期间写法不对：年度写 2025，季度写 2025Q2',
    'range_too_long': f'一次最多 {MAX_PERIOD_POINTS} 期',
    'bad_alignment': 'alignment 只能是 fiscal 或 calendar，年度只能按财年',
    'bad_as_of': 'as_of 必须是 YYYY-MM-DD',
    'bad_transform': 'transform 只能包含 type、comparison、base，type 为 level、difference 或 growth_rate',
    'base_requires_period': '比较基期时必须给出 base 期间',
    'growth_of_ratio': '比率类指标不算增长率，请改用差额（百分点）',
    'single_period_only': '该操作只能取一个期间',
    'op_period_unsupported': '该操作还不支持期间参数',
    'period_conflict': '给了 period 就不要再给年份参数',
}


def parse_key(key, frequency: str):
    """'2025Q2' → (2025, 2)；年度 '2025' 或 2025 → (2025, None)。"""
    s = str(key)
    m = (_KEY_Q if frequency == 'quarter' else _KEY_Y).match(s)
    if not m:
        raise PeriodError('bad_period_key', f'{PERIOD_ERRORS["bad_period_key"]}：{key!r}', 'period.range')
    return (int(m.group(1)), int(m.group(2))) if frequency == 'quarter' else (int(m.group(1)), None)


def key_of(year: int, quarter: int | None) -> str:
    return f'{year}Q{quarter}' if quarter else str(year)


def key_index(year: int, quarter: int | None) -> int:
    return year * 4 + quarter - 1 if quarter else year


def key_from_index(i: int, frequency: str) -> str:
    return key_of(*divmod(i, 4)[:1], divmod(i, 4)[1] + 1) if frequency == 'quarter' else str(i)


def period_label(key: str, frequency: str, alignment: str = 'fiscal') -> str:
    y, q = parse_key(key, frequency)
    if q is None:
        return f'{y} 年'
    return f'{y} 年第{QUARTER_ZH[q - 1]}季度' if alignment == 'calendar' else f'{y} 财年第{QUARTER_ZH[q - 1]}季度'


def normalize_period(raw, *, kinds: set[str]) -> dict:
    """校验并补全期间参数。kinds 是本步骤指标的类型集合（flow / stock）。"""
    if not isinstance(raw, dict) or set(raw) - {'frequency', 'basis', 'range', 'alignment', 'as_of'}:
        raise PeriodError('bad_period', PERIOD_ERRORS['bad_period'])
    freq = raw.get('frequency')
    if freq not in ('annual', 'quarter'):
        raise PeriodError('bad_frequency', PERIOD_ERRORS['bad_frequency'], 'period.frequency', ['annual', 'quarter'])
    if freq == 'quarter' and len(kinds) > 1:
        raise PeriodError('mixed_kinds', PERIOD_ERRORS['mixed_kinds'], 'metrics')
    stock = kinds == {'stock'}
    allowed = ['reported'] if freq == 'annual' or stock else ['single', 'ytd', 'ttm']
    basis = raw.get('basis') or allowed[0]
    if basis not in allowed:
        code = 'basis_not_for_stock' if stock and basis in ('single', 'ytd', 'ttm') else 'bad_basis'
        raise PeriodError(code, f'{PERIOD_ERRORS[code]}（可选：{"、".join(allowed)}）', 'period.basis', allowed)
    alignment = raw.get('alignment') or 'fiscal'
    if alignment not in ('fiscal', 'calendar') or (freq == 'annual' and alignment != 'fiscal'):
        raise PeriodError('bad_alignment', PERIOD_ERRORS['bad_alignment'], 'period.alignment', ['fiscal', 'calendar'])
    rng = raw.get('range') or {'type': 'latest', 'count': 1}
    if not isinstance(rng, dict) or rng.get('type') not in ('latest', 'span', 'list'):
        raise PeriodError('bad_range', PERIOD_ERRORS['bad_range'], 'period.range', ['latest', 'span', 'list'])
    if rng['type'] == 'latest':
        n = rng.get('count', 1)
        if set(rng) - {'type', 'count'} or type(n) is not int or n < 1:
            raise PeriodError('bad_range', 'latest 需要正整数 count', 'period.range.count')
        if n > MAX_PERIOD_POINTS:
            raise PeriodError('range_too_long', PERIOD_ERRORS['range_too_long'], 'period.range.count')
        rng = {'type': 'latest', 'count': n}
    elif rng['type'] == 'span':
        if set(rng) != {'type', 'start', 'end'}:
            raise PeriodError('bad_range', 'span 需要 start 和 end', 'period.range')
        a, b = (key_index(*parse_key(rng[k], freq)) for k in ('start', 'end'))
        if a > b:
            raise PeriodError('bad_range', 'span 的 start 不能晚于 end', 'period.range')
        if b - a + 1 > MAX_PERIOD_POINTS:
            raise PeriodError('range_too_long', PERIOD_ERRORS['range_too_long'], 'period.range')
        rng = {'type': 'span', 'start': key_of(*parse_key(rng['start'], freq)), 'end': key_of(*parse_key(rng['end'], freq))}
    else:
        ps = rng.get('periods')
        if set(rng) != {'type', 'periods'} or not isinstance(ps, list) or not ps:
            raise PeriodError('bad_range', 'list 需要非空的 periods 数组', 'period.range')
        if len(ps) > MAX_PERIOD_POINTS:
            raise PeriodError('range_too_long', PERIOD_ERRORS['range_too_long'], 'period.range')
        keys = sorted({key_of(*parse_key(k, freq)) for k in ps}, key=lambda k: key_index(*parse_key(k, freq)))
        rng = {'type': 'list', 'periods': keys}
    out = {'frequency': freq, 'basis': basis, 'range': rng, 'alignment': alignment}
    if raw.get('as_of') is not None:
        try:
            date.fromisoformat(raw['as_of'])
        except (TypeError, ValueError):
            raise PeriodError('bad_as_of', PERIOD_ERRORS['bad_as_of'], 'period.as_of') from None
        out['as_of'] = raw['as_of']
    return out


def normalize_transform(raw, *, period: dict, unit: str) -> dict:
    if raw is None:
        return {'type': 'level'}
    if not isinstance(raw, dict) or set(raw) - {'type', 'comparison', 'base'} or raw.get('type') not in (
            'level', 'difference', 'growth_rate'):
        raise PeriodError('bad_transform', PERIOD_ERRORS['bad_transform'], 'transform',
                          ['level', 'difference', 'growth_rate'])
    if raw['type'] == 'level':
        if set(raw) != {'type'}:
            raise PeriodError('bad_transform', 'level 不需要 comparison 或 base', 'transform')
        return {'type': 'level'}
    comp = raw.get('comparison')
    if comp not in ('previous', 'yoy', 'base_period'):
        raise PeriodError('bad_transform', 'comparison 只能是 previous、yoy 或 base_period', 'transform.comparison',
                          ['previous', 'yoy', 'base_period'])
    if raw['type'] == 'growth_rate' and unit in ('%', 'percentage_point', 'pp_plain', 'ratio'):
        raise PeriodError('growth_of_ratio', PERIOD_ERRORS['growth_of_ratio'], 'transform.type', ['difference'])
    out = {'type': raw['type'], 'comparison': comp}
    if comp == 'base_period':
        if raw.get('base') is None:
            raise PeriodError('base_requires_period', PERIOD_ERRORS['base_requires_period'], 'transform.base')
        out['base'] = key_of(*parse_key(raw['base'], period['frequency']))
    elif 'base' in raw:
        raise PeriodError('bad_transform', '只有 base_period 需要 base', 'transform.base')
    if period['frequency'] == 'annual' and comp == 'yoy':
        out['comparison'] = 'previous'  # 年度的上一期就是上年同期
    return out


def measure_zh(zh_name: str, period: dict | None, transform: dict | None, *, stock: bool = False) -> str:
    """“单季营业收入同比增速”“滚动四季销售净利率”“季末资产负债率”。"""
    if not period or period['frequency'] == 'annual':
        prefix = ''
    else:
        prefix = '季末' if stock else BASIS_ZH[period['basis']]
    t = transform or {'type': 'level'}
    if t['type'] == 'level':
        return prefix + zh_name
    comp = COMPARISON_ZH[t['comparison']] if period and period['frequency'] == 'quarter' or t['comparison'] == 'base_period' \
        else '同比'
    if t['comparison'] == 'base_period':
        comp = f'较{period_label(t["base"], period["frequency"], period.get("alignment", "fiscal"))}'
    return prefix + zh_name + comp + ('增速' if t['type'] == 'growth_rate' else '变化')


def transform_unit(unit: str, transform: dict | None) -> str:
    t = (transform or {}).get('type', 'level')
    if t == 'growth_rate':
        return '%'
    if t == 'difference' and unit == '%':
        return 'percentage_point'
    return unit
