"""B4-R2：统一期间取值。

先解析实际日历和要展示的期间，再展开依赖（同比要上年同季、滚动四季要前三季），按截止日筛选已披露的
原始季报，计算基础值、窗口值和变化，最后只返回展示区间。每个值记录实际起止日、最晚可用日、计算方式、
申报编号和缺失原因。

年度取值沿用面板原有的 ``Panel.metric``；季度取值只用快照里冻结的原始披露（``Panel.quarter_data``），
复用 ``quarters.py`` 的单季差分、取整容差和滚动四季规则。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from functools import lru_cache
from typing import Any

from .dictionary import canonical_metric_id, get_metric
from .metrics_engine import evaluate_metric
from .periods import (PeriodError, decode, key_from_index, key_index, measure_zh, parse_key, period_label,
                      transform_unit)
from .quarters import single_quarter, trailing_flow

QUARTER_FIELDS = ('revenue', 'cost_of_revenue', 'profit', 'parent_profit', 'operating_cash_flow', 'assets',
                  'total_liabilities')
STOCK_FIELDS = {'assets', 'total_liabilities'}


def _quarter_fields(mid: str) -> tuple[str, list[str]] | str:
    """季度可算时返回 (flow|stock, 所需字段)，否则返回原因。"""
    if mid in QUARTER_FIELDS:
        return ('stock' if mid in STOCK_FIELDS else 'flow'), [mid]
    spec = get_metric(mid).get('expr_spec') or {}
    req = spec.get('required') or []
    if len(req) == 1 and req[0][0] in QUARTER_FIELDS and list(req[0][1]) == [-1, 0]:
        return (f'{get_metric(mid)["zh_name"]}是年度指标；季度请改用 {req[0][0]} 加 '
                'transform={type: growth_rate, comparison: yoy}')
    if not req or any(f not in QUARTER_FIELDS or list(o) != [0] for f, o in req):
        return f'{get_metric(mid)["zh_name"]}还不能按季度计算'
    kinds = {'stock' if f in STOCK_FIELDS else 'flow' for f, _ in req}
    if len(kinds) != 1:
        return f'{get_metric(mid)["zh_name"]}混用流量和余额，不能按季度计算'
    return kinds.pop(), [f for f, _ in req]


@lru_cache(maxsize=1)
def _quarter_metric_ids() -> tuple[str, ...]:
    from .dictionary import INDICATOR_DICTIONARY
    return tuple(m for m in INDICATOR_DICTIONARY if not isinstance(_quarter_fields(m), str))


def growth_base(mid: str) -> str | None:
    """年度同比增速指标对应的季度字段（revenue_growth_pct → revenue）。"""
    req = (get_metric(mid).get('expr_spec') or {}).get('required') or []
    if len(req) == 1 and req[0][0] in QUARTER_FIELDS and list(req[0][1]) == [-1, 0]:
        return req[0][0]
    return None


def quarter_metrics() -> list[str]:
    return list(_quarter_metric_ids())


def metric_plan(mid: str) -> tuple[str, list[str]]:
    """季度可算的指标：返回 (flow|stock, 所需字段)。比率只接受同一期间、同为流量或同为余额的字段。"""
    got = _quarter_fields(canonical_metric_id(mid))
    if isinstance(got, str):
        raise PeriodError('metric_not_quarterly', got, 'metrics', quarter_metrics())
    return got


def metric_kind(mid: str, frequency: str) -> str:
    """年度不区分（统一视为 flow）；季度按 metric_plan。"""
    return metric_plan(mid)[0] if frequency == 'quarter' else 'flow'


@dataclass
class Value:
    value: Fraction | None
    reason: str | None = None
    start: str | None = None
    end: str | None = None
    filed: str | None = None
    method: str = ''
    evidence: list[dict] = field(default_factory=list)


def _cal_key(start: str | None, end: str) -> tuple[int, int]:
    """自然季度：按期间中点所在的季度。"""
    e = date.fromisoformat(end)
    s = date.fromisoformat(start) if start else date.fromordinal(e.toordinal() - 90)
    mid = date.fromordinal((s.toordinal() + e.toordinal()) // 2)
    return mid.year, (mid.month - 1) // 3 + 1


def _available_at(fact: Disclosure) -> str | None:
    from .disclosure import available_at
    return available_at(fact)


def _latest_disclosure(facts: list, *, check_values: bool = True, date_fn=_available_at) -> Disclosure | None:
    if not facts:
        return None
    latest = max(date_fn(f) for f in facts)
    same_day = [f for f in facts if date_fn(f) == latest]
    if check_values and len({f.value for f in same_day}) != 1:
        raise ValueError('同日披露数值冲突，请核对申报版本')
    from .periods import encode
    return min(same_day, key=encode)


def _next_disclosure(facts: list, *, date_fn=_available_at) -> Disclosure | None:
    if not facts:
        return None
    from .periods import encode
    first = min(date_fn(f) for f in facts)
    return min((f for f in facts if date_fn(f) == first), key=encode)


class QuarterBook:
    """一家公司冻结的季度披露。所有取值都从这里来，按截止日过滤。"""

    def __init__(self, panel, code: str, as_of: str | None, *, use_available_at: bool = True):
        self.panel, self.code, self.as_of = panel, code, as_of
        self.use_available_at = use_available_at
        self.data = (panel.quarter_data or {}).get(code, {})
        ent = panel.quarter_entities.get(code) or {}
        self.cik, self.currency = ent.get('company_id'), ent.get('currency')
        self.blocked = (panel.quarter_blocked or {}).get(code, {})
        self.revised: dict[str, str] = {}  # 旧版重放的来源更新提示：申报编号 → 更新日
        self.restatements: dict[tuple, dict] = {}
        self._obs: dict[tuple[str, int], dict] = {}
        self._cache: dict[tuple, Any] = {}

    def _date(self, fact: Disclosure) -> str | None:
        return _available_at(fact) if self.use_available_at else fact.filed_at

    def years(self) -> list[int]:
        return sorted(int(y) for y in self.data)

    def obs(self, fld: str, fy: int) -> dict:
        k = (fld, fy)
        if k not in self._obs:
            from .periods import encode
            versions: dict[tuple[int, str], list] = {}
            for raw in self.data.get(str(fy), []):
                if raw['field'] != fld:
                    continue
                f = decode(json.dumps(raw))
                p = f.period
                if (p.company_id != self.cik or p.fiscal_year != fy or f.currency != self.currency
                        or f.unit != self.currency or f.basis not in ('reported', 'amendment')):
                    raise ValueError('披露与公司、财年、币种或版本口径不符')
                if not self._date(f):
                    raise ValueError(f'{fy} 年{get_metric(fld)["zh_name"]}披露日期未知，不能用于截止日还原')
                slot = (p.fiscal_quarter or 4, p.period_type)
                versions.setdefault(slot, []).append(f)
                upd = f.revision_id[3:] if f.revision_id.startswith('em@') else None
                if not self.use_available_at and self.as_of and upd and f.filed_at <= self.as_of < upd:
                    self.revised[f.accession] = upd
            got, late = {}, {}
            for slot, facts in versions.items():
                unique = {encode(f): f for f in facts}
                available = [f for f in unique.values() if not self.as_of or self._date(f) <= self.as_of]
                future = [f for f in unique.values() if self.as_of and self._date(f) > self.as_of]
                if len(unique) > 1:
                    history = []
                    for f in sorted(available, key=lambda f: (self._date(f), encode(f))):
                        item = {'accession': f.accession, 'revision_id': f.revision_id, 'filed_at': f.filed_at,
                                'value': str(Fraction(f.value))}
                        if self.use_available_at and self._date(f) != f.filed_at:
                            item['available_at'] = self._date(f)
                        history.append(item)
                    for version in available:
                        key = (self.code, fld, fy, slot, version.accession, version.revision_id)
                        self.restatements[key] = {'selection': 'latest_available', 'versions': history}
                chosen = _latest_disclosure(available, date_fn=self._date)
                later = _next_disclosure(future, date_fn=self._date)
                if chosen is not None:
                    got[slot] = chosen
                if later is not None:
                    late[slot] = later
            self._obs[k] = {'got': got, 'late': late}
        return self._obs[k]

    def _missing(self, fld: str, fy: int, q: int, slot) -> str:
        late = self.obs(fld, fy)['late'].get(slot)
        zh = get_metric(fld)['zh_name']
        if late:
            return (f'截至 {self.as_of} {fy} 财年第{"一二三四"[q - 1]}季度{zh}尚未披露或无法确认当时原值；'
                    f'后续版本于 {self._date(late)} 才可用')
        return f'{fy} 财年第{"一二三四"[q - 1]}季度缺少可匹配的{zh}'

    def single(self, fld: str, fy: int, q: int):
        """单季流量或季末余额（quarters.Quarter）。"""
        ck = ('single', fld, fy, q)
        if ck in self._cache:
            hit = self._cache[ck]
            if isinstance(hit, Exception):
                raise hit
            return hit
        try:
            why = self.blocked.get(f'{fy}Q{q}:{fld}')
            if why:
                raise ValueError(f'来源之间存在冲突，暂不取值：{why}')
            obs = self.obs(fld, fy)['got']
            direct = (q, 'Q')
            original = obs.get(direct) or self.obs(fld, fy)['late'].get(direct)
            if original and original.source == 'cninfo_table':
                if direct not in obs:
                    raise ValueError(self._missing(fld, fy, q, direct))
                out = single_quarter(original, use_available_at=self.use_available_at)
            elif fld in STOCK_FIELDS:
                slot = (q, 'FY' if q == 4 else 'Q')
                if slot not in obs:
                    raise ValueError(self._missing(fld, fy, q, slot))
                out = single_quarter(obs[slot], use_available_at=self.use_available_at)
            else:
                slot = (q, 'FY' if q == 4 else 'YTD')
                if slot not in obs:
                    raise ValueError(self._missing(fld, fy, q, slot))
                prev = obs.get((q - 1, 'YTD')) if q > 1 else None
                if q > 1 and prev is None:
                    raise ValueError(self._missing(fld, fy, q - 1, (q - 1, 'YTD')))
                out = single_quarter(obs[slot], prev, direct=obs.get((q, 'Q')), use_available_at=self.use_available_at)
        except ValueError as exc:
            self._cache[ck] = exc
            raise
        self._cache[ck] = out
        return out

    def ytd(self, fld: str, fy: int, q: int):
        obs = self.obs(fld, fy)['got']
        slot = (q, 'FY' if q == 4 else 'YTD')
        if slot not in obs:
            raise ValueError(self._missing(fld, fy, q, slot))
        return single_quarter(obs[slot], use_available_at=self.use_available_at) if q == 1 else _ytd_point(obs[slot], use_available_at=self.use_available_at)

    def ttm(self, fld: str, fy: int, q: int):
        idx = key_index(fy, q)
        pts = [self.single(fld, *divmod(i, 4)[:1], i % 4 + 1) for i in range(idx - 3, idx + 1)]
        return pts, trailing_flow(pts)

    def window(self, fld: str, fy: int, q: int, basis: str) -> Value:
        """一个字段在一个期间的取值（含证据）。"""
        try:
            if fld in STOCK_FIELDS or basis == 'single':
                p = self.single(fld, fy, q)
                return self._mark(Value(p.value, start=p.start, end=p.end, filed=p.available_on, method=p.method,
                                        evidence=[_ev(p, use_available_at=self.use_available_at)]))
            if basis == 'ytd':
                if any(r['source'] == 'cninfo_table' and r['field'] == fld for r in self.data.get(str(fy), [])):
                    pts = [self.single(fld, fy, i) for i in range(1, q+1)]
                    return Value(sum(p.value for p in pts), start=pts[0].start, end=pts[-1].end,
                                 filed=max(p.available_on for p in pts), method='sum_year_to_date',
                                 evidence=[_ev(p, use_available_at=self.use_available_at) for p in pts])
                p = self.ytd(fld, fy, q)
                return self._mark(Value(p.value, start=p.start, end=p.end, filed=p.available_on, method='reported_ytd',
                                        evidence=[_ev(p, use_available_at=self.use_available_at)]))
            pts, total = self.ttm(fld, fy, q)
            return self._mark(Value(total, start=pts[0].start, end=pts[-1].end, filed=max(x.available_on for x in pts),
                                    method='sum_four_quarters', evidence=[_ev(x, use_available_at=self.use_available_at) for x in pts]))
        except ValueError as exc:
            return Value(None, reason=str(exc))

    def _mark(self, v: Value) -> Value:
        """旧版重放在实际证据上注明来源更新；当前版本不会选用截止日后的更新值。"""
        if self.revised:
            for e in v.evidence:
                ds = [self.revised[a] for a in e.get('filings') or [] if a in self.revised]
                if ds:
                    e['updated_after_as_of'] = max(ds)
        for e in v.evidence:
            history = [h for (company, field, year, slot, accession, _revision), h in self.restatements.items()
                       if company == self.code and field == e.get('field') and year == e.get('year')
                       and slot[0] == (e.get('quarter') or 4) and accession in (e.get('filings') or [])]
            if history:
                e['revision_history'] = history[0]
        return v

    def first_filed(self, fy: int, q: int) -> str | None:
        """该财季最早一份披露的日期。"""
        ds = [self._date(decode(json.dumps(r))) for r in self.data.get(str(fy), [])
              if (r['period'].get('fiscal_quarter') or 4) == q]
        ds = [d for d in ds if d]
        return min(ds) if ds else None

    def end_of(self, fy: int, q: int) -> tuple[str | None, str | None]:
        """财季起止日：期末取该季任一披露的期末；期初为财年起始日（第一季）或上一季期末的次日。"""
        ck = ('dates', fy)
        if ck not in self._cache:
            ends: dict[int, str] = {}
            fy_start = None
            for raw in self.data.get(str(fy), []):
                p = raw['period']
                ends.setdefault(p.get('fiscal_quarter') or 4, p['period_end'])
                if (p['period_type'] in ('YTD', 'FY') or p['fiscal_quarter'] == 1) and p.get('period_start'):
                    fy_start = p['period_start']
            self._cache[ck] = (ends, fy_start)
        ends, fy_start = self._cache[ck]
        end = ends.get(q)
        if not end:
            return None, None
        if q == 1:
            return fy_start, end
        prev = ends.get(q - 1)
        return (date.fromordinal(date.fromisoformat(prev).toordinal() + 1).isoformat() if prev else None), end


@dataclass(frozen=True)
class _YtdPoint:
    value: Fraction
    start: str | None
    end: str
    available_on: str | None
    method: str
    inputs: tuple
    year: int
    quarter: int
    rounding: dict | None = None


def _ytd_point(f, *, use_available_at: bool = True) -> _YtdPoint:
    available = _available_at(f) if use_available_at else f.filed_at
    return _YtdPoint(Fraction(f.value), f.period.period_start, f.period.period_end, available, 'reported_ytd', (f,),
                     f.period.fiscal_year, f.period.fiscal_quarter or 4)


def _ev(x, *, use_available_at: bool = True) -> dict:
    from .ops.engine import num
    e = {'field': x.inputs[0].field, 'year': x.year, 'quarter': x.quarter, 'method': x.method,
         'value': num(x.value), 'filings': [f.accession for f in x.inputs]}
    if use_available_at:
        e['filed_at'] = [f.filed_at for f in x.inputs]
        e['revision_ids'] = [f.revision_id for f in x.inputs]
    if getattr(x, 'rounding', None):  # 直接披露与累计差分只差取整：取直接披露值，差分结果一并保留
        r = x.rounding
        e['rounding'] = {'calculated': num(r['calculated']), 'difference': num(r['difference']), 'unit': r['unit'],
                         'filings': [f.accession for f in r['inputs']]}
    return e


class PeriodEngine:
    """在一个已校验的期间与变换下，为若干公司取一个指标的值。"""

    def __init__(self, panel, period: dict, transform: dict, mid: str, *, use_available_at: bool = True):
        self.panel, self.period, self.transform = panel, period, transform
        self.use_available_at = use_available_at
        self.mid = canonical_metric_id(mid)
        self.freq = period['frequency']
        self.books: dict[str, QuarterBook] = {}
        if self.freq == 'quarter':
            self.kind, self.fields = metric_plan(self.mid)
        else:
            self.kind, self.fields = 'flow', []
        spec = get_metric(self.mid)
        self.unit = transform_unit(spec['unit'], transform)
        self.zh = measure_zh(spec['zh_name'], period, transform, stock=self.kind == 'stock')

    # ---- 日历
    def book(self, code: str) -> QuarterBook:
        if code not in self.books:
            self.books[code] = QuarterBook(self.panel, code, self.period.get('as_of'),
                                           use_available_at=self.use_available_at)
        return self.books[code]

    def fiscal_of(self, code: str, key: str) -> tuple[int, int | None] | None:
        """展示期间 → 该公司的财年（财季）。自然季度对齐时按各公司实际期间映射，找不到返回 None。"""
        y, q = parse_key(key, self.freq)
        if self.freq == 'annual' or self.period['alignment'] == 'fiscal':
            return y, q
        for fy in self.book(code).years():
            for fq in range(1, 5):
                s, e = self.book(code).end_of(fy, fq)
                if e and _cal_key(s, e) == (y, q):
                    return fy, fq
        return None

    def calendar(self, codes: list[str]) -> list[str]:
        """共同报告日历：所选公司有数据的期间的并集，按时间排序。不为每家公司各取最近一期。"""
        keys: set[int] = set()
        cut = self.period.get('as_of')
        for c in codes:
            if self.freq == 'annual':
                for y in self.panel.year_map(c):
                    per = self.panel.period(c, y) or {}
                    filed = (self.panel.field_availability(c, y, [self.mid]) if self.use_available_at
                             else per.get('filed'))
                    seen = str(filed or per.get('period_end') or '')[:10]  # 截止日按披露日判断
                    if not cut or not seen or seen <= cut:
                        keys.add(y)
                continue
            b = self.book(c)
            for fy in b.years():
                for fq in range(1, 5):
                    s, e = b.end_of(fy, fq)
                    if not e:  # 没有任何披露的财季（如尚未发布的年报）不进入日历
                        continue
                    if cut and (b.first_filed(fy, fq) or e) > cut:  # 截止日时还没有披露的财季不占“最近 N 期”
                        continue
                    if self.period['alignment'] == 'calendar':
                        keys.add(key_index(*_cal_key(s, e)))
                    else:
                        keys.add(key_index(fy, fq))
        return [key_from_index(i, self.freq) for i in sorted(keys)]

    def keys(self, codes: list[str]) -> list[str]:
        rng = self.period['range']
        if rng['type'] == 'list':
            return list(rng['periods'])
        if rng['type'] == 'span':
            a, b = key_index(*parse_key(rng['start'], self.freq)), key_index(*parse_key(rng['end'], self.freq))
            return [key_from_index(i, self.freq) for i in range(a, b + 1)]
        cal = self.calendar(codes)
        return cal[-rng['count']:]

    def shift(self, key: str, steps: int) -> str:
        return key_from_index(key_index(*parse_key(key, self.freq)) + steps, self.freq)

    def label(self, key: str) -> str:
        return period_label(key, self.freq, self.period['alignment'])

    # ---- 取值
    def base(self, code: str, key: str) -> Value:
        fq = self.fiscal_of(code, key)
        if fq is None:
            return Value(None, reason=f'{self.label(key)}没有对应的财季')
        fy, q = fq
        if self.freq == 'annual':
            v, err = self.panel.metric(code, self.mid, fy)
            per = self.panel.period(code, fy) or {}
            cut = self.period.get('as_of')
            avail = self.panel.field_availability(code, fy, [self.mid], use_available_at=self.use_available_at)
            if v is not None and cut:
                if not avail or str(avail)[:10] > cut:
                    return Value(None, reason=f'截至 {cut} {fy} 财年数据尚未披露或披露日未知')
            return Value(v, reason=None if v is not None else err, end=per.get('period_end'),
                         filed=avail if self.use_available_at else per.get('filed'),
                         method='annual', evidence=[{'year': fy, 'method': 'annual', 'filings': [per['accn']]}]
                         if per.get('accn') else [])
        if code not in self.panel.quarter_entities or not self.book(code).data:
            return Value(None, reason='快照没有这家公司的季度数据')
        parts = {f: self.book(code).window(f, fy, q, self.period['basis']) for f in self.fields}
        bad = next((p for p in parts.values() if p.value is None), None)
        first = next(iter(parts.values()))
        ev = [e for p in parts.values() for e in p.evidence]
        if bad:
            return Value(None, reason=bad.reason, evidence=ev)
        filed = max(p.filed for p in parts.values()) if all(p.filed for p in parts.values()) else None
        if self.mid in QUARTER_FIELDS:
            val, err = parts[self.mid].value, None
        else:
            val, err = evaluate_metric(self.mid, {0: {f: p.value for f, p in parts.items()}}, 0)
        return Value(val, reason=err if val is None else None, start=first.start, end=first.end, filed=filed,
                     method=first.method, evidence=ev)

    def value(self, code: str, key: str) -> tuple[Value, dict | None]:
        """展示值与（若有变换）基期信息。"""
        cur = self.base(code, key)
        t = self.transform
        if t['type'] == 'level':
            return cur, None
        if t['comparison'] == 'base_period':
            bkey = t['base']
        else:
            bkey = self.shift(key, -1 if t['comparison'] == 'previous' or self.freq == 'annual' else -4)
        base = self.base(code, bkey)
        binfo = {'key': bkey, 'label': self.label(bkey), 'value': base.value, 'filed': base.filed, 'end': base.end}
        if cur.value is None or base.value is None:
            why = cur.reason if cur.value is None else f'基期{self.label(bkey)}：{base.reason}'
            return Value(None, reason=why, start=cur.start, end=cur.end, evidence=cur.evidence + base.evidence), binfo
        if t['type'] == 'difference':
            out = cur.value - base.value
        elif base.value <= 0:
            return Value(None, reason=f'基期{self.label(bkey)}的值不为正，增长率没有意义', start=cur.start, end=cur.end,
                         evidence=cur.evidence + base.evidence), binfo
        else:
            out = 100 * (cur.value - base.value) / base.value
        filed = max(cur.filed, base.filed) if cur.filed and base.filed else None
        return Value(out, start=cur.start, end=cur.end, filed=filed, method=cur.method,
                     evidence=cur.evidence + base.evidence), binfo


def point_dict(eng: PeriodEngine, key: str, v: Value, base: dict | None, num) -> dict:
    y, q = parse_key(key, eng.freq)
    p: dict[str, Any] = {'key': key, 'label': eng.label(key), 'fiscal_year': y, 'value': num(v.value),
                         'reason': v.reason}
    if q:
        p['quarter'] = q
    for k in ('start', 'end', 'filed'):
        if getattr(v, k):
            p[k] = getattr(v, k)
    if v.method:
        p['method'] = v.method
    if v.evidence:
        p['evidence'] = v.evidence
    if base:
        p['base'] = {'key': base['key'], 'label': base['label'], 'value': num(base['value'])}
    return p


def describe_period(period: dict, transform: dict, engine: str = 'period') -> dict:
    """写进结果的期间说明（页面、报告、复算共用）。engine=annual 表示换回按年份参数、输出与旧计划相同。"""
    return {'contract': 'period-v1', **period, 'transform': transform, 'engine': engine}


def period_shaped(o: dict | None) -> bool:
    """结果是否按期间结构输出（points/by_period 带 key、label），而不是旧的按年份结构。"""
    return ((o or {}).get('period') or {}).get('engine') == 'period'


def period_note(o: dict) -> str:
    """一句话说明口径：“财季对齐，单季，截至 2026-03-01 已披露”。"""
    p = o.get('period') or {}
    if not p:
        return ''
    bits = []
    if p.get('frequency') == 'quarter':
        bits.append('自然季度对齐' if p.get('alignment') == 'calendar' else '按各公司财季')
        bits.append({'single': '单季值', 'ytd': '年初至今累计', 'ttm': '滚动四季合计', 'reported': '季末余额'}[p['basis']])
    if p.get('as_of'):
        bits.append(f'只用截至 {p["as_of"]} 已披露的数据')
    t = p.get('transform') or {}
    if t.get('type') == 'growth_rate':
        bits.append({'yoy': '同比增速＝本期÷上年同期−1',
                     'previous': '环比增速＝本期÷上一期−1' if p.get('frequency') == 'quarter' else '同比增速＝本年÷上年−1',
                     'base_period': f'较基期 {t.get("base")} 的增速'}[t['comparison']])
    elif t.get('type') == 'difference':
        bits.append({'yoy': '同比差额＝本期−上年同期',
                     'previous': '环比差额＝本期−上一期' if p.get('frequency') == 'quarter' else '同比差额＝本年−上年',
                     'base_period': f'较基期 {t.get("base")} 的差额'}[t['comparison']])
    return '，'.join(bits)
