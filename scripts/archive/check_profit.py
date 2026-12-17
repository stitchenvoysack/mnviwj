# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Inspect one issuer for annual consolidated statement fields, without exporting the full table."""
from pathlib import Path
import akshare as ak
import json
import pandas as pd

df = ak.stock_profit_sheet_by_report_em(symbol='SH600519')
keys=['REPORT_DATE','OPERATE_INCOME','TOTAL_OPERATE_INCOME','NETPROFIT','PARENT_NETPROFIT']
print('Missing:',sorted(set(keys)-set(df.columns)),flush=True)
years = pd.to_datetime(df['REPORT_DATE']).dt.strftime('%Y%m%d')
sub = df.loc[years.isin(['20221231','20231231','20241231']),keys]
print(sub.to_string(index=False))
if len(sub)!=3 or sub.REPORT_DATE.nunique()!=3 or sub.isna().any().any():
    raise ValueError('年报不完整')
out=Path(__file__).resolve().parents[1]/'reports'
out.mkdir(exist_ok=True)
(out/'profit_check.json').write_text(json.dumps(dict(symbol='SH600519',years=3,fields=keys,
    different_profit=int((sub.NETPROFIT!=sub.PARENT_NETPROFIT).sum()),
    different_revenue=int((sub.OPERATE_INCOME!=sub.TOTAL_OPERATE_INCOME).sum())),indent=2))
