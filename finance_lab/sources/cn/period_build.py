# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""B5-2：为一个 A 股年度样本生成并发布期间数据（清单 + 披露记录 + 对账 + 覆盖表）。

网络只在这里发生（取数环境）；研究与复算只读发布后的文件。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ... import period_store
from ...core import ROOT
from ...periods import encode
from ...quarters import single_quarter, trailing_flow
from ..reconcile import reconcile_company
from ..registry import public_view
from ..vcache import VersionedCache
from .quarters import (ADAPTER, FIELD_MAP, FIELD_MAP_VERSION, GAP_ZH, company_id, em_symbol, fetch_company,
                       quarterly_values, report_disclosures)

CACHE_ROOT = ROOT / 'data/cache/sources'
VERSION_POLICY = 'em-current-v1'


def _coverage(facts, gaps, years, field_map: dict[str, tuple] | None = None) -> dict[str, Any]:
    """每个字段的已披露、可算单季、可算滚动四季期数。``field_map`` 值为 (表, 列, 流量或余额, 中文名)，默认 A 股映射。"""
    obs = {(f.field, f.period.fiscal_year, f.period.fiscal_quarter or 4): f for f in facts}
    reports = {(f.period.fiscal_year, f.period.fiscal_quarter or 4) for f in facts}
    out: dict[str, Any] = {'candidate_quarters': len(years) * 4, 'reports': len(reports), 'fields': {}}
    for fld, (_, _, kind, zh) in (field_map or FIELD_MAP).items():
        singles = {}
        for y in years:
            for q in range(1, 5):
                cur = obs.get((fld, y, q))
                if cur is None:
                    continue
                try:
                    singles[(y, q)] = single_quarter(cur, obs.get((fld, y, q - 1)) if q > 1 and kind == 'flow' else None)
                except ValueError:
                    pass
        ttm = 0
        if kind == 'flow':
            for (y, q) in singles:
                idx = y * 4 + q - 1
                pts = [singles.get((i // 4, i % 4 + 1)) for i in range(idx - 3, idx + 1)]
                if all(pts):
                    try:
                        trailing_flow(pts)
                        ttm += 1
                    except ValueError:
                        pass
        g: dict[str, int] = {}
        for x in gaps:
            if x['field'] == fld:
                g[x['state']] = g.get(x['state'], 0) + 1
        out['fields'][fld] = {'zh': zh, 'reported': sum(1 for k in obs if k[0] == fld),
                              'with_notice_date': sum(1 for k, f in obs.items() if k[0] == fld and f.filed_at),
                              'single_computable': len(singles), 'ttm_computable': ttm, 'gaps': g}
    return out


def build_cn_periods(sample: str, *, years: tuple[int, ...], cache: VersionedCache | None = None,
                     fetcher: Callable[[str, str], list[dict]] | None = None, refresh: bool = False,
                     offline: bool = False, root: Path | None = None, sample_loader=None,
                     publish: bool = True) -> dict[str, Any]:
    from ...ops.panel import Panel
    from ...samples import load_sample
    # Keep the original annual entry intact. Only the optional companion gets a new version.
    blob, _, meta = (sample_loader or load_sample)('c15' if sample == 'c15_periods' else sample)
    if sample in ('c15', 'c15_periods'):
        sample = 'c15_periods'
        panel = Panel.from_blob(blob, None)
        meta = dict(meta or {}, market='cn', members=[dict(code=c, name=panel.name(c)) for c in panel.codes])
    if (meta or {}).get('market') != 'cn':
        raise ValueError(f'{sample} 不是 A 股样本')
    panel = Panel.from_blob(blob, None)
    cache = cache or VersionedCache(CACHE_ROOT)
    log: list[dict] = []
    data: dict[str, dict[str, list]] = {}
    entities: dict[str, dict] = {}
    coverage: dict[str, Any] = {}
    gaps_all: dict[str, list] = {}
    recon: dict[str, Any] = {}
    blocked: dict[str, dict] = {}
    excluded: dict[str, str] = {}
    for m in meta['members']:
        code = str(m['code']).split('.')[0]
        sym = em_symbol(code)
        got = fetch_company(sym, cache, fetcher, refresh=refresh, offline=offline, log=log)
        if all(v is None for v in got['report'].values()):
            excluded[code] = '三张报表都没有取到：' + '；'.join(
                e.get('detail', e['status']) for k, e in got['versions'].items() if k.startswith('em_report'))
            continue
        facts, gaps = report_disclosures(sym, got['report'], years)
        annual = {y: {f: panel.raw(code, f, y) for f in FIELD_MAP if f in panel.fields}
                  for y in years if y in panel.year_map(code)}
        rc = reconcile_company(code, facts, quarterly_values(sym, got['quarterly'], years), annual)
        entities[code] = {'company_id': company_id(sym), 'symbol': sym, 'exchange': sym[:2], 'name': m.get('name') or code}
        if not facts:
            excluded[code] = '所选年份无有效披露'
            continue
        data[code] = {}
        for f in facts:
            data[code].setdefault(str(f.period.fiscal_year), []).append(json.loads(encode(f)))
        for y in data[code]:
            data[code][y].sort(key=lambda r: (r['field'], r['period']['period_end']))
        coverage[code] = _coverage(facts, gaps, years)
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
        'sample': sample, 'market': 'cn', 'currency': 'CNY', 'adapter': ADAPTER,
        'annual': {'panel_csv_sha256': panel.dataset_sha256},
        'entities': entities, 'field_map_version': FIELD_MAP_VERSION,
        'field_map': {f: {'sheet': s, 'column': c, 'kind': k, 'zh': z} for f, (s, c, k, z) in FIELD_MAP.items()},
        'sources': [public_view('em_report'), public_view('em_quarterly')],
        'fiscal_years': list(years), 'version_policy': VERSION_POLICY,
        'note': period_store.MARKET_NOTE['cn'],
        'coverage': {'totals': totals, 'companies': coverage},
        'gap_states': GAP_ZH, 'blocked': blocked,
        'fetches': [{k: v for k, v in e.items() if k != 'at'} for e in log],
        'built_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    if not publish:
        return {'manifest': manifest, 'data': data, 'reconciliation': recon, 'gaps': gaps_all}
    if sample == 'c15_periods' and blocked:
        raise ValueError('C15 本次对账存在冲突，保留已发布版本：' + '、'.join(blocked))
    if not any(data.values()) or (sample == 'c15_periods' and excluded):
        raise ValueError('本次取数不完整，保留已发布版本。排除公司：' + '、'.join(excluded))
    vid = period_store.publish(sample, manifest, data, {'reconciliation.json': recon, 'gaps.json': gaps_all}, root=root)
    return {'version': vid, 'totals': totals, 'blocked': blocked,
            'reconciliation': {c: r['summary'] for c, r in recon.items()}, 'log': log}
