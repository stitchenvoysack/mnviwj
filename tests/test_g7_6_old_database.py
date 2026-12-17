# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G7-6：首版数据库的升级（B-46）与旧研究补进目录（B-47）。"""
from __future__ import annotations

import shutil

import duckdb
import pytest
from fastapi.testclient import TestClient

from finance_lab import question_log as log
from finance_lab import research_migration as migration
from finance_lab.api import SESSION_COOKIE_NAME, create_app
from finance_lab.research_directory import ResearchDirectory
from finance_lab.research_store import ResearchStore
from finance_lab.storage import has_current_schema, init_db, run_from_snapshot
from tests.test_b1_fields_and_metrics import _build_legacy_b0_db
from tests.test_g6_directory import _original_digests, _quick, _research


def _first_layout(path):
    """2026-12-13 上午的首版结构：财务表没有名称和行业，快照表没有分类标准。"""
    ids = _build_legacy_b0_db(path)
    with duckdb.connect(str(path)) as con:
        con.execute('DROP VIEW metrics')
        for name in ('display_name', 'industry_name', 'industry_standard', 'industry_version'):
            con.execute(f'ALTER TABLE financials DROP COLUMN {name}')
        con.execute('CREATE TABLE s2 AS SELECT * EXCLUDE (industry_standard) FROM snapshots')
        con.execute('DROP TABLE snapshots')
        con.execute('ALTER TABLE s2 RENAME TO snapshots')
    return ids


def test_first_layout_upgrades_with_names_and_same_results(tmp_path):
    db = tmp_path / 'first.duckdb'
    ids = _first_layout(db)
    init_db(db)
    init_db(db)
    assert has_current_schema(db) and db.with_name(db.name + '.pre_b1.bak').is_file()
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT DISTINCT display_name, industry_name FROM financials WHERE company_id='SIM:001'").fetchall() == [('甲', '制造业')]
        assert con.execute('SELECT count(*) FROM snapshots WHERE industry_standard IS NULL').fetchone()[0] == 0
    # 与直接导入相同数据的固定结果编号一致
    assert run_from_snapshot(db, ids['demo'], year=2023, industry='制造业', op='gt', threshold_pp=0)['id'] == 'ea6adbd58d620bf1'
    assert run_from_snapshot(db, ids['annual'], year=2023, industry='白酒样本', op='gt', threshold_pp=0)['id'] == 'bbaea5a9811bed40'


def test_first_layout_without_industry_stops_and_keeps_data(tmp_path):
    db = tmp_path / 'first.duckdb'
    _first_layout(db)
    with duckdb.connect(str(db)) as con:
        con.execute('DELETE FROM industry_history')
        before = con.execute('SELECT * FROM financials ORDER BY ALL').fetchall()
    with pytest.raises(ValueError, match='缺少公司名称或行业'):
        init_db(db)
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute('SELECT * FROM financials ORDER BY ALL').fetchall() == before


@pytest.mark.parametrize('error,status,code', [
    (duckdb.BinderException('Referenced column "display_name" not found'), 500, 'database_error'),
    (duckdb.IOException('Could not set lock on file "/x/finance_lab.duckdb"'), 503, 'database_busy'),
])
def test_database_errors_are_not_shown_raw(tmp_path, monkeypatch, error, status, code):
    from finance_lab.study_service import StudyService

    def fail(*_a, **_k):
        raise error

    with TestClient(create_app(tmp_path / 'x.duckdb')) as c:
        monkeypatch.setattr(StudyService, 'parse_question', fail)
        r = c.post('/api/v1/parse', json={'sample': 'demo', 'question': '2023 年甲的 ROA', 'mode': 'rule'})
    assert r.status_code == status and r.json()['detail']['code'] == code
    assert 'display_name' not in r.text and '/x/' not in r.text and '数据库' in r.json()['detail']['message']


def _history(db):
    _quick(db, 's', 'ST_1', 'RS_1', '甲公司毛利率', '2026-01-01T00:00:00')
    _quick(db, 's', 'ST_1', 'RS_2', '换成净利率', '2026-01-01T00:01:00')
    _research(ResearchStore(db), 's', 'RR_1', created='2026-02-01T00:00:00')
    _quick(db, 's', 'ST_h', 'RS_h', '隐藏问题', '2026-02-02T00:00:00', hide=True)
    _quick(db, 'other', 'ST_o', 'RS_o', '其他会话', '2026-02-03T00:00:00')


def _start(db):
    return TestClient(create_app(db, preload_samples=True, warmup_strategy='current'))


def test_startup_adds_old_research_once_with_backup(tmp_path):
    db = tmp_path / 'old.duckdb'
    _history(db)
    before = _original_digests(db)
    with _start(db) as c:
        c.cookies.set(SESSION_COOKIE_NAME, 's')
        items = c.get('/api/v1/research-projects').json()['items']
        assert len(items) == 2 and '隐藏问题' not in str(items) and '其他会话' not in str(items)
    backup = db.with_name(db.name + '.pre_directory_v1.bak')
    assert backup.is_file() and _original_digests(backup) == before == _original_digests(db)
    # 用户之后归档和改名，再次启动不会被改回，也不会重复添加
    directory = ResearchDirectory(db)
    kept = directory.rename('s', items[0]['project_id'], '我的名称', expected_revision=directory.get(
        's', items[0]['project_id'])['project']['revision'])['project']
    with _start(db):
        pass
    assert migration.backfill_directory_once(db) is None
    assert directory.list('s')['total'] == 2
    assert directory.get('s', kept['project_id'])['project']['title'] == '我的名称'


def test_backfill_leaves_complete_research_untouched_and_skips_backup(tmp_path):
    db = tmp_path / 'new.duckdb'
    qid = log.submit(db, 's', mode='quick', question='甲公司毛利率', sample='c15', study_id='ST_1', result_id='RS_1')
    log.update(db, qid, status='done')
    directory = ResearchDirectory(db)
    project = directory.create_project('s', title='甲公司 · 毛利率', sample='c15')
    directory.add_entry('s', project['project_id'], kind='quick', question='甲公司毛利率', study_id='ST_1', result_id='RS_1',
                        question_id=qid, request_id='result:RS_1')
    before = directory.get('s', project['project_id'])
    assert migration.backfill_directory_once(db) == {'added_projects': 0, 'added_entries': 0}
    assert directory.get('s', project['project_id']) == before
    assert not db.with_name(db.name + '.pre_directory_v1.bak').exists()


def test_interrupted_backfill_writes_nothing_and_retries(tmp_path, monkeypatch):
    db = tmp_path / 'old.duckdb'
    _history(db)
    real, seen = ResearchDirectory.add_entry, []

    def stop_midway(self, *a, **k):
        seen.append(1)
        if len(seen) == 3:
            raise RuntimeError('中断')
        return real(self, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(ResearchDirectory, 'add_entry', stop_midway)
        with _start(db) as c:  # 补录失败不影响启动
            assert c.get('/api/v1/samples').status_code == 200
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute('SELECT count(*) FROM research_projects').fetchone()[0] == 0
    assert migration.backfill_directory_once(db)['added_projects'] == 3


def test_failed_backup_stops_backfill(tmp_path, monkeypatch):
    db = tmp_path / 'old.duckdb'
    _history(db)

    def no_space(*_a, **_k):
        raise OSError('No space left on device')

    with monkeypatch.context() as m:
        m.setattr(shutil, 'copy2', no_space)
        with pytest.raises(OSError):
            migration.backfill_directory_once(db)
    assert ResearchDirectory(db).list('s')['total'] == 0
    assert migration.backfill_directory_once(db)['added_projects'] == 3
