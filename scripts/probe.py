# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Live check only. Stores column names and counts, never sends data to a model."""
import json
import sys
import time
from pathlib import Path
import akshare as ak

out = Path(__file__).resolve().parents[1]/'reports'
out.mkdir(exist_ok=True)
summary={'version':ak.__version__, 'checks':[]}
for date in sys.argv[1:] or ['20231231']:
    if len(date)!=8 or not date.isdigit() or not date.endswith('1231'):
        raise ValueError('请用 YYYY1231')
    for method in ('stock_zcfz_em','stock_lrb_em'):
        item=dict(date=date,method=method)
        try:
            df=getattr(ak,method)(date=date)
            item.update(rows=len(df),columns=list(df.columns),unique=int(df['股票代码'].nunique()))
            if df.empty:
                item.update(error='空表')
        except Exception as exc:
            item.update(error=type(exc).__name__)
        summary['checks'].append(item)
        print(item,flush=True)
        (out/'probe.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
        if 'error' in item:
            sys.exit(1)
        time.sleep(1)
