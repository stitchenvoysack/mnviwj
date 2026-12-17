# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G5-2R12：全部非原始指标的年度、模板、年份与季度覆盖审计。"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from finance_lab import period_store, semantics
from finance_lab.dictionary import INDICATOR_DICTIONARY
from finance_lab.metrics_g5 import METRICS_G5
from finance_lab.ops import Panel, validate_program
from finance_lab.period_values import PeriodEngine, metric_kind
from finance_lab.periods import PeriodError, normalize_period
from finance_lab.samples import load_sample

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'reports' / 'g5' / 'metric_coverage_r12.json'
SAMPLES = ('c15', 'us_sic3711', 'us_sic6021')
NEW = set(METRICS_G5) | {'ap_turnover_days', 'operating_cycle_days', 'ccc_days'}
_PANELS: dict[str, Panel] = {}


def panel_for(sample: str) -> Panel:
    if sample not in _PANELS:
        blob, _, meta = load_sample(sample)
        _PANELS[sample] = Panel.from_blob(blob, period_store.attach(sample, blob, meta))
    return _PANELS[sample]


def reason_kind(error: str | None) -> str:
    text = error or ''
    if any(x in text for x in ('基期', '相邻', '上年', '年前')):
        return 'missing_base'
    if any(x in text for x in ('非正', '为零', '分母')):
        return 'invalid_denominator'
    return 'missing_field'


def annual(sample: str, mid: str) -> dict:
    panel = panel_for(sample)
    _, _, meta = load_sample(sample)
    template = (meta or {}).get('statement_template') or 'general'
    applicable = semantics.applicability(mid, template)['ok']
    years = {}
    reasons = Counter()
    for year in panel.years:
        valid = 0
        for code in panel.codes:
            value, error = panel.metric(code, mid, year)
            if value is not None:
                valid += 1
            elif applicable:
                reasons[reason_kind(error)] += 1
        years[str(year)] = {'companies': len(panel.codes), 'applicable': len(panel.codes) if applicable else 0, 'valid': valid}
    cells = len(panel.codes) * len(panel.years)
    valid = sum(y['valid'] for y in years.values())
    return {'template': template, 'company_years': cells, 'applicable': cells if applicable else 0,
            'valid': valid, 'valid_pct': round(100 * valid / cells, 2) if applicable and cells else None,
            'missing_reasons': dict(reasons), 'years': years}


def quarterly(mid: str) -> dict:
    panel = panel_for('us_sic3711')
    out = {}
    for basis in ('single', 'ytd', 'ttm'):
        try:
            period = normalize_period({'frequency': 'quarter', 'basis': basis, 'alignment': 'fiscal',
                                       'range': {'type': 'list', 'periods': ['2025Q2']}},
                                      kinds={metric_kind(mid, 'quarter')})
            engine = PeriodEngine(panel, period, {'type': 'level'}, mid)
            values = [engine.value(code, '2025Q2')[0] for code in panel.codes]
            out[basis] = {'supported': True, 'companies': len(panel.codes),
                          'valid': sum(v.value is not None for v in values)}
        except PeriodError as exc:
            out[basis] = {'supported': False, 'companies': len(panel.codes), 'valid': 0,
                          'reason': str(exc)}
    return out


def operation_access(mid: str) -> dict:
    panel = panel_for('us_sic3711')
    code = panel.codes[0]
    industry = panel.industry(code, 2025)
    programs = {
        'query': {'steps': [{'id': 'R1', 'op': 'series', 'args': {'company': code, 'metrics': [mid], 'years': [2025]}}]},
        'rank': {'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {'year': 2025, 'metric': mid, 'peers': industry}}]},
        'filter': {'steps': [{'id': 'R1', 'op': 'screen', 'args': {'year': 2025, 'peers': industry,
                                                                  'conditions': [{'metric': mid, 'op': 'gt', 'threshold': 0}]}}]},
        'trend': {'steps': [{'id': 'R1', 'op': 'trend', 'args': {'company': code, 'metric': mid,
                                                                'start_year': 2024, 'end_year': 2025}}]},
    }
    return {name: not validate_program(program, panel) for name, program in programs.items()}


def main() -> None:
    metrics = sorted(mid for mid, spec in INDICATOR_DICTIONARY.items() if spec.get('kind') in ('derived', 'composite'))
    result = {'metric_count': len(metrics), 'derived_count': sum(INDICATOR_DICTIONARY[m].get('kind') == 'derived' for m in metrics),
              'composite_count': sum(INDICATOR_DICTIONARY[m].get('kind') == 'composite' for m in metrics),
              'new_count': len(NEW), 'samples': list(SAMPLES), 'quarter_sample': 'us_sic3711', 'metrics': {}}
    for mid in metrics:
        spec = INDICATOR_DICTIONARY[mid]
        entry = {'zh_name': spec['zh_name'], 'unit': spec['unit'], 'new_g5_2': mid in NEW,
                 'formula': spec['formula'], 'depends_on': spec.get('depends_on'),
                 'annual': {sample: annual(sample, mid) for sample in SAMPLES},
                 'quarterly': quarterly(mid)}
        if mid in NEW:
            access = operation_access(mid)
            access['research'] = access['query'] and access['rank']
            entry['operation_access'] = access
        result['metrics'][mid] = entry
        print(mid, flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'written {OUT} ({len(metrics)} metrics)')


if __name__ == '__main__':
    main()
