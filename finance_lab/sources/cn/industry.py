# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""B7-2 / G3R：A 股按证监会（中国上市公司协会）行业分类建样，年报 2016–2025。

选样沿用 C15 官方样本的做法：
1. 候选池：东方财富 2025 年报业绩表中所处行业属于目标细分行业的股票（例如汽车整车 = 乘用车 + 商用车）；
2. 行业确认：巨潮资讯行业变更记录中，截至 2025-12-31 最新的「中国上市公司协会上市公司行业分类标准」（008001）
   行业编码等于目标大类（例如 C36）；
3. 剔除北交所、ST / *ST、2020-12-31 以后上市（截至 2025 年末不满 5 年）的公司；
4. 2016–2025 至少 5 年有年报，缺的年份不补（非平衡面板）。

原始返回缓存在 data/raw/b7_cn（不入库），年报三大表缓存在 data/cache/cn。
"""
from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path
from typing import Any, Callable

from ...core import ROOT
from ..base import SourceError
from ..sample_files import atomic_write
from .build import CN_ROOT, build_cn_sample
from .client import AkClient

RAW = ROOT / 'data/raw/b7_cn'
AS_OF = '2025-12-31'
LISTED_BY = '2020-12-31'
YEARS = tuple(range(2016, 2026))
MIN_YEARS = 5
STANDARD = '中国上市公司协会上市公司行业分类标准 (008001)'

# about：按规则选出的候选公司数（2026-12-18 试算），只用于开始前估计规模
INDUSTRIES: dict[str, dict[str, Any]] = {
    'cn_csrc_c36_vehicles': {'csrc': 'C36', 'csrc_name': '汽车制造业', 'em': ('乘用车', '商用车'), 'label': '汽车整车',
                             'about': 22},
    'cn_csrc_c39_semis': {'csrc': 'C39', 'csrc_name': '计算机、通信和其他电子设备制造业', 'em': ('半导体',), 'label': '半导体',
                          'about': 48},
    'cn_csrc_c15_beverages': {'csrc': 'C15', 'csrc_name': '酒、饮料和精制茶制造业', 'em': ('白酒Ⅱ', '非白酒', '饮料乳品'),
                              'label': '酒、饮料和精制茶', 'about': 38},
    'cn_csrc_c36_parts': {'csrc': 'C36', 'csrc_name': '汽车制造业', 'em': ('汽车零部件',), 'label': '汽车零部件', 'about': 116},
    'cn_csrc_c27_pharma': {'csrc': 'C27', 'csrc_name': '医药制造业', 'em': ('化学制药',), 'label': '化学制药', 'about': 103},
    'cn_csrc_c26_chemicals': {'csrc': 'C26', 'csrc_name': '化学原料和化学制品制造业', 'em': ('化学制品',), 'label': '化学制品',
                              'about': 95},
    'cn_csrc_i65_software': {'csrc': 'I65', 'csrc_name': '软件和信息技术服务业', 'em': ('软件开发',), 'label': '软件开发',
                             'about': 82},
    'cn_csrc_c34_machinery': {'csrc': 'C34', 'csrc_name': '通用设备制造业', 'em': ('通用设备',), 'label': '通用设备',
                              'about': 78},
    'cn_csrc_d44_power': {'csrc': 'D44', 'csrc_name': '电力、热力生产和供应业', 'em': ('电力',), 'label': '电力', 'about': 78},
    'cn_csrc_c35_medical': {'csrc': 'C35', 'csrc_name': '专用设备制造业', 'em': ('医疗器械',), 'label': '医疗器械', 'about': 43},
}


# 随仓库提供，页面不能删除
BUNDLED = frozenset({'cn_csrc_c36_vehicles', 'cn_csrc_c39_semis', 'cn_csrc_c15_beverages'})


def source_code(spec: dict[str, Any]) -> str:
    return f'证监会 {spec["csrc"]}'


def preflight() -> dict[str, Any]:
    if importlib.util.find_spec('akshare') is None:
        return {'problems': [{'code': 'missing_dependency',
                              'message': '没有安装 akshare，无法读取 A 股数据。请按 README 重新安装依赖。'}], 'notes': []}
    return {'problems': [], 'notes': []}


def _cached(name: str, fetch: Callable[[Any], Any], offline: bool, pause: float = 0.4) -> list[dict]:
    p = RAW / f'{name}.json'
    if p.is_file():
        return json.loads(p.read_text(encoding='utf-8'))
    if offline:
        raise SourceError('offline_cache_miss', f'离线模式下没有 A 股名单缓存 {name}')
    for attempt in range(2):
        try:
            import akshare as ak  # 联网时才需要

            df = fetch(ak)
            break
        except ImportError as exc:
            raise SourceError('missing_dependency', '未安装 akshare，无法读取 A 股数据') from exc
        except Exception as exc:  # noqa: BLE001 - 网络、限流或返回格式异常
            if attempt:
                raise SourceError('network_error', f'读取 A 股行业名单失败（{name}：{type(exc).__name__}），'
                                                   '可能是网络或来源网站限制，请稍后重试') from exc
            time.sleep(2)
    rows = json.loads(df.to_json(orient='records', force_ascii=False, date_format='iso'))
    atomic_write(p, json.dumps(rows, ensure_ascii=False).encode('utf-8'))
    time.sleep(pause)
    return rows


def universe(offline: bool = False) -> tuple[list[dict], dict[str, str]]:
    yj = _cached('yjbb_20251231', lambda ak: ak.stock_yjbb_em(date='20251231'), offline)
    listed = {}
    for board in ('主板A股', '科创板'):
        for r in _cached(f'sh_name_code_{board}', lambda ak, b=board: ak.stock_info_sh_name_code(symbol=b), offline):
            listed[str(r['证券代码'])] = str(r.get('上市日期') or '')[:10]
    for r in _cached('sz_name_code', lambda ak: ak.stock_info_sz_name_code(symbol='A股列表'), offline):
        listed[str(r['A股代码']).zfill(6)] = str(r.get('A股上市日期') or '')[:10]
    return yj, listed


def _day(v: Any) -> str:
    if isinstance(v, (int, float)):  # pandas 以毫秒时间戳写出日期
        return time.strftime('%Y-%m-%d', time.gmtime(v / 1000))
    return str(v or '')[:10]


def csrc_as_of(code: str, offline: bool = False) -> dict | None:
    rows = _cached(f'cninfo_ind_{code}', lambda ak: ak.stock_industry_change_cninfo(
        symbol=code, start_date='20100101', end_date='20261231'), offline)
    rows = [r for r in rows if str(r.get('分类标准编码')) == '008001' and _day(r.get('变更日期')) <= AS_OF]
    rows.sort(key=lambda r: _day(r.get('变更日期')))
    return rows[-1] if rows else None


def select(spec: dict[str, Any], yj: list[dict], listed: dict[str, str], *, offline: bool = False,
           progress: Callable[[str, int, int, str], None] | None = None) -> tuple[list, list[dict], list[dict]]:
    """返回（候选池, 入选, 排除）。"""
    say = progress or (lambda *a: None)
    pool = sorted({str(r['股票代码']): r for r in yj if r.get('所处行业') in spec['em']}.items())
    members, excluded = [], []
    for i, (code, r) in enumerate(pool):
        name = str(r.get('股票简称') or '').replace(' ', '')
        say('confirming', i, len(pool), f'核对 {name}（{code}）的证监会行业')
        base = {'code': code, 'name': name, 'em_industry': r.get('所处行业')}
        if code.startswith(('4', '8', '92')):
            excluded.append({**base, 'reason': 'beijing_exchange'})
            continue
        if code.startswith(('200', '900')):
            excluded.append({**base, 'reason': 'b_share'})
            continue
        row = csrc_as_of(code, offline)
        if not row or row.get('行业编码') != spec['csrc']:
            excluded.append({**base, 'reason': 'not_in_csrc_industry',
                             'csrc_code': (row or {}).get('行业编码'), 'csrc_name': (row or {}).get('行业大类')})
            continue
        if 'ST' in name.upper():
            excluded.append({**base, 'reason': 'st'})
            continue
        day = listed.get(code)
        if not day or day > LISTED_BY:
            excluded.append({**base, 'reason': 'listed_too_late', 'list_date': day})
            continue
        members.append({**base, 'csrc_code': row['行业编码'], 'csrc_date': _day(row.get('变更日期')), 'list_date': day})
    return pool, members, excluded


def _stop_when_blocked(key: str, out_root: Path) -> Callable[[str, SourceError, int], None]:
    """连续失败或原样本公司取不到时中止：不能用残缺名单替换原样本。"""
    try:
        before = {m['code'] for m in json.loads((out_root / key / 'panel.json').read_text(encoding='utf-8'))['members']}
    except (OSError, ValueError, KeyError):
        before = set()

    def check(code: str, exc: SourceError, in_a_row: int) -> None:
        if exc.code == 'missing_dependency':
            raise exc
        if in_a_row >= 3:
            raise SourceError('source_blocked', f'连续 {in_a_row} 家公司读取失败，已停止导入，原样本未改动。'
                                                f'可能是东方财富限制了访问，请稍后重试；已下载的部分会继续使用。最近一次：{exc}')
        if code in before:
            raise SourceError('source_error', f'原样本中的公司 {code} 这次没有读到，已停止导入，原样本未改动。{exc}')
    return check


def build(key: str, *, offline: bool = False, progress: Callable[[str, int, int, str], None] | None = None,
          client: AkClient | None = None, out_root: Path | None = None) -> dict[str, Any]:
    spec = INDUSTRIES[key]
    if progress:
        progress('listing', 0, 0, '读取 A 股业绩表与上市名单')
    yj, listed = universe(offline)
    pool, members, excluded = select(spec, yj, listed, offline=offline, progress=progress)
    rules = [
        f'候选池：东方财富 2025 年报业绩表所处行业为 {"、".join(spec["em"])} 的股票（{len(pool)} 只）',
        f'截至 {AS_OF}，{STANDARD} 最新记录为 {spec["csrc"]}（{spec["csrc_name"]}）',
        '只取沪深 A 股（含创业板、科创板），剔除北交所、B 股和 ST / *ST 公司',
        f'{LISTED_BY} 以前上市（截至 2025 年末满 5 年）',
        f'{YEARS[0]}–{YEARS[-1]} 至少 {MIN_YEARS} 年有年报，缺的年份不补；报表模板一致',
    ]
    return build_cn_sample(
        spec['label'], [m['code'] for m in members], years=YEARS, client=client or AkClient(offline=offline),
        min_years=MIN_YEARS, out_root=out_root, progress=progress, pool={'listed_count': len(pool), 'excluded': excluded},
        on_fetch_error=_stop_when_blocked(key, out_root or CN_ROOT),
        selection={'key': key, 'title': f'A股·{spec["label"]}（证监会 {spec["csrc"]}） {YEARS[0]}–{YEARS[-1]}',
                   'industry_standard': STANDARD, 'industry_version': AS_OF, 'csrc_code': spec['csrc'],
                   'selection_rules': rules, 'selection_members': members})
