"""G3R：日本、韩国、A 股按行业导入的统一入口。行业清单与选样规则在各市场的 ``industry.py``。"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Callable

from ..samples import SAMPLES
from ..schema import FIELD_REGISTRY
from .base import SourceError
from .cn import industry as cn
from .jp import industry as jp
from .kr import industry as kr

MARKETS = {'cn': cn, 'jp': jp, 'kr': kr}
MARKET_ZH = {'cn': 'A股', 'jp': '日股', 'kr': '韩股'}
CONFIRM_ABOVE = 150  # 预计公司数超过它时，页面要求先确认

# 每家公司约需秒数与缓存 MB，按 2026-12 本机联网构建的缓存记录估计；已有缓存时更快
_PER_COMPANY = {'cn': (7, 0.5), 'jp': (8.5, 1.05), 'kr': (45, 0.4)}  # 韩国接口每次约 1–11 秒，波动大，按实测偏慢估计

CORE_FIELDS = ('revenue', 'cost_of_revenue', 'operating_profit', 'profit', 'assets', 'total_liabilities', 'total_equity',
               'current_assets', 'current_liabilities', 'ar', 'inventory', 'operating_cash_flow')


def get_spec(market: str, key: str) -> dict[str, Any]:
    if market not in MARKETS:
        raise SourceError('unknown_market', f'不支持的市场：{market}')
    spec = MARKETS[market].INDUSTRIES.get(key)
    if spec is None:
        raise SourceError('unknown_industry', f'行业不在可导入的目录中：{key}')
    return spec


def label(market: str, key: str) -> str:
    return f'{MARKET_ZH[market]}·{get_spec(market, key)["label"]}'


def preflight(market: str) -> dict[str, Any]:
    """开工前检查。只说明缺什么，不返回任何密钥内容。"""
    if market not in MARKETS:
        raise SourceError('unknown_market', f'不支持的市场：{market}')
    r = MARKETS[market].preflight()
    return {'ready': not r['problems'], **r}


def options(market: str, built: set[str], sizes: dict[str, Any]) -> list[dict[str, Any]]:
    sec, mb = _PER_COMPANY[market]
    return [{
        'key': key, 'sample': key, 'market': market, 'zh': spec['label'], 'source_code': MARKETS[market].source_code(spec),
        'template': 'general', 'built': key in built, 'storage': sizes.get(key),
        'estimate': {'companies': spec['about'], 'minutes': max(1, round(spec['about'] * sec / 60)),
                     'mb': max(1, round(spec['about'] * mb)), 'confirm': spec['about'] > CONFIRM_ABOVE},
    } for key, spec in MARKETS[market].INDUSTRIES.items()]


def build(market: str, key: str, *, offline: bool = False,
          progress: Callable[[str, int, int, str], None] | None = None) -> dict[str, Any]:
    get_spec(market, key)
    res = MARKETS[market].build(key, offline=offline, progress=progress)
    return {**res, 'low_coverage': low_coverage(SAMPLES[res['sample']][1])}


def low_coverage(panel_csv: Path, *, below: float = 0.6) -> list[dict[str, Any]]:
    """常用字段中有值比例偏低的，导入完成后提示；缺值的指标照常拒绝计算，不补数。"""
    with Path(panel_csv).open(encoding='utf-8') as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for f in CORE_FIELDS:
        share = sum(bool(r.get(f)) for r in rows) / len(rows) if rows else 0
        if share < below:
            out.append({'field': f, 'zh': FIELD_REGISTRY[f]['zh_name'], 'pct': round(100 * share)})
    return out
