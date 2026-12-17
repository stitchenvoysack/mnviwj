# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B7-3：韩国季度期间数据（OpenDART 一季报 11013、半年报 11012、三季报 11014、事业报告 11011）。

- 合并报表（CFS），原币 KRW。
- 损益表：季度报告同时给当期三个月（thstrm_amount）和当年累计（thstrm_add_amount）。累计数登记为披露记录
  （与美股、A 股相同，单季由累计差分），三个月数只用于对账；一季报的当期数即累计数。
- 现金流量表：季度报告只给累计数（thstrm_amount）。资产负债表：期末余额。
- 第四季度＝全年−前三季累计；韩国报告不单列第四季度三个月数，所以没有「四季合计对全年」的独立核对。
- 披露日取接收编号（rcept_no）前 8 位；同一报告的更正版本以 OpenDART 返回的最新接收编号为准。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from ... import period_store
from ...periods import encode
from ..base import CompanyPeriod, Disclosure, SourceError
from ..cn.period_build import _coverage
from ..reconcile import reconcile_company
from ..registry import public_view
from .build import pick
from .client import NO_DATA, DartClient

ADAPTER = 'finance_lab.sources.kr.quarters@1'
FIELD_MAP_VERSION = 'kr-quarter-fields-v1'
VERSION_POLICY = 'dart-latest-rcept-v1'
REPORTS = (('11013', 1, '1분기보고서'), ('11012', 2, '반기보고서'), ('11014', 3, '3분기보고서'), ('11011', 4, '사업보고서'))
# field -> (报表, 取值列说明, flow|instant, 中文名)
FIELD_MAP: dict[str, tuple[str, str, str, str]] = {
    'revenue': ('IS', 'thstrm_add_amount', 'flow', '营业收入'),
    'cost_of_revenue': ('IS', 'thstrm_add_amount', 'flow', '营业成本'),
    'profit': ('IS', 'thstrm_add_amount', 'flow', '净利润'),
    'parent_profit': ('IS', 'thstrm_add_amount', 'flow', '归属于母公司股东的净利润'),
    'operating_cash_flow': ('CF', 'thstrm_amount', 'flow', '经营活动产生的现金流量净额'),
    'assets': ('BS', 'thstrm_amount', 'instant', '资产总计'),
    'total_liabilities': ('BS', 'thstrm_amount', 'instant', '负债合计'),
}
GAP_ZH = {
    'not_fetched': '未获取',
    'report_missing': '来源中没有该期报告',
    'not_disclosed': '该期报告未单独披露此项',
    'currency_mismatch': '币种不是韩元',
    'bad_date': '接收日早于报告期末',
}
QEND = {1: '03-31', 2: '06-30', 3: '09-30', 4: '12-31'}


def company_id(corp_code: str) -> str:
    return f'DART:{corp_code}'


def _rdate(rcept: str) -> str | None:
    return f'{rcept[:4]}-{rcept[4:6]}-{rcept[6:8]}' if rcept and len(rcept) >= 8 and rcept[:8].isdigit() else None


def report_disclosures(corp_code: str, reports: dict[tuple[int, int], list[dict] | None], years
                       ) -> tuple[list[Disclosure], list[dict], dict[tuple, dict]]:
    """返回 (累计披露记录, 缺口, 当期三个月值 {(field, fy, q): {'value'}})。"""
    cid = company_id(corp_code)
    facts: list[Disclosure] = []
    gaps: list[dict] = []
    three: dict[tuple, dict] = {}
    for y in years:
        for reprt, q, form in REPORTS:
            rows = reports.get((y, q))
            end = f'{y}-{QEND[q]}'
            if rows is None:
                gaps += [{'field': f, 'fiscal_year': y, 'quarter': q, 'state': 'not_fetched'} for f in FIELD_MAP]
                continue
            if not rows:
                gaps += [{'field': f, 'fiscal_year': y, 'quarter': q, 'state': 'report_missing'} for f in FIELD_MAP]
                continue
            for fld, (sheet, col, kind, _zh) in FIELD_MAP.items():
                column = col
                if sheet == 'IS' and q in (1, 4):
                    column = 'thstrm_amount'  # 一季报与年报的当期数就是累计数
                v, src = pick(rows, fld, column)
                if v is None and sheet == 'IS' and q == 1:
                    v, src = pick(rows, fld, 'thstrm_add_amount')
                filed = _rdate((src or {}).get('rcept_no') or rows[0].get('rcept_no') or '')
                cur = {r.get('currency') for r in rows} - {None, ''}
                problem = None
                if cur and cur != {'KRW'}:
                    problem = 'currency_mismatch'
                elif filed and filed < end:
                    problem = 'bad_date'
                if problem or v is None:
                    gaps.append({'field': fld, 'fiscal_year': y, 'quarter': q, 'state': problem or 'not_disclosed',
                                 **({'notice_date': filed} if filed else {})})
                    continue
                if kind == 'instant':
                    per = CompanyPeriod(cid, y, None if q == 4 else q, 'FY' if q == 4 else 'Q', None, end)
                else:
                    per = CompanyPeriod(cid, y, None if q == 4 else q, 'FY' if q == 4 else 'YTD', f'{y}-01-01', end)
                tag = src.get('account_id') if src.get('matched_by') == 'account_id' else f"名称:{src.get('account_nm')}"
                facts.append(Disclosure(per, fld, kind, Decimal(v), 'opendart_api', src.get('rcept_no') or '-', filed,
                                        f"dart@{src.get('rcept_no')}", 'KRW', 'KRW', tag, 'reported', form))
                if sheet == 'IS' and q in (1, 2, 3):
                    t, _ = pick(rows, fld, 'thstrm_amount')
                    if t is not None:
                        three[(fld, y, q)] = {'value': t}
    return facts, gaps, three


def build_kr_periods(sample: str, *, years: tuple[int, ...], client: DartClient | None = None,
                     root: Path | None = None, publish: bool = True) -> dict[str, Any]:
    from ...ops.panel import Panel
    from ...samples import load_sample
    blob, _, meta = load_sample(sample)
    if (meta or {}).get('market') != 'kr':
        raise ValueError(f'{sample} 不是韩国样本')
    panel = Panel.from_blob(blob, None)
    client = client or DartClient()
    data: dict[str, dict[str, list]] = {}
    entities, coverage, gaps_all, recon, blocked, excluded = {}, {}, {}, {}, {}, {}
    fetches: list[dict] = []
    for m in meta['members']:
        code, corp = m['code'], m['corp_code']
        reports: dict[tuple[int, int], list[dict] | None] = {}
        for y in years:
            for reprt, q, _form in REPORTS:
                try:
                    body, fm = client.statements(corp, y, reprt, 'CFS')
                except SourceError as exc:
                    if exc.code != 'offline_cache_miss':
                        raise
                    reports[(y, q)] = None
                    continue
                fetches.append({k: fm.get(k) for k in ('endpoint', 'params', 'fetched_at', 'sha256', 'status')})
                reports[(y, q)] = [] if fm.get('status') == NO_DATA else body.get('list') or []
        facts, gaps, three = report_disclosures(corp, reports, years)
        if not facts:
            excluded[code] = '所选年份没有季度报告'
            continue
        annual = {y: {f: panel.raw(code, f, y) for f in FIELD_MAP if f in panel.fields}
                  for y in years if y in panel.year_map(code)}
        rc = reconcile_company(code, facts, three, annual, ('opendart_api',), unit='韩元',
                               labels=('OpenDART 累计', 'OpenDART 当期三个月', '年度样本'), rounded=True)
        entities[code] = {'company_id': company_id(corp), 'symbol': code, 'exchange': m.get('market_segment') or 'KRX',
                          'name': m.get('name') or code}
        data[code] = {}
        for f in facts:
            data[code].setdefault(str(f.period.fiscal_year), []).append(json.loads(encode(f)))
        for y in data[code]:
            data[code][y].sort(key=lambda r: (r['field'], r['period']['period_end']))
        coverage[code] = _coverage(facts, gaps, years, FIELD_MAP)
        gaps_all[code] = gaps
        recon[code] = rc
        if rc['blocked']:
            blocked[code] = rc['blocked']
    if not data:
        raise ValueError('没有任何公司取到季度数据：' + json.dumps(excluded, ensure_ascii=False))
    totals = {'companies': len(meta['members']), 'with_data': len(data), 'excluded': excluded,
              'candidate_company_quarters': len(meta['members']) * len(years) * 4,
              'reports': sum(c['reports'] for c in coverage.values())}
    manifest = {
        'sample': sample, 'market': 'kr', 'currency': 'KRW', 'adapter': ADAPTER,
        'annual': {'panel_csv_sha256': panel.dataset_sha256},
        'entities': entities, 'field_map_version': FIELD_MAP_VERSION,
        'field_map': {f: {'sheet': s, 'column': c, 'kind': k, 'zh': z} for f, (s, c, k, z) in FIELD_MAP.items()},
        'sources': [public_view('opendart_api')],
        'fiscal_years': list(years), 'version_policy': VERSION_POLICY,
        'note': period_store.MARKET_NOTE['kr'],
        'coverage': {'totals': totals, 'companies': coverage},
        'gap_states': GAP_ZH, 'blocked': blocked,
        'fetches': fetches,
        'built_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    if not publish:
        return {'manifest': manifest, 'data': data, 'reconciliation': recon, 'gaps': gaps_all}
    vid = period_store.publish(sample, manifest, data, {'reconciliation.json': recon, 'gaps.json': gaps_all}, root=root)
    return {'version': vid, 'totals': totals, 'blocked': blocked,
            'reconciliation': {c: r['summary'] for c, r in recon.items()}, 'network': client.stats['network']}
