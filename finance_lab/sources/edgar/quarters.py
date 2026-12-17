# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Pilot: original 10-Q and 10-K observations for a known fiscal year window."""
from datetime import date
from decimal import Decimal

from ..base import CompanyPeriod, Disclosure
from .concepts import CONCEPTS
from .extract import _usd_facts

FIELDS = ('revenue', 'cost_of_revenue', 'profit', 'operating_cash_flow', 'assets', 'total_liabilities')


def quarterly_disclosures(facts, *, cik, year, start, end):
    """Only own-period USD facts; never relabel comparative figures as original releases."""
    if int(facts['cik']) != int(cik):
        raise ValueError('申报主体与请求不一致')
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if not 350 <= days <= 380:
        raise ValueError('财年跨度异常')
    for field in FIELDS:
        kind = CONCEPTS[field]['kind']
        found = {}
        for tag in CONCEPTS[field]['tags']:
            for row in _usd_facts(facts, tag):
                fp = row.get('fp')
                if fp not in ('Q1','Q2','Q3','FY') or row.get('form') != ('10-K' if fp == 'FY' else '10-Q'):
                    continue
                if not start <= row['end'] <= end or not row.get('filed') or row.get('val') is None:
                    continue
                q = 4 if fp == 'FY' else int(fp[1])
                age = (date.fromisoformat(row['end']) - date.fromisoformat(start)).days + 1
                if (q == 4 and row['end'] != end) or abs(age - 91*q) > 16:
                    continue
                # Exclude prior-year columns supplied by a later filing of the same form.
                if (date.fromisoformat(row['filed'])-date.fromisoformat(row['end'])).days not in range(181):
                    continue
                begin = row.get('start')
                if kind == 'instant':
                    if begin:
                        continue
                    typ = 'FY' if q == 4 else 'Q'
                elif begin == start:
                    typ = 'FY' if q == 4 else 'YTD'
                elif begin and begin > start and q in (2,3) and 77 <= (
                        date.fromisoformat(row['end']) - date.fromisoformat(begin)).days + 1 <= 105:
                    typ = 'Q'
                else:
                    continue
                k = (q, typ)
                if k in found and found[k].tag != tag:
                    continue
                p = CompanyPeriod(f'SEC:{int(cik):010d}', year, None if typ == 'FY' else q, typ, begin, row['end'])
                item = Disclosure(p, field, kind, Decimal(str(row['val'])), 'SEC', row['accn'],
                                  row['filed'], row['accn'], 'USD', 'USD', tag, 'reported', row['form'])
                if k in found and found[k] != item:
                    raise ValueError(f'{field} 第 {q} 季存在多个披露版本')
                found[k] = item
        yield from found.values()
