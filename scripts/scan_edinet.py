"""B7-4：逐日扫描 EDINET 书类一览并缓存（取到即保存，应对 10 年滚动窗口过期）。

只缓存一览元数据，不下载书类正文。用法：scan_edinet.py [起始日] [截止日]
"""
import sys
from datetime import date, timedelta

from finance_lab.sources.base import SourceError
from finance_lab.sources.jp.client import EdinetClient

start = date.fromisoformat(sys.argv[1] if len(sys.argv) > 1 else '2016-12-20')
end = date.fromisoformat(sys.argv[2] if len(sys.argv) > 2 else (date.today() - timedelta(days=8)).isoformat())
c = EdinetClient()
d, n, missing = start, 0, []
while d <= end:
    try:
        n += len(c.documents(d.isoformat()))
    except SourceError as exc:
        missing.append((d.isoformat(), exc.code))
    d += timedelta(days=1)
    if d.day == 1:
        print(d.isoformat(), 'docs', n, 'network', c.stats['network'], 'missing', len(missing), flush=True)
print('done', n, c.stats, 'missing', missing[:20], len(missing))
