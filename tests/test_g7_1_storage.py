# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G7-1：批量写入与建表检查缓存不改变结果。"""
import json
import shutil

import duckdb
import pytest

from finance_lab import storage
from finance_lab.samples import load_sample
from finance_lab.storage import apply_crosscheck_verification, import_snapshot, init_db

LEDGER = 'docs/annual_crosscheck.json'


@pytest.fixture(scope='module')
def base(tmp_path_factory):
    path = tmp_path_factory.mktemp('g71') / 'base.duckdb'
    blob, _, meta = load_sample('c15')
    return path, import_snapshot(path, blob, meta, sample_key='c15')['snapshot_id']


@pytest.fixture
def db(base, tmp_path):
    path = tmp_path / 'x.duckdb'
    shutil.copy2(base[0], path)
    return path, base[1]


def query(path, sql, params=()):
    with duckdb.connect(str(path)) as con:
        return con.execute(sql, list(params)).fetchall()


def test_repeated_verification_keeps_last_entry(db):
    """同一批里重复的条目以最后一次为准；换批重写同一依据不留旧行。"""
    path, sid = db
    item = json.loads((storage.ROOT / LEDGER).read_text(encoding='utf-8'))['fields'][0]
    where = 'SELECT matched FROM field_verifications WHERE snapshot_id = ? AND basis = ?'
    out = apply_crosscheck_verification(path, sid, {'fields': [item, {**item, 'match': False}]}, basis='t')
    assert (out['matched'], out['mismatched']) == (1, 1)
    assert query(path, where, [sid, 't']) == [(False,)]
    conflicts = "SELECT count(*) FROM field_sources WHERE snapshot_id = ? AND verify_status = 'mismatch'"
    assert query(path, conflicts, [sid]) == [(1,)]
    apply_crosscheck_verification(path, sid, {'fields': [item]}, basis='t')
    assert query(path, where, [sid, 't']) == [(True,)]
    assert query(path, conflicts, [sid]) == [(0,)]


def test_failed_import_leaves_nothing(tmp_path):
    path = tmp_path / 'x.duckdb'
    blob, _, meta = load_sample('c15')
    with pytest.raises(RuntimeError):
        import_snapshot(path, blob, meta, sample_key='c15', _fail_after_staging=True)
    for table in ('snapshots', 'financial_periods', 'financial_values', 'field_sources', 'metrics'):
        assert query(path, f'SELECT count(*) FROM {table}') == [(0,)], table


def test_unchanged_file_is_checked_once(db, monkeypatch):
    path, _ = db
    init_db(path)
    opened = []
    real = storage._connect
    monkeypatch.setattr(storage, '_connect', lambda *a, **k: opened.append(1) or real(*a, **k))
    init_db(path)
    assert not opened


@pytest.mark.parametrize('change', ['edited', 'deleted', 'replaced'])
def test_changed_file_is_checked_again(db, tmp_path, change):
    """外部改动、删除或替换库文件后，仍会补建表和回填指标。"""
    path, sid = db
    count = 'SELECT count(*) FROM metrics WHERE snapshot_id = ?'
    init_db(path)
    full = query(path, count, [sid])
    init_db(path)
    if change == 'edited':
        query(path, 'DELETE FROM metrics')
    elif change == 'deleted':
        path.unlink()
    else:
        other = tmp_path / 'other.duckdb'
        with duckdb.connect(str(other)) as con:
            con.execute('CREATE TABLE unrelated (x INT)')
        other.replace(path)
    init_db(path)
    assert query(path, count, [sid]) == (full if change == 'edited' else [(0,)])
