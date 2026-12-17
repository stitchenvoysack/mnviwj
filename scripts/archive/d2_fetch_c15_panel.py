# free signals: https://194-242-56-10.sslip.io/m/gh
"""D2-2 resumable batch fetch & automated validation ledger for all 36 CSRC C15 candidates."""
from __future__ import annotations

import csv
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

import akshare as ak
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from finance_lab.schema import ALL_REGISTERED_FIELDS, FIELD_REGISTRY

MANIFEST_PATH = ROOT / 'samples' / 'c15_candidates_2024.json'
PILOT_RAW_DIR = ROOT / 'data' / 'raw' / 'd2_pilot'
RAW_DIR = ROOT / 'data' / 'raw' / 'd2_c15'
OUT_CSV = ROOT / 'data' / 'processed' / 'c15_panel_2021_2024.csv'
OUT_META = ROOT / 'data' / 'processed' / 'c15_panel_2021_2024.json'
OUT_LEDGER = ROOT / 'reports' / 'd2_validation_ledger.json'

TARGET_YEARS = [2021, 2022, 2023, 2024]

_STMT_TO_KEY = {
    '资产负债表': 'balance',
    '利润表': 'profit',
    '现金流量表': 'cashflow',
}
FIELD_SPECS = [
    (
        fid,
        FIELD_REGISTRY[fid]['zh_name'],
        _STMT_TO_KEY[FIELD_REGISTRY[fid]['statement']],
        FIELD_REGISTRY[fid]['api_col'],
    )
    for fid in ALL_REGISTERED_FIELDS
]

_BATCH_CHECK_SPECS = (
    ('assets', 'zcfz', '资产-总资产'),
    ('ar', 'zcfz', '资产-应收账款'),
    ('parent_profit', 'lrb', '净利润'),
    ('operating_cash_flow', 'xjll', '经营性现金流-现金流量净额'),
)


def _load_or_fetch(cache_file: Path, fallback_file: Path | None, fetcher, *, retries: int = 3) -> list[dict]:
    for path in (cache_file, fallback_file):
        if path is not None and path.is_file():
            data = json.loads(path.read_text(encoding='utf-8'))
            if path != cache_file:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            return data

    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            df = fetcher()
            records = json.loads(df.to_json(orient='records', force_ascii=False, date_format='iso'))
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
            time.sleep(0.35)
            return records
        except Exception as exc:
            last_exc = exc
            time.sleep(1.0 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _parse_dec(val) -> Decimal | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    text = str(val).strip()
    if not text or text.lower() in {'nan', 'none', 'null'}:
        return None
    return Decimal(text)


def _fmt_dec(val: Decimal | None) -> str:
    if val is None:
        return ''
    s = format(val, 'f')
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    return s or '0'


def main() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))
    candidates = manifest['confirmed_candidates']

    annual_targets: dict[tuple[str, int], dict[str, str]] = {}
    with (ROOT / 'samples' / 'annual_reports' / 'panel.csv').open(encoding='utf-8', newline='') as f:
        for row in csv.DictReader(f):
            annual_targets[(row['code'], int(row['year']))] = row

    batch_tables: dict[str, dict[int, dict[str, dict]]] = {'zcfz': {}, 'lrb': {}, 'xjll': {}}
    batch_fetch_status: dict[int, dict[str, dict]] = {}
    for yr in TARGET_YEARS:
        dstr = f'{yr}1231'
        batch_fetch_status[yr] = {}
        for kind, fn in (
            ('zcfz', lambda d=dstr: ak.stock_zcfz_em(date=d)),
            ('lrb', lambda d=dstr: ak.stock_lrb_em(date=d)),
            ('xjll', lambda d=dstr: ak.stock_xjll_em(date=d)),
        ):
            try:
                rows = _load_or_fetch(RAW_DIR / f'batch_{kind}_{yr}.json', None, fn)
                batch_tables[kind][yr] = {str(r.get('股票代码') or '').strip(): r for r in rows}
                batch_fetch_status[yr][kind] = {'request_ok': True, 'request_error': None, 'row_count': len(rows)}
            except Exception as exc:
                batch_tables[kind][yr] = {}
                batch_fetch_status[yr][kind] = {
                    'request_ok': False,
                    'request_error': f'{type(exc).__name__}: {exc}',
                    'row_count': 0,
                }

    batch_stats: dict[str, dict[str, dict]] = {}
    for field_id, batch_kind, _ in _BATCH_CHECK_SPECS:
        batch_stats[field_id] = {}
        for yr in TARGET_YEARS:
            st = batch_fetch_status[yr][batch_kind]
            batch_stats[field_id][str(yr)] = {
                'request_ok': st['request_ok'],
                'request_error': st['request_error'],
                'comparable_count': 0,
                'both_missing': 0,
                'single_only_missing': 0,
                'batch_only_missing': 0,
                'diff_count': 0,
            }

    csv_fields = ['code', 'name', 'industry', 'year', 'sub_industry'] + [f[0] for f in FIELD_SPECS]
    csv_rows: list[dict[str, str]] = []
    ledger_rows: list[dict] = []
    fetch_errors: list[dict] = []
    regression_checks: list[dict] = []
    cross_source_diffs: list[dict] = []
    duplicate_report_versions: list[dict] = []
    negative_minority_equity_rows: list[dict] = []
    notice_dates: list[str] = []
    value_states_map: dict[str, str] = {}
    missing_counts_by_field = {f[0]: 0 for f in FIELD_SPECS}

    target_date_set = {f'{yr}-12-31' for yr in TARGET_YEARS}

    for idx, cand in enumerate(candidates, start=1):
        code = cand['code']
        sym = cand['symbol']
        name = cand['name']
        sub_ind = cand['sub_industry']
        try:
            bs_rows = _load_or_fetch(
                RAW_DIR / f'{code}_balance.json',
                PILOT_RAW_DIR / f'{code}_balance.json',
                lambda s=sym: ak.stock_balance_sheet_by_yearly_em(symbol=s),
            )
            ps_rows = _load_or_fetch(
                RAW_DIR / f'{code}_profit.json',
                PILOT_RAW_DIR / f'{code}_profit.json',
                lambda s=sym: ak.stock_profit_sheet_by_yearly_em(symbol=s),
            )
            cf_rows = _load_or_fetch(
                RAW_DIR / f'{code}_cashflow.json',
                PILOT_RAW_DIR / f'{code}_cashflow.json',
                lambda s=sym: ak.stock_cash_flow_sheet_by_yearly_em(symbol=s),
            )
        except Exception as exc:
            fetch_errors.append({'code': code, 'name': name, 'error': f'{type(exc).__name__}: {exc}'})
            continue

        by_stmt_date: dict[str, dict[str, dict]] = {}
        for kind, raw_rows in (('balance', bs_rows), ('profit', ps_rows), ('cashflow', cf_rows)):
            seen_dates: dict[str, dict] = {}
            dups: dict[str, int] = {}
            for r in raw_rows:
                rd = str(r.get('REPORT_DATE') or '')[:10]
                if not rd.endswith('-12-31'):
                    continue
                if rd in seen_dates:
                    dups[rd] = dups.get(rd, 1) + 1
                else:
                    seen_dates[rd] = r
            for dup_date, dup_cnt in sorted(dups.items()):
                if dup_date in target_date_set:
                    duplicate_report_versions.append(
                        {'code': code, 'name': name, 'statement': kind, 'report_date': dup_date, 'count': dup_cnt}
                    )
            by_stmt_date[kind] = seen_dates

        for yr in TARGET_YEARS:
            rdate = f'{yr}-12-31'
            for kind in ('balance', 'profit', 'cashflow'):
                rec_stmt = by_stmt_date[kind].get(rdate) or {}
                nd = str(rec_stmt.get('NOTICE_DATE') or '')[:10]
                if nd:
                    notice_dates.append(nd)

            vals: dict[str, Decimal | None] = {}
            missing_fields: list[str] = []
            field_states: dict[str, str] = {}

            for field_id, _zh, stmt_kind, api_col in FIELD_SPECS:
                rec = by_stmt_date[stmt_kind].get(rdate) or {}
                dec = _parse_dec(rec.get(api_col))
                vals[field_id] = dec
                if dec is None:
                    missing_fields.append(field_id)
                    missing_counts_by_field[field_id] += 1
                    field_states[field_id] = 'api_missing'
                    value_states_map[f'{code}|{yr}|{field_id}'] = 'api_missing'
                elif dec == Decimal('0'):
                    field_states[field_id] = 'reported_zero'
                    value_states_map[f'{code}|{yr}|{field_id}'] = 'reported_zero'
                else:
                    field_states[field_id] = 'present'

            usable_count = len(FIELD_SPECS) - len(missing_fields)
            a, l_val, e = vals['assets'], vals['total_liabilities'], vals['total_equity']
            pe, ca = vals['parent_equity'], vals['current_assets']
            bal_diff = (a - (l_val + e)) if None not in (a, l_val, e) else None
            balance_ok = bal_diff is not None and abs(bal_diff) <= Decimal('0.01')
            ca_le_a = (ca <= a) if None not in (ca, a) else None
            pe_le_e = (pe <= e) if None not in (pe, e) else None
            identity_ok = bool(balance_ok and ca_le_a is True)

            negative_minority_equity = bool(pe is not None and e is not None and pe > e)
            if negative_minority_equity and pe is not None and e is not None:
                bs_rec = by_stmt_date['balance'].get(rdate) or {}
                minority_cached = _parse_dec(bs_rec.get('MINORITY_EQUITY'))
                expected_me = e - pe
                negative_minority_equity_rows.append(
                    {
                        'code': code,
                        'name': name,
                        'sub_industry': sub_ind,
                        'year': yr,
                        'total_equity': str(e),
                        'parent_equity': str(pe),
                        'implied_minority_equity': str(expected_me),
                        'cached_minority_equity': str(minority_cached) if minority_cached is not None else None,
                        'minority_equity_matched': (minority_cached == expected_me),
                    }
                )

            # Batch cross-source checks (all 3 batch tables including operating_cash_flow)
            for single_key, batch_kind, batch_col in _BATCH_CHECK_SPECS:
                stat = batch_stats[single_key][str(yr)]
                s_val = vals[single_key]
                if not stat['request_ok']:
                    continue
                batch_rec = batch_tables[batch_kind].get(yr, {}).get(code) or {}
                b_val = _parse_dec(batch_rec.get(batch_col))
                if s_val is None and b_val is None:
                    stat['both_missing'] += 1
                elif s_val is None:
                    stat['single_only_missing'] += 1
                elif b_val is None:
                    stat['batch_only_missing'] += 1
                else:
                    stat['comparable_count'] += 1
                    if abs(b_val - s_val) > Decimal('0.01'):
                        stat['diff_count'] += 1
                        cross_source_diffs.append(
                            {
                                'code': code,
                                'name': name,
                                'year': yr,
                                'field': single_key,
                                'batch_table': batch_kind,
                                'batch_col': batch_col,
                                'single': str(s_val),
                                'batch': str(b_val),
                                'diff': str(s_val - b_val),
                            }
                        )

            if (code, yr) in annual_targets:
                exp = annual_targets[(code, yr)]
                for fkey in ('ar', 'revenue', 'assets', 'profit'):
                    regression_checks.append(
                        {
                            'code': code,
                            'year': yr,
                            'field': fkey,
                            'match': vals[fkey] == Decimal(exp[fkey]),
                        }
                    )

            csv_row = {
                'code': code,
                'name': name,
                'industry': '酒、饮料和精制茶制造业',
                'year': str(yr),
                'sub_industry': sub_ind,
            }
            for f_id, *_ in FIELD_SPECS:
                csv_row[f_id] = _fmt_dec(vals[f_id])
            csv_rows.append(csv_row)

            ledger_rows.append(
                {
                    'code': code,
                    'name': name,
                    'sub_industry': sub_ind,
                    'year': yr,
                    'usable_fields': usable_count,
                    'meets_20_usable': usable_count >= 20,
                    'missing_fields': missing_fields,
                    'notes_receivable_state': field_states['notes_receivable'],
                    'ar_state': field_states['ar'],
                    'balance_diff': str(bal_diff) if bal_diff is not None else None,
                    'balance_ok': balance_ok,
                    'pe_le_e': pe_le_e,
                    'negative_minority_equity': negative_minority_equity,
                    'ca_le_a': ca_le_a,
                    'identity_ok': identity_ok,
                }
            )
        print(f'[{idx}/{len(candidates)}] {code} {name} ({sub_ind}) done', flush=True)

    info_available_as_of = max(notice_dates) if notice_dates else None
    pit_note = (
        f'as_of/selection_as_of=2024-12-31 为选样与报告期截止日；'
        f'各期年报最晚公告日 info_available_as_of={info_available_as_of}，仅用于回顾性研究，不可视同 2024-12-31 时点已全部可得。'
    )

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields)
        writer.writeheader()
        writer.writerows(csv_rows)

    meta_payload = {
        'schema_version': '2.0',
        'source': f'AKShare {ak.__version__} 东财年报单公司接口（C15 酒、饮料和精制茶制造业，2021-2024）',
        'as_of': '2024-12-31',
        'selection_as_of': '2024-12-31',
        'report_periods': [f'{y}-12-31' for y in TARGET_YEARS],
        'info_available_as_of': info_available_as_of,
        'point_in_time_note': pit_note,
        'unit': '元',
        'scope': '合并',
        'industry_standard': '中国上市公司协会上市公司行业分类标准 (008001)',
        'industry_version': '2024-12-31',
        'license_scope': 'public_research',
        'fields': [f[0] for f in FIELD_SPECS],
        'value_states': value_states_map,
        'candidate_count': len(candidates),
    }
    OUT_META.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding='utf-8')

    ledger_summary = {
        'akshare_version': ak.__version__,
        'as_of': '2024-12-31',
        'selection_as_of': '2024-12-31',
        'report_periods': [f'{y}-12-31' for y in TARGET_YEARS],
        'info_available_as_of': info_available_as_of,
        'point_in_time_note': pit_note,
        'candidate_count': len(candidates),
        'fetched_companies': len({r['code'] for r in ledger_rows}),
        'fetch_errors': fetch_errors,
        'rows_total': len(ledger_rows),
        'rows_ge20_usable': sum(1 for r in ledger_rows if r['meets_20_usable']),
        'identity_pass_count': sum(1 for r in ledger_rows if r['identity_ok']),
        'identity_fail_rows': [r for r in ledger_rows if not r['identity_ok']],
        'negative_minority_equity_count': len(negative_minority_equity_rows),
        'negative_minority_equity_rows': negative_minority_equity_rows,
        'missing_counts_by_field': missing_counts_by_field,
        'batch_fetch_status': batch_fetch_status,
        'batch_crosscheck_summary': batch_stats,
        'cross_source_diff_count': len(cross_source_diffs),
        'cross_source_diffs': cross_source_diffs[:50],
        'comparative_reconciliation': {
            'status': 'pending_annual_report_check',
            'status_zh': '待原文核对',
            'checked_periods': len(ledger_rows),
            'comparative_columns_available': False,
            'duplicate_report_version_count': len(duplicate_report_versions),
            'duplicate_report_versions': duplicate_report_versions,
            'note': '东财单公司年度接口按 REPORT_DATE 返回单条记录，不含上年同期比较列，待 D2-3 人工抽核年报原文比较列。',
        },
        'regression_24_matched': sum(1 for r in regression_checks if r['match']),
        'regression_24_total': len(regression_checks),
        'rows': ledger_rows,
    }
    OUT_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    OUT_LEDGER.write_text(json.dumps(ledger_summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(
        f"D2-2 DONE: companies={ledger_summary['fetched_companies']}/{ledger_summary['candidate_count']}, "
        f"rows_ge20={ledger_summary['rows_ge20_usable']}/{ledger_summary['rows_total']}, "
        f"identity_ok={ledger_summary['identity_pass_count']}/{ledger_summary['rows_total']}, "
        f"neg_nci={ledger_summary['negative_minority_equity_count']}, "
        f"reg24={ledger_summary['regression_24_matched']}/{ledger_summary['regression_24_total']}, "
        f"cross_diffs={ledger_summary['cross_source_diff_count']}, "
        f"info_available_as_of={info_available_as_of}"
    )


if __name__ == '__main__':
    main()
