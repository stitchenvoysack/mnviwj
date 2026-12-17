# free signals: https://194-242-56-10.sslip.io/m/gh
"""Single-quarter and trailing flows. Preserve exact inputs, never splice filing vintages."""
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from .sources.base import Disclosure


@dataclass(frozen=True)
class Quarter:
    year: int
    quarter: int
    start: str | None
    end: str
    value: Fraction
    inputs: tuple[Disclosure, ...]
    method: str
    # 直接披露与累计差分只差披露取整时，取直接披露值，并在这里记下差分结果与差额
    rounding: dict | None = None
    use_available_at: bool = True

    @property
    def available_on(self):
        from .disclosure import available_at
        dates = [(available_at(f) if self.use_available_at else f.filed_at) for f in self.inputs]
        return max(dates) if all(dates) else None

    @property
    def series(self):
        return _series(self.inputs[0])


def _series(f):
    return (f.period.company_id, f.field, f.kind, f.currency, f.unit, f.scope, f.source, f.tag)


def _days(start, end):
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def rounding_unit(*values) -> int:
    """披露取整的单位：所有输入都是它的整数倍的最大 10 的幂（最多到百万）。"""
    for exp in range(6, 0, -1):
        unit = 10 ** exp
        if all(Fraction(v) % unit == 0 for v in values):
            return unit
    return 1


def single_quarter(current: Disclosure, previous: Disclosure | None = None,
                   *, direct: Disclosure | None = None, use_available_at: bool = True) -> Quarter:
    p = current.period
    q = p.fiscal_quarter or 4
    value = Fraction(current.value)
    start = p.period_start
    inputs = (current,)
    method = 'reported'
    if current.kind == 'instant' or p.period_type == 'Q' or q == 1:
        if previous or direct:
            raise ValueError('时点、单季或首季不做差分')
    else:
        if not previous or not start:
            raise ValueError('缺少同口径前期累计值')
        if _series(previous) != _series(current):
            a, b = _series(previous), _series(current)
            what = '科目标签' if a[7] != b[7] and a[:7] == b[:7] else '口径'
            raise ValueError(f'缺少同口径前期累计值：前期累计与本期{what}不一致（{a[7]} 与 {b[7]}）')
        prev = previous.period
        if abs(_days(start, p.period_end) - q*91) > 16 or abs(_days(start, prev.period_end) - (q-1)*91) > 16:
            raise ValueError('累计期间跨度异常')
        if prev.period_type != 'YTD' or prev.fiscal_year != p.fiscal_year or prev.fiscal_quarter != q-1 or prev.period_start != start:
            raise ValueError('累计期间或修订口径不兼容')
        if any(x.basis == 'comparative' for x in (current, previous)):
            raise ValueError('比较数据需要单独核对口径')
        if any(x.basis == 'amendment' for x in (current, previous)) and (
                current.accession, current.revision_id, current.basis) != (previous.accession, previous.revision_id, previous.basis):
            raise ValueError('累计值来自不同修订版本，不能直接差分')
        start = (date.fromisoformat(prev.period_end) + timedelta(days=1)).isoformat()
        value -= Fraction(previous.value)
        method = 'difference'
        inputs += (previous,)
    if current.kind == 'flow' and (not start or not 77 <= _days(start, p.period_end) <= 105):
        raise ValueError('非常规财季，需核实财年变动')
    result = Quarter(p.fiscal_year, q, start, p.period_end, value, inputs, method,
                     use_available_at=use_available_at)
    if direct:
        if direct.period.period_type != 'Q':
            raise ValueError('必须提供单季披露')
        if (direct.accession, direct.revision_id, direct.basis) != (
                current.accession, current.revision_id, current.basis):
            raise ValueError('单季和累计值来自不同披露版本')
        actual = single_quarter(direct, use_available_at=use_available_at)
        if (actual.series, actual.year, actual.quarter, actual.start, actual.end) != (
                result.series, result.year, result.quarter, result.start, result.end):
            raise ValueError('直接披露与累计差分存在冲突，请核对')
        if actual.value != result.value:
            # 三个输入各自四舍五入到同一单位时，差分与直接披露最多相差一个单位（每个误差不超过半个单位）
            unit = rounding_unit(*(f.value for f in (direct, *inputs)))
            if unit == 1 or abs(actual.value - result.value) > unit:
                raise ValueError('直接披露与累计差分存在冲突，请核对')
            return Quarter(actual.year, actual.quarter, actual.start, actual.end, actual.value, actual.inputs,
                           actual.method, rounding={'calculated': result.value, 'difference': actual.value - result.value,
                                                    'unit': unit, 'inputs': inputs}, use_available_at=use_available_at)
        return actual
    return result


def trailing_flow(points):
    if len(points) != 4:
        raise ValueError('需要连续四个季度')
    if any(x.series != points[0].series or not x.start or x.inputs[0].kind != 'flow' for x in points):
        raise ValueError('TTM 要求同一口径的流量')
    if any(f.basis in ('amendment', 'comparative') for x in points for f in x.inputs):
        raise ValueError('修订或比较数据需要单独核对后才能计算 TTM')
    for a, b in zip(points, points[1:]):
        if (b.year*4+b.quarter != a.year*4+a.quarter+1 or
                _days(a.end, b.start) != 2):
            raise ValueError('四季不连续')
    if not 350 <= _days(points[0].start, points[-1].end) <= 380:
        raise ValueError('财年跨度异常')
    return sum((x.value for x in points), Fraction())


def trailing_margin(profits, revenues):
    profit, revenue = trailing_flow(profits), trailing_flow(revenues)
    for p, r in zip(profits, revenues):
        a, b = p.inputs[0], r.inputs[0]
        if (a.field != 'profit' or b.field != 'revenue' or p.series[0] != r.series[0]
                or p.series[3:7] != r.series[3:7] or (p.year, p.quarter, p.start, p.end)
                != (r.year, r.quarter, r.start, r.end)):
            raise ValueError('净利润和收入的主体、期间或口径不一致')
    if not revenue:
        raise ValueError('营业收入为零')
    return 100 * profit / revenue


@dataclass(frozen=True)
class WindowResult:
    method: str
    value: Fraction
    points: tuple[Quarter, ...]

    @property
    def available_on(self):
        dates = [p.available_on for p in self.points]
        return max(dates) if all(dates) else None


def quarter_change(current: Quarter, baseline: Quarter, *, mode: str) -> WindowResult:
    """Absolute change in original units, including cases with zero or negative baseline."""
    if mode not in ('yoy', 'qoq'):
        raise ValueError('仅支持同比或环比')
    gap = (current.year - baseline.year)*4 + current.quarter - baseline.quarter
    if current.series != baseline.series or gap != (4 if mode == 'yoy' else 1):
        raise ValueError('请使用同口径上年同季或上一财季')
    if any(f.basis in ('amendment', 'comparative') for p in (baseline, current) for f in p.inputs):
        raise ValueError('修订或比较数据需要先核对')
    days = _days(baseline.end, current.end) - 1
    if mode == 'yoy' and not 350 <= days <= 380:
        raise ValueError('财年跨度变化，无法直接同比')
    if mode == 'qoq' and (not 77 <= days <= 105 or
                          (current.start and _days(baseline.end, current.start) != 2)):
        raise ValueError('财季不连续')
    return WindowResult(mode + '_delta', current.value - baseline.value, (baseline, current))


def ttm(points) -> WindowResult:
    quarters = tuple(points)
    return WindowResult('sum_four_quarters', trailing_flow(quarters), quarters)
