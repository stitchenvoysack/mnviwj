# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G3-2：样本 CSV 的唯一读取接口（任务层 query 与操作层 Panel 共用）。

统一的规则：
- 编码按 ``core.decode_csv_bytes`` 识别；列布局按 ``import_csv._detect_csv_layout``；
- 代码规范化与导入时一致（SH600519 → 600519，TSLA.US → TSLA），否则复算找不到企业；
- 标识列（code、name、industry、year）不能为空，年份须为整数；同一公司年度不能重复；
- 数值按字符串转成精确分数；空格或空串即缺失（None），不当作 0；千分位、百分号、NA、非有限值一律报错。

另提供 ``dataset_version``：把年度样本、口径元数据、季度版本、主体映射与来源清单绑定成一个数据集版本。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

YearRow = dict[str, Fraction | None]
_ID_FIELDS = ('code', 'name', 'industry', 'year')


@dataclass(frozen=True)
class DatasetRows:
    dataset_sha256: str
    value_fields: list[str]
    rows: dict[str, dict[int, tuple[str, str, YearRow]]]  # code → year → (name, industry, values)
    row_count: int
    normalization_version: str | None = None
    source_unit: str | None = None
    unit_multiplier: str | None = None


def read_rows(blob: bytes, metadata: dict | None = None) -> DatasetRows:
    from .core import decode_csv_bytes
    from .import_csv import _detect_csv_layout
    from .schema import normalize_stock_code, UNIT_MULTIPLIERS, to_yuan

    normalized = bool(metadata and metadata.get('input_normalization') == 'exact-amount-v1')
    source_unit = (metadata or {}).get('unit') if normalized else None
    multiplier = UNIT_MULTIPLIERS[source_unit] if normalized else None

    reader = csv.DictReader(io.StringIO(decode_csv_bytes(blob)))
    _is_v2, _has_sub, value_fields = _detect_csv_layout(reader.fieldnames)
    rows: dict[str, dict[int, tuple[str, str, YearRow]]] = {}
    count = 0
    for n, row in enumerate(reader, 2):
        if None in row or None in row.values() or not all(row[k].strip() for k in _ID_FIELDS):
            raise ValueError(f'第 {n} 行标识或列数有误')
        count += 1
        code = normalize_stock_code(row['code'])[1]
        try:
            year = int(row['year'].strip())
        except ValueError:
            raise ValueError(f'第 {n} 行 year 列的年份“{row["year"].strip()}”不是有效整数') from None
        if year in rows.get(code, {}):
            raise ValueError('重复公司年度，请先核对版本')
        vals: YearRow = {}
        for f in value_fields:
            s = (row[f] or '').strip()
            if not s:
                vals[f] = None
                continue
            try:
                d = Decimal(s)
            except InvalidOperation:
                raise ValueError(f'第 {n} 行 {f} 列的值“{s}”不是数字；请去掉千分位逗号、百分号或 NA，缺失请留空') from None
            if not d.is_finite():
                raise ValueError(f'第 {n} 行 {f} 列存在非有限值')
            if normalized:
                vals[f] = Fraction(to_yuan(d, source_unit))
            else:
                vals[f] = Fraction(d)
        rows.setdefault(code, {})[year] = (row['name'].strip(), row['industry'].strip(), vals)
    if not count:
        raise ValueError('空样本')
    return DatasetRows(hashlib.sha256(blob).hexdigest(), list(value_fields), rows, count,
                       'exact-amount-v1' if normalized else None,
                       str(source_unit) if normalized else None,
                       str(multiplier) if normalized else None)


def select_company_years(companies: list[tuple[str, str, str, dict[int, YearRow]]], year: int, industry: str,
                         years_needed: list[int], *, pre_excluded: dict[str, str] | None = None):
    """按基准年行业筛选公司，并保留所需年份的空值键。"""
    if not any(sector == industry for _, _, sector, years in companies if year in years):
        return []
    wanted = set(years_needed)
    selected = []
    for code, name, sector, years in sorted(companies):
        if year not in years:
            continue
        if sector != industry:
            if pre_excluded is not None and code not in pre_excluded:
                pre_excluded[code] = f'基准年行业为 {sector}，与所选 {industry} 不符'
            continue
        selected.append((code, name, {y: dict(values) for y, values in sorted(years.items()) if y in wanted}))
    return selected


def load_year_rows(blob: bytes, year: int, industry: str, years_needed: list[int], *,
                   pre_excluded: dict[str, str] | None = None, metadata: dict | None = None):
    data = read_rows(blob, metadata)
    companies = [(code, years[year][0], years[year][1], {y: rec[2] for y, rec in years.items()})
                 for code, years in data.rows.items() if year in years]
    return data.dataset_sha256, select_company_years(companies, year, industry, years_needed,
                                                     pre_excluded=pre_excluded)


def _sha_json(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def dataset_version(blob: bytes, metadata: dict | None) -> dict[str, Any]:
    """数据集版本：年度样本、口径元数据（不含挂载的季度载荷）、季度版本、主体映射与来源清单。

    任何一项变化都会得到新的版本编号；研究快照按 CSV + 完整元数据的哈希保存，与这里一一对应。"""
    meta = dict(metadata or {})
    q = meta.pop('quarter_v2', None) or {}
    meta.pop('quarter_status', None)
    manifest = q.get('manifest') or {}
    parts = {
        'annual_csv_sha256': hashlib.sha256(blob).hexdigest(),
        'metadata_sha256': _sha_json(meta),
        'quarter_version': manifest.get('version'),
        'quarter_sha256': _sha_json(q.get('companies')) if q else None,
        'entities_sha256': _sha_json(q.get('entities')) if q else None,
        'sources': sorted({*map(str, meta.get('source_ids') or []),
                           *(str(s.get('id')) for s in manifest.get('sources') or [] if isinstance(s, dict))}),
    }
    return {'id': 'DV-' + _sha_json(parts)[:16], **parts}
