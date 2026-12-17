"""G2-5：固定版本的 10-K 短摘录。只关联已计算的公司数值，不参与假设判定或模型提示。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote

from .conclusion import build_catalog
from .ops import Panel

VERSION = 'g2-10k-v1'
# 版本须与对应快照中的公司、财年、原始申报编号、期末和披露日同时相符。
_FILINGS = {
    ('TSLA', 2024): ('1318605', '0001628280-25-003063', '2025-01-30'),
    ('TSLA', 2025): ('1318605', '0001628280-26-003952', '2026-01-29'),
    ('F', 2024): ('37996', '0000037996-25-000013', '2025-02-06'),
    ('F', 2025): ('37996', '0000037996-26-000015', '2026-02-11'),
}


@dataclass(frozen=True)
class Passage:
    kind: str
    section: str
    excerpt: str
    reading: str


# 英文为逐字短摘，中文为人工概述。更新时保留旧版本，供历史包重放。
_PASSAGES = {
    ('TSLA', 2024): (
        Passage('management', 'Item 7 · Automotive sales', 'lower average selling price on our vehicles driven by overall price reductions',
                '特斯拉谈及汽车销售收入下滑时，提到降价对平均售价的影响。'),
    ),
    ('F', 2024): (
        Passage('management', 'Item 7 · Ford Model e', 'Full year 2024 revenue decreased 35%, driven primarily by lower net pricing and lower wholesales.',
                '福特将 Model e 分部营收下滑主要归于净售价和批发量下降。'),
    ),
    ('TSLA', 2025): (
        Passage('management', 'Item 7 · Automotive sales', 'lower average selling price per unit',
                '特斯拉在汽车销售收入分析中提到交付量和平均售价下降。'),
        Passage('segment', 'Item 8 · Note 16', 'two operating and reportable segments',
                '特斯拉分别披露汽车、能源生产与储存业务。合并指标覆盖两者。'),
        Passage('risk', 'Item 1A · Suppliers and trade policy', 'heightened import tariffs',
                '公司提示关税变动可能影响供应链成本。该风险描述不量化利润影响。'),
        Passage('policy', 'Item 8 · Warranties', 'our accrued warranty balance',
                '公司说明质保计提余额主要涉及汽车业务，估计依赖未来索赔情况。'),
    ),
    ('F', 2025): (
        Passage('management', 'Item 7 · Ford Blue', 'lower wholesales offset partially by favorable net pricing',
                '福特称 Ford Blue 批发量下降，净售价和产品组合部分抵消了影响。'),
        Passage('segment', 'Item 8 · Note 25', 'Prior period amounts were adjusted retrospectively',
                '福特调整了原 Ford Next 相关投入的分配，并追溯调整分部比较数据。'),
        Passage('risk', 'Item 1A · Trade policy', 'significant disruption, increased costs',
                '福特在风险因素中讨论了关税对汽车行业的影响。'),
        Passage('policy', 'Item 8 · Note 2 · Use of Estimates', 'marketing accruals, warranty costs',
                '福特将营销应计和质保成本列为依赖会计估计的项目。'),
    ),
}
_SALES = {'revenue', 'revenue_growth_pct'}
_MARGIN = {'gross_margin_pct', 'net_margin', 'profit', 'cost_of_revenue'}


def collect(results: list[dict], panel: Panel) -> list[dict]:
    """只匹配直接取值，跳过行业汇总、缺失、排名与变动量。按公司和财年合并引用。"""
    if not panel.edgar_ciks:
        return []
    # 补充分析也不得带入研究截止日之后才披露的材料。
    dates = [r['args']['as_of'] for r in results if r.get('args', {}).get('as_of')]
    cutoff = min(dates, default='9999-12-31')
    groups: dict[tuple[str, int], dict] = {}
    for result in results:
        if result['op'] not in ('series', 'company_compare', 'cross_section'):
            continue
        out = result['output']
        if (out.get('period') or {}).get('engine') == 'period':
            continue  # 季度、变化率结果不关联年报原文
        for ref, fact in build_catalog([result], 'USD').items():
            if not ref.endswith('.value') or len(fact['years']) != 1 or len(fact['metrics']) != 1:
                continue
            metric, year = fact['metrics'][0], fact['years'][0]
            if metric not in _SALES | _MARGIN:
                continue
            if result['op'] == 'company_compare':
                # 引用路径由 build_catalog 生成，按行取得代码，避免公司同名。
                i, j, k = map(int, re.findall(r'\[(\d+)\]', ref))
                code = out['metrics'][i]['by_year'][j]['rows'][k]['code']
            elif result['op'] == 'cross_section':
                # 同业排名只关联目标公司的年报；没有目标公司的排名题（如“谁成长最快”）没有 target
                if not (ref.split(':', 1)[1].startswith('target.') and out.get('target')):
                    continue
                code = out['target']['code']
            else:
                code = out['company']
            key = (code, year)
            if key not in _FILINGS:
                continue
            cik, accn, filed = _FILINGS[key]
            period = panel.period(code, year) or {}
            end = f'{year}-12-31'
            if (filed > cutoff or panel.edgar_ciks.get(code) != cik or period.get('accn') != accn
                    or period.get('filed') != filed or period.get('period_end') != end
                    or not panel.has_year(code, year) or fact['names'] != [panel.name(code, year)]):
                continue
            if panel.metric(code, metric, year)[0] != fact['value']:
                continue
            group = groups.setdefault(key, {'code': code, 'name': panel.name(code, year), 'year': year,
                'cik': cik, 'accession': accn, 'period_end': end, 'filed': filed, 'form': '10-K',
                'url': f'https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace("-", "")}/{code.lower()}-{year}1231.htm',
                'facts': [], 'passages': []})
            group['facts'].append({'ref': ref, 'metric': metric, 'label': fact['label'], 'display': fact['display']})
    for key, group in groups.items():
        for p in _PASSAGES[key]:
            if p.kind in ('risk', 'policy') and not any(f['metric'] in _MARGIN for f in group['facts']):
                continue
            group['passages'].append({'kind': p.kind, 'section': p.section, 'excerpt': p.excerpt,
                                      'reading': p.reading, 'anchor': '#:~:text=' + quote(p.excerpt, safe='')})
    return sorted(groups.values(), key=lambda g: (-g['year'], g['code']))
