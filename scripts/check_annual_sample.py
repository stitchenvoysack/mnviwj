# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Compare the public annual-report extract with independent AKShare fields."""
import csv
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import akshare as ak

ROOT = Path(__file__).resolve().parents[1]
SOURCE_COLUMNS = {
    'stock_balance_sheet_by_yearly_em': {'ar': 'ACCOUNTS_RECE', 'assets': 'TOTAL_ASSETS'},
    'stock_profit_sheet_by_yearly_em': {'revenue': 'OPERATE_INCOME', 'profit': 'NETPROFIT'},
}


def compare():
    by_code = defaultdict(dict)
    with (ROOT / 'samples/annual_reports/panel.csv').open(encoding='utf-8', newline='') as source:
        for row in csv.DictReader(source):
            by_code[row['code']][f"{row['year']}-12-31"] = row
    checks = []
    for code, dates in by_code.items():
        for endpoint, mapping in SOURCE_COLUMNS.items():
            frame = getattr(ak, endpoint)(symbol=f'SH{code}')
            for date, expected in dates.items():
                mask = (frame.REPORT_DATE.str[:10] == date) & (frame.SECURITY_CODE == code)
                selected = frame.loc[mask]
                if len(selected) != 1:
                    raise ValueError(f'{code} {date} {endpoint} 返回 {len(selected)} 条记录')
                row = selected.iloc[0]
                for csv_column, api_column in mapping.items():
                    actual = Decimal(str(row[api_column]))
                    target = Decimal(expected[csv_column])
                    checks.append(dict(code=code, date=date, endpoint=endpoint, field=api_column,
                                       report_value=str(target), api_value=str(actual),
                                       notice_date=str(row['NOTICE_DATE']), match=actual == target))
            print(code, endpoint, '已核对三个年末', flush=True)
    return checks


if __name__ == '__main__':
    checks = compare()
    reports = ROOT / 'reports'
    reports.mkdir(exist_ok=True)
    passed = sum(item['match'] for item in checks)
    summary = dict(akshare=ak.__version__, matched=passed, checked=len(checks), fields=checks)
    (reports / 'annual_crosscheck.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                                   encoding='utf-8')
    print(f'{passed}/{len(checks)} 个字段逐分一致', flush=True)
    raise SystemExit(0 if passed == len(checks) else 1)
