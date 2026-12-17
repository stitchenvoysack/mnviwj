# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import builtins
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest

from finance_lab.dataset_reader import read_rows
from finance_lab.ops import Panel
from finance_lab.query import _load_panel_from_snapshot
from finance_lab.storage import import_snapshot, init_db
from finance_lab.tasks import get_task

CSV = '''code,name,industry,year,ar,revenue,assets,profit
SH600519,甲,制造业,2022,100,1000,1000,100
SH600519,甲,制造业,2023,130,1100,1100,120
SH600519,甲,制造业,2024,140,1200,1200,110
SZ000002,乙,制造业,2022,100,1000,1000,80
SZ000002,乙,制造业,2023,105,1100,1100,
SZ000002,乙,制造业,2024,110,1200,1200,140
003,丙,其他,2022,100,1000,1000,100
003,丙,其他,2023,105,1100,1100,100
003,丙,其他,2024,110,1200,1200,120
'''
META = {'kind': 'manual', 'source': 'G6-4C 输入对照', 'as_of': '2026-12-22', 'unit': '元',
        'scope': '合并', 'industry_version': '测试行业', 'columns': {
            'ar': '应收账款', 'revenue': '营业收入', 'assets': '总资产', 'profit': '净利润'}}


def test_csv_snapshot_and_ops_panel_share_company_year_inputs(tmp_path):
    from finance_lab.compat.task_executor import load_panel_from_blob

    blob = CSV.encode()
    data = read_rows(blob)
    assert list(data.rows) == ['600519', '000002', '003']
    assert data.rows['000002'][2023][2]['profit'] is None
    excluded = {}
    sha_csv, csv_selected = load_panel_from_blob(blob, 2023, '制造业', [2022, 2023, 2024], pre_excluded=excluded)
    db = tmp_path / 'inputs.duckdb'
    sid = import_snapshot(db, blob, META, sample_key=None, owner_session='s')['snapshot_id']
    db_excluded = {}
    sha_db, db_selected = _load_panel_from_snapshot(db, sid, 2023, '制造业', [2022, 2023, 2024], 's',
                                                    pre_excluded=db_excluded)
    panel = Panel.from_blob(blob, META)
    panel_selected = [(code, panel.name(code), panel.year_map(code)) for code in panel.members(2023, '制造业')]
    assert sha_csv == sha_db == panel.dataset_sha256
    assert csv_selected == db_selected == panel_selected
    assert [row[0] for row in csv_selected] == ['000002', '600519']
    assert excluded == db_excluded == {'003': '基准年行业为 其他，与所选 制造业 不符'}
    assert csv_selected[0][2][2023]['profit'] is None
    assert panel.metric('000002', 'net_margin', 2023) == (None, '缺当年营收或净利润')
    assert panel.metric('600519', 'net_margin', 2023)[0] == Fraction(120 * 100, 1100)
    assert load_panel_from_blob(blob, 2023, '不存在', [2023])[1] == []
    _, forward_only = _load_panel_from_snapshot(db, sid, 2023, '制造业', [2024], 's')
    assert [row[0] for row in forward_only] == ['000002', '600519']
    assert all(list(row[2]) == [2024] for row in forward_only)


def test_invalid_or_duplicate_normalized_input_is_rejected():
    with pytest.raises(ValueError, match='不是数字'):
        read_rows(CSV.replace('130,1100', 'NA,1100', 1).encode())
    duplicate = CSV + '600519,甲,制造业,2023,130,1100,1100,120\n'
    with pytest.raises(ValueError, match='重复公司年度'):
        read_rows(duplicate.encode())


def test_historical_csv_recompute_uses_shared_primitives_without_legacy_executor():
    plan = {'task': 'compare', 'year': 2023, 'industry': '制造业',
            'group_by': {'metric': 'ar_minus_revenue_growth_pp', 'op': 'gt', 'threshold_pp': 0},
            'outcome': {'metric': 'roa', 'horizon': 1, 'event': 'decrease'}, 'summary': 'event_rate'}
    plugin = get_task('compare')
    original = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == 'finance_lab.compat.task_executor' or name.endswith('.compat.task_executor'):
            raise ImportError('legacy executor blocked')
        return original(name, *args, **kwargs)

    builtins.__import__ = blocked
    try:
        result = plugin.recompute_from_csv(CSV.encode(), plan, exclude_codes={'600519'})
    finally:
        builtins.__import__ = original
    assert result['excluded']['600519'] == '已按指定条件移除'
    assert result['excluded']['003'].startswith('基准年行业为 其他')
    assert len(result['groups']) == 2 and result['groups'][0]['n'] == result['groups'][1]['n'] == 0


def test_declared_amount_unit_is_normalized_once_across_csv_snapshot_and_ops(tmp_path):
    from finance_lab.query import _load_panel_from_snapshot

    root = Path(__file__).resolve().parent / 'fixtures' / 'g6_4c'
    blob = (root / 'panel.csv').read_bytes()
    original = json.loads((root / 'panel.json').read_text())
    normalized = {**original, 'input_normalization': 'exact-amount-v1'}
    legacy = read_rows(blob, original)
    current = read_rows(blob, normalized)
    assert legacy.rows['001'][2024][2]['revenue'] == 1200
    assert current.rows['001'][2024][2]['revenue'] == 12_000_000
    assert current.normalization_version == 'exact-amount-v1'
    assert current.source_unit == '万元' and current.unit_multiplier == '10000'
    db = tmp_path / 'units.duckdb'
    sid = import_snapshot(db, blob, original, sample_key=None, owner_session='s')['snapshot_id']
    _, selected = _load_panel_from_snapshot(db, sid, 2024, '制造业', [2024], 's')
    assert selected[0][2][2024]['revenue'] == 12_000_000
    ops_panel = Panel.from_blob(blob, normalized)
    assert ops_panel.raw('001', 'revenue', 2024) == 12_000_000
    # 已换算的规范化输入不会再次乘倍率。
    twice = read_rows((root / 'panel.csv').read_bytes(), normalized)
    assert twice.rows['001'][2024][2]['revenue'] == current.rows['001'][2024][2]['revenue']


DECIMAL_CSV = '''code,name,industry,year,ar,revenue,assets,profit
001,甲,制造业,2024,100,1200.123,1000,12
002,乙,制造业,2024,100,1200.124,1000,12
'''
DECIMAL_META = {'kind': 'manual', 'source': '小数精度对照', 'as_of': '2026-12-22', 'unit': '元',
                'scope': '合并', 'industry_version': '测试行业', 'input_normalization': 'exact-amount-v1',
                'columns': {'ar': '应收账款', 'revenue': '营业收入', 'assets': '总资产', 'profit': '净利润'}}


def test_decimal_precision_preserves_ranking_and_threshold_boundaries(tmp_path):
    from finance_lab.ops import run_program

    db = tmp_path / 'decimal.duckdb'
    sid = import_snapshot(db, DECIMAL_CSV.encode(), DECIMAL_META, sample_key=None, owner_session='s')['snapshot_id']
    _, selected = _load_panel_from_snapshot(db, sid, 2024, '制造业', [2024], 's')
    values = {code: ymap[2024]['revenue'] for code, _, ymap in selected}
    assert values == {'001': Fraction('1200.123'), '002': Fraction('1200.124')}
    panel = Panel.from_blob(DECIMAL_CSV.encode(), DECIMAL_META)
    record = run_program({'steps': [{'id': 'R1', 'op': 'cross_section', 'args': {
        'metric': 'revenue', 'year': 2024, 'order': 'desc'}}]}, panel)
    members = record['results'][0]['output']['members']
    assert {m['code']: m['rank'] for m in members} == {'001': 2, '002': 1}
    assert all(m['tie_count'] == 1 for m in members)
    peer = get_task('peer_compare').recompute_from_csv(DECIMAL_CSV.encode(), {
        'task': 'peer_compare', 'year': 2024, 'industry': '制造业', 'company_code': '001',
        'metric': 'revenue', 'order': 'desc'}, exclude_codes=set(), metadata=DECIMAL_META)
    assert {r['code']: r['rank'] for r in peer['records']} == {'001': 2, '002': 1}
    screen = get_task('screen').recompute_from_csv(DECIMAL_CSV.encode(), {
        'task': 'screen', 'year': 2024, 'industry': '制造业',
        'conditions': [{'metric': 'revenue', 'op': 'gt', 'threshold': 1200.123}]},
        exclude_codes=set(), metadata=DECIMAL_META)
    assert [r['code'] for r in screen['records'] if r['observed']] == ['002']


def test_legacy_bundle_without_normalization_marker_keeps_original_replay():
    from finance_lab.replay import verify_bundle
    fixture = Path(__file__).resolve().parent / 'fixtures' / 'g6_legacy_agent' / 'legacy_full_report.zip'
    assert verify_bundle(fixture)['ok'] is True


def test_existing_decimal_database_migrates_once_and_preserves_old_values(tmp_path):
    from finance_lab.storage import _connect

    db = tmp_path / 'old.duckdb'
    with _connect(db) as con:
        con.execute('''CREATE TABLE financial_values(snapshot_id VARCHAR, company_id VARCHAR, year INT,
                       field VARCHAR, amount DECIMAL(24,2), value_state VARCHAR, PRIMARY KEY(snapshot_id, company_id, year, field))''')
        con.execute("INSERT INTO financial_values VALUES ('old', '001', 2024, 'revenue', 1200.12, 'reported')")
    init_db(db)
    init_db(db)
    with _connect(db, read_only=True) as con:
        kind = con.execute("SELECT data_type FROM information_schema.columns WHERE table_name='financial_values' AND column_name='amount'").fetchone()[0]
        assert kind == 'VARCHAR'
        assert con.execute("SELECT CAST(amount AS VARCHAR), value_state FROM financial_values WHERE snapshot_id='old'").fetchone() == ('1200.12', 'reported')
        assert con.execute("SELECT count(*) FROM schema_migrations WHERE name='financial_values_amount_text_v1'").fetchone()[0] == 1
    sid = import_snapshot(db, DECIMAL_CSV.encode(), DECIMAL_META, sample_key=None, owner_session='s')['snapshot_id']
    _, selected = _load_panel_from_snapshot(db, sid, 2024, '制造业', [2024], 's')
    assert {code: ymap[2024]['revenue'] for code, _, ymap in selected} == {
        '001': Fraction('1200.123'), '002': Fraction('1200.124')}


def test_all_missing_values_initialize_normalization_without_runtime_error():
    blob = 'code,name,industry,year,ar,revenue,assets,profit\n001,甲,制造业,2024,,,,\n'.encode()
    data = read_rows(blob, {'input_normalization': 'exact-amount-v1', 'unit': '万元'})
    assert data.rows['001'][2024][2] == {'ar': None, 'revenue': None, 'assets': None, 'profit': None}
    assert data.unit_multiplier == '10000'


def test_single_result_cli_passes_explicit_metadata_for_current_and_legacy_results(tmp_path):
    root = Path(__file__).resolve().parent / 'fixtures' / 'g6_4c'
    blob = (root / 'panel.csv').read_bytes()
    legacy_meta = json.loads((root / 'panel.json').read_text())
    current_meta = {**legacy_meta, 'input_normalization': 'exact-amount-v1'}
    plan = {'task': 'peer_compare', 'year': 2024, 'industry': '制造业', 'company_code': '001',
            'metric': 'revenue', 'order': 'desc'}
    plugin = get_task('peer_compare')
    current = tmp_path / 'current.json'
    legacy = tmp_path / 'legacy.json'
    current.write_text(json.dumps(plugin.recompute_from_csv(blob, plan, exclude_codes=set(), metadata=current_meta)))
    legacy.write_text(json.dumps(plugin.recompute_from_csv(blob, plan, exclude_codes=set(), metadata=legacy_meta)))
    current_meta_path = tmp_path / 'current_meta.json'
    legacy_meta_path = tmp_path / 'legacy_meta.json'
    current_meta_path.write_text(json.dumps(current_meta))
    legacy_meta_path.write_text(json.dumps(legacy_meta))
    csv_path = root / 'panel.csv'

    def run(target, meta=None):
        command = [sys.executable, '-m', 'finance_lab.replay', str(target), '--csv', str(csv_path)]
        if meta is not None:
            command += ['--meta', str(meta)]
        return subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)

    assert run(current, current_meta_path).returncode == 0
    assert run(legacy, legacy_meta_path).returncode == 0
    assert run(current).returncode != 0
    assert run(current, legacy_meta_path).returncode != 0
