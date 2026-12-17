# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Validate a prepared, trusted UTF-8 CSV with an accompanying local metadata file."""
from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from .core import EXPECTED_HEADER, FIELDS, decode_csv_bytes, run, verify
from .schema import (
    FIELD_REGISTRY,
    STANDARD_FIELDS,
    UNIT_MULTIPLIERS,
    is_registered_field,
    normalize_stock_code,
    parse_decimal_amount,
    to_yuan,
    validate_mapping,
)


def _validate_v2_fields(fields: object) -> list[str]:
    if not isinstance(fields, list) or not fields:
        raise ValueError('v2 元数据 fields 必须为非空列表')
    seen: set[str] = set()
    cleaned: list[str] = []
    for f in fields:
        if not isinstance(f, str) or not is_registered_field(f):
            raise ValueError(f'元数据包含未登记字段: {f!r}')
        if f in seen:
            raise ValueError(f'元数据 fields 存在重复字段: {f}')
        seen.add(f)
        cleaned.append(f)
    return cleaned


def validate_metadata(metadata):
    if not isinstance(metadata, dict):
        raise ValueError('元数据应为 JSON 对象')

    is_v2 = str(metadata.get('schema_version') or '').startswith('2') or (
        'fields' in metadata and 'columns' not in metadata
    )

    if is_v2:
        for field in ('source', 'unit', 'scope', 'industry_version', 'as_of'):
            if not metadata.get(field):
                raise ValueError('缺少元数据 ' + field)
        if metadata['scope'] != '合并' or metadata['unit'] not in UNIT_MULTIPLIERS:
            raise ValueError('检查单位与合并口径')
        validated = dict(metadata)
        kind = metadata.get('kind') or 'eastmoney'
        validated['kind'] = kind
        fields_list = _validate_v2_fields(metadata['fields']) if 'fields' in metadata else None
        if 'columns' in metadata and metadata['columns']:
            if kind == 'eastmoney':
                validate_mapping(metadata['columns'])
            elif kind not in ('manual', 'edgar', 'akshare_em', 'opendart', 'edinet', 'composite') or not isinstance(metadata['columns'], dict):
                raise ValueError('未知来源类型')
        elif fields_list is not None:
            validated['columns'] = {f: FIELD_REGISTRY[f]['api_col'] for f in fields_list}
        else:
            raise ValueError('缺少元数据 columns')
        return validated

    for field in ('source', 'unit', 'scope', 'industry_version', 'columns', 'as_of', 'kind'):
        if not metadata.get(field):
            raise ValueError('缺少元数据 ' + field)
    if metadata['scope'] != '合并' or metadata['unit'] not in ['元', '万元']:
        raise ValueError('检查单位与合并口径')
    if metadata['kind'] == 'eastmoney':
        validate_mapping(metadata['columns'])
    elif metadata['kind'] == 'manual':
        required = {'ar': '应收账款', 'revenue': '营业收入', 'assets': '总资产', 'profit': '净利润'}
        if metadata['columns'] != required:
            raise ValueError('检查手工字段映射')
    else:
        raise ValueError('未知来源类型')
    return metadata


def _detect_csv_layout(fieldnames: list[str] | None) -> tuple[bool, bool, list[str]]:
    """Return (is_v2, has_sub_industry, value_fields) or raise ValueError."""
    if not fieldnames:
        raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')
    if fieldnames == FIELDS:
        return False, False, list(STANDARD_FIELDS)
    if fieldnames[:4] != ['code', 'name', 'industry', 'year']:
        raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')

    idx = 4
    has_sub_industry = False
    if len(fieldnames) > 4 and fieldnames[4] == 'sub_industry':
        has_sub_industry = True
        idx = 5

    value_fields = fieldnames[idx:]
    if not value_fields:
        raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')

    seen: set[str] = set()
    for col in value_fields:
        if not is_registered_field(col) or col in seen:
            raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')
        seen.add(col)

    return True, has_sub_industry, list(value_fields)


_ALLOWED_VALUE_STATES = frozenset(
    {'reported', 'reported_zero', 'confirmed_zero', 'api_missing', 'not_separately_reported', 'missing'}
)
_NULL_VALUE_STATES = frozenset({'api_missing', 'not_separately_reported', 'missing'})
_ZERO_VALUE_STATES = frozenset({'reported_zero', 'confirmed_zero', 'reported'})


def _extract_value_states_lookup(metadata: dict) -> dict[tuple[str, int, str], str]:
    raw_states = metadata.get('value_states')
    if raw_states is None:
        return {}
    if not isinstance(raw_states, dict):
        raise ValueError('元数据 value_states 必须为 JSON 对象')
    lookup: dict[tuple[str, int, str], str] = {}
    for key, val in raw_states.items():
        if isinstance(val, str):
            parts = str(key).split('|')
            if len(parts) != 3:
                raise ValueError(f'元数据 value_states 键格式非法: {key!r}')
            code_raw, yr_raw, field_name = parts[0].strip(), parts[1].strip(), parts[2].strip()
            try:
                yr_int = int(yr_raw)
            except ValueError as exc:
                raise ValueError(f'元数据 value_states 年份非法: {yr_raw!r}') from exc
            if not is_registered_field(field_name) or val not in _ALLOWED_VALUE_STATES:
                raise ValueError(f'元数据 value_states 字段或状态非法: {key!r} -> {val!r}')
            lookup[(code_raw, yr_int, field_name)] = val
        elif isinstance(val, dict):
            code_raw = str(key).strip()
            for yr_key, fdict in val.items():
                try:
                    yr_int = int(str(yr_key).strip())
                except ValueError as exc:
                    raise ValueError(f'元数据 value_states 年份非法: {yr_key!r}') from exc
                if not isinstance(fdict, dict):
                    raise ValueError(f'元数据 value_states 结构非法: {key!r}/{yr_key!r}')
                for field_name, state in fdict.items():
                    if not is_registered_field(field_name) or state not in _ALLOWED_VALUE_STATES:
                        raise ValueError(f'元数据 value_states 字段或状态非法: {field_name!r} -> {state!r}')
                    lookup[(code_raw, yr_int, field_name)] = state
        else:
            raise ValueError(f'元数据 value_states 条目类型非法: {key!r}')
    return lookup


def parse_and_validate_csv(blob: bytes, metadata: dict) -> dict:
    """Parse and validate a CSV + metadata pair into normalized yuan rows and coverage stats."""
    validated_meta = validate_metadata(metadata)
    unit = validated_meta['unit']
    multiplier = UNIT_MULTIPLIERS[unit]
    value_states_lookup = _extract_value_states_lookup(validated_meta)

    text = decode_csv_bytes(blob)

    reader = csv.DictReader(io.StringIO(text))
    is_v2, has_sub_industry, present_fields = _detect_csv_layout(reader.fieldnames)
    if is_v2 and 'fields' in validated_meta:
        declared_set = set(validated_meta['fields'])
        actual_set = set(present_fields)
        if declared_set != actual_set:
            missing_cols = sorted(declared_set - actual_set)
            extra_cols = sorted(actual_set - declared_set)
            raise ValueError(
                f'v2 元数据 fields 与 CSV 表头字段集合不一致（缺少: {missing_cols}；多余: {extra_cols}）'
            )

    rows = []
    seen_keys: set[tuple[str, int]] = set()
    missing_by_field = {field: 0 for field in present_fields}
    zero_by_field = {field: 0 for field in present_fields}
    negative_by_field = {field: 0 for field in present_fields}
    years_set: set[int] = set()
    companies_set: set[str] = set()
    industries_by_year: dict[int, set[str]] = defaultdict(set)

    id_cols = FIELDS[:4]
    for row_num, raw_row in enumerate(reader, 2):
        if None in raw_row or None in raw_row.values() or not all(raw_row[k].strip() for k in id_cols):
            raise ValueError(f'第 {row_num} 行标识或列数有误')
        market, code, company_id = normalize_stock_code(raw_row['code'])
        name = raw_row['name'].strip()
        industry = raw_row['industry'].strip()
        sub_industry = raw_row['sub_industry'].strip() or None if has_sub_industry else None
        try:
            year = int(raw_row['year'].strip())
        except ValueError as exc:
            raise ValueError(f'第 {row_num} 行年份非整数: {raw_row["year"]!r}') from exc

        key = (code, year)
        if key in seen_keys:
            raise ValueError('重复公司年度，请先核对版本')
        seen_keys.add(key)

        years_set.add(year)
        companies_set.add(company_id)
        industries_by_year[year].add(industry)

        raw_amounts: dict[str, str | None] = {}
        yuan_amounts: dict[str, Decimal | None] = {}
        row_value_states: dict[str, str] = {}
        for field in present_fields:
            raw_text = raw_row[field].strip()
            parsed = parse_decimal_amount(raw_text, field, row_num)
            explicit_state = value_states_lookup.get((code, year, field)) or value_states_lookup.get(
                (raw_row['code'].strip(), year, field)
            )
            if parsed is None:
                missing_by_field[field] += 1
                if explicit_state is not None:
                    if explicit_state not in _NULL_VALUE_STATES:
                        raise ValueError(f'第 {row_num} 行 {field} 值为空，与状态 {explicit_state} 冲突')
                    row_value_states[field] = explicit_state
                elif is_v2 and validated_meta.get('kind') == 'eastmoney':
                    row_value_states[field] = 'api_missing'
                else:
                    row_value_states[field] = 'missing'
            else:
                if parsed == 0:
                    zero_by_field[field] += 1
                    if explicit_state is not None:
                        if explicit_state not in _ZERO_VALUE_STATES:
                            raise ValueError(f'第 {row_num} 行 {field} 值为 0，与状态 {explicit_state} 冲突')
                        row_value_states[field] = explicit_state
                    else:
                        row_value_states[field] = 'reported_zero'
                else:
                    if parsed < 0:
                        negative_by_field[field] += 1
                    if explicit_state is not None:
                        if explicit_state != 'reported':
                            raise ValueError(f'第 {row_num} 行 {field} 值非零，与状态 {explicit_state} 冲突')
                        row_value_states[field] = explicit_state
                    else:
                        row_value_states[field] = 'reported'
            raw_amounts[field] = raw_text or None
            yuan_amounts[field] = to_yuan(parsed, unit)

        rows.append(
            {
                'market': market,
                'code': code,
                'company_id': company_id,
                'name': name,
                'industry': industry,
                'sub_industry': sub_industry,
                'year': year,
                'present_fields': list(present_fields),
                'raw_amounts': raw_amounts,
                'yuan_amounts': yuan_amounts,
                'value_states': row_value_states,
            }
        )

    if not rows:
        raise ValueError('空样本')

    by_code_industries: dict[str, dict] = {}
    for row in rows:
        ent = by_code_industries.setdefault(row['code'], {'code': row['code'], 'name': row['name'], 'by_year': {}})
        ent['by_year'][row['year']] = row['industry']
    industry_inconsistencies = [
        ent for _, ent in sorted(by_code_industries.items()) if len(set(ent['by_year'].values())) > 1
    ]

    stats = {
        'raw_rows': len(rows),
        'unique_companies': len(companies_set),
        'years': sorted(years_set),
        'industries_by_year': {str(y): sorted(inds) for y, inds in sorted(industries_by_year.items())},
        'industry_inconsistencies': industry_inconsistencies,
        'present_fields': list(present_fields),
        'schema_version': '2.0' if is_v2 else '1.0',
        'missing_by_field': missing_by_field,
        'zero_by_field': zero_by_field,
        'negative_by_field': negative_by_field,
        'unit': unit,
        'unit_multiplier': str(multiplier),
    }
    return {'metadata': validated_meta, 'rows': rows, 'stats': stats}


def load_pair(csv_path, meta_path):
    metadata = json.loads(Path(meta_path).read_text(encoding='utf-8'))
    return Path(csv_path).read_bytes(), validate_metadata(metadata)


def compare(path,metadata,year,industry):
    blob,source = load_pair(path,metadata)
    results=[run(blob,year,industry),run(blob,year,industry,'ge',10)]
    for saved in results:
        verify(blob,saved)
    return dict(source=source,runs=results)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('csv')
    parser.add_argument('metadata')
    parser.add_argument('year',type=int)
    parser.add_argument('industry')
    parser.add_argument('--db', type=Path, help='可选：同时将快照写入 DuckDB 数据库')
    a=parser.parse_args()
    try:
        output = compare(a.csv,a.metadata,a.year,a.industry)
        if a.db is not None:
            from .storage import import_snapshot, init_db, sync_indicator_dictionary
            blob, meta = load_pair(a.csv, a.metadata)
            init_db(a.db)
            sync_indicator_dictionary(a.db)
            output['snapshot'] = import_snapshot(a.db, blob, meta)
        print(json.dumps(output,ensure_ascii=False,indent=2))
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(1, f'导入失败：{exc}\n')
