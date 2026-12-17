"""Offline group comparison. Monetary columns share a unit, thresholds use percentage points."""
from __future__ import annotations

import csv
import hashlib
import io
import json
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

import duckdb

from .schema import STANDARD_FIELDS, is_registered_field

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / 'tests/fixtures/demo.csv'
FIELDS = 'code name industry year ar revenue assets profit'.split()
EXPECTED_HEADER = ','.join(FIELDS)


def _parse_v01_csv_header(fieldnames: list[str] | None) -> list[str]:
    """Return numeric column names for v1 8-column or v2 multi-field CSVs containing STANDARD_FIELDS."""
    if not fieldnames:
        raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')
    if fieldnames == FIELDS:
        return list(FIELDS[4:])
    if fieldnames[:4] != ['code', 'name', 'industry', 'year']:
        raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')

    idx = 5 if (len(fieldnames) > 4 and fieldnames[4] == 'sub_industry') else 4
    value_fields = fieldnames[idx:]
    if not value_fields:
        raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')

    seen: set[str] = set()
    for col in value_fields:
        if not is_registered_field(col) or col in seen:
            raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')
        seen.add(col)

    if not set(STANDARD_FIELDS).issubset(seen):
        raise ValueError(f'列名或顺序不符合模板，正确列名应为：{EXPECTED_HEADER}')
    return list(value_fields)


def decode_csv_bytes(blob: bytes) -> str:
    """Decode UTF-8 CSV bytes; detect GBK / invalid encodings with clear Chinese guidance."""
    try:
        return blob.decode('utf-8-sig')
    except UnicodeDecodeError:
        try:
            blob.decode('gbk')
        except UnicodeDecodeError:
            raise ValueError('文件不是有效的 UTF-8 CSV 文本，请检查文件编码与格式') from None
        raise ValueError('文件是 GBK 编码，请在 Excel 中另存为「CSV UTF-8（逗号分隔）」后再上传') from None


def detect_industry_inconsistencies(blob: bytes) -> list[dict]:
    """Return companies whose industry label differs across years in the CSV."""
    text = decode_csv_bytes(blob)
    rows = csv.DictReader(io.StringIO(text))
    try:
        _parse_v01_csv_header(rows.fieldnames)
    except ValueError:
        return []
    by_code: dict[str, dict] = {}
    for row in rows:
        if None in row or None in row.values():
            continue
        code = str(row['code']).strip()
        name = str(row['name']).strip()
        ind = str(row['industry']).strip()
        yr_raw = str(row['year']).strip()
        if not (code and ind and yr_raw):
            continue
        try:
            yr = int(yr_raw)
        except ValueError:
            continue
        entry = by_code.setdefault(code, {'code': code, 'name': name or code, 'by_year': {}})
        if name:
            entry['name'] = name
        entry['by_year'][yr] = ind

    inconsistent: list[dict] = []
    for code, entry in sorted(by_code.items()):
        if len(set(entry['by_year'].values())) > 1:
            inconsistent.append(entry)
    return inconsistent


def panel(blob, year, industry):
    text = decode_csv_bytes(blob)
    rows = csv.DictReader(io.StringIO(text))
    value_fields = _parse_v01_csv_header(rows.fieldnames)
    values = []
    for n, row in enumerate(rows, 2):
        if None in row or None in row.values() or not all(row[k].strip() for k in FIELDS[:4]):
            raise ValueError(f'第 {n} 行标识或列数有误')
        try:
            yr = int(row['year'].strip())
        except ValueError:
            raise ValueError(f'第 {n} 行 year 列的年份“{row["year"].strip()}”不是有效整数') from None
        parsed_vals: dict[str, str | None] = {}
        for field in value_fields:
            s = row[field].strip()
            if s:
                try:
                    d = Decimal(s)
                except InvalidOperation:
                    raise ValueError(
                        f'第 {n} 行 {field} 列的值“{s}”不是数字；请去掉千分位逗号、百分号或 NA，缺失请留空'
                    ) from None
                if not d.is_finite():
                    raise ValueError(f'第 {n} 行 {field} 列存在非有限值')
            parsed_vals[field] = s or None
        values.append(
            (
                *[row[k].strip() for k in FIELDS[:3]],
                yr,
                *(parsed_vals[f] for f in STANDARD_FIELDS),
            )
        )
    if not values:
        raise ValueError('空样本')
    with duckdb.connect(':memory:', config={'enable_external_access': 'false'}) as db:
        db.execute('CREATE TABLE f(code VARCHAR, label VARCHAR, sector VARCHAR, yr INT, ar VARCHAR, rev VARCHAR, assets VARCHAR, profit VARCHAR)')
        db.executemany('INSERT INTO f VALUES (?,?,?,?,?,?,?,?)', values)
        if db.execute('SELECT code, yr FROM f GROUP BY code, yr HAVING count(*)>1').fetchone():
            raise ValueError('重复公司年度，请先核对版本')
        # Exact year joins prevent gaps from being treated as adjacent periods.
        selected = db.execute('''SELECT t.code,t.label,t.sector,b.ar,b.rev,b.assets,t.ar,t.rev,t.assets,t.profit,
            u.assets,u.profit FROM f t LEFT JOIN f b ON b.code=t.code AND b.yr=t.yr-1
            LEFT JOIN f u ON u.code=t.code AND u.yr=t.yr+1
            WHERE t.yr=? ORDER BY t.code''', [year]).fetchall()
    if not any(row[2] == industry for row in selected):
        raise ValueError('基准年或行业无数据')
    valid, excluded = [], {}
    for code, name, sector, *amounts in selected:
        if sector != industry:
            excluded[code] = f'基准年行业为 {sector}，与所选 {industry} 不符'
            continue
        if None in amounts:
            excluded[code] = '缺相邻年份或必要字段'
            continue
        ar0, rev0, a0, ar, rev, a, profit, a1, profit1 = map(Fraction, amounts)
        if min(ar0, rev0, a0, a, a1) <= 0:
            excluded[code] = '基期应收、营收或资产非正'
            continue
        gap = 100 * (ar/ar0 - rev/rev0)
        now, later = 200*profit/(a0+a), 200*profit1/(a+a1)
        valid.append((code, name, gap, now, later))
    return valid, excluded


def run(blob, year=2023, industry='制造业', op='gt', threshold_pp=0):
    if op not in ('gt', 'ge') or type(threshold_pp) not in (int, float):
        raise ValueError('只支持 gt、ge 和数值门槛')
    threshold = Fraction(str(threshold_pp))
    valid, excluded = panel(blob, year, industry)
    records = []
    for code, name, gap, now, later in valid:
        observed = gap > threshold if op == 'gt' else gap >= threshold
        records.append(dict(code=code, name=name, gap_pp=float(gap), roa_pct=float(now),
                            next_roa_pct=float(later), down=later<now, observed=observed))
    groups = []
    for flag in (True, False):
        subset = [r for r in records if r['observed']==flag]
        k = sum(r['down'] for r in subset)
        groups.append(dict(n=len(subset), down=k, rate=k/len(subset) if subset else None))
    params = dict(year=year, industry=industry, op=op, threshold_pp=threshold_pp)
    result = dict(version='0.1', dataset=hashlib.sha256(blob).hexdigest(), params=params,
                  records=records, excluded=excluded, groups=groups)
    result['id'] = hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()[:16]
    return result


def verify(blob, saved):
    if saved != run(blob, **saved['params']):
        raise ValueError('数据、参数或结果不一致')
    return True


def demo():
    blob = DEMO.read_bytes()
    runs = [run(blob), run(blob, op='ge', threshold_pp=10)]
    folder = ROOT/'reports'
    folder.mkdir(exist_ok=True)
    for result in runs:
        path = folder / (result['id']+'.json')
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2), encoding='utf-8')
        verify(blob,json.loads(path.read_text(encoding='utf-8')))
        print(path.name, result['groups'])


if __name__ == '__main__':
    demo()
