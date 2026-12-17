"""Cache audited SEC originals by CIK and accession. Default is strictly offline."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

from finance_lab.sources.base import SourceError
from finance_lab.sources.edgar.client import EdgarClient

GM_REPORTS = ['https://www.sec.gov/Archives/edgar/data/1467858/000146785825000096/gm-20250331.htm',
              'https://www.sec.gov/Archives/edgar/data/1467858/000146785825000121/gm-20250630.htm']


def sync(client, root, urls):
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    for url in sorted(set(urls)):
        cik, accession, filename = url.rsplit('/', 3)[1:]
        if not cik.isdigit() or not accession.isdigit() or not filename.endswith('.htm'):
            raise ValueError('申报路径格式不符')
        dest = root/cik/accession/filename
        item = dict(cik=cik, accession=accession, url=url)
        try:
            cached = client.cached_meta(url) or {}
            refresh = cached.get('status') == 404 and not client.offline
            body, meta = client.get_bytes(url, refresh=refresh)
            digest = hashlib.sha256(body).hexdigest()
            if digest != meta['sha256'] or b'<html' not in body.lower():
                raise ValueError('原文内容或哈希异常')
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists() or hashlib.sha256(dest.read_bytes()).hexdigest()!=digest:
                tmp = dest.with_suffix('.part')
                tmp.write_bytes(body)
                tmp.replace(dest)
            item.update(status='cached', sha256=digest, path=str(dest.relative_to(root)))
        except (SourceError, ValueError, OSError) as e:
            item.update(status='failed', reason=e.code if isinstance(e,SourceError) else str(e))
        entries.append(item)
        (root/'manifest.json').write_text(json.dumps(entries,ensure_ascii=False,indent=2))
    return entries


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--online',action='store_true')
    parser.add_argument('--ticker',help='One ticker from docs/sec_annual_anchors.csv')
    args = parser.parse_args()
    ticker = (args.ticker or '').upper()
    with Path('docs/sec_annual_anchors.csv').open() as f:
        sources = [r['source'] for r in csv.DictReader(f) if not ticker or r['ticker']==ticker]
    if not sources:
        parser.error('未找到对应的原文核对记录')
    if not ticker or ticker=='GM':
        sources += GM_REPORTS
    rows = sync(EdgarClient(offline=not args.online), Path('reports/g2_13b/filings')/(ticker or 'all'), sources)
    n = sum(x['status']=='cached' for x in rows)
    print(f'{n}/{len(rows)} 份原文已缓存')
    raise SystemExit(int(n!=len(rows)))
