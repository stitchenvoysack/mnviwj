# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Single pure-Python Fraction formula evaluator backing all queries, storage metrics, tools, and replay."""
from __future__ import annotations

from fractions import Fraction
from typing import Any

from .dictionary import canonical_metric_id
from .dictionary import get_metric_shared as get_metric  # G4-2：求值只读定义，共享引用代替逐次 deepcopy
from .schema import is_registered_field


def _as_fraction(val: Any) -> Fraction | None:
    if val is None:
        return None
    if isinstance(val, Fraction):
        return val
    return Fraction(str(val))


def _eval_node(
    node: Any,
    year_map: dict[int, dict[str, Fraction | None]],
    target_year: int,
    missing_reason: str,
) -> tuple[Fraction | None, str | None]:
    op = node[0] if isinstance(node, (tuple, list)) else None
    if isinstance(node, (int, float)):
        return Fraction(node), None
    if op == 'const':
        return Fraction(str(node[1])), None
    if op == 'field':
        field_name = str(node[1])
        offset = int(node[2]) if len(node) > 2 else 0
        row = year_map.get(target_year + offset)
        if not row or row.get(field_name) is None:
            return None, missing_reason
        return _as_fraction(row[field_name]), None
    if op == 'avg':
        field_name = str(node[1])
        prev_row = year_map.get(target_year - 1)
        curr_row = year_map.get(target_year)
        if not prev_row or not curr_row:
            return None, missing_reason
        v0 = prev_row.get(field_name)
        v1 = curr_row.get(field_name)
        if v0 is None or v1 is None:
            return None, missing_reason
        f0 = _as_fraction(v0)
        f1 = _as_fraction(v1)
        assert f0 is not None and f1 is not None
        return (f0 + f1) / 2, None
    if op == 'add':
        a, err_a = _eval_node(node[1], year_map, target_year, missing_reason)
        if err_a:
            return None, err_a
        b, err_b = _eval_node(node[2], year_map, target_year, missing_reason)
        if err_b:
            return None, err_b
        assert a is not None and b is not None
        return a + b, None
    if op == 'sub':
        a, err_a = _eval_node(node[1], year_map, target_year, missing_reason)
        if err_a:
            return None, err_a
        b, err_b = _eval_node(node[2], year_map, target_year, missing_reason)
        if err_b:
            return None, err_b
        assert a is not None and b is not None
        return a - b, None
    if op == 'mul':
        a, err_a = _eval_node(node[1], year_map, target_year, missing_reason)
        if err_a:
            return None, err_a
        b, err_b = _eval_node(node[2], year_map, target_year, missing_reason)
        if err_b:
            return None, err_b
        assert a is not None and b is not None
        return a * b, None
    if op == 'div':
        a, err_a = _eval_node(node[1], year_map, target_year, missing_reason)
        if err_a:
            return None, err_a
        b, err_b = _eval_node(node[2], year_map, target_year, missing_reason)
        if err_b:
            return None, err_b
        assert a is not None and b is not None
        if b == 0:
            return None, '分母为零，无法计算'
        return a / b, None
    if op == 'cagr':
        # G5-2R1：多年复合增速。开方无法精确表示，用浮点近似（指标声明 approx=True），
        # 基期与本期须为正；不参与精确恒等式，避免破坏现有精确运算语义。
        field_name = str(node[1][1])
        n = int(node[2])
        cur_row = year_map.get(target_year)
        base_row = year_map.get(target_year - n)
        if not cur_row or not base_row:
            return None, missing_reason
        cur_v, base_v = cur_row.get(field_name), base_row.get(field_name)
        if cur_v is None or base_v is None:
            return None, missing_reason
        cur_f, base_f = _as_fraction(cur_v), _as_fraction(base_v)
        if base_f <= 0 or cur_f <= 0:
            return None, '基期或本期非正，复合增速无法开方'
        approx = (float(cur_f) / float(base_f)) ** (1.0 / n) - 1.0
        return Fraction(approx).limit_denominator(10 ** 6) * 100, None
    if op == 'sum':
        total = Fraction(0)
        for item in node[1:]:
            v, err = _eval_node(item, year_map, target_year, missing_reason)
            if err:
                return None, err
            assert v is not None
            total += v
        return total, None
    if op == 'positive_3y':
        field_name = str(node[1])
        vals: list[Fraction] = []
        for yr in (target_year - 3, target_year - 2, target_year - 1, target_year):
            row = year_map.get(yr)
            if not row or row.get(field_name) is None:
                return None, missing_reason
            fval = _as_fraction(row[field_name])
            assert fval is not None
            vals.append(fval)
        if vals[0] <= 0:
            return None, f'基期 {field_name} 非正'
        is_up = vals[1] > vals[0] and vals[2] > vals[1] and vals[3] > vals[2]
        return Fraction(1 if is_up else 0), None
    raise ValueError(f'未知指标表达式节点: {node!r}')


def _check_domain_guards(
    guards: list[dict],
    year_map: dict[int, dict[str, Fraction | None]],
    target_year: int,
    missing_reason: str,
) -> str | None:
    for guard in guards:
        kind = guard['op']
        if kind == 'gt0':
            fval, err = _eval_node(('field', guard['field'], guard.get('offset', 0)), year_map, target_year, missing_reason)
            if err:
                return err
            assert fval is not None
            if fval <= 0:
                return guard.get('reason') or '计算条件不满足（分母或基期非正）'
        elif kind == 'ge0':
            fval, err = _eval_node(('field', guard['field'], guard.get('offset', 0)), year_map, target_year, missing_reason)
            if err:
                return err
            assert fval is not None
            if fval < 0:
                return guard.get('reason') or '计算条件不满足（数值为负）'
        elif kind == 'non_null':
            _, err = _eval_node(('field', guard['field'], guard.get('offset', 0)), year_map, target_year, missing_reason)
            if err:
                return err
        elif kind == 'avg_gt0':
            avg_val, err = _eval_node(('avg', guard['field']), year_map, target_year, missing_reason)
            if err:
                return err
            assert avg_val is not None
            if avg_val <= 0:
                return guard.get('reason') or '平均值分母非正'
    return None


def evaluate_metric(
    metric_id: str,
    year_map: dict[int, dict[str, Fraction | None]],
    target_year: int,
) -> tuple[Fraction | None, str | None]:
    """Evaluate any registered or derived metric for a single (company, year) in exact Fraction."""
    if is_registered_field(metric_id):
        spec = get_metric(metric_id)
        row = year_map.get(target_year)
        if not row or row.get(metric_id) is None:
            return None, spec.get('missing_reason') or f'缺少字段 {metric_id}'
        val = _as_fraction(row[metric_id])
        return val, None

    entry = get_metric(metric_id)
    expr_spec = entry.get('expr_spec')
    if not expr_spec:
        raise ValueError(f'指标 {metric_id} 缺少可执行表达式定义')

    missing_reason = expr_spec.get('missing_reason') or f'缺少计算 {metric_id} 所需字段或年份'
    # Check required fields first so missing errors stay consistent regardless of guard order
    for dep_field, offsets in expr_spec.get('required', []):
        for off in offsets:
            row = year_map.get(target_year + off)
            if not row or row.get(dep_field) is None:
                return None, missing_reason

    guard_err = _check_domain_guards(expr_spec.get('guards', []), year_map, target_year, missing_reason)
    if guard_err:
        return None, guard_err

    val, eval_err = _eval_node(expr_spec['ast'], year_map, target_year, missing_reason)
    if eval_err:
        return None, eval_err
    return val, None


def compute_metric(metric_id: str, year_map: dict[int, dict[str, Fraction | None]],
                   target_year: int) -> tuple[Fraction | None, str | None]:
    try:
        return evaluate_metric(canonical_metric_id(metric_id), year_map, target_year)
    except KeyError as exc:
        raise ValueError(f'暂不支持执行的指标: {metric_id}') from exc


def evaluate_dupont_roe(
    year_map: dict[int, dict[str, Fraction | None]],
    target_year: int,
) -> dict[str, Any]:
    """Evaluate exact 3-factor DuPont decomposition with verified Fraction multiplicative identity."""
    roe_pct, dupont_err = evaluate_metric('dupont_roe', year_map, target_year)
    if dupont_err or roe_pct is None:
        return {'ok': False, 'reason': dupont_err or '无法计算杜邦分解'}

    curr = year_map.get(target_year) or {}
    prev = year_map.get(target_year - 1) or {}
    rev = _as_fraction(curr.get('revenue'))
    p_profit = _as_fraction(curr.get('parent_profit'))
    a0, a1 = _as_fraction(prev.get('assets')), _as_fraction(curr.get('assets'))
    pe0, pe1 = _as_fraction(prev.get('parent_equity')), _as_fraction(curr.get('parent_equity'))

    if None in (rev, p_profit, a0, a1, pe0, pe1):
        return {'ok': False, 'reason': '缺少杜邦分解所需营业收入、归母净利润或相邻两年总资产/归母权益'}
    assert rev is not None and p_profit is not None and a0 is not None and a1 is not None and pe0 is not None and pe1 is not None
    if rev <= 0 or a0 <= 0 or a1 <= 0 or pe0 <= 0 or pe1 <= 0:
        return {'ok': False, 'reason': '营业收入、期初期末总资产或归母权益非正，无法分解杜邦三因子'}
    avg_assets = (a0 + a1) / 2
    avg_parent_equity = (pe0 + pe1) / 2
    if avg_assets <= 0 or avg_parent_equity <= 0:
        return {'ok': False, 'reason': '平均总资产或平均归母权益非正'}

    f1_parent_net_margin = p_profit / rev
    f2_asset_turnover = rev / avg_assets
    f3_equity_multiplier = avg_assets / avg_parent_equity
    product = f1_parent_net_margin * f2_asset_turnover * f3_equity_multiplier
    roe_ratio = roe_pct / 100
    assert product == roe_ratio

    return {
        'ok': True,
        'year': target_year,
        'roe_pct': roe_pct,
        'roe_ratio': roe_ratio,
        'net_profit_margin_parent': f1_parent_net_margin,
        'net_profit_margin_parent_pct': f1_parent_net_margin * 100,
        'asset_turnover': f2_asset_turnover,
        'equity_multiplier': f3_equity_multiplier,
        'identity_exact': (product == roe_ratio),
    }
