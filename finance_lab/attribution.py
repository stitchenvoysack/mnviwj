# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R2：通用归因算法模块。

支持加法恒等式、乘法恒等式、对称两因素分摊、连环替代、精确 Shapley 枚举与顺序敏感性分析。
全部精确 Fraction；Shapley 仅在少量因素（≤4）时精确枚举，超出明确拒绝而不静默降级。
统一输出：起终点、总变化、各因子原值/变化/带符号贡献/排序、主导与抵消因素、
方法版本、恒等式核验、顺序敏感性与未解释部分。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from itertools import permutations
from typing import Any, Iterable

F0 = Fraction(0)


@dataclass
class Factor:
    id: str
    name: str
    base: Fraction
    curr: Fraction

    @property
    def change(self) -> Fraction:
        return self.curr - self.base


@dataclass
class AttributionResult:
    start: Fraction
    end: Fraction
    contributions: dict[str, Fraction]
    method: str
    method_version: str
    identity_exact: bool
    order_sensitive: bool | None = None
    unexplained: Fraction | None = None
    notes: list[str] = field(default_factory=list)
    factor_values: dict[str, dict[str, Fraction]] = field(default_factory=dict)

    @property
    def total_change(self) -> Fraction:
        return self.end - self.start

    @property
    def dominant(self) -> str | None:
        if not self.contributions:
            return None
        return max(self.contributions, key=lambda k: abs(self.contributions[k]))

    @property
    def offsetting(self) -> list[str]:
        """与总变化方向相反的抵消因素（总变化为零时为空，避免贡献百分比失真）。"""
        if self.total_change == 0:
            return []
        return [k for k, v in self.contributions.items() if v and (v > 0) != (self.total_change > 0)]

    def as_dict(self) -> dict[str, Any]:
        return {
            'start': str(self.start), 'end': str(self.end), 'total_change': str(self.total_change),
            'contributions': {k: str(v) for k, v in self.contributions.items()},
            'method': self.method, 'method_version': self.method_version,
            'identity_exact': self.identity_exact, 'order_sensitive': self.order_sensitive,
            'unexplained': None if self.unexplained is None else str(self.unexplained),
            'dominant': self.dominant, 'offsetting': self.offsetting, 'notes': list(self.notes),
            'factor_values': {k: {p: str(x) for p, x in v.items()} for k, v in self.factor_values.items()},
        }


def _factor_values(factors: Iterable[Factor]) -> dict[str, dict[str, Fraction]]:
    return {f.id: {'base': f.base, 'curr': f.curr, 'change': f.change} for f in factors}


def additive(factors: Iterable[Factor], *, start: Fraction, end: Fraction, method_version: str) -> AttributionResult:
    """加法恒等式：总变化 = 各因子变化之和。unexplained 单独保留，不包装成已知原因。"""
    fs = list(factors)
    contributions = {f.id: f.change for f in fs}
    total = sum(contributions.values(), F0)
    delta = end - start
    return AttributionResult(start=start, end=end, contributions=contributions, method='additive',
                             method_version=method_version, identity_exact=total == delta,
                             unexplained=delta - total if total != delta else F0,
                             factor_values=_factor_values(fs))


def chain_substitution(factors: list[Factor], evaluate, *, method_version: str) -> AttributionResult:
    """连环替代：按给定顺序逐项替换，贡献 = 替换该因子前后的结果差。

    evaluate(values: dict[str, Fraction]) -> Fraction：给定因子取值计算结果。
    起点为全基期值，终点为全本期值；各步贡献之和恒等于总变化。
    """
    ids = [f.id for f in factors]
    base_vals = {f.id: f.base for f in factors}
    curr_vals = {f.id: f.curr for f in factors}
    start, end = evaluate(base_vals), evaluate(curr_vals)
    contributions: dict[str, Fraction] = {}
    current = dict(base_vals)
    prev = start
    for f in factors:
        current[f.id] = f.curr
        now = evaluate(current)
        contributions[f.id] = now - prev
        prev = now
    return AttributionResult(start=start, end=end, contributions=contributions, method='chain_substitution',
                             method_version=method_version, identity_exact=sum(contributions.values(), F0) == end - start,
                             factor_values=_factor_values(factors))


def shapley(factors: list[Factor], evaluate, *, method_version: str, max_factors: int = 4) -> AttributionResult:
    """精确 Shapley：全排列枚举的边际贡献均值。仅少量因素（≤4）精确枚举，超出明确拒绝。"""
    if len(factors) > max_factors:
        raise ValueError(f'Shapley 精确枚举最多支持 {max_factors} 个因子，当前 {len(factors)} 个；请改用连环替代并做顺序敏感性分析')
    ids = [f.id for f in factors]
    base_vals = {f.id: f.base for f in factors}
    start, end = evaluate(base_vals), evaluate({f.id: f.curr for f in factors})
    contributions = {i: F0 for i in ids}
    perms = list(permutations(ids))
    for order in perms:
        current = dict(base_vals)
        prev = evaluate(current)
        for fid in order:
            current[fid] = next(f.curr for f in factors if f.id == fid)
            now = evaluate(current)
            contributions[fid] += now - prev
            prev = now
    contributions = {i: v / len(perms) for i, v in contributions.items()}
    return AttributionResult(start=start, end=end, contributions=contributions, method='shapley',
                             method_version=method_version, identity_exact=sum(contributions.values(), F0) == end - start,
                             order_sensitive=False, factor_values=_factor_values(factors))


def symmetric_two_factor(a: Factor, b: Factor, evaluate, *, method_version: str) -> AttributionResult:
    """对称两因素分摊：Y = A × B。
    A 的贡献 = (A1−A0)(B0+B1)/2；B 的贡献 = (B1−B0)(A0+A1)/2。与顺序无关。
    内部按小数计算；输出单位由调用方决定（金额或百分点）。
    """
    start, end = evaluate({a.id: a.base, b.id: b.base}), evaluate({a.id: a.curr, b.id: b.curr})
    ca = (a.curr - a.base) * (b.base + b.curr) / 2
    cb = (b.curr - b.base) * (a.base + a.curr) / 2
    return AttributionResult(start=start, end=end, contributions={a.id: ca, b.id: cb},
                             method='symmetric_two_factor', method_version=method_version,
                             identity_exact=ca + cb == end - start, order_sensitive=False,
                             factor_values=_factor_values([a, b]))


def multiplicative(factors: list[Factor], evaluate, *, method_version: str) -> AttributionResult:
    """乘法恒等式：Y = Π 因子。默认按声明顺序做连环替代；另用 Shapley（≤4 因子）做无顺序对照。"""
    base = chain_substitution(factors, evaluate, method_version=method_version)
    base.method = 'multiplicative_chain'
    if len(factors) <= 4:
        sh = shapley(factors, evaluate, method_version=method_version)
        base.order_sensitive = any(base.contributions[k] != sh.contributions[k] for k in base.contributions)
        base.notes.append('Shapley 对照：' + ('各顺序贡献一致' if not base.order_sensitive else '贡献随替换顺序变化'))
    else:
        base.order_sensitive = None
    return base


def order_sensitivity(factors: list[Factor], evaluate, *, method_version: str) -> dict[str, Any]:
    """顺序敏感性：正序与逆序连环替代的贡献对比（因素 ≤4 时可另用 Shapley 做全排列基准）。"""
    forward = chain_substitution(factors, evaluate, method_version=method_version)
    backward = chain_substitution(list(reversed(factors)), evaluate, method_version=method_version)
    sensitive = any(forward.contributions[k] != backward.contributions[k] for k in forward.contributions)
    return {'forward': forward.as_dict(), 'backward': backward.as_dict(), 'order_sensitive': sensitive}
