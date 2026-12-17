# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""D2-1 pilot fetch (600519, 600809, 600600 x 2021-2024 x 23 fields) and CSRC C15 candidate discovery."""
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
RAW_DIR = ROOT / 'data' / 'raw' / 'd2_pilot'
OUT_PATH = ROOT / 'reports' / 'd2_pilot_summary.json'
MANIFEST_PATH = ROOT / 'samples' / 'c15_candidates_2024.json'
AS_OF_DATE = '2024-12-31'

PILOT_COMPANIES = [
    ('600519', 'SH600519', '贵州茅台', '白酒'),
    ('600809', 'SH600809', '山西汾酒', '白酒'),
    ('600600', 'SH600600', '青岛啤酒', '啤酒'),
]
PILOT_YEARS = [2021, 2022, 2023, 2024]

# Candidate 23-field AKShare column mapping (exact columns verified on yearly EM endpoints)
FIELD_SPECS: list[tuple[str, str, str, str]] = [
    ('cash', '货币资金', 'balance', 'MONETARYFUNDS'),
    ('notes_receivable', '应收票据', 'balance', 'NOTE_RECE'),
    ('ar', '应收账款', 'balance', 'ACCOUNTS_RECE'),
    ('inventory', '存货', 'balance', 'INVENTORY'),
    ('current_assets', '流动资产合计', 'balance', 'TOTAL_CURRENT_ASSETS'),
    ('fixed_assets', '固定资产', 'balance', 'FIXED_ASSET'),
    ('assets', '总资产', 'balance', 'TOTAL_ASSETS'),
    ('ap', '应付账款', 'balance', 'ACCOUNTS_PAYABLE'),
    ('current_liabilities', '流动负债合计', 'balance', 'TOTAL_CURRENT_LIAB'),
    ('total_liabilities', '负债合计', 'balance', 'TOTAL_LIABILITIES'),
    ('total_equity', '所有者权益合计', 'balance', 'TOTAL_EQUITY'),
    ('parent_equity', '归母所有者权益', 'balance', 'TOTAL_PARENT_EQUITY'),
    ('revenue', '营业收入', 'profit', 'OPERATE_INCOME'),
    ('cost_of_revenue', '营业成本', 'profit', 'OPERATE_COST'),
    ('sales_expense', '销售费用', 'profit', 'SALE_EXPENSE'),
    ('admin_expense', '管理费用', 'profit', 'MANAGE_EXPENSE'),
    ('rd_expense', '研发费用', 'profit', 'RESEARCH_EXPENSE'),
    ('finance_expense', '财务费用', 'profit', 'FINANCE_EXPENSE'),
    ('operating_profit', '营业利润', 'profit', 'OPERATE_PROFIT'),
    ('profit', '净利润', 'profit', 'NETPROFIT'),
    ('parent_profit', '归母净利润', 'profit', 'PARENT_NETPROFIT'),
    ('operating_cash_flow', '经营活动现金流净额', 'cashflow', 'NETCASH_OPERATE'),
    ('cash_for_long_term_assets', '购建长期资产支付的现金', 'cashflow', 'CONSTRUCT_LONG_ASSET'),
]


def _load_or_fetch_json(cache_file: Path, fetcher) -> list[dict]:
    if cache_file.is_file():
        return json.loads(cache_file.read_text(encoding='utf-8'))
    df = fetcher()
    records = json.loads(df.to_json(orient='records', force_ascii=False, date_format='iso'))
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    time.sleep(0.35)
    return records


def _market_symbol(code: str) -> str:
    if code.startswith(('6', '9')):
        return f'SH{code}'
    if code.startswith(('0', '3')):
        return f'SZ{code}'
    return f'BJ{code}'


def _parse_num(val) -> Decimal | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    text = str(val).strip()
    if not text or text.lower() in {'nan', 'none', 'null'}:
        return None
    return Decimal(text)


def run_pilot() -> dict:
    # Load existing 24-cell regression targets
    annual_targets: dict[tuple[str, int], dict[str, str]] = {}
    with (ROOT / 'samples' / 'annual_reports' / 'panel.csv').open(encoding='utf-8', newline='') as f:
        for row in csv.DictReader(f):
            annual_targets[(row['code'], int(row['year']))] = row

    panel_rows: list[dict] = []
    missing_by_field = {f[0]: 0 for f in FIELD_SPECS}
    missing_details: list[dict] = []
    identity_checks: list[dict] = []
    regression_checks: list[dict] = []
    special_column_observations: list[dict] = []

    for code, sym, name, sub_ind in PILOT_COMPANIES:
        bs_rows = _load_or_fetch_json(
            RAW_DIR / f'{code}_balance.json',
            lambda s=sym: ak.stock_balance_sheet_by_yearly_em(symbol=s),
        )
        ps_rows = _load_or_fetch_json(
            RAW_DIR / f'{code}_profit.json',
            lambda s=sym: ak.stock_profit_sheet_by_yearly_em(symbol=s),
        )
        cf_rows = _load_or_fetch_json(
            RAW_DIR / f'{code}_cashflow.json',
            lambda s=sym: ak.stock_cash_flow_sheet_by_yearly_em(symbol=s),
        )

        by_stmt_date = {}
        for kind, rows in (('balance', bs_rows), ('profit', ps_rows), ('cashflow', cf_rows)):
            idx = {}
            for r in rows:
                rdate = str(r.get('REPORT_DATE') or '')[:10]
                if rdate.endswith('-12-31'):
                    idx[rdate] = r
            by_stmt_date[kind] = idx

        for yr in PILOT_YEARS:
            rdate = f'{yr}-12-31'
            vals: dict[str, Decimal | None] = {}
            for field_id, zh_name, stmt_kind, api_col in FIELD_SPECS:
                rec = by_stmt_date[stmt_kind].get(rdate) or {}
                dec = _parse_num(rec.get(api_col))
                vals[field_id] = dec
                if dec is None:
                    missing_by_field[field_id] += 1
                    missing_details.append(
                        {'code': code, 'name': name, 'year': yr, 'field': field_id, 'api_col': api_col}
                    )

            # Observe extra related columns for disambiguation
            bs_rec = by_stmt_date['balance'].get(rdate) or {}
            ps_rec = by_stmt_date['profit'].get(rdate) or {}
            special_column_observations.append(
                {
                    'code': code,
                    'year': yr,
                    'NOTE_RECE': str(bs_rec.get('NOTE_RECE')),
                    'ACCOUNTS_RECE': str(bs_rec.get('ACCOUNTS_RECE')),
                    'NOTE_ACCOUNTS_RECE': str(bs_rec.get('NOTE_ACCOUNTS_RECE')),
                    'OPERATE_INCOME': str(ps_rec.get('OPERATE_INCOME')),
                    'TOTAL_OPERATE_INCOME': str(ps_rec.get('TOTAL_OPERATE_INCOME')),
                    'RESEARCH_EXPENSE': str(ps_rec.get('RESEARCH_EXPENSE')),
                    'ME_RESEARCH_EXPENSE': str(ps_rec.get('ME_RESEARCH_EXPENSE')),
                    'NETPROFIT': str(ps_rec.get('NETPROFIT')),
                    'PARENT_NETPROFIT': str(ps_rec.get('PARENT_NETPROFIT')),
                    'FINANCE_EXPENSE': str(ps_rec.get('FINANCE_EXPENSE')),
                    'CONSTRUCT_LONG_ASSET': str((by_stmt_date['cashflow'].get(rdate) or {}).get('CONSTRUCT_LONG_ASSET')),
                }
            )

            # Accounting identity checks
            a = vals['assets']
            l_val = vals['total_liabilities']
            e = vals['total_equity']
            pe = vals['parent_equity']
            ca = vals['current_assets']
            balance_diff = (a - (l_val + e)) if (a is not None and l_val is not None and e is not None) else None
            identity_ok = (
                balance_diff is not None
                and abs(balance_diff) <= Decimal('0.01')
                and (pe is not None and e is not None and pe <= e)
                and (ca is not None and a is not None and ca <= a)
            )
            identity_checks.append(
                {
                    'code': code,
                    'year': yr,
                    'balance_diff': str(balance_diff) if balance_diff is not None else None,
                    'pe_le_e': (pe <= e) if (pe is not None and e is not None) else None,
                    'ca_le_a': (ca <= a) if (ca is not None and a is not None) else None,
                    'ok': identity_ok,
                }
            )

            # 24-cell regression check against annual_reports/panel.csv
            if (code, yr) in annual_targets:
                expected_row = annual_targets[(code, yr)]
                for fkey in ('ar', 'revenue', 'assets', 'profit'):
                    exp_dec = Decimal(expected_row[fkey])
                    act_dec = vals[fkey]
                    regression_checks.append(
                        {
                            'code': code,
                            'year': yr,
                            'field': fkey,
                            'expected': str(exp_dec),
                            'actual': str(act_dec) if act_dec is not None else None,
                            'match': act_dec == exp_dec,
                        }
                    )

            panel_rows.append(
                {
                    'code': code,
                    'name': name,
                    'sub_industry': sub_ind,
                    'year': yr,
                    **{k: (str(v) if v is not None else None) for k, v in vals.items()},
                }
            )

    total_cells = len(PILOT_COMPANIES) * len(PILOT_YEARS) * len(FIELD_SPECS)
    total_missing = sum(missing_by_field.values())
    return {
        'companies': [c[0] for c in PILOT_COMPANIES],
        'years': PILOT_YEARS,
        'field_count': len(FIELD_SPECS),
        'total_cells': total_cells,
        'non_null_cells': total_cells - total_missing,
        'missing_cells': total_missing,
        'missing_by_field': missing_by_field,
        'missing_details': missing_details,
        'identity_all_ok': all(c['ok'] for c in identity_checks),
        'identity_checks': identity_checks,
        'regression_24_matched': sum(1 for r in regression_checks if r['match']),
        'regression_24_total': len(regression_checks),
        'regression_mismatches': [r for r in regression_checks if not r['match']],
        'special_column_observations': special_column_observations,
        'sample_rows': panel_rows,
    }


def _infer_sub_industry(em_ind: str, cninfo_rows: list[dict], name: str) -> str:
    if em_ind == '白酒Ⅱ':
        return '白酒'
    for row in reversed(cninfo_rows):
        if row.get('分类标准编码') == '008003':
            mid = str(row.get('行业中类') or row.get('行业次类') or '')
            if '白酒' in mid:
                return '白酒'
            if '啤酒' in mid:
                return '啤酒'
            if '软饮料' in mid:
                return '软饮料'
            if '乳' in mid:
                return '乳品'
            if mid:
                return mid
    if '啤酒' in name:
        return '啤酒'
    return em_ind or '其他饮品'


def discover_candidates() -> dict:
    yj_rows = _load_or_fetch_json(
        RAW_DIR / 'yjbb_20241231.json',
        lambda: ak.stock_yjbb_em(date='20241231'),
    )
    sh_rows = _load_or_fetch_json(
        RAW_DIR / 'sh_name_code.json',
        ak.stock_info_sh_name_code,
    )
    sz_rows = _load_or_fetch_json(
        RAW_DIR / 'sz_name_code.json',
        ak.stock_info_sz_name_code,
    )

    list_dates: dict[str, str] = {}
    for r in sh_rows:
        c = str(r.get('证券代码') or '').strip()
        d = str(r.get('上市日期') or '')[:10]
        if c and d:
            list_dates[c] = d
    for r in sz_rows:
        c = str(r.get('A股代码') or '').strip()
        d = str(r.get('A股上市日期') or '')[:10]
        if c and d:
            list_dates[c] = d

    target_em_inds = {'白酒Ⅱ', '非白酒', '饮料乳品'}
    raw_pool = [r for r in yj_rows if str(r.get('所处行业') or '') in target_em_inds]

    c15_confirmed: list[dict] = []
    excluded: list[dict] = []

    for r in raw_pool:
        code = str(r.get('股票代码') or '').strip()
        name = str(r.get('股票简称') or '').strip()
        em_ind = str(r.get('所处行业') or '').strip()
        list_date = list_dates.get(code)
        if not list_date and code.startswith(('4', '8', '9')):
            excluded.append({'code': code, 'name': name, 'em_ind': em_ind, 'reason': '北交所/非沪深主板样本，先排除'})
            continue

        # Check CNINFO classification history
        try:
            cn_rows = _load_or_fetch_json(
                RAW_DIR / f'cninfo_ind_{code}.json',
                lambda c=code: ak.stock_industry_change_cninfo(symbol=c, start_date='20180101', end_date='20250101'),
            )
        except Exception as exc:
            excluded.append({'code': code, 'name': name, 'em_ind': em_ind, 'reason': f'CNINFO分类查询异常: {type(exc).__name__}'})
            continue

        csrc_rows = [
            row
            for row in cn_rows
            if str(row.get('分类标准编码') or '') == '008001'
            and str(row.get('变更日期') or '')[:10] <= AS_OF_DATE
        ]
        csrc_rows.sort(key=lambda x: str(x.get('变更日期') or ''))
        latest_csrc = csrc_rows[-1] if csrc_rows else None
        if not latest_csrc or str(latest_csrc.get('行业编码') or '') != 'C15':
            actual_csrc = (latest_csrc or {}).get('行业大类') or (latest_csrc or {}).get('行业编码') or '未查到008001'
            excluded.append({'code': code, 'name': name, 'em_ind': em_ind, 'reason': f'证监会行业分类非C15（实际为 {actual_csrc}）'})
            continue

        if 'ST' in name.upper() or '*' in name:
            excluded.append({'code': code, 'name': name, 'em_ind': em_ind, 'list_date': list_date, 'reason': 'ST或风险警示公司'})
            continue

        if not list_date or list_date > '2019-12-31':
            excluded.append({'code': code, 'name': name, 'em_ind': em_ind, 'list_date': list_date, 'reason': f'上市未满5年（截至2024年末；上市日期 {list_date}）'})
            continue

        sub_ind = _infer_sub_industry(em_ind, cn_rows, name)
        c15_confirmed.append(
            {
                'code': code,
                'symbol': _market_symbol(code),
                'name': name,
                'industry': '酒、饮料和精制茶制造业',
                'csrc_code': 'C15',
                'csrc_date': str(latest_csrc.get('变更日期') or '')[:10],
                'sub_industry': sub_ind,
                'em_industry': em_ind,
                'list_date': list_date,
                'c15_history_count': sum(1 for x in csrc_rows if x.get('行业编码') == 'C15'),
            }
        )

    c15_confirmed.sort(key=lambda x: (x['sub_industry'], x['code']))
    sub_counts: dict[str, int] = {}
    for item in c15_confirmed:
        sub_counts[item['sub_industry']] = sub_counts.get(item['sub_industry'], 0) + 1

    return {
        'as_of_date': AS_OF_DATE,
        'csrc_standard': '中国上市公司协会上市公司行业分类标准 (008001)',
        'csrc_code': 'C15',
        'industry': '酒、饮料和精制茶制造业',
        'selection_rules': [
            '截至 2024-12-31 证监会行业分类最新有效记录为 C15（酒、饮料和精制茶制造业）',
            '排除 ST / *ST 风险警示公司',
            '排除北交所/非沪深主板样本及 2019-12-31 后上市（未满 5 年）的公司',
        ],
        'em_pool_count': len(raw_pool),
        'confirmed_c15_count': len(c15_confirmed),
        'excluded_count': len(excluded),
        'sub_industry_counts': sub_counts,
        'confirmed_candidates': c15_confirmed,
        'excluded_candidates': excluded,
    }


def main() -> None:
    pilot = run_pilot()
    candidates = discover_candidates()
    summary = {'pilot': pilot, 'candidates': candidates}
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding='utf-8')
    print(
        f"PILOT: cells={pilot['non_null_cells']}/{pilot['total_cells']} non-null, "
        f"missing={pilot['missing_cells']}, identity_all_ok={pilot['identity_all_ok']}, "
        f"reg24={pilot['regression_24_matched']}/{pilot['regression_24_total']}"
    )
    print('MISSING_BY_FIELD:', {k: v for k, v in pilot['missing_by_field'].items() if v > 0})
    print(
        f"CANDIDATES: em_pool={candidates['em_pool_count']}, "
        f"confirmed_C15_5yr_nonST={candidates['confirmed_c15_count']}, "
        f"sub_counts={candidates['sub_industry_counts']}"
    )


if __name__ == '__main__':
    main()
