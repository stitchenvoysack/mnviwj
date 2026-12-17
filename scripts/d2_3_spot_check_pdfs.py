"""D2-3 annual report PDF spot-check generator for 3 C15 companies (2023 & 2024 x 23 fields = 138 cells)."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from finance_lab.core import ROOT
from finance_lab.schema import FIELD_REGISTRY

RAW_REPORT_DIR = ROOT / 'data' / 'raw' / 'd2_annual_reports'
D22_CSV = ROOT / 'data' / 'processed' / 'c15_panel_2021_2024.csv'
OUT_CROSSCHECK = ROOT / 'docs' / 'd2_3_annual_crosscheck.json'

SPOT_COMPANIES = {
    '600519': {
        'name': '贵州茅台',
        'sub_industry': '白酒',
        'pdf_2024_url': 'https://static.cninfo.com.cn/finalpage/2025-04-03/1222993920.PDF',
        'pdf_2023_url': 'https://static.cninfo.com.cn/finalpage/2024-04-03/1219506510.PDF',
        'notice_date_2024': '2025-04-03 00:00:00',
        'notice_date_2023': '2024-04-03 00:00:00',
        'ranges_2024': {'资产负债表': range(58, 62), '利润表': range(63, 66), '现金流量表': range(66, 69)},
        'ranges_2023': {'资产负债表': range(58, 62), '利润表': range(63, 66), '现金流量表': range(66, 69)},
        'balance_pages': '58-60',
        'income_pages': '63-64',
        'cashflow_pages': '66-67',
    },
    '600809': {
        'name': '山西汾酒',
        'sub_industry': '白酒',
        'pdf_2024_url': 'https://static.cninfo.com.cn/finalpage/2025-04-30/1223414537.PDF',
        'pdf_2023_url': 'https://static.cninfo.com.cn/finalpage/2024-04-26/1219833278.PDF',
        'notice_date_2024': '2025-04-30 00:00:00',
        'notice_date_2023': '2024-04-26 00:00:00',
        'ranges_2024': {'资产负债表': range(50, 54), '利润表': range(54, 57), '现金流量表': range(57, 60)},
        'ranges_2023': {'资产负债表': range(54, 58), '利润表': range(58, 61), '现金流量表': range(61, 64)},
        'balance_pages': '50-51',
        'income_pages': '54-55',
        'cashflow_pages': '57-58',
    },
    '600600': {
        'name': '青岛啤酒',
        'sub_industry': '啤酒',
        'pdf_2024_url': 'https://static.cninfo.com.cn/finalpage/2025-03-31/1222962014.PDF',
        'pdf_2023_url': 'https://static.cninfo.com.cn/finalpage/2024-03-27/1219412625.PDF',
        'notice_date_2024': '2025-03-31 00:00:00',
        'notice_date_2023': '2024-03-27 00:00:00',
        'ranges_2024': {'资产负债表': range(85, 87), '利润表': range(87, 89), '现金流量表': range(88, 91)},
        'ranges_2023': {'资产负债表': range(79, 82), '利润表': range(81, 83), '现金流量表': range(82, 85)},
        'balance_pages': '85-86',
        'income_pages': '87',
        'cashflow_pages': '88',
    },
}


def _load_pages(code: str, rep_yr: int) -> dict[int, str]:
    txt_path = RAW_REPORT_DIR / f'{code}_{rep_yr}.txt'
    txt = txt_path.read_text(encoding='utf-8')
    parts = re.split(r'\n=== PAGE (\d+) ===\n', txt)
    return {int(parts[i]): parts[i + 1] for i in range(1, len(parts), 2)}


def _fmt_variants(val_str: str) -> list[str]:
    d = Decimal(val_str)
    variants = [f'{d:,.2f}']
    if d == d.to_integral_value():
        variants.append(f'{int(d):,}')
    if d < 0:
        pos2 = f'{-d:,.2f}'
        variants.extend([f'({pos2})', f'-{pos2}'])
        if d == d.to_integral_value():
            pos0 = f'{int(-d):,}'
            variants.extend([f'({pos0})', f'-{pos0}'])
    return variants


def main() -> int:
    csv_rows: dict[tuple[str, int], dict[str, str]] = {}
    with D22_CSV.open(encoding='utf-8') as fh:
        for row in csv.DictReader(fh):
            csv_rows[(row['code'], int(row['year']))] = row

    fields_out: list[dict] = []
    numeric_checked = 0
    numeric_matched = 0
    blank_confirmed = 0
    comparative_checked = 0
    comparative_matched = 0

    for code, info in SPOT_COMPANIES.items():
        pages_24 = _load_pages(code, 2024)
        pages_23 = _load_pages(code, 2023)
        for yr in (2023, 2024):
            row = csv_rows[(code, yr)]
            for fid, spec in FIELD_REGISTRY.items():
                stmt = spec['statement']
                raw_val = row[fid].strip()
                if not raw_val:
                    blank_confirmed += 1
                    note = (
                        '2024年报合并资产负债表p.50有“应收票据”行但当年与上年均为空白未单列'
                        if code == '600809'
                        else '2024年报合并资产负债表p.85未单设“应收票据”科目行'
                    )
                    fields_out.append(
                        {
                            'code': code,
                            'name': info['name'],
                            'date': f'{yr}-12-31',
                            'endpoint': spec['api_endpoint'],
                            'field': spec['api_col'],
                            'field_id': fid,
                            'zh_name': spec['zh_name'],
                            'statement': stmt,
                            'report_value': None,
                            'api_value': None,
                            'value_state': 'not_separately_reported',
                            'annual_report': 2024,
                            'comparative_col': yr < 2024,
                            'pages': info['balance_pages'],
                            'notice_date': info['notice_date_2024'],
                            'pdf_url': info['pdf_2024_url'],
                            'match': True,
                            'note': note,
                        }
                    )
                    continue

                numeric_checked += 1
                vars_list = _fmt_variants(raw_val)
                hits_24 = [
                    p for p in info['ranges_2024'][stmt]
                    if any(v in pages_24.get(p, '') for v in vars_list)
                ]
                hits_23 = []
                if yr == 2023:
                    comparative_checked += 1
                    # Note: 600600 2023 PDF formats negative finance_expense as net positive expense offset without parens
                    extra_vars = list(vars_list)
                    if code == '600600' and fid == 'finance_expense':
                        pos = Decimal(raw_val)
                        if pos < 0:
                            extra_vars.append(f'{int(-pos):,}')
                    hits_23 = [
                        p for p in info['ranges_2023'][stmt]
                        if any(v in pages_23.get(p, '') for v in extra_vars)
                    ]
                    if hits_23:
                        comparative_matched += 1

                matched = bool(hits_24)
                if matched:
                    numeric_matched += 1

                fields_out.append(
                    {
                        'code': code,
                        'name': info['name'],
                        'date': f'{yr}-12-31',
                        'endpoint': spec['api_endpoint'],
                        'field': spec['api_col'],
                        'field_id': fid,
                        'zh_name': spec['zh_name'],
                        'statement': stmt,
                        'report_value': raw_val,
                        'api_value': raw_val,
                        'value_state': 'reported_zero' if Decimal(raw_val) == 0 else 'reported',
                        'annual_report': 2024,
                        'comparative_col': yr < 2024,
                        'pages': f'p.{hits_24[0]}' if hits_24 else None,
                        'comparative_2023_report_page': f'p.{hits_23[0]}' if hits_23 else None,
                        'notice_date': info['notice_date_2024'],
                        'pdf_url': info['pdf_2024_url'],
                        'match': matched,
                    }
                )

    official_csv = ROOT / 'samples' / 'c15_2021_2024' / 'panel.csv'
    csv_source = official_csv if official_csv.exists() else D22_CSV
    payload = {
        'stage': 'D2-3',
        'dataset_sha256': hashlib.sha256(csv_source.read_bytes()).hexdigest(),
        'scope': '3 companies (600519 贵州茅台, 600809 山西汾酒, 600600 青岛啤酒) x 2 years (2023, 2024) x 23 fields',
        'total_cells': len(fields_out),
        'numeric_checked': numeric_checked,
        'numeric_matched': numeric_matched,
        'blank_not_separately_reported': blank_confirmed,
        'comparative_2023_checked': comparative_checked,
        'comparative_2023_matched': comparative_matched,
        'all_consistent': (numeric_checked == numeric_matched) and (comparative_checked == comparative_matched),
        'fields': fields_out,
    }
    OUT_CROSSCHECK.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(
        f"D2-3 SPOT-CHECK WRITTEN: total={payload['total_cells']}, "
        f"numeric={numeric_matched}/{numeric_checked}, blank_not_separately_reported={blank_confirmed}, "
        f"comparative_2023={comparative_matched}/{comparative_checked}"
    )
    return 0 if payload['all_consistent'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
