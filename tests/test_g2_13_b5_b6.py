# free signals: https://194-242-56-10.sslip.io/m/gh
"""B5（A 股季度）与 B6（来源登记、版本化缓存、对账、发布）。"""
from __future__ import annotations

import json
import threading
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

import pytest

from finance_lab import period_store
from finance_lab.conclusion import build_catalog, stability_claim_errors, verify_fact
from finance_lab.ops import Panel, replay_program, run_program
from finance_lab.periods import PeriodError
from tests.legacy_quarter import attach_pilot
from finance_lab.samples import load_sample
from finance_lab.sources.base import SourceError
from finance_lab.sources.cn.period_build import build_cn_periods
from finance_lab.sources.cn.quarters import report_disclosures
from finance_lab.sources.registry import SOURCES, independent, public_view
from finance_lab.sources.vcache import VersionedCache, fetch_versioned

CODE, SYM = '002594', 'SZ002594'
YEARS = (2021, 2022, 2023, 2024)
ENDS = ['03-31', '06-30', '09-30', '12-31']
RTYPE = ['一季报', '中报', '三季报', '年报']
QTYPE = ['一季度', '二季度', '三季度', '四季度']
CUM = [100, 230, 390, 600]  # 累计（百万元）→ 单季 100、130、160、210


def _mult(y):
    return y - 2019  # 2021 ×2，2022 ×3 ……


def _em_rows(drop=(), tweak=None, quarterly_off=None):
    """模拟 AKShare 的返回：按报告期累计三表与单季表。"""
    tweak = tweak or {}
    rep = {'profit': [], 'balance': [], 'cashflow': []}
    qtr = {'profit': [], 'cashflow': []}
    for y in YEARS:
        for q in range(4):
            end = f'{y}-{ENDS[q]}'
            notice = f'{y + (q == 3)}-{["04-28", "08-28", "10-28", "03-28"][q]}'
            base = {'SECUCODE': '002594.SZ', 'REPORT_DATE': end + 'T00:00:00.000', 'REPORT_TYPE': RTYPE[q],
                    'NOTICE_DATE': notice + 'T00:00:00.000', 'UPDATE_DATE': f'{y + 1}-10-30T00:00:00.000',
                    'CURRENCY': 'CNY'}
            m = _mult(y) * 10**6
            cum = CUM[q] * m
            row_p = {**base, 'OPERATE_INCOME': cum, 'TOTAL_OPERATE_INCOME': cum, 'OPERATE_COST': cum * 0.8,
                     'NETPROFIT': cum * 0.1, 'PARENT_NETPROFIT': cum * 0.09}
            row_b = {**base, 'TOTAL_ASSETS': 1000 * m + q, 'TOTAL_LIABILITIES': 700 * m}
            row_c = {**base, 'NETCASH_OPERATE': cum * 0.15}
            for sheet, row in (('profit', row_p), ('balance', row_b), ('cashflow', row_c)):
                if (sheet, f'{y}Q{q + 1}') in drop:
                    continue
                row = {**row, **tweak.get((sheet, f'{y}Q{q + 1}'), {})}
                rep[sheet].append(row)
            single = (CUM[q] - (CUM[q - 1] if q else 0)) * m
            off = (quarterly_off or {}).get(f'{y}Q{q + 1}', 0)
            qb = {**base, 'REPORT_TYPE': QTYPE[q]}
            qtr['profit'].append({**qb, 'OPERATE_INCOME': single + off, 'OPERATE_COST': single * 0.8,
                                  'NETPROFIT': single * 0.1, 'PARENT_NETPROFIT': single * 0.09})
            qtr['cashflow'].append({**qb, 'NETCASH_OPERATE': single * 0.15})
    return rep, qtr


def _fetcher(rep, qtr, calls=None):
    from finance_lab.sources.cn.quarters import QUARTERLY_FUNCS, REPORT_FUNCS
    inv = {f: ('rep', s) for s, f in REPORT_FUNCS.items()} | {f: ('qtr', s) for s, f in QUARTERLY_FUNCS.items()}

    def fetch(func, symbol):
        if calls is not None:
            calls.append(func)
        kind, sheet = inv[func]
        return deepcopy((rep if kind == 'rep' else qtr)[sheet])
    return fetch


def _annual_sample(extra_year_value=None):
    """与合成季报一致的年度样本（全年值 = 600 × 倍数）。"""
    lines = ['code,name,industry,year,sub_industry,revenue,cost_of_revenue,profit,parent_profit,operating_cash_flow,assets,total_liabilities']
    for y in YEARS:
        m = _mult(y) * 10**6
        rev = 600 * m if not (extra_year_value and y in extra_year_value) else extra_year_value[y]
        lines.append(f'{CODE},比亚迪,A股·汽车整车,{y},,{rev},{600 * m * 0.8},{600 * m * 0.1},{600 * m * 0.09},'
                     f'{600 * m * 0.15},{1000 * m + 3},{700 * m}')
    blob = ('\n'.join(lines) + '\n').encode()
    meta = {'market': 'cn', 'kind': 'akshare_em', 'currency': 'CNY', 'unit': '元',
            'members': [{'code': CODE, 'name': '比亚迪'}], 'title': '合成 A 股'}
    return blob, meta


def _build(tmp_path, *, rep=None, qtr=None, annual=None, refresh=False):
    if rep is None:
        rep, qtr = _em_rows()
    blob, meta = annual or _annual_sample()
    cache = VersionedCache(tmp_path / 'cache')
    out = build_cn_periods('cn_syn', years=YEARS, cache=cache, fetcher=_fetcher(rep, qtr), root=tmp_path / 'periods',
                           sample_loader=lambda s: (blob, None, meta), refresh=refresh)
    m2 = period_store.attach('cn_syn', blob, meta, root=tmp_path / 'periods')
    return out, blob, m2, Panel.from_blob(blob, m2)


def _run(panel, op, **args):
    rec = run_program({'steps': [{'id': 'R1', 'op': op, 'args': args}]}, panel)
    return rec, rec['results'][0]


def _pts(res):
    return {p['key']: (Fraction(p['value']['fraction']) if p['value'] else None, p.get('reason'))
            for p in res['output']['metrics'][0]['points']}


def _q(period_keys, basis='single', **kw):
    return {'frequency': 'quarter', 'basis': basis, 'range': {'type': 'list', 'periods': period_keys}, **kw}


# ---------------------------------------------------------------- B6-0 来源登记

def test_registry_counts_independent_sources_by_upstream():
    assert independent(['em_report', 'em_quarterly']) == 1
    assert independent(['em_report', 'sec_companyfacts']) == 2
    assert SOURCES['cninfo']['status'] == 'candidate'
    v = public_view('em_report')
    assert v['redistribution'] == 'restricted' and '只分享数值' in v['redistribution_zh']
    assert not any('key' in k.lower() or 'token' in k.lower() for k in v)
    with pytest.raises(KeyError):
        public_view('nope')


# ---------------------------------------------------------------- B6-1 版本化缓存

def test_versioned_cache_is_idempotent_keeps_old_versions_and_detects_tampering(tmp_path):
    c = VersionedCache(tmp_path)
    a = c.put('em_report', (SYM, 'profit'), [{'x': 1}])
    b = c.put('em_report', (SYM, 'profit'), [{'x': 1}])
    assert a['new'] and not b['new'] and len(c.index('em_report', (SYM, 'profit'))) == 1
    d = c.put('em_report', (SYM, 'profit'), [{'x': 2}])
    assert d['new'] and d['version'] == 2
    assert c.get('em_report', (SYM, 'profit'))[0] == [{'x': 2}]
    assert c.get('em_report', (SYM, 'profit'), a['sha256'])[0] == [{'x': 1}]  # 旧版本仍可读
    (tmp_path / 'em_report' / SYM / 'profit' / f'{d["sha256"]}.json').write_text('[{"x":3}]')
    with pytest.raises(ValueError, match='哈希'):
        c.get('em_report', (SYM, 'profit'))
    with pytest.raises(ValueError):
        c.put('em_report', ('../x',), [])


def test_fetch_failures_are_logged_and_never_touch_existing_versions(tmp_path):
    c = VersionedCache(tmp_path)
    log: list = []
    key = (SYM, 'profit')
    rows, e = fetch_versioned(c, 'em_report', key, lambda: [{'A': 1}], required={'A'}, log=log)
    assert e['status'] == 'ok' and e['new_version']
    tries = []

    def flaky():
        tries.append(1)
        raise SourceError('rate_limited', '限流')
    rows, e = fetch_versioned(c, 'em_report', key, flaky, refresh=True, retries=3, sleep=lambda s: None, log=log)
    assert e['status'] == 'temporary_failure' and len(tries) == 3 and rows is None
    rows, e = fetch_versioned(c, 'em_report', key, lambda: (_ for _ in ()).throw(SourceError('permission_denied', '凭证失效')),
                              refresh=True, log=log)
    assert e['status'] == 'permission_denied'
    rows, e = fetch_versioned(c, 'em_report', key, lambda: [{'B': 1}], required={'A'}, refresh=True, log=log)
    assert e['status'] == 'format_changed' and '缺少列：A' in e['detail']
    assert c.get('em_report', key)[0] == [{'A': 1}] and len(c.index('em_report', key)) == 1
    rows, e = fetch_versioned(c, 'em_report', key, lambda: [{'A': 1}], required={'A'}, refresh=True, log=log)
    assert e['status'] == 'ok' and not e['new_version']  # 重复获取不新增版本
    rows, e = fetch_versioned(c, 'em_report', (SYM, 'balance'), lambda: [], offline=True, log=log)
    assert e['status'] == 'offline_cache_miss'
    assert all(set(x) <= {'source', 'key', 'at', 'status', 'detail', 'sha256', 'version', 'new_version', 'from_cache',
                          'attempts'} for x in log)


def test_concurrent_refresh_and_leftover_temp_files_do_not_create_extra_versions(tmp_path):
    c = VersionedCache(tmp_path)
    key = (SYM, 'cashflow')
    d = tmp_path / 'em_report' / SYM / 'cashflow'
    d.mkdir(parents=True)
    (d / '.index.json.999.tmp').write_text('半个文件')  # 模拟中途崩溃留下的临时文件
    ts = [threading.Thread(target=c.put, args=('em_report', key, [{'v': 1}])) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    idx = c.index('em_report', key)
    assert len(idx) == 1 and idx[0]['seen'] == 8


# ---------------------------------------------------------------- B5-2 取数与缺口

def test_report_rows_become_disclosures_and_gaps_are_typed():
    rep, _ = _em_rows(tweak={('profit', '2022Q2'): {'OPERATE_INCOME': None},
                             ('profit', '2022Q3'): {'NOTICE_DATE': None},
                             ('balance', '2023Q1'): {'CURRENCY': 'USD'}})
    rep['cashflow'].append({**rep['cashflow'][5], 'NETCASH_OPERATE': 1})  # 同一报告期两条不同值
    facts, gaps = report_disclosures(SYM, rep, YEARS)
    st = {(g['field'], g['fiscal_year'], g['quarter']): g['state'] for g in gaps}
    assert st[('revenue', 2022, 2)] == 'not_disclosed'  # 不用营业总收入替代
    assert st[('revenue', 2022, 3)] == 'date_unknown' and st[('profit', 2022, 3)] == 'date_unknown'
    assert st[('assets', 2023, 1)] == 'currency_mismatch'
    assert st[('operating_cash_flow', 2022, 2)] == 'conflict'
    got = {(f.field, f.period.fiscal_year, f.period.fiscal_quarter or 4) for f in facts}
    assert ('revenue', 2022, 2) not in got and ('cost_of_revenue', 2022, 2) in got
    f = next(x for x in facts if x.field == 'revenue' and x.period.fiscal_year == 2021 and x.period.fiscal_quarter == 2)
    assert (f.period.period_type, f.period.period_start, f.tag, f.currency, f.filed_at, f.revision_id) == \
        ('YTD', '2021-01-01', 'OPERATE_INCOME', 'CNY', '2021-08-28', 'em@2022-10-30')
    a = next(x for x in facts if x.field == 'assets' and x.period.fiscal_year == 2021 and x.period.fiscal_quarter == 2)
    assert a.kind == 'instant' and a.period.period_start is None and a.period.period_type == 'Q'
    bad = deepcopy(rep)
    bad['profit'][0]['SECUCODE'] = '000625.SZ'
    with pytest.raises(SourceError, match='其他证券'):
        report_disclosures(SYM, bad, YEARS)


# ---------------------------------------------------------------- B5-3 手算与通用操作

def test_cn_singles_ttm_and_net_margin_match_hand_calculation(tmp_path):
    out, blob, meta, panel = _build(tmp_path)
    assert out['blocked'] == {} and 'quarter_v2' in meta
    _, r = _run(panel, 'series', company=CODE, metrics=['revenue'], period=_q(['2023Q1', '2023Q2', '2023Q3', '2023Q4']))
    m = _mult(2023) * 10**6
    assert [v for v, _ in _pts(r).values()] == [100 * m, 130 * m, 160 * m, 210 * m]
    _, r = _run(panel, 'series', company=CODE, metrics=['net_margin'], period=_q(['2024Q2'], 'ttm'))
    # 滚动四季净利率 = 四季利润合计 ÷ 四季收入合计（不是四季净利率平均）
    assert _pts(r)['2024Q2'][0] == Fraction(10)
    _, r = _run(panel, 'series', company=CODE, metrics=['revenue'], period=_q(['2024Q2'], 'ttm'),
                transform={'type': 'growth_rate', 'comparison': 'yoy'})
    cur = (160 + 210) * _mult(2023) + (100 + 130) * _mult(2024)
    base = (160 + 210) * _mult(2022) + (100 + 130) * _mult(2023)
    assert _pts(r)['2024Q2'][0] == Fraction(100 * (cur - base), base)
    _, r = _run(panel, 'series', company=CODE, metrics=['assets'],
                period={'frequency': 'quarter', 'range': {'type': 'list', 'periods': ['2023Q2', '2023Q4']}})
    assert [v for v, _ in _pts(r).values()] == [1000 * m + 1, 1000 * m + 3]  # 余额不做差分
    with pytest.raises(Exception) as ei:
        _run(panel, 'series', company=CODE, metrics=['revenue', 'assets'], period=_q(['2023Q1']))
    assert 'mixed_kinds' in str(ei.value) or '流量' in str(ei.value)


def test_dropping_one_cumulative_only_blanks_dependent_windows(tmp_path):
    rep, qtr = _em_rows(drop={('profit', '2023Q2')})
    _, _, _, panel = _build(tmp_path, rep=rep, qtr=qtr)
    keys = [f'{y}Q{q}' for y in (2023, 2024) for q in range(1, 5)]
    _, r = _run(panel, 'series', company=CODE, metrics=['revenue'], period=_q(keys))
    miss = {k for k, (v, _) in _pts(r).items() if v is None}
    assert miss == {'2023Q2', '2023Q3'}
    _, r = _run(panel, 'series', company=CODE, metrics=['revenue'], period=_q(keys, 'ttm'))
    miss = {k for k, (v, _) in _pts(r).items() if v is None}
    assert miss == {'2023Q2', '2023Q3', '2023Q4', '2024Q1', '2024Q2'}
    _, r = _run(panel, 'series', company=CODE, metrics=['operating_cash_flow'], period=_q(['2023Q2']))
    assert _pts(r)['2023Q2'][0] is not None  # 其他报表的字段不受影响


def test_as_of_does_not_use_em_values_whose_original_cannot_be_reconstructed(tmp_path):
    _, blob, meta, panel = _build(tmp_path)
    latest1 = {'type': 'latest', 'count': 1}
    for cut in ('2024-10-27', '2024-10-28'):
        _, r = _run(panel, 'series', company=CODE, metrics=['revenue'],
                    period={'frequency': 'quarter', 'basis': 'single', 'range': latest1, 'as_of': cut})
        assert list(_pts(r)) == ['2022Q4']
        assert _pts(r)['2022Q4'][0] is not None
        assert 'version_note' not in r['output']
    _, r = _run(panel, 'series', company=CODE, metrics=['revenue'],
                period={'frequency': 'quarter', 'basis': 'single', 'range': latest1, 'as_of': '2026-01-01'})
    assert list(_pts(r)) == ['2024Q4'] and 'version_note' not in r['output']


def test_four_period_ops_run_on_cn_and_replay(tmp_path):
    _, blob, meta, panel = _build(tmp_path)
    Q = {'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': 4}}
    steps = [{'id': 'R1', 'op': 'series', 'args': {'company': CODE, 'metrics': ['revenue'], 'period': Q}},
             {'id': 'R2', 'op': 'series', 'args': {'company': CODE, 'metrics': ['gross_margin_pct'], 'period': Q}},
             {'id': 'R3', 'op': 'trend', 'args': {'company': CODE, 'metric': 'revenue', 'period': Q}},
             {'id': 'R4', 'op': 'cross_section', 'args': {'metric': 'revenue', 'target': CODE,
                                                          'period': {**Q, 'range': {'type': 'list', 'periods': ['2024Q4']}}}}]
    rec = run_program({'steps': steps}, panel)
    assert [r['op'] for r in rec['results']] == ['series', 'series', 'trend', 'cross_section']
    assert {p['value']['value'] for p in rec['results'][1]['output']['metrics'][0]['points']} == {20.0}
    assert rec['results'][0]['output']['keys'] == ['2024Q1', '2024Q2', '2024Q3', '2024Q4']
    assert rec['results'][3]['output']['n'] == 1
    assert replay_program(rec, blob, meta)['ok']
    # 篡改冻结输入（单位、财季、主体、公告日）：复算能发现
    for path, val in (('currency', 'USD'), ('period.fiscal_quarter', 3), ('period.company_id', 'CN:SZ000001'),
                      ('filed_at', '2030-01-01'), ('value', '1')):
        bad = deepcopy(meta)
        row = next(x for x in bad['quarter_v2']['companies'][CODE]['2024'] if x['field'] == 'revenue'
                   and x['period']['fiscal_quarter'] == 2)
        tgt, key = (row['period'], path.split('.')[1]) if '.' in path else (row, path)
        tgt[key] = val
        try:
            rep = replay_program(rec, blob, bad)
            assert not rep['ok'], path
        except (ValueError, KeyError):
            pass


# ---------------------------------------------------------------- B6-2 对账与冲突隔离

def test_reconciliation_blocks_conflicts_and_tolerates_cents(tmp_path):
    rep, qtr = _em_rows(quarterly_off={'2023Q2': 5_000_000, '2023Q3': 0.01})
    out, _, _, panel = _build(tmp_path, rep=rep, qtr=qtr)
    assert set(out['blocked'][CODE]) == {'2023Q2:revenue'}
    assert out['reconciliation'][CODE].get('rounding') and out['reconciliation'][CODE].get('conflict')
    _, r = _run(panel, 'series', company=CODE, metrics=['revenue'], period=_q(['2023Q2', '2023Q3']))
    p = _pts(r)
    assert p['2023Q2'][0] is None and '来源之间存在冲突' in p['2023Q2'][1]
    assert p['2023Q3'][0] is not None
    recon = json.loads((period_store.current_version('cn_syn', tmp_path / 'periods') / 'reconciliation.json').read_text())
    assert recon[CODE]['independent_sources'] == 1 and '不算独立核实' in recon[CODE]['note']


def test_annual_mismatch_with_yearly_sample_is_blocked(tmp_path):
    out, *_ = _build(tmp_path, annual=_annual_sample({2022: 1}))
    assert '2022Q4:revenue' in out['blocked'][CODE]


# ---------------------------------------------------------------- B5-1 清单挂载、发布与回滚

def test_manifest_binding_failures_stop_quarters_but_keep_annual(tmp_path):
    out, blob, meta, _ = _build(tmp_path)
    root = tmp_path / 'periods'
    vdir = period_store.current_version('cn_syn', root)
    _, meta0 = _annual_sample()
    other = blob.replace(b'2024,,', b'2024,,1', 1)
    m = period_store.attach('cn_syn', other, meta0, root=root)
    assert 'quarter_v2' not in m and '年度样本' in m['quarter_status']['reason']
    assert Panel.from_blob(other, m).quarter_data == {}
    m = period_store.attach('cn_syn', blob, {**meta0, 'members': [{'code': '000001'}]}, root=root)
    assert '以外的公司' in m['quarter_status']['reason']
    d = vdir / 'disclosures.json'
    d.write_text(d.read_text().replace('"CNY"', '"USD"', 1))
    period_store._load.cache_clear()
    m = period_store.attach('cn_syn', blob, meta0, root=root)
    assert '哈希' in m['quarter_status']['reason']
    p = Panel.from_blob(blob, m)
    assert p.raw(CODE, 'revenue', 2023) is not None  # 年度照常


def test_publish_is_idempotent_and_rollback_keeps_old_research_replayable(tmp_path):
    out1, blob, meta1, panel1 = _build(tmp_path)
    again, *_ = _build(tmp_path)
    assert again['version'] == out1['version']
    assert period_store.versions('cn_syn', tmp_path / 'periods') == [out1['version']]
    rec = run_program({'steps': [{'id': 'R1', 'op': 'series', 'args': {
        'company': CODE, 'metrics': ['revenue'], 'period': _q(['2023Q2'])}}]}, panel1)
    rep, qtr = _em_rows(tweak={('profit', '2023Q2'): {'OPERATE_INCOME': 999 * 10**6}},
                        quarterly_off={'2023Q2': 0})
    out2, _, meta2, panel2 = _build(tmp_path, rep=rep, qtr=qtr, refresh=True)
    assert out2['version'] != out1['version']
    assert len(period_store.versions('cn_syn', tmp_path / 'periods')) == 2
    # 新研究读新版；旧研究按自己冻结的快照复算
    assert replay_program(rec, blob, meta1)['ok']
    assert not replay_program(rec, blob, meta2)['ok']
    period_store.switch('cn_syn', out1['version'], root=tmp_path / 'periods')  # 回滚只改指向
    m = period_store.attach('cn_syn', blob, _annual_sample()[1], root=tmp_path / 'periods')
    assert m['quarter_v2']['companies'] == meta1['quarter_v2']['companies']
    cache = VersionedCache(tmp_path / 'cache')
    assert len(cache.index('em_report', (SYM, 'profit'))) == 2


def test_us_pilot_migrated_to_manifest_and_plain_annual_samples_untouched():
    """B7-0：旧试点迁成期间版本后，挂载的披露记录与原试点逐条相同；无清单的样本不挂季度数据。"""
    b, _, m = load_sample('us_sic3711')
    attached = period_store.attach('us_sic3711', b, m)
    assert attached['quarter_v2']['companies'] == attach_pilot('us_sic3711', b, m)['quarter_v1']
    assert attached['quarter_v2']['entities']['TSLA'] == {'company_id': 'SEC:0001318605', 'symbol': 'TSLA'}
    assert attached['quarter_v2']['manifest']['coverage']['companies']['TSLA']['fields']['revenue']['single_computable'] == 16
    b2, _, m2 = load_sample('us_sic5812')
    assert period_store.attach('us_sic5812', b2, m2) == m2


# ---------------------------------------------------------------- 真实样本（已发布的六家车企）

@pytest.fixture(scope='module')
def cn():
    b, _, m = load_sample('cn_1858ffc4')
    m = period_store.attach('cn_1858ffc4', b, m)
    if 'quarter_v2' not in m:
        pytest.skip('未发布 A 股期间数据')
    return b, m, Panel.from_blob(b, m)


def test_real_byd_single_quarter_is_half_year_minus_first_quarter(cn):
    b, m, panel = cn
    rows = {(r['field'], r['period']['period_end']): int(Fraction(r['value']))
            for r in m['quarter_v2']['companies'][CODE]['2025']}
    _, r = _run(panel, 'series', company=CODE, metrics=['revenue'], period=_q(['2025Q2']))
    assert _pts(r)['2025Q2'][0] == rows[('revenue', '2025-06-30')] - rows[('revenue', '2025-03-31')] == 200920500000
    _, r = _run(panel, 'series', company=CODE, metrics=['parent_profit'], period=_q(['2025Q2']))
    assert _pts(r)['2025Q2'][0] is not None


def test_real_coverage_reconciles_and_calendar_skips_unpublished_quarters(cn):
    b, m, panel = cn
    man = m['quarter_v2']['manifest']
    assert man['currency'] == 'CNY' and man['market'] == 'cn' and m['quarter_v2']['blocked'] == {}
    vdir = period_store.current_version('cn_1858ffc4')
    recon = json.loads((vdir / 'reconciliation.json').read_text())
    assert all(not r['summary'].get('conflict') for r in recon.values())
    assert all(any(c['kind'] == 'four_quarters' for c in r['checks']) for r in recon.values())
    _, r = _run(panel, 'company_compare', companies=['002594', '000625'], metrics=['revenue'],
                period={'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': 8}},
                transform={'type': 'growth_rate', 'comparison': 'yoy'})
    keys = r['output']['keys']
    have = {f'{y}Q{(x["period"]["fiscal_quarter"] or 4)}' for y, rows in m['quarter_v2']['companies'][CODE].items()
            for x in rows}
    assert len(keys) == 8 and set(keys) <= have


def test_real_as_of_on_notice_day_and_day_before(cn):
    b, m, panel = cn
    notice = next(r['filed_at'] for r in m['quarter_v2']['companies'][CODE]['2025']
                  if r['field'] == 'revenue' and r['period']['fiscal_quarter'] == 3)
    from datetime import date, timedelta
    before = (date.fromisoformat(notice) - timedelta(days=1)).isoformat()
    got = {}
    for cut in (before, notice):
        _, r = _run(panel, 'series', company=CODE, metrics=['revenue'],
                    period={'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': 1},
                            'as_of': cut})
        got[cut] = list(_pts(r))[0]
    assert got[before] == '2025Q2' and got[notice] == '2025Q3'


# ---------------------------------------------------------------- 写作核对

def test_stability_claims_need_a_registered_method():
    assert stability_claim_errors('比亚迪的单季营收同比增速更稳定')
    assert stability_claim_errors('长安汽车波动更大')
    assert not stability_claim_errors('现有结果无法判断谁更稳定，只能列出逐期增速')
    assert stability_claim_errors('长安汽车的增速较为平稳')
    assert not stability_claim_errors('青松电子的毛利率每年都好于同行中位数，优势比较稳定。')


def test_missing_values_are_citable_only_as_missing(cn):
    b, m, panel = cn
    rec, r = _run(panel, 'company_compare', companies=['002594', '601127'], metrics=['revenue'],
                  period={'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'list', 'periods': ['2019Q1']}},
                  transform={'type': 'growth_rate', 'comparison': 'yoy'})
    cat = build_catalog(rec['results'])
    gaps = [k for k, v in cat.items() if v['kind'] == 'missing']
    assert gaps
    e = cat[gaps[0]]
    nm = e['names'][0]
    ok = verify_fact({'text': f'{nm} 2019 年第一季度单季营业收入同比增速无法计算，原因是缺少上年同期数据。', 'refs': [gaps[0]]},
                     cat, rec['results'], [nm])
    assert ok['ok'], ok['errors']
    bad = verify_fact({'text': f'{nm} 2019 年第一季度单季营业收入同比增速为 5%。', 'refs': [gaps[0]]},
                      cat, rec['results'], [nm])
    assert not bad['ok']
    bad2 = verify_fact({'text': f'{nm} 2019 年第一季度单季营业收入同比增速下滑。', 'refs': [gaps[0]]},
                       cat, rec['results'], [nm])
    assert not bad2['ok']


def test_quarter_range_listing_is_checked_in_order(cn):
    b, m, panel = cn
    rec, r = _run(panel, 'company_compare', companies=['002594', '000625'], metrics=['revenue'],
                  period={'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': 8}},
                  transform={'type': 'growth_rate', 'comparison': 'yoy'})
    cat = build_catalog(rec['results'])
    o = r['output']
    refs = [f'R1:metrics[0].by_period[{j}].rows[{k}].value' for j, e in enumerate(o['metrics'][0]['by_period'])
            for k, x in enumerate(e['rows']) if x['code'] == CODE]
    vals = [cat[x]['display'] for x in refs]
    first, last = o['metrics'][0]['by_period'][0]['label'], o['metrics'][0]['by_period'][-1]['label']
    t = f'比亚迪 {first}至{last}单季营业收入同比增速依次为 {"、".join(vals)}。'
    assert verify_fact({'text': t, 'refs': refs}, cat, rec['results'], ['比亚迪', '长安汽车'])['ok']
    sw = vals[:]
    sw[1], sw[2] = sw[2], sw[1]
    t2 = f'比亚迪 {first}至{last}单季营业收入同比增速依次为 {"、".join(sw)}。'
    assert not verify_fact({'text': t2, 'refs': refs}, cat, rec['results'], ['比亚迪', '长安汽车'])['ok']


def test_unreconstructable_updates_are_missing_and_citable(cn):
    b, m, panel = cn
    rec, r = _run(panel, 'company_compare', companies=['002594', '000625'], metrics=['revenue'],
                  period={'frequency': 'quarter', 'basis': 'ttm', 'range': {'type': 'latest', 'count': 2},
                          'as_of': '2024-10-31'}, transform={'type': 'growth_rate', 'comparison': 'yoy'})
    assert 'version_note' not in r['output']
    cat = build_catalog(rec['results'])
    gaps = [k for k, v in cat.items() if v['kind'] == 'missing']
    assert gaps
    e = cat[gaps[0]]
    assert '无法确认当时原值' in e['reason']
    t = f'{e["names"][0]} {e["label"].split(" ", 1)[1]}无法计算，原因是无法确认当时原值。'
    verified = verify_fact({'text': t, 'refs': [gaps[0]]}, cat, rec['results'], [e['names'][0]])
    assert verified['ok'], (t, e, verified['errors'])
    bad = f'{e["names"][0]} {e["label"].split(" ", 1)[1]}为 5%。'
    assert not verify_fact({'text': bad, 'refs': [gaps[0]]}, cat, rec['results'], [e['names'][0]])['ok']
    from finance_lab.conclusion import wording_hits, DISALLOWED_INTERP
    assert wording_hits('结果里只有增速，没有营业收入绝对额', DISALLOWED_INTERP) == []
    assert wording_hits('比亚迪绝对领先', DISALLOWED_INTERP) == ['绝对']


def test_missing_reason_with_cutoff_date_and_base_year_can_be_quoted(cn):
    b, m, panel = cn
    rec, r = _run(panel, 'company_compare', companies=['002594', '000625'], metrics=['revenue'],
                  period={'frequency': 'annual', 'range': {'type': 'list', 'periods': ['2021', '2024']},
                          'as_of': '2024-10-31'}, transform={'type': 'growth_rate', 'comparison': 'yoy'})
    cat = build_catalog(rec['results'])
    gaps = {k: v for k, v in cat.items() if v['kind'] == 'missing'}
    by_year = {}
    for k, v in gaps.items():
        by_year.setdefault(v['periods'][0], []).append((k, v))
    for lab, items in by_year.items():
        refs = [k for k, _ in items]
        t = '；'.join(f'{v["names"][0]} {v["label"].split(" ", 1)[1]}无法计算（{v["reason"]}）' for _, v in items) + '。'
        res = verify_fact({'text': t, 'refs': refs}, cat, rec['results'], ['比亚迪', '长安汽车'])
        assert res['ok'], (t, res['errors'])
