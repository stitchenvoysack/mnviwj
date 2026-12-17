# free signals: https://194-242-56-10.sslip.io/m/gh
"""Import the quarterly table of a frozen CNInfo annual report, at its actual publication date."""
import calendar
import hashlib
import json
import re
from datetime import date
from decimal import Decimal
from fractions import Fraction

from ... import period_store
from ...core import ROOT
from ...ops.panel import Panel
from ...periods import encode
from ...samples import load_sample
from ..base import CompanyPeriod, Disclosure
from ..registry import public_view
from .quarters import company_id, em_symbol

FIELDS = {'revenue': '营业收入', 'parent_profit': '归属于上市公司股东的净利润',
          'operating_cash_flow': '经营活动产生的现金流量净额'}
PILOT = ('600519', '600809', '600600')
YEAR_RANGE = range(2021, 2025)


def extract(text):
    text = text.replace('\0', '')
    pos = text.index('分季度主要财务')
    page = int(re.findall(r'=== PAGE (\d+) ===', text[:pos])[-1])
    section = text[pos:pos + 900]
    header = ''.join(section.split('营业收入')[0].split())
    if '单位：元' not in header or not re.search('第一季度.*第二季度.*第三季度.*第四季度', header):
        raise ValueError('季度列或人民币单位不匹配')
    # Limit to the four rows, including the non-recurring-item adjusted profit row.
    nums = list(re.finditer(r'[-−]?\s*\d{1,3}(?:,\d{3})+(?:\.\d+)?', section))
    if len(nums) < 16:
        raise ValueError('季度表数值不完整')
    values = {}
    for field, offset in zip(FIELDS, (0, 4, 12)):
        label = section[nums[offset-1].end() if offset else 0:nums[offset+3].end()+12]
        if FIELDS[field] not in re.sub(r'[\s\d,\.−-]', '', label):
            raise ValueError('缺少行标题 ' + field)
        values[field] = [Decimal(''.join(m.group().split()).replace(',', '').replace('−', '-'))
                         for m in nums[offset:offset+4]]
    return page, values


def build(directory=ROOT/'data/raw/d2_annual_reports', *, root=None, activate=False):
    sample = 'c15_periods'
    blob, _, _ = load_sample('c15')
    panel = Panel.from_blob(blob, None)
    urls = json.loads((ROOT/'docs/c15_annual_locators.json').read_text())
    data, entities, audit, gaps = {}, {}, {}, {}
    for code in [*PILOT, *sorted(set(panel.codes) - set(PILOT))]:
        sym = em_symbol(code)
        cid = company_id(sym)
        entities[code] = dict(company_id=cid, symbol=sym, exchange=sym[:2], name=panel.name(code))
        for year in YEAR_RANGE:
            key = f'{code}_{year}'
            pdf, txt = (directory / (key + ext) for ext in ('.pdf', '.txt'))
            if key not in urls or not pdf.exists() or not txt.exists():
                gaps[key] = '本地没有完整原文和定位'
                continue
            locator = urls[key]
            url = locator['url']
            if not re.fullmatch(r'https://static[.]cninfo[.]com[.]cn/finalpage/[0-9-]+/[0-9]+[.]PDF', url):
                raise ValueError(key + ' 公告定位不合法')
            pdf_bytes = pdf.read_bytes()
            digest = hashlib.sha256(pdf_bytes).hexdigest()
            if digest != locator['pdf_sha256'] or hashlib.sha256(txt.read_bytes()).hexdigest() != locator['txt_sha256']:
                raise ValueError(key + ' 原文或抽取文本哈希改变，须重新核对')
            filed = date.fromisoformat(url.split('/')[-2]).isoformat()
            text = txt.read_text()
            if str(year) not in text[:500] or not pdf_bytes.startswith(b'%PDF'):
                raise ValueError(key + ' 年份或文件类型错误')
            page, table = extract(text)
            entry = audit[key] = dict(url=url, page=page, pdf_sha256=digest,
                                      text_sha256=hashlib.sha256(text.encode()).hexdigest(), fields={})
            for field, amounts in table.items():
                annual = panel.raw(code, field, year)
                ok = annual == Fraction(sum(amounts))
                entry['fields'][field] = dict(sum=str(sum(amounts)), annual=str(annual), matched=ok)
                if not ok:
                    gaps[key + ':' + field] = '四季合计与冻结年报不符，排除该字段'
                    continue
                rows = data.setdefault(code, {}).setdefault(str(year), [])
                for q, amount in enumerate(amounts, 1):
                    month = 3*q
                    p = CompanyPeriod(cid, year, q, 'Q', f'{year}-{month-2:02}-01',
                                      date(year, month, calendar.monthrange(year, month)[1]).isoformat())
                    fact = Disclosure(p, field, 'flow', amount, 'cninfo_table', f'{url}#page={page}',
                                      filed, digest, 'CNY', 'CNY', FIELDS[field], 'reported', '年报分季度表')
                    rows.append(json.loads(encode(fact)))
    if not all(data.get(c) for c in PILOT):
        raise ValueError('三家抽核样本尚未齐备，停止发布')
    coverage = {}
    for code, years in data.items():
        fields = {}
        for field in FIELDS:
            ys = {int(y) for y, rows in years.items() if any(r['field'] == field for r in rows)}
            n = len(ys)*4
            fields[field] = dict(zh=FIELDS[field], reported=n, with_notice_date=n, single_computable=n,
                                 ttm_computable=len(ys)+3*sum(y-1 in ys for y in ys), gaps={})
        coverage[code] = dict(fields=fields, reports=len(years))
    totals = dict(companies=len(panel.codes), with_data=len(data), reports=len(audit),
                  candidate_company_quarters=len(panel.codes)*len(YEAR_RANGE)*4,
                  excluded={c:'无可核对原文' for c in panel.codes if c not in data})
    for k in ('single_computable', 'ttm_computable', 'with_notice_date'):
        totals[k] = sum(f[k] for c in coverage.values() for f in c['fields'].values())
    manifest = dict(sample=sample, market='cn', currency='CNY', entities=entities,
                    annual=dict(panel_csv_sha256=panel.dataset_sha256), field_map_version='cninfo-table-v1',
                    sources=[public_view('cninfo_table')], version_policy='annual_filing_date',
                    note='年报分季度表，仅含核对通过的营收、归母净利润和经营现金流。按年报公告日可用，不代表季报首发值。',
                    coverage=dict(totals=totals, companies=coverage), blocked={})
    vid = period_store.publish(sample, manifest, data, {'reconciliation.json':audit, 'gaps.json':gaps},
                               root=root, keep_current=not activate)
    return vid, totals, {k:v for k,v in gaps.items() if ':' in k}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--activate', action='store_true')
    print(build(activate=parser.parse_args().activate))
