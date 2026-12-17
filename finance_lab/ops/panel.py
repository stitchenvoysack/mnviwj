# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""操作层的数据面板：从样本 CSV 读出全部公司、全部年度的精确分数值。

与任务层共用 ``dataset_reader.read_rows`` 及基准年选样函数（代码规范化、
Fraction 精确值、空值即缺失），但不按单一年度和行业预先过滤，
便于操作之间自由组合（同一程序里可以取不同年份、不同参照系）。
"""
from __future__ import annotations

from fractions import Fraction

from ..metrics_engine import compute_metric
from ..dictionary import canonical_metric_id

YearRow = dict[str, Fraction | None]


class Panel:
    def __init__(self, dataset_sha256: str, rows: dict[str, dict[int, tuple[str, str, YearRow]]], fields: list[str],
                 periods: dict[str, dict[int, dict]] | None = None):
        self.dataset_sha256 = dataset_sha256
        self._rows = rows
        self.fields = list(fields)
        # D-01：各公司各财年的期末日期与披露日期（样本元数据提供；内置样本没有）
        self.periods = periods or {}
        self.quarter_data = {}
        self.edgar_ciks: dict[str, str] = {}
        # 季度主体与币种（B5-1）：{code: {'company_id', 'currency'}}；阻断值 {code: {'2025Q2:revenue': 原因}}
        self.quarter_entities: dict[str, dict] = {}
        self.quarter_blocked: dict[str, dict] = {}
        self.quarter_manifest: dict = {}
        self.disclosure_events = {}
        # B7-6：跨市场样本各公司的原币（{code: 'USD'}）；单一币种样本为空
        self.currencies: dict[str, str] = {}
        self.currency: str | None = None
        self.accounting_standard: str | None = None

    @classmethod
    def from_blob(cls, blob: bytes, meta: dict | None = None) -> 'Panel':
        from ..dataset_reader import read_rows  # G3-2：与任务层同一读取接口
        data = read_rows(blob, meta)
        rows, value_fields = data.rows, data.value_fields
        periods = {str(c): {int(y): dict(v) for y, v in ys.items()}
                   for c, ys in ((meta or {}).get('periods') or {}).items()}
        panel = cls(data.dataset_sha256, rows, value_fields, periods)
        panel.disclosure_events = (meta or {}).get('disclosure_events') or {}
        panel.currencies = {str(c): str(v) for c, v in ((meta or {}).get('company_currency') or {}).items()}
        if meta:  # G3-1：样本币种与会计准则（数值记录用；逐公司、逐年的登记优先）
            from ..currency import normalize
            from ..fin_values import _STANDARD_BY_KIND
            panel.currency = normalize(str(meta.get('currency') or meta.get('unit') or ''))
            panel.accounting_standard = meta.get('accounting_standard') or _STANDARD_BY_KIND.get(str(meta.get('kind') or ''))
        if meta and meta.get('kind') == 'edgar':
            panel.quarter_data = meta.get('quarter_v1', {})
            panel.edgar_ciks = {str(m['code']).split('.')[0]: str(m['cik']) for m in meta.get('members') or []
                                if isinstance(m, dict) and m.get('code') and m.get('cik')}
            panel.quarter_entities = {c: {'company_id': f'SEC:{int(k):010d}', 'currency': 'USD'}
                                      for c, k in panel.edgar_ciks.items()}
        q2 = (meta or {}).get('quarter_v2')
        if q2:  # 按期间清单挂载（任意市场）；同一主体、币种由清单给出
            panel.quarter_data = q2['companies']
            cur = q2['manifest']['currency']
            panel.quarter_entities = {c: {'company_id': e['company_id'], 'currency': cur} for c, e in q2['entities'].items()}
            panel.quarter_blocked = q2.get('blocked') or {}
            panel.quarter_manifest = q2['manifest']
        return panel

    # ---- 基本信息 ----
    @property
    def codes(self) -> list[str]:
        return sorted(self._rows)

    @property
    def years(self) -> list[int]:
        return sorted({y for ym in self._rows.values() for y in ym})

    def period(self, code: str, year: int) -> dict | None:
        return self.periods.get(code, {}).get(year)

    def has_company(self, code: str) -> bool:
        return code in self._rows

    def has_year(self, code: str, year: int) -> bool:
        return year in self._rows.get(code, {})

    def name(self, code: str, year: int | None = None) -> str:
        ym = self._rows[code]
        if year is not None and year in ym:
            return ym[year][0]
        return ym[max(ym)][0]

    def industry(self, code: str, year: int) -> str | None:
        rec = self._rows.get(code, {}).get(year)
        return rec[1] if rec else None

    def industries(self, year: int | None = None) -> list[str]:
        out = {
            rec[1]
            for ym in self._rows.values()
            for y, rec in ym.items()
            if year is None or y == year
        }
        return sorted(out)

    def members(self, year: int, industry: str) -> list[str]:
        """基准年行业归属等于 industry 的公司（与任务层一致：按基准年归属）。"""
        return [c for c in self.codes if self.industry(c, year) == industry]

    def field_has_data(self, field: str) -> bool:
        """该字段在样本中是否至少有一个非空值（有列不等于有数）。"""
        cache = self.__dict__.setdefault('_field_data', {})
        if field not in cache:
            cache[field] = any(rec[2].get(field) is not None for ym in self._rows.values() for rec in ym.values())
        return cache[field]

    def year_map(self, code: str) -> dict[int, YearRow]:
        return {y: dict(rec[2]) for y, rec in self._rows.get(code, {}).items()}

    def raw(self, code: str, field: str, year: int) -> Fraction | None:
        rec = self._rows.get(code, {}).get(year)
        return rec[2].get(field) if rec else None

    def metric(self, code: str, metric_id: str, year: int) -> tuple[Fraction | None, str | None]:
        if year not in self._rows.get(code, {}):
            return None, f'{year} 年无该公司数据'
        val, err = compute_metric(metric_id, self.year_map(code), year)
        if err is not None or val is None:
            return None, err or '缺少必要字段'
        return val, None

    def field_availability(self, code: str, year: int, metrics: list[str], *, use_available_at: bool = True) -> str | None:
        """Latest filing required by the query, including comparative and lagged inputs."""
        from ..dictionary import get_metric
        from ..disclosure import field_available_at
        dates = []
        for metric in metrics:
            mid = canonical_metric_id(metric)
            spec = get_metric(mid).get('expr_spec') or {}
            for field, offsets in spec.get('required') or [(mid, [0])]:
                for offset in offsets:
                    y = year + offset
                    if self.raw(code, field, y) is None:
                        continue  # ordinary missing-value handling remains in evaluate_metric
                    period = self.period(code, y) or {}
                    filed = (field_available_at(period, field) if use_available_at else
                             period.get('field_filed', {}).get(field, period.get('filed')))
                    if not filed:
                        return None
                    dates.append(filed)
        default_period = self.period(code, year) or {}
        default = field_available_at(default_period) if use_available_at else default_period.get('filed')
        return max(dates, default=default)

    def cohort(self, years, metric, *, mode, companies=None, industry=None, as_of: str | None = None,
               legacy_balanced: bool = False, use_available_at: bool = True):
        """Return eligible names and denominators. Missing observations never become zero."""
        if mode not in {'dynamic', 'fixed', 'balanced'} or not years:
            raise ValueError('请选择有效样本范围与年份')
        codes = sorted(set(self.codes if companies is None else companies))
        if not set(codes) <= set(self.codes):
            raise ValueError('指定公司不在当前样本中')
        if industry:
            codes = [c for c in codes if any(self.industry(c, y) == industry for y in years)]
        eligible, reasons = {}, {}
        for y in years:
            eligible[y], reasons[y] = [], {}
            for c in codes:
                if industry and self.has_year(c, y) and self.industry(c, y) != industry:
                    reasons[y][c] = '当年不属于指定行业'
                    continue
                value, why = self.metric(c, metric, y)
                if value is not None and as_of:
                    filed = self.field_availability(c, y, [metric], use_available_at=use_available_at)
                    if not filed or filed > as_of:
                        value, why = None, f'截至 {as_of} 尚未披露或披露日期未知'
                if value is None:
                    reasons[y][c] = why
                else:
                    eligible[y].append(c)
        common = set(codes).intersection(*map(set, eligible.values()))
        return {
            'mode': mode, 'candidates': codes if mode == 'balanced' and legacy_balanced else
                                   (sorted(common) if mode == 'balanced' else codes),
            'periods': [{'year': y, 'roster': codes if mode == 'fixed' else
                         (sorted(common) if mode == 'balanced' else eligible[y]),
                         'effective': sorted(common) if mode == 'balanced' else eligible[y],
                         'excluded': {c: reasons[y].get(c, '其他年度数据不齐')
                                      for c in codes if c in reasons[y] or (mode == 'balanced' and c not in common)}}
                        for y in years],
        }
