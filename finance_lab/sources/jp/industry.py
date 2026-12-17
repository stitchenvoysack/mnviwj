# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""B7-4 / G3R：日本按东证 33 业种（EDINET 提出者業種）建年报样本，2016–2025 财年。

名单来自 EDINET 提交者代码表（data/raw/b7_jp）。书类一览按日缓存，导入时自动补齐缺失的日期。
银行、证券、保险、其他金融不提供：现有科目映射只适合一般企业。
"""
from __future__ import annotations

import csv
import io
import urllib.error
import urllib.request
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ..base import SourceError
from ..credentials import configured
from ..sample_files import atomic_write
from .build import annual_docs, build_jp_sample
from .client import EdinetClient

RAW = ROOT / 'data/raw/b7_jp'
CODELIST_URL = 'https://disclosure2dl.edinet-fsa.go.jp/searchdocument/codelist/Edinetcode.zip'
CODELIST_CSV = 'EdinetcodeDlInfo.csv'
YEARS = tuple(range(2016, 2026))
FIRST_DAY = date(2016, 12, 20)


def _i(ja: str, label: str, about: int) -> dict[str, Any]:
    return {'industry_ja': ja, 'label': label, 'about': about}


# about：名单中有合并报表的上市公司数（EDINET 代码表，2026-12-17），只用于开始前估计规模
INDUSTRIES: dict[str, dict[str, Any]] = {
    'jp_tse33_transport': _i('輸送用機器', '运输设备（含整车与零部件）', 75),
    'jp_tse33_foods': _i('食料品', '食品（含饮料）', 105),
    'jp_tse33_electric': _i('電気機器', '电气设备（含电子）', 218),
    'jp_tse33_machinery': _i('機械', '机械', 186),
    'jp_tse33_precision': _i('精密機器', '精密仪器', 47),
    'jp_tse33_chemicals': _i('化学', '化学', 181),
    'jp_tse33_pharma': _i('医薬品', '医药', 49),
    'jp_tse33_textiles': _i('繊維製品', '纺织品', 44),
    'jp_tse33_paper': _i('パルプ・紙', '纸浆与造纸', 21),
    'jp_tse33_petroleum': _i('石油・石炭製品', '石油与煤炭制品', 9),
    'jp_tse33_rubber': _i('ゴム製品', '橡胶制品', 16),
    'jp_tse33_glass': _i('ガラス・土石製品', '玻璃与土石制品', 45),
    'jp_tse33_steel': _i('鉄鋼', '钢铁', 32),
    'jp_tse33_nonferrous': _i('非鉄金属', '有色金属', 27),
    'jp_tse33_metal_products': _i('金属製品', '金属制品', 77),
    'jp_tse33_other_products': _i('その他製品', '其他制造', 85),
    'jp_tse33_construction': _i('建設業', '建筑业', 129),
    'jp_tse33_real_estate': _i('不動産業', '房地产', 109),
    'jp_tse33_retail': _i('小売業', '零售', 251),
    'jp_tse33_wholesale': _i('卸売業', '批发（含商社）', 264),
    'jp_tse33_telecom_it': _i('情報・通信業', '信息与通信', 418),
    'jp_tse33_services': _i('サービス業', '服务业', 427),
    'jp_tse33_utilities': _i('電気・ガス業', '电力与燃气', 26),
    'jp_tse33_land_transport': _i('陸運業', '陆运', 59),
    'jp_tse33_marine': _i('海運業', '海运', 11),
    'jp_tse33_air': _i('空運業', '空运', 3),
    'jp_tse33_warehousing': _i('倉庫・運輸関連', '仓储与运输相关', 30),
    'jp_tse33_fishery': _i('水産・農林業', '水产与农林', 10),
    'jp_tse33_mining': _i('鉱業', '矿业', 5),
}


def source_code(spec: dict[str, Any]) -> str:
    return f'东证 33 业种 {spec["industry_ja"]}'


def _last_day() -> date:
    return date.today() - timedelta(days=8)  # 最近 7 天的一览可能还会补充，不作为最终结果


def _days(client: EdinetClient) -> tuple[list[str], list[str]]:
    """(已缓存的日期, 仍可从 EDINET 取得但尚未缓存的日期)。超过约 10 年的日期已经取不到。"""
    folder = client.cache_dir / 'documents'
    have = {p.stem for p in folder.glob('*.json')} if folder.is_dir() else set()
    oldest = date.today() - timedelta(days=3650)
    cached, missing, d = [], [], FIRST_DAY
    while d <= _last_day():
        s = d.isoformat()
        if s in have:
            cached.append(s)
        elif d >= oldest:
            missing.append(s)
        d += timedelta(days=1)
    return cached, missing


def preflight() -> dict[str, Any]:
    problems, notes = [], []
    if not configured()['edinet_api']:
        problems.append({'code': 'missing_key', 'message': '还没有配置 EDINET 密钥，请在上方填写。'})
    if not (RAW / 'codelist' / CODELIST_CSV).is_file():
        notes.append('首次导入会自动下载 EDINET 公司名单。')
    _, missing = _days(EdinetClient(offline=True))
    if len(missing) > 60:
        minutes = max(1, round(len(missing) * 0.4 / 60))
        notes.append(f'首次导入要先下载 {len(missing)} 天的书类一览，约 {minutes} 分钟、'
                     f'{round(len(missing) * 0.17)} MB；各行业共用，只需一次。')
    return {'problems': problems, 'notes': notes}


def code_list(offline: bool = False) -> tuple[list[list[str]], str]:
    p = RAW / 'codelist' / CODELIST_CSV
    if not p.is_file():
        if offline:
            raise SourceError('offline_cache_miss', '离线模式下没有 EDINET 公司名单')
        try:
            with urllib.request.urlopen(CODELIST_URL, timeout=60) as r:
                raw = r.read()
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                body = z.read(next(n for n in z.namelist() if n.endswith(CODELIST_CSV)))
            _parse_codes(body)  # 能解析才落盘
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceError('network_error', f'下载 EDINET 公司名单失败：{exc}。也可以从 {CODELIST_URL} 下载，'
                                               f'解压后放到 data/raw/b7_jp/codelist/') from None
        except (zipfile.BadZipFile, StopIteration, IndexError, ValueError):
            raise SourceError('format_changed', 'EDINET 公司名单的格式与预期不同，请检查来源网站') from None
        atomic_write(p, body)
    return _parse_codes(p.read_bytes())


def _parse_codes(body: bytes) -> tuple[list[list[str]], str]:
    lines = list(csv.reader(io.StringIO(body.decode('cp932'))))
    as_of = lines[0][1].replace('現在', '').replace('年', '-').replace('月', '-').replace('日', '')
    y, m, d = as_of.split('-')
    return lines[2:], f'{y}-{int(m):02d}-{int(d):02d}'


def scan(client: EdinetClient, progress: Callable[[str, int, int, str], None] | None = None) -> list[str]:
    """补齐书类一览，返回可用日期。断网时停止，已取到的日期保留。"""
    cached, missing = _days(client)
    if client.offline:
        return cached
    got = []
    for i, d in enumerate(missing):
        if progress:
            progress('scanning', i, len(missing), f'下载 EDINET 书类一览（{d}）')
        try:
            client.documents(d)
            got.append(d)
        except SourceError as exc:
            if exc.code != 'not_found':
                raise
    return sorted(cached + got)


def select(spec: dict[str, Any], rows: list[list[str]]) -> tuple[list, list[dict], list[dict]]:
    pool = [r for r in rows if r[2] == '上場' and r[1] == '内国法人・組合' and r[10] == spec['industry_ja']]
    cands, excluded = [], []
    for r in pool:
        base = {'code': r[11], 'name': r[6]}
        if r[3] != '有':
            excluded.append({**base, 'reason': 'no_consolidated'})
            continue
        if not r[11]:
            excluded.append({**base, 'reason': 'no_sec_code'})
            continue
        cands.append({'edinet_code': r[0], 'sec_code': r[11], 'name': r[6], 'name_en': r[7], 'fy_end': r[5],
                      'industry': r[10]})
    return pool, cands, excluded


def build(key: str, *, offline: bool = False, progress: Callable[[str, int, int, str], None] | None = None,
          client: EdinetClient | None = None, out_root: Path | None = None) -> dict[str, Any]:
    spec = INDUSTRIES[key]
    if progress:
        progress('listing', 0, 0, '读取 EDINET 公司名单')
    rows, as_of = code_list(offline)
    pool, cands, excluded = select(spec, rows)
    client = client or EdinetClient(offline=offline)
    days = scan(client, progress)
    docs = annual_docs(client, days, {c['edinet_code'] for c in cands}, progress)
    rules = [
        f'EDINET 提交者代码表（{as_of}）中上市的内国法人，提出者業種为「{spec["industry_ja"]}」（{len(pool)} 家）',
        '有合并财务报表',
        f'{YEARS[0]}–{YEARS[-1]} 财年至少 5 年有带 CSV 的有価証券報告書（EDINET 只保留约 10 年）',
        '不按规模筛选；业种为东证 33 业种，没有更细的整车或饮料分类',
    ]
    return {**build_jp_sample(key, {**spec, 'as_of': as_of}, cands, excluded, docs, years=YEARS, client=client,
                              listed_count=len(pool), selection_rules=rules, out_root=out_root, progress=progress),
            'document_days': len(days)}
