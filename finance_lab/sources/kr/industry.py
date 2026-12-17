# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B7-3 / G3R：韩国按 KRX 业种（KSIC）建年报样本，2016–2025。

名单来自 KRX KIND 上市公司名单（一次下载，缓存在 data/raw/b7_kr），公司代码对照来自 OpenDART corpCode.xml，
入选公司再用 OpenDART company.json 的 induty_code 复核行业。
"""
from __future__ import annotations

import datetime
import html
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ..base import SourceError
from ..credentials import configured
from ..sample_files import atomic_write
from .build import build_kr_sample
from .client import DartClient

RAW = ROOT / 'data/raw/b7_kr'
KIND_URL = 'https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13'
LISTED_BY = '2020-12-31'
YEARS = tuple(range(2016, 2026))


def _i(ko: str, ksic: str, label: str, about: int) -> dict[str, Any]:
    return {'industry_ko': ko, 'ksic': ksic, 'ksic_label': ksic, 'label': label, 'about': about}


# about：按名单规则选出的候选公司数（2026-12-18 试算），只用于开始前估计规模
INDUSTRIES: dict[str, dict[str, Any]] = {
    'kr_ksic_vehicles': _i('자동차용 엔진 및 자동차 제조업', '301', '汽车整车', 4),
    'kr_ksic_semis': _i('반도체 제조업', '261', '半导体', 51),
    'kr_ksic_parts': _i('자동차 신품 부품 제조업', '303', '汽车零部件', 91),
    'kr_ksic_components': _i('전자부품 제조업', '262', '电子部件', 106),
    'kr_ksic_telecom': _i('통신 및 방송 장비 제조업', '264', '通信与广播设备', 56),
    'kr_ksic_pharma': _i('의약품 제조업', '212', '医药', 89),
    'kr_ksic_steel': _i('1차 철강 제조업', '241', '钢铁', 52),
    'kr_ksic_software': _i('소프트웨어 개발 및 공급업', '582', '软件', 106),
    'kr_ksic_foods': _i('기타 식품 제조업', '108', '食品（其他食品制造）', 29),
    'kr_ksic_machinery': _i('특수 목적용 기계 제조업', '292', '专用机械（含半导体设备）', 116),
}


def source_code(spec: dict[str, Any]) -> str:
    return f'KSIC {spec["ksic_label"]}'


def preflight() -> dict[str, Any]:
    problems, notes = [], []
    if not configured()['opendart_api']:
        problems.append({'code': 'missing_key', 'message': '还没有配置 OpenDART 密钥，请在上方填写。'})
    if not (RAW / 'kind_corplist.html').is_file():
        notes.append('首次导入会自动下载 KRX 上市公司名单。')
    return {'problems': problems, 'notes': notes}


def _parse_kind(body: bytes) -> list[dict[str, str]]:
    out = []
    for tr in re.findall(r'<tr>(.*?)</tr>', body.decode('euc-kr', errors='replace'), re.S)[1:]:
        tds = [re.sub(r'\s+', ' ', html.unescape(re.sub('<[^>]+>', '', x))).strip()
               for x in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)]
        if len(tds) >= 7:
            out.append({'name': tds[0], 'market': tds[1], 'stock_code': tds[2], 'industry': tds[3],
                        'products': tds[4], 'list_date': tds[5], 'fy_end': tds[6]})
    return out


def kind_list(offline: bool = False) -> tuple[list[dict[str, str]], float]:
    p = RAW / 'kind_corplist.html'
    if not p.is_file():
        if offline:
            raise SourceError('offline_cache_miss', '离线模式下没有 KRX 名单缓存')
        try:
            with urllib.request.urlopen(KIND_URL, timeout=60) as r:
                body = r.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceError('network_error', f'下载 KRX 上市公司名单失败：{exc}') from None
        if len(_parse_kind(body)) < 1000:  # 正常约 2,700 家；错误页不能当名单缓存
            raise SourceError('format_changed', 'KRX 上市公司名单的内容与预期不同，未保存')
        atomic_write(p, body)
    return _parse_kind(p.read_bytes()), p.stat().st_mtime


def select(spec: dict[str, Any], listing: list[dict], client: DartClient,
           progress: Callable[[str, int, int, str], None] | None = None) -> tuple[list, list[dict], list[dict]]:
    corp = {r['stock_code']: r for r in client.corp_codes()}
    pool = [r for r in listing if r['industry'] == spec['industry_ko']]
    cands, excluded = [], []
    for i, r in enumerate(pool):
        if progress:
            progress('confirming', i, len(pool), f'核对 {r["name"]} 的行业代码')
        base = {'code': r['stock_code'], 'name': r['name']}
        if r['market'] not in ('유가', '코스닥'):
            excluded.append({**base, 'reason': 'konex'})
            continue
        if r['list_date'] > LISTED_BY:
            excluded.append({**base, 'reason': 'listed_too_late', 'list_date': r['list_date']})
            continue
        if r['fy_end'] != '12월':
            excluded.append({**base, 'reason': 'non_december_fy', 'fy_end': r['fy_end']})
            continue
        c = corp.get(r['stock_code'])
        if not c:
            excluded.append({**base, 'reason': 'no_corp_code'})
            continue
        ksic = str(client.company(c['corp_code']).get('induty_code') or '')
        if not ksic.startswith(spec['ksic']):
            excluded.append({**base, 'reason': 'ksic_mismatch', 'ksic': ksic})
            continue
        cands.append({**r, 'corp_code': c['corp_code'], 'name_en': c.get('corp_eng_name'), 'ksic': ksic,
                      'market': {'유가': 'KOSPI', '코스닥': 'KOSDAQ'}[r['market']]})
    return pool, cands, excluded


def build(key: str, *, offline: bool = False, progress: Callable[[str, int, int, str], None] | None = None,
          client: DartClient | None = None, out_root: Path | None = None) -> dict[str, Any]:
    spec = INDUSTRIES[key]
    if progress:
        progress('listing', 0, 0, '读取 KRX 上市公司名单与 OpenDART 公司代码')
    client = client or DartClient(offline=offline)
    listing, mtime = kind_list(offline)
    as_of = datetime.date.fromtimestamp(mtime).isoformat()
    pool, cands, excluded = select(spec, listing, client, progress)
    rules = [
        f'KRX 上市公司名单（{as_of} 下载）中业种为「{spec["industry_ko"]}」的公司（{len(pool)} 家）',
        'KOSPI 与 KOSDAQ 上市，剔除 KONEX',
        f'{LISTED_BY} 以前上市（截至 2025 年末满 5 年），12 月结算',
        f'OpenDART 公司信息的 KSIC 产业代码以 {spec["ksic"]} 开头',
        f'{YEARS[0]}–{YEARS[-1]} 至少 5 年有合并报表事业报告，缺的年份不补',
    ]
    return build_kr_sample(key, {**spec, 'as_of': as_of}, cands, excluded, years=YEARS, client=client,
                           listed_count=len(pool), selection_rules=rules, out_root=out_root, progress=progress)
