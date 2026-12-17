"""B7-0：用真实密钥对四个海外来源各做几次最小请求，核实计划第 2 节标「待测」的能力。

用法（仓库根目录）：
    PYTHONPATH=. .isolated/bin/python scripts/probe_overseas.py            # 已配置密钥的来源都测
    PYTHONPATH=. .isolated/bin/python scripts/probe_overseas.py opendart_api

每个来源最多 5 次请求，结果写到 ``reports/b7_probe/<来源>.json``（不入库）。
记录里只有状态码、条数、字段名、日期范围等摘要，不存财务数值；网址和错误信息都经过脱敏，不含密钥。
未配置密钥的来源记为 skipped。
"""
from __future__ import annotations

import base64
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from finance_lab.core import ROOT
from finance_lab.sources.credentials import KEY_ENV, MissingKey, api_key, redact_text, redact_url

OUT = ROOT / 'reports' / 'b7_probe'
UA = 'line-item-course-project/1.0 (probe)'


def _get(url: str, headers: dict[str, str] | None, secret: str, timeout: int = 30) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers={'User-Agent': UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:2000], dict(e.headers or {})
    except Exception as e:  # noqa: BLE001 - 网络错误也要记录（已脱敏）
        return -1, redact_text(f'{type(e).__name__}: {e}', [secret]).encode(), {}


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return None


def _call(log: list, label: str, url: str, secret: str, headers: dict | None = None) -> tuple[int, Any, dict]:
    t0 = time.time()
    status, body, hdr = _get(url, headers, secret)
    log.append({'step': label, 'url': redact_url(url), 'status': status, 'ms': round((time.time() - t0) * 1000),
                'content_type': hdr.get('Content-Type') or hdr.get('content-type'), 'bytes': len(body)})
    return status, _json(body), {'raw_head': redact_text(body[:300].decode('utf-8', 'replace'), [secret])}


def _business_day(days_back: int) -> str:
    d = date.today() - timedelta(days=days_back)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


# ---------------------------------------------------------------- 各来源

def probe_edinet(key: str) -> dict:
    log: list = []
    base = 'https://api.edinet-fsa.go.jp/api/v2/documents.json'
    found: dict[str, Any] = {}
    for label, back in (('recent', 14), ('5y', 365 * 5 + 30), ('9y', 365 * 9), ('11y', 365 * 11)):
        day = _business_day(back)
        st, js, extra = _call(log, f'documents {label} {day}', f'{base}?date={day}&type=2&Subscription-Key={key}', key)
        res = (js or {}).get('results') if isinstance(js, dict) else None
        if res is None:
            found[label] = {'date': day, 'status': st, 'message': (js or {}).get('metadata', {}).get('message') if isinstance(js, dict) else extra['raw_head']}
            continue
        found[label] = {'date': day, 'status': st, 'documents': len(res),
                        'annual_reports_120': sum(1 for r in res if r.get('docTypeCode') == '120'),
                        'with_csv': sum(1 for r in res if str(r.get('csvFlag')) == '1'),
                        'with_xbrl': sum(1 for r in res if str(r.get('xbrlFlag')) == '1'),
                        'fields': sorted(res[0])[:40] if res else []}
        time.sleep(1)
    return {'requests': log, 'findings': found}


def probe_jquants(key: str) -> dict:
    log: list = []
    found: dict[str, Any] = {}
    hdr = {'x-api-key': key}
    st, js, extra = _call(log, 'fins/summary 7203', 'https://api.jquants.com/v2/fins/summary?code=72030', key, hdr)
    rows = None
    if isinstance(js, dict):
        rows = next((v for v in js.values() if isinstance(v, list)), None)
    if rows:
        dates = sorted(str(r.get('DiscDate') or r.get('DisclosedDate') or '') for r in rows)
        found['summary'] = {'status': st, 'rows': len(rows), 'first_disclosed': dates[0], 'last_disclosed': dates[-1],
                            'fields': sorted(rows[0])[:60],
                            'period_types': sorted({str(r.get('CurPerType') or r.get('TypeOfCurrentPeriod')) for r in rows})}
    else:
        found['summary'] = {'status': st, 'body': extra['raw_head']}
    return {'requests': log, 'findings': found}


def probe_opendart(key: str) -> dict:
    log: list = []
    found: dict[str, Any] = {}
    base = 'https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json'
    for label, year, rc in (('2024 Q3', 2024, '11014'), ('2024 annual', 2024, '11011'), ('2015 annual', 2015, '11011'),
                            ('2014 annual', 2014, '11011')):
        url = f'{base}?crtfc_key={key}&corp_code=00126380&bsns_year={year}&reprt_code={rc}&fs_div=CFS'
        st, js, extra = _call(log, f'fnlttSinglAcntAll {label}', url, key)
        if isinstance(js, dict):
            lst = js.get('list') or []
            found[label] = {'status': st, 'dart_status': js.get('status'), 'message': js.get('message'), 'rows': len(lst),
                            'statements': sorted({r.get('sj_div') for r in lst}),
                            'has_cumulative_column': any(r.get('thstrm_add_amount') not in (None, '') for r in lst),
                            'currency': sorted({r.get('currency') for r in lst if r.get('currency')}),
                            'rcept_no_sample': lst[0].get('rcept_no') if lst else None,
                            'fields': sorted(lst[0])[:40] if lst else []}
        else:
            found[label] = {'status': st, 'body': extra['raw_head']}
        time.sleep(0.5)
    return {'requests': log, 'findings': found}


def probe_companies_house(key: str) -> dict:
    log: list = []
    found: dict[str, Any] = {}
    auth = {'Authorization': 'Basic ' + base64.b64encode(f'{key}:'.encode()).decode()}
    base = 'https://api.company-information.service.gov.uk'
    # Diageo plc（00023307）：首批英国行业为饮料
    st, js, extra = _call(log, 'company 00023307', f'{base}/company/00023307', key, auth)
    found['company'] = ({'status': st, 'name': js.get('company_name'), 'type': js.get('type'), 'sic_codes': js.get('sic_codes'),
                         'accounts_ref_date': (js.get('accounts') or {}).get('accounting_reference_date')}
                        if isinstance(js, dict) else {'status': st, 'body': extra['raw_head']})
    st, js, extra = _call(log, 'filing-history accounts', f'{base}/company/00023307/filing-history?category=accounts&items_per_page=5',
                          key, auth)
    items = (js or {}).get('items') or [] if isinstance(js, dict) else []
    found['accounts_filings'] = [{'date': i.get('date'), 'type': i.get('type'), 'description': i.get('description'),
                                  'has_document': bool((i.get('links') or {}).get('document_metadata'))} for i in items]
    meta_url = next(((i.get('links') or {}).get('document_metadata') for i in items
                     if (i.get('links') or {}).get('document_metadata')), None)
    if meta_url:
        st, js, extra = _call(log, 'document metadata (latest accounts)', meta_url, key, auth)
        found['latest_accounts_formats'] = sorted((js or {}).get('resources', {}).keys()) if isinstance(js, dict) else extra['raw_head']
    return {'requests': log, 'findings': found}


PROBES: dict[str, Callable[[str], dict]] = {
    'edinet_api': probe_edinet, 'jquants_api': probe_jquants,
    'opendart_api': probe_opendart, 'companies_house_api': probe_companies_house,
}


def main(selected: list[str]) -> dict[str, str]:
    OUT.mkdir(parents=True, exist_ok=True)
    summary = {}
    for sid in selected or list(PROBES):
        try:
            key = api_key(sid)
        except MissingKey as e:
            summary[sid] = f'skipped：{e}'
            continue
        result = {'source': sid, 'probed_at': date.today().isoformat(), **PROBES[sid](key)}
        text = json.dumps(result, ensure_ascii=False, indent=1)
        if key in text:  # 最后一道检查：任何情况下都不落盘密钥
            raise RuntimeError(f'{sid} 的探测结果含密钥原文，已中止写入')
        (OUT / f'{sid}.json').write_text(text + '\n', encoding='utf-8')
        codes = [r['status'] for r in result['requests']]
        summary[sid] = f'{len(codes)} 次请求，状态 {codes}'
    return summary


if __name__ == '__main__':
    bad = [a for a in sys.argv[1:] if a not in KEY_ENV]
    if bad:
        sys.exit(f'未知来源：{bad}；可选 {list(KEY_ENV)}')
    for k, v in main(sys.argv[1:]).items():
        print(k, v)
