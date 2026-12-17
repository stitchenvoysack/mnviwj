# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Shared types for data-source adapters."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any


SEC_SIC_STANDARD = 'SEC SIC（Standard Industrial Classification）'
SEC_SIC_VERSION = 'sec-sic-v1'


def sic_version_key(version: str) -> str:
    """Legacy EDGAR builds used the download date as their SIC mapping version."""
    if isinstance(version, str) and len(version) == 10:
        try:
            if date.fromisoformat(version).isoformat() == version:
                return SEC_SIC_VERSION
        except ValueError:
            pass
    return version


FISCAL_YEAR_RULE = '期末在 6 月及以后记为当年，否则记为上一年'


def fiscal_year_label(period_end: str) -> int:
    """全部市场共用的财年标签（B7-0 冻结）：财年多数月份所在的公历年。

    12 月期末 → 当年；3 月期末（日本多数公司）→ 上一年，与日本「年度」习惯一致；
    6 月期末 → 当年。页面始终同时显示起止日，跨市场按年对齐时注明各家财年截止月。
    """
    d = date.fromisoformat(period_end)
    return d.year if d.month >= 6 else d.year - 1


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _fmt(v: Decimal | None) -> str:
    if v is None:
        return ''
    s = format(v, 'f')
    return s.rstrip('0').rstrip('.') if '.' in s else s


class SourceError(RuntimeError):
    """Structured failure from a data source (network, rate limit, missing data)."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {'code': self.code, 'message': str(self), 'details': self.details}


class BuildCancelled(Exception):
    """用户取消导入。不继承 SourceError，避免被「单家公司取数失败」的处理吞掉。"""


@dataclass
class FieldValue:
    """One canonical field value for one company-year, with where it came from."""

    value: Decimal | None
    state: str  # reported | reported_zero | not_separately_reported | missing
    concept: str | None = None  # source tag actually used, or a derivation formula
    accn: str | None = None  # filing accession number
    form: str | None = None
    filed: str | None = None
    period_end: str | None = None
    note: str | None = None

    period_start: str | None = None

    def provenance(self) -> dict[str, Any]:
        d = asdict(self)
        d['value'] = None if self.value is None else str(self.value)
        return {k: v for k, v in d.items() if v is not None}


@dataclass
class CompanyYear:
    code: str
    name: str
    year: int
    period_end: str
    accn: str
    fields: dict[str, FieldValue] = field(default_factory=dict)
    filed: str | None = None


@dataclass(frozen=True, slots=True)
class CompanyPeriod:
    """An issuer's reporting window. FY labels need not match calendar years."""
    company_id: str
    fiscal_year: int
    fiscal_quarter: int | None
    period_type: str
    period_start: str | None
    period_end: str

    def __post_init__(self):
        if not self.company_id or type(self.fiscal_year) is not int or not 1 <= self.fiscal_year <= 9999:
            raise ValueError('无效公司或财年')
        if self.period_type == 'FY':
            if self.fiscal_quarter is not None:
                raise ValueError('年报不应指定财季')
        elif (self.period_type not in ('Q', 'YTD') or type(self.fiscal_quarter) is not int
              or not 1 <= self.fiscal_quarter <= 4):
            raise ValueError('无效期间或财季')
        end = date.fromisoformat(self.period_end)
        if self.period_start is not None and date.fromisoformat(self.period_start) > end:
            raise ValueError('期间起止日错误')


@dataclass(frozen=True, slots=True)
class Disclosure:
    """A single reported observation, with immutable origin and exact amount."""
    period: CompanyPeriod
    field: str
    kind: str
    value: Decimal
    source: str
    accession: str
    filed_at: str | None
    revision_id: str
    currency: str
    unit: str
    tag: str
    basis: str
    form: str
    scope: str = 'consolidated'
    available_at: str | None = None

    def __post_init__(self):
        if self.kind not in ('instant', 'flow') or not self.value.is_finite():
            raise ValueError('字段属性或金额无效')
        if self.kind == 'instant' and self.period.period_start is not None:
            raise ValueError('时点值不能有期间起始日')
        if self.kind == 'flow' and self.period.period_type != 'FY' and not self.period.period_start:
            raise ValueError('季度流量必须标明起始日')
        if self.filed_at and date.fromisoformat(self.filed_at) < date.fromisoformat(self.period.period_end):
            raise ValueError('披露日早于报告期末')
        if self.available_at:
            available = date.fromisoformat(self.available_at)
            if self.filed_at and available < date.fromisoformat(self.filed_at):
                raise ValueError('版本可用日不得早于原始披露日')
        if not all((self.field, self.source, self.accession, self.revision_id, self.currency,
                    self.unit, self.tag, self.basis, self.form, self.scope)):
            raise ValueError('披露记录缺少来源或口径')

    @property
    def key(self):
        return (self.period, self.field, self.kind, self.currency, self.unit, self.scope, self.source)
