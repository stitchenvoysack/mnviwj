# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Persistent DuckDB snapshot storage, provenance tracking, and 0.1-compatible queries."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Callable, TypeVar

import duckdb

_T = TypeVar('_T')
_LOCKS_GUARD = threading.Lock()
_DB_LOCKS: dict[str, threading.RLock] = {}


def _get_db_lock(db_path: Path | str) -> threading.RLock:
    key = str(Path(db_path).resolve())
    with _LOCKS_GUARD:
        lock = _DB_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _DB_LOCKS[key] = lock
        return lock


def run_db_write(db_path: Path | str, fn: Callable[[], _T], *, retries: int = 5) -> _T:
    """Single DuckDB write gate: serialize write transactions per path and retry transient lock conflicts."""
    lock = _get_db_lock(db_path)
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            with lock:
                return fn()
        except (duckdb.TransactionException, duckdb.IOException, duckdb.ConnectionException) as exc:
            last_exc = exc
            if attempt >= retries - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


_run_write_with_lock = run_db_write

from .sources.base import SEC_SIC_STANDARD, sic_version_key
from .core import ROOT
from .dictionary import DICT_VERSION, INDICATOR_DICTIONARY, export_for_db
from .import_csv import parse_and_validate_csv, validate_metadata
from .metrics_engine import evaluate_metric
from .schema import ALL_REGISTERED_FIELDS, FIELD_REGISTRY, STANDARD_FIELDS

DEFAULT_DB = ROOT / 'data' / 'processed' / 'finance_lab.duckdb'
RULE_VERSION = '0.1'

_CROSSCHECK_FIELD_MAP = {
    **{spec['api_col']: fid for fid, spec in FIELD_REGISTRY.items()},
    **{fid: fid for fid in FIELD_REGISTRY},
}

VERIFY_STATUS_LABELS_ZH = {
    'verified': '已核对原文',
    'auto_verified': '自动校验通过',
    'mismatch': '有冲突',
    'declared': '自报未核验',
}

_FINANCIAL_PERIODS_DDL = """
    CREATE TABLE IF NOT EXISTS financial_periods (
        snapshot_id VARCHAR NOT NULL,
        company_id VARCHAR NOT NULL,
        year INT NOT NULL,
        report_date DATE NOT NULL,
        display_name VARCHAR NOT NULL,
        industry_name VARCHAR NOT NULL,
        sub_industry VARCHAR,
        industry_standard VARCHAR NOT NULL,
        industry_version VARCHAR NOT NULL,
        scope VARCHAR NOT NULL,
        currency VARCHAR NOT NULL,
        PRIMARY KEY (snapshot_id, company_id, year)
    )
    """

_SCHEMA_MIGRATIONS_DDL = """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        name VARCHAR PRIMARY KEY,
        applied_at VARCHAR NOT NULL DEFAULT current_timestamp
    )
    """
_FINANCIAL_VALUES_DDL = """
    CREATE TABLE IF NOT EXISTS financial_values (
        snapshot_id VARCHAR NOT NULL,
        company_id VARCHAR NOT NULL,
        year INT NOT NULL,
        field VARCHAR NOT NULL,
        amount VARCHAR,
        value_state VARCHAR NOT NULL DEFAULT 'reported',
        PRIMARY KEY (snapshot_id, company_id, year, field)
    )
    """

_METRICS_TABLE_DDL = """
    CREATE TABLE IF NOT EXISTS metrics (
        snapshot_id VARCHAR NOT NULL,
        company_id VARCHAR NOT NULL,
        year INT NOT NULL,
        metric_id VARCHAR NOT NULL,
        version VARCHAR NOT NULL,
        value DOUBLE,
        status VARCHAR NOT NULL,
        missing_reason VARCHAR,
        PRIMARY KEY (snapshot_id, company_id, year, metric_id)
    )
    """

_DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS companies (
        company_id VARCHAR PRIMARY KEY,
        market VARCHAR NOT NULL,
        code VARCHAR NOT NULL,
        name VARCHAR NOT NULL,
        list_date DATE,
        delist_date DATE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS industry_history (
        company_id VARCHAR NOT NULL,
        standard VARCHAR NOT NULL,
        valid_from DATE NOT NULL,
        valid_to DATE,
        industry_code VARCHAR,
        industry_name VARCHAR NOT NULL,
        version VARCHAR NOT NULL,
        basis VARCHAR,
        PRIMARY KEY (company_id, standard, valid_from)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sources (
        source_id VARCHAR PRIMARY KEY,
        source_type VARCHAR NOT NULL,
        location VARCHAR,
        content_sha256 VARCHAR,
        notice_date DATE,
        fetched_at TIMESTAMP NOT NULL,
        license_scope VARCHAR,
        verified BOOLEAN NOT NULL,
        metadata_json VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS snapshots (
        snapshot_id VARCHAR PRIMARY KEY,
        sample_key VARCHAR,
        dataset_sha256 VARCHAR NOT NULL,
        metadata_sha256 VARCHAR NOT NULL,
        as_of DATE NOT NULL,
        rule_version VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        prev_snapshot_id VARCHAR,
        unit VARCHAR NOT NULL,
        scope VARCHAR NOT NULL,
        industry_standard VARCHAR NOT NULL,
        industry_version VARCHAR NOT NULL,
        source_summary VARCHAR,
        owner_session VARCHAR,
        row_count INT NOT NULL,
        stats_json VARCHAR,
        created_at TIMESTAMP NOT NULL
    )
    """,
    _FINANCIAL_PERIODS_DDL,
    _FINANCIAL_VALUES_DDL,
    _METRICS_TABLE_DDL,
    """
    CREATE TABLE IF NOT EXISTS field_sources (
        snapshot_id VARCHAR NOT NULL,
        company_id VARCHAR NOT NULL,
        year INT NOT NULL,
        field VARCHAR NOT NULL,
        source_id VARCHAR NOT NULL,
        raw_item VARCHAR,
        raw_value VARCHAR,
        raw_unit VARCHAR NOT NULL,
        unit_multiplier DECIMAL(18,6) NOT NULL,
        pages VARCHAR,
        comparative_col BOOLEAN NOT NULL,
        version_basis VARCHAR,
        verify_status VARCHAR NOT NULL,
        PRIMARY KEY (snapshot_id, company_id, year, field)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS field_verifications (
        verification_id VARCHAR PRIMARY KEY,
        snapshot_id VARCHAR NOT NULL,
        dataset_sha256 VARCHAR NOT NULL,
        company_id VARCHAR NOT NULL,
        year INT NOT NULL,
        report_date DATE NOT NULL,
        field VARCHAR NOT NULL,
        verified_raw_value VARCHAR NOT NULL,
        verified_amount DECIMAL(24,2) NOT NULL,
        verified_unit VARCHAR NOT NULL,
        report_version VARCHAR,
        basis VARCHAR NOT NULL,
        matched BOOLEAN NOT NULL,
        verified_at TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS indicator_dictionary (
        metric_id VARCHAR NOT NULL,
        version VARCHAR NOT NULL,
        zh_name VARCHAR NOT NULL,
        aliases_json VARCHAR NOT NULL,
        formula VARCHAR NOT NULL,
        depends_on_json VARCHAR NOT NULL,
        unit VARCHAR NOT NULL,
        window_years INT NOT NULL,
        scope_rule VARCHAR,
        anomaly_rule VARCHAR,
        test_cases_json VARCHAR,
        PRIMARY KEY (metric_id, version)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS studies (
        study_id VARCHAR PRIMARY KEY,
        session_id VARCHAR,
        question VARCHAR NOT NULL,
        snapshot_id VARCHAR NOT NULL,
        dict_version VARCHAR NOT NULL,
        model_version VARCHAR,
        prompt_version VARCHAR,
        status VARCHAR NOT NULL,
        created_at TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plans (
        plan_id VARCHAR PRIMARY KEY,
        study_id VARCHAR NOT NULL,
        parent_plan_id VARCHAR,
        params_json VARCHAR NOT NULL,
        changes_json VARCHAR,
        assumptions_json VARCHAR,
        is_primary BOOLEAN NOT NULL,
        created_at TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS members (
        plan_id VARCHAR NOT NULL,
        company_id VARCHAR NOT NULL,
        year INT NOT NULL,
        eligible BOOLEAN NOT NULL,
        exclude_reason VARCHAR,
        group_name VARCHAR,
        metric_value DOUBLE,
        next_outcome DOUBLE,
        PRIMARY KEY (plan_id, company_id, year)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS calls (
        call_id VARCHAR PRIMARY KEY,
        plan_id VARCHAR NOT NULL,
        round_no INT NOT NULL,
        tool_name VARCHAR NOT NULL,
        params_json VARCHAR NOT NULL,
        input_summary VARCHAR,
        started_at TIMESTAMP NOT NULL,
        ended_at TIMESTAMP,
        error VARCHAR,
        retry_no INT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS results (
        result_id VARCHAR PRIMARY KEY,
        call_id VARCHAR NOT NULL,
        member_summary_json VARCHAR NOT NULL,
        numerator DOUBLE,
        denominator DOUBLE,
        value DOUBLE,
        unit VARCHAR,
        chart_path VARCHAR,
        summary_text VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS claims (
        claim_id VARCHAR PRIMARY KEY,
        claim_type VARCHAR NOT NULL,
        template VARCHAR,
        scope_text VARCHAR,
        evidence_field VARCHAR,
        verify_status VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS claim_refs (
        claim_id VARCHAR NOT NULL,
        result_id VARCHAR NOT NULL,
        field VARCHAR NOT NULL,
        PRIMARY KEY (claim_id, result_id, field)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS claim_attempts (
        attempt_id VARCHAR PRIMARY KEY,
        claim_id VARCHAR NOT NULL,
        session_id VARCHAR NOT NULL,
        result_id VARCHAR,
        verify_status VARCHAR NOT NULL,
        error_code VARCHAR,
        reason VARCHAR,
        created_at TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS study_drafts (
        session_id VARCHAR NOT NULL,
        dataset_key VARCHAR NOT NULL,
        snapshot_id VARCHAR NOT NULL,
        active_study_id VARCHAR,
        pending_candidate_json VARCHAR,
        pending_clarification_json VARCHAR,
        updated_at TIMESTAMP NOT NULL,
        PRIMARY KEY (session_id, dataset_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS study_state (
        study_id VARCHAR PRIMARY KEY,
        session_id VARCHAR NOT NULL,
        snapshot_id VARCHAR NOT NULL,
        dataset_key VARCHAR NOT NULL,
        revision INT NOT NULL,
        last_result_id VARCHAR,
        pending_candidate_json VARCHAR,
        pending_clarification_json VARCHAR,
        updated_at TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS quick_ops (
        study_id VARCHAR NOT NULL,
        result_id VARCHAR PRIMARY KEY,
        payload VARCHAR NOT NULL,
        digest VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS study_operations (
        operation_id VARCHAR PRIMARY KEY,
        study_id VARCHAR NOT NULL,
        session_id VARCHAR NOT NULL,
        revision_before INT NOT NULL,
        revision_after INT NOT NULL,
        candidate_digest VARCHAR NOT NULL,
        result_id VARCHAR NOT NULL,
        execution_json VARCHAR NOT NULL,
        created_at TIMESTAMP NOT NULL,
        UNIQUE (study_id, operation_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mandatory_checks_runs (
        run_id VARCHAR PRIMARY KEY,
        study_id VARCHAR NOT NULL,
        snapshot_id VARCHAR NOT NULL,
        primary_plan_id VARCHAR NOT NULL,
        primary_result_id VARCHAR NOT NULL,
        task_id VARCHAR NOT NULL,
        checks_version VARCHAR NOT NULL,
        options_json VARCHAR NOT NULL,
        batch_no INTEGER NOT NULL,
        payload_json VARCHAR NOT NULL,
        created_at TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_runs (
        run_id VARCHAR PRIMARY KEY,
        study_id VARCHAR NOT NULL,
        snapshot_id VARCHAR NOT NULL,
        primary_plan_id VARCHAR NOT NULL,
        primary_result_id VARCHAR NOT NULL,
        run_mode VARCHAR NOT NULL,
        stop_reason VARCHAR NOT NULL,
        payload_json VARCHAR NOT NULL,
        created_at TIMESTAMP NOT NULL
    )
    """,
)

_FINANCIALS_VIEW_SQL = """
CREATE OR REPLACE VIEW financials AS
SELECT
    p.snapshot_id,
    p.company_id,
    p.year,
    p.report_date,
    p.display_name,
    p.industry_name,
    p.sub_industry,
    p.industry_standard,
    p.industry_version,
    p.scope,
    p.currency,
    MAX(CASE WHEN v.field = 'ar' THEN v.amount END) AS ar,
    MAX(CASE WHEN v.field = 'revenue' THEN v.amount END) AS revenue,
    MAX(CASE WHEN v.field = 'assets' THEN v.amount END) AS assets,
    MAX(CASE WHEN v.field = 'profit' THEN v.amount END) AS profit
FROM financial_periods p
LEFT JOIN financial_values v
  ON v.snapshot_id = p.snapshot_id
 AND v.company_id = p.company_id
 AND v.year = p.year
 AND v.field IN ('ar', 'revenue', 'assets', 'profit')
GROUP BY
    p.snapshot_id,
    p.company_id,
    p.year,
    p.report_date,
    p.display_name,
    p.industry_name,
    p.sub_industry,
    p.industry_standard,
    p.industry_version,
    p.scope,
    p.currency
"""


def _bulk_insert(con: duckdb.DuckDBPyConnection, table: str, columns: tuple[tuple[str, str], ...],
                 rows: list[tuple]) -> None:
    """一条语句写入整批行。逐行 INSERT 是新库首次导入的主要耗时（G7-1）。"""
    if not rows:
        return
    names = ', '.join(name for name, _ in columns)
    values = ', '.join(f'UNNEST(CAST(? AS {kind}[]))' for _, kind in columns)
    con.execute(f'INSERT INTO {table}({names}) SELECT {values}', [list(col) for col in zip(*rows, strict=True)])


def _populate_snapshot_metrics(con: duckdb.DuckDBPyConnection, snapshot_id: str) -> None:
    """Compute and persist all derived/composite dictionary metrics into the metrics table."""
    periods = con.execute(
        '''SELECT DISTINCT company_id, year
           FROM financial_periods
           WHERE snapshot_id = ?
           ORDER BY company_id, year''',
        [snapshot_id],
    ).fetchall()
    if not periods:
        return

    val_rows = con.execute(
        '''SELECT company_id, year, field, amount
           FROM financial_values
           WHERE snapshot_id = ? AND amount IS NOT NULL''',
        [snapshot_id],
    ).fetchall()
    by_company: dict[str, dict[int, dict[str, Fraction | None]]] = {}
    for company_id, yr, field, amount in val_rows:
        ymap = by_company.setdefault(company_id, {})
        frow = ymap.setdefault(int(yr), {})
        frow[field] = Fraction(amount)

    metric_ids = [
        mid
        for mid, spec in INDICATOR_DICTIONARY.items()
        if spec.get('kind') != 'raw' and spec.get('expr_spec')
    ]
    rows_to_insert: list[tuple] = []
    for company_id, yr in periods:
        yr_int = int(yr)
        ymap = by_company.get(company_id, {})
        for metric_id in metric_ids:
            val, err = evaluate_metric(metric_id, ymap, yr_int)
            rows_to_insert.append(
                (
                    snapshot_id,
                    company_id,
                    yr_int,
                    metric_id,
                    DICT_VERSION,
                    float(val) if val is not None else None,
                    'ok' if err is None else 'missing',
                    err,
                )
            )

    con.execute('DELETE FROM metrics WHERE snapshot_id = ?', [snapshot_id])
    _bulk_insert(con, 'metrics', (
        ('snapshot_id', 'VARCHAR'), ('company_id', 'VARCHAR'), ('year', 'INT'), ('metric_id', 'VARCHAR'),
        ('version', 'VARCHAR'), ('value', 'DOUBLE'), ('status', 'VARCHAR'), ('missing_reason', 'VARCHAR'),
    ), rows_to_insert)


@contextmanager
def _connect(db_path: Path | str, read_only: bool = False):
    path = Path(db_path)
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    with _get_db_lock(path):
        con = duckdb.connect(str(path), read_only=read_only)
        try:
            yield con
        finally:
            con.close()


def _canonical_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def _parse_as_of(value: str) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise ValueError(f'元数据 as_of 日期格式非法: {value!r}') from exc


def _parse_strict_iso_date(value: object) -> date | None:
    """Parse strictly formatted YYYY-MM-DD dates; reject missing, year-only, or invalid dates."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def has_current_schema(db_path: Path | str = DEFAULT_DB) -> bool:
    """Return True if an existing DuckDB file matches the normalized B1+ schema."""
    path = Path(db_path)
    if not path.exists():
        return False
    try:
        with _connect(path, read_only=True) as con:
            tbl_types = {
                row[0]: row[1]
                for row in con.execute(
                    """SELECT table_name, table_type
                       FROM information_schema.tables
                       WHERE table_schema = 'main'
                         AND table_name IN ('financial_periods', 'financial_values', 'financials', 'metrics')"""
                ).fetchall()
            }
            if (
                tbl_types.get('financial_periods') != 'BASE TABLE'
                or tbl_types.get('financial_values') != 'BASE TABLE'
                or tbl_types.get('metrics') != 'BASE TABLE'
                or tbl_types.get('financials') != 'VIEW'
            ):
                return False
            fp_cols = {row[1] for row in con.execute("PRAGMA table_info('financial_periods')").fetchall()}
            val_cols = {row[1] for row in con.execute("PRAGMA table_info('financial_values')").fetchall()}
            fv_cols = {row[1] for row in con.execute("PRAGMA table_info('field_verifications')").fetchall()}
            return (
                'sub_industry' in fp_cols
                and 'value_state' in val_cols
                and 'report_date' in fv_cols
            )
    except Exception:
        return False


def _verify_legacy_migration(con: duckdb.DuckDBPyConnection) -> None:
    """Validate counts, primary keys, values, and missing states before dropping legacy financials."""
    old_cnt = int(con.execute('SELECT count(*) FROM financials').fetchone()[0] or 0)
    new_cnt = int(con.execute('SELECT count(*) FROM financial_periods').fetchone()[0] or 0)
    if new_cnt != old_cnt:
        raise ValueError(f'旧库迁移期间行数不一致: financial_periods={new_cnt}, financials={old_cnt}')

    val_cnt = int(con.execute('SELECT count(*) FROM financial_values').fetchone()[0] or 0)
    if val_cnt != old_cnt * len(STANDARD_FIELDS):
        raise ValueError(
            f'旧库迁移长表数量不一致: financial_values={val_cnt}, expected={old_cnt * len(STANDARD_FIELDS)}'
        )

    diff_keys = int(
        con.execute(
            '''SELECT count(*) FROM (
                   (SELECT snapshot_id, company_id, year FROM financials
                    EXCEPT
                    SELECT snapshot_id, company_id, year FROM financial_periods)
                   UNION ALL
                   (SELECT snapshot_id, company_id, year FROM financial_periods
                    EXCEPT
                    SELECT snapshot_id, company_id, year FROM financials)
               )'''
        ).fetchone()[0]
        or 0
    )
    if diff_keys:
        raise ValueError(f'旧库迁移主键集合不一致: diff={diff_keys}')

    for field in STANDARD_FIELDS:
        mismatch = int(
            con.execute(
                f'''SELECT count(*)
                    FROM financials o
                    JOIN financial_values v
                      ON v.snapshot_id = o.snapshot_id
                     AND v.company_id = o.company_id
                     AND v.year = o.year
                     AND v.field = ?
                    WHERE o.{field} IS DISTINCT FROM v.amount''',
                [field],
            ).fetchone()[0]
            or 0
        )
        if mismatch:
            raise ValueError(f'旧库迁移字段金额不一致: {field}, diff={mismatch}')

    bad_states = int(
        con.execute(
            '''SELECT count(*) FROM financial_values
               WHERE (amount IS NULL AND value_state NOT IN ('missing', 'api_missing', 'not_separately_reported'))
                  OR (amount IS NOT NULL AND value_state IN ('missing', 'api_missing', 'not_separately_reported'))'''
        ).fetchone()[0]
        or 0
    )
    if bad_states:
        raise ValueError(f'旧库迁移状态一致性校验失败: bad_states={bad_states}')


def _migrate_amount_to_text(con) -> None:
    con.execute(_SCHEMA_MIGRATIONS_DDL)
    name = 'financial_values_amount_text_v1'
    if con.execute('SELECT 1 FROM schema_migrations WHERE name = ?', [name]).fetchone():
        return
    row = con.execute("""SELECT data_type FROM information_schema.columns
                         WHERE table_name = 'financial_values' AND column_name = 'amount'""").fetchone()
    if row and row[0].upper() != 'VARCHAR':
        before = con.execute('''SELECT snapshot_id, company_id, year, field, CAST(amount AS VARCHAR), value_state
                                FROM financial_values ORDER BY snapshot_id, company_id, year, field''').fetchall()
        con.execute('ALTER TABLE financial_values ALTER COLUMN amount TYPE VARCHAR')
        after = con.execute('''SELECT snapshot_id, company_id, year, field, CAST(amount AS VARCHAR), value_state
                               FROM financial_values ORDER BY snapshot_id, company_id, year, field''').fetchall()
        if before != after:
            raise ValueError('金额字段迁移前后主键、金额或缺失状态不一致')
    con.execute('INSERT INTO schema_migrations (name) VALUES (?)', [name])


def _upgrade_first_layout(con) -> None:
    """2026-12-13 上午的首版库：财务表没有名称和行业，快照表没有分类标准。都从同库的公司表和行业历史还原。"""
    def columns(table: str) -> set[str]:
        return {r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='main' AND table_name=?", [table]).fetchall()}

    snapshots = columns('snapshots')
    if snapshots and 'industry_standard' not in snapshots:
        con.execute('ALTER TABLE snapshots ADD COLUMN industry_standard VARCHAR')
        # 首版只有一个字段，标准与版本同值
        con.execute('UPDATE snapshots SET industry_standard = industry_version')
    financials = columns('financials')
    if not financials or 'display_name' in financials:
        return
    for name in ('display_name', 'industry_name', 'industry_standard', 'industry_version'):
        con.execute(f'ALTER TABLE financials ADD COLUMN {name} VARCHAR')
    con.execute('''UPDATE financials SET
            display_name = (SELECT c.name FROM companies c WHERE c.company_id = financials.company_id),
            industry_standard = (SELECT s.industry_standard FROM snapshots s WHERE s.snapshot_id = financials.snapshot_id),
            industry_version = (SELECT s.industry_version FROM snapshots s WHERE s.snapshot_id = financials.snapshot_id)''')
    con.execute('''UPDATE financials SET industry_name = (
            SELECT max(h.industry_name) FROM industry_history h
            WHERE h.company_id = financials.company_id AND h.standard = financials.industry_standard
              AND year(h.valid_from) = financials.year)''')
    missing = con.execute('''SELECT count(*) FROM financials WHERE display_name IS NULL OR industry_name IS NULL
                              OR industry_standard IS NULL OR industry_version IS NULL''').fetchone()[0]
    if missing:
        raise ValueError(f'旧数据库有 {missing} 行缺少公司名称或行业，无法升级。原文件已备份，没有改动')


_CHECKED_FILES: dict[str, tuple] = {}


def _file_state(path: Path) -> tuple | None:
    """库文件与预写日志的身份、大小和修改时间；任何写入、替换或删除都会改变它。"""
    def one(p: Path) -> tuple | None:
        try:
            st = p.stat()
        except FileNotFoundError:
            return None
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns

    main = one(path)
    return None if main is None else (main, one(path.with_name(path.name + '.wal')))


def init_db(db_path: Path | str = DEFAULT_DB) -> Path:
    """Create persistent tables, compatibility financials view, and transactionally migrate pre-B1 schemas.

    文件自上次检查后没有变化时直接返回：一次确认会走到这里约 10 次，重复检查曾占确认耗时的四成。
    """
    path = Path(db_path)
    key = str(path.resolve())

    def _op() -> Path:
        state = _file_state(path)
        if state is not None and _CHECKED_FILES.get(key) == state:
            return path
        with _connect(path) as con:
            tbl_types = {
                row[0]: row[1]
                for row in con.execute(
                    """SELECT table_name, table_type
                       FROM information_schema.tables
                       WHERE table_schema = 'main'
                         AND table_name IN ('financials', 'metrics')"""
                ).fetchall()
            }
            is_legacy_table = tbl_types.get('financials') == 'BASE TABLE'
            if is_legacy_table and path.is_file():
                backup_path = path.with_name(path.name + '.pre_b1.bak')
                if not backup_path.exists():
                    shutil.copy2(path, backup_path)

            amount_type = con.execute("""SELECT data_type FROM information_schema.columns
                                         WHERE table_name = 'financial_values' AND column_name = 'amount'""").fetchone()
            if amount_type and amount_type[0].upper() != 'VARCHAR':
                con.execute('CHECKPOINT')
                backup_path = path.with_name(path.name + '.pre_exact_amount_v1.bak')
                if not backup_path.exists():
                    shutil.copy2(path, backup_path)

            con.execute('BEGIN TRANSACTION')
            try:
                if is_legacy_table:
                    _upgrade_first_layout(con)
                    con.execute(_FINANCIAL_PERIODS_DDL)
                    con.execute(_FINANCIAL_VALUES_DDL)
                    # Explicit recovery from any non-transactional partial pre-fix state
                    con.execute('DELETE FROM financial_values')
                    con.execute('DELETE FROM financial_periods')
                    con.execute(
                        '''INSERT INTO financial_periods(
                            snapshot_id, company_id, year, report_date,
                            display_name, industry_name, sub_industry,
                            industry_standard, industry_version, scope, currency
                        )
                        SELECT
                            snapshot_id, company_id, year, report_date,
                            display_name, industry_name, NULL,
                            industry_standard, industry_version, scope, currency
                        FROM financials'''
                    )
                    for field in STANDARD_FIELDS:
                        con.execute(
                            f'''INSERT INTO financial_values(
                                snapshot_id, company_id, year, field, amount, value_state
                            )
                            SELECT
                                snapshot_id, company_id, year, ?, {field},
                                CASE
                                    WHEN {field} IS NULL THEN 'missing'
                                    WHEN TRY_CAST({field} AS DOUBLE) = 0 THEN 'reported_zero'
                                    ELSE 'reported'
                                END
                            FROM financials''',
                            [field],
                        )
                    _verify_legacy_migration(con)
                    con.execute('DROP TABLE financials')

                if tbl_types.get('metrics') == 'VIEW':
                    con.execute('DROP VIEW IF EXISTS metrics')

                for ddl in _DDL_STATEMENTS:
                    con.execute(ddl)
                _migrate_amount_to_text(con)
                con.execute(_FINANCIALS_VIEW_SQL)

                pending_snapshots = [
                    r[0]
                    for r in con.execute(
                        '''SELECT DISTINCT p.snapshot_id
                           FROM financial_periods p
                           JOIN snapshots s ON s.snapshot_id = p.snapshot_id
                           WHERE s.status = 'ready'
                             AND NOT EXISTS (
                                 SELECT 1 FROM metrics m WHERE m.snapshot_id = p.snapshot_id
                             )'''
                    ).fetchall()
                ]
                derived_cnt = sum(
                    1
                    for spec in INDICATOR_DICTIONARY.values()
                    if spec.get('kind') != 'raw' and spec.get('expr_spec')
                )
                for sid in pending_snapshots:
                    _populate_snapshot_metrics(con, sid)
                    period_cnt = int(
                        con.execute(
                            'SELECT count(*) FROM financial_periods WHERE snapshot_id = ?',
                            [sid],
                        ).fetchone()[0]
                        or 0
                    )
                    metric_cnt = int(
                        con.execute(
                            'SELECT count(*) FROM metrics WHERE snapshot_id = ?',
                            [sid],
                        ).fetchone()[0]
                        or 0
                    )
                    if metric_cnt != period_cnt * derived_cnt:
                        raise ValueError(
                            f'指标回填行数校验失败: snapshot={sid}, got={metric_cnt}, expected={period_cnt * derived_cnt}'
                        )

                con.execute('COMMIT')
            except Exception:
                try:
                    con.execute('ROLLBACK')
                except Exception:
                    pass
                raise
        _CHECKED_FILES[key] = _file_state(path)
        return path

    return _run_write_with_lock(path, _op)


def sync_indicator_dictionary(db_path: Path | str = DEFAULT_DB) -> int:
    """Idempotently sync the Python indicator dictionary into DuckDB."""
    rows = export_for_db()

    def _op() -> int:
        init_db(db_path)
        with _connect(db_path) as con:
            con.execute('BEGIN TRANSACTION')
            try:
                for row in rows:
                    con.execute(
                        'DELETE FROM indicator_dictionary WHERE metric_id = ? AND version = ?',
                        [row['metric_id'], row['version']],
                    )
                    con.execute(
                        '''INSERT INTO indicator_dictionary(
                            metric_id, version, zh_name, aliases_json, formula,
                            depends_on_json, unit, window_years, scope_rule,
                            anomaly_rule, test_cases_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                        [
                            row['metric_id'],
                            row['version'],
                            row['zh_name'],
                            row['aliases_json'],
                            row['formula'],
                            row['depends_on_json'],
                            row['unit'],
                            row['window_years'],
                            row['scope_rule'],
                            row['anomaly_rule'],
                            row['test_cases_json'],
                        ],
                    )
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise
        return len(rows)

    return _run_write_with_lock(db_path, _op)


def _index_reports(metadata: dict) -> dict[tuple[str, int], dict]:
    index: dict[tuple[str, int], dict] = {}
    for report in metadata.get('reports') or []:
        code = str(report['code']).strip()
        for yr in report.get('covers') or []:
            index[(code, int(yr))] = report
    return index


def _authorize_snapshot(con: duckdb.DuckDBPyConnection, snapshot_id: str, session_id: str | None = None) -> dict:
    row = con.execute(
        '''SELECT snapshot_id, sample_key, dataset_sha256, metadata_sha256, as_of,
                  rule_version, status, unit, scope, industry_standard,
                  industry_version, source_summary, owner_session, row_count, stats_json
           FROM snapshots WHERE snapshot_id = ?''',
        [snapshot_id],
    ).fetchone()
    if row is None:
        raise ValueError(f'快照不存在: {snapshot_id}')
    columns = [
        'snapshot_id', 'sample_key', 'dataset_sha256', 'metadata_sha256', 'as_of',
        'rule_version', 'status', 'unit', 'scope', 'industry_standard',
        'industry_version', 'source_summary', 'owner_session', 'row_count', 'stats_json',
    ]
    info = dict(zip(columns, row))
    if info['status'] != 'ready':
        raise ValueError(f'快照尚未就绪: {snapshot_id}')
    owner = info['owner_session']
    if owner is not None and owner != session_id:
        raise PermissionError(f'无权访问其他会话的快照: {snapshot_id}')
    return info


def metadata_digest(metadata: dict) -> str:
    """口径元数据的摘要，与快照登记时的算法相同。"""
    return hashlib.sha256(_canonical_json(validate_metadata(metadata)).encode('utf-8')).hexdigest()


def load_snapshot_metadata(con: duckdb.DuckDBPyConnection, info: dict) -> dict | None:
    """快照导入时冻结的口径元数据；没有保存或与登记摘要不符时返回 None。"""
    source_id = _short_hash(f'dataset|{info["dataset_sha256"]}|{info["metadata_sha256"]}')
    row = con.execute('SELECT metadata_json FROM sources WHERE source_id = ?', [source_id]).fetchone()
    if row is None or not row[0]:
        return None
    meta = json.loads(row[0])
    return meta if hashlib.sha256(_canonical_json(meta).encode('utf-8')).hexdigest() == info['metadata_sha256'] else None


def import_snapshot(
    db_path: Path | str,
    blob: bytes,
    metadata: dict,
    *,
    sample_key: str | None = None,
    owner_session: str | None = None,
    prev_snapshot_id: str | None = None,
    _fail_after_staging: bool = False,
) -> dict:
    """Validate and atomically import a CSV + metadata snapshot into DuckDB."""
    parsed = parse_and_validate_csv(blob, metadata)
    validated_meta = {**parsed['metadata'], 'input_normalization': 'exact-amount-v1'}
    parsed['metadata'] = validated_meta
    rows = parsed['rows']
    stats = parsed['stats']

    dataset_sha256 = hashlib.sha256(blob).hexdigest()
    metadata_sha256 = hashlib.sha256(_canonical_json(validated_meta).encode('utf-8')).hexdigest()
    snapshot_id = _short_hash(f'{dataset_sha256}|{metadata_sha256}|{RULE_VERSION}|{owner_session or ""}')
    as_of_date = _parse_as_of(validated_meta['as_of'])
    now_ts = datetime.now(timezone.utc).replace(tzinfo=None)

    def _do_import() -> dict:
        init_db(db_path)
        with _connect(db_path) as con:
            existing = con.execute(
                'SELECT status, row_count FROM snapshots WHERE snapshot_id = ?',
                [snapshot_id],
            ).fetchone()
            if existing is not None and existing[0] == 'ready':
                return {
                    'snapshot_id': snapshot_id,
                    'reused': True,
                    'row_count': int(existing[1]),
                    'dataset_sha256': dataset_sha256,
                    'metadata_sha256': metadata_sha256,
                    'stats': stats,
                }

            report_index = _index_reports(validated_meta)
            standard = str(validated_meta.get('industry_standard', validated_meta['industry_version']))
            version = validated_meta['industry_version']
            is_edgar_sic = validated_meta['kind'] == 'edgar' and standard == SEC_SIC_STANDARD
            unit_multiplier = Decimal(stats['unit_multiplier'])
            base_source_id = _short_hash(f'dataset|{dataset_sha256}|{metadata_sha256}')

            con.execute('BEGIN TRANSACTION')
            try:
                # 1. Sources (never pre-mark verified before value-bound checks)
                if not con.execute('SELECT 1 FROM sources WHERE source_id = ?', [base_source_id]).fetchone():
                    con.execute(
                        '''INSERT INTO sources(
                            source_id, source_type, location, content_sha256,
                            notice_date, fetched_at, license_scope, verified, metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                        [
                            base_source_id,
                            validated_meta['kind'],
                            validated_meta['source'],
                            dataset_sha256,
                            None,
                            now_ts,
                            validated_meta.get('license_scope', 'local'),
                            False,
                            _canonical_json(validated_meta),
                        ],
                    )

                report_source_ids: dict[tuple[str, int], str] = {}
                for (rep_code, rep_year), report in report_index.items():
                    src_id = _short_hash('report|' + _canonical_json(report))
                    report_source_ids[(rep_code, rep_year)] = src_id
                    if not con.execute('SELECT 1 FROM sources WHERE source_id = ?', [src_id]).fetchone():
                        con.execute(
                            '''INSERT INTO sources(
                                source_id, source_type, location, content_sha256,
                                notice_date, fetched_at, license_scope, verified, metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                            [
                                src_id,
                                validated_meta['kind'],
                                report.get('url'),
                                dataset_sha256,
                                None,
                                now_ts,
                                validated_meta.get('license_scope', 'public'),
                                False,
                                _canonical_json(report),
                            ],
                        )

                # 2. Companies & industry history
                seen_companies: set[str] = set()
                for row in rows:
                    company_id = row['company_id']
                    if company_id not in seen_companies:
                        seen_companies.add(company_id)
                        if not con.execute('SELECT 1 FROM companies WHERE company_id = ?', [company_id]).fetchone():
                            con.execute(
                                'INSERT INTO companies(company_id, market, code, name) VALUES (?, ?, ?, ?)',
                                [company_id, row['market'], row['code'], row['name']],
                            )

                    valid_from = date(row['year'], 1, 1)
                    valid_to = date(row['year'], 12, 31)
                    overlaps = con.execute(
                        '''SELECT valid_from, valid_to, industry_name, version
                           FROM industry_history
                           WHERE company_id = ? AND standard = ?
                             AND valid_from <= ?
                             AND (valid_to IS NULL OR valid_to >= ?)''',
                        [company_id, standard, valid_to, valid_from],
                    ).fetchall()
                    # Compare legacy SIC versions only for the shared history. Each
                    # snapshot and its financial periods keep their original metadata.
                    is_sic = is_edgar_sic and row['market'] == 'US'
                    exact_match = False
                    for ov_from, ov_to, ov_name, ov_ver in overlaps:
                        if (
                            ov_from == valid_from
                            and ov_to == valid_to
                            and ov_name == row['industry']
                            and (ov_ver == version or (is_sic and sic_version_key(ov_ver) == sic_version_key(version)))
                        ):
                            exact_match = True
                        else:
                            raise ValueError(
                                f'行业有效区间重叠冲突: {company_id} {valid_from}..{valid_to} '
                                f'({row["industry"]}，版本 {version} vs {ov_name}，版本 {ov_ver}，'
                                f'已有区间 {ov_from}..{ov_to})'
                            )
                    if not exact_match:
                        con.execute(
                            '''INSERT INTO industry_history(
                                company_id, standard, valid_from, valid_to,
                                industry_code, industry_name, version, basis
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                            [
                                company_id,
                                standard,
                                valid_from,
                                valid_to,
                                None,
                                row['industry'],
                                validated_meta['industry_version'],
                                validated_meta['source'],
                            ],
                        )

                # 3. Staging snapshot record
                con.execute(
                    '''INSERT INTO snapshots(
                        snapshot_id, sample_key, dataset_sha256, metadata_sha256, as_of,
                        rule_version, status, prev_snapshot_id, unit, scope,
                        industry_standard, industry_version, source_summary,
                        owner_session, row_count, stats_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    [
                        snapshot_id,
                        sample_key,
                        dataset_sha256,
                        metadata_sha256,
                        as_of_date,
                        RULE_VERSION,
                        'staging',
                        prev_snapshot_id,
                        validated_meta['unit'],
                        validated_meta['scope'],
                        standard,
                        validated_meta['industry_version'],
                        validated_meta['source'],
                        owner_session,
                        len(rows),
                        _canonical_json(stats),
                        now_ts,
                    ],
                )

                # 4. Financial periods + long financial_values + field_sources
                columns_map = validated_meta.get('columns') or {}
                expected_field_rows = 0
                period_rows: list[tuple] = []
                value_rows: list[tuple] = []
                source_rows: list[tuple] = []
                for row in rows:
                    company_id = row['company_id']
                    yr = row['year']
                    yuan = row['yuan_amounts']
                    present_fields = row.get('present_fields') or list(STANDARD_FIELDS)
                    expected_field_rows += len(present_fields)

                    period_rows.append((
                        snapshot_id,
                        company_id,
                        yr,
                        date(yr, 12, 31),
                        row['name'],
                        row['industry'],
                        row.get('sub_industry'),
                        standard,
                        validated_meta['industry_version'],
                        validated_meta['scope'],
                        'CNY',
                    ))

                    report = report_index.get((row['code'], yr))
                    src_id = report_source_ids.get((row['code'], yr), base_source_id)
                    for field in present_fields:
                        val = yuan.get(field)
                        explicit_states = row.get('value_states') or {}
                        if field in explicit_states:
                            val_state = explicit_states[field]
                        elif val is None:
                            val_state = 'missing'
                        elif val == 0:
                            val_state = 'reported_zero'
                        else:
                            val_state = 'reported'
                        value_rows.append((
                            snapshot_id,
                            company_id,
                            yr,
                            field,
                            str(val) if val is not None else None,
                            val_state,
                        ))

                        f_spec = FIELD_REGISTRY.get(field, {})
                        stmt = f_spec.get('statement', '')
                        if report is not None:
                            if stmt == '资产负债表':
                                pages = report.get('balance_pages')
                            elif stmt == '现金流量表':
                                pages = report.get('cashflow_pages') or report.get('income_pages')
                            else:
                                pages = report.get('income_pages')
                            comparative_col = yr < int(report['annual_report'])
                            col_kind = '比较列' if comparative_col else '当期列'
                            version_basis = f"{report['annual_report']}年报{col_kind}"
                        else:
                            pages = None
                            comparative_col = False
                            version_basis = validated_meta['source']

                        # Default is always 'declared'; 'verified' requires explicit value-bound check.
                        source_rows.append((
                            snapshot_id,
                            company_id,
                            yr,
                            field,
                            src_id,
                            columns_map.get(field) or f_spec.get('api_col'),
                            row['raw_amounts'].get(field),
                            validated_meta['unit'],
                            str(unit_multiplier),
                            pages,
                            comparative_col,
                            version_basis,
                            'declared',
                        ))

                key = (('snapshot_id', 'VARCHAR'), ('company_id', 'VARCHAR'), ('year', 'INT'))
                _bulk_insert(con, 'financial_periods', (
                    *key, ('report_date', 'DATE'), ('display_name', 'VARCHAR'), ('industry_name', 'VARCHAR'),
                    ('sub_industry', 'VARCHAR'), ('industry_standard', 'VARCHAR'), ('industry_version', 'VARCHAR'),
                    ('scope', 'VARCHAR'), ('currency', 'VARCHAR'),
                ), period_rows)
                _bulk_insert(con, 'financial_values', (
                    *key, ('field', 'VARCHAR'), ('amount', 'VARCHAR'), ('value_state', 'VARCHAR'),
                ), value_rows)
                _bulk_insert(con, 'field_sources', (
                    *key, ('field', 'VARCHAR'), ('source_id', 'VARCHAR'), ('raw_item', 'VARCHAR'),
                    ('raw_value', 'VARCHAR'), ('raw_unit', 'VARCHAR'), ('unit_multiplier', 'VARCHAR'),
                    ('pages', 'VARCHAR'), ('comparative_col', 'BOOLEAN'), ('version_basis', 'VARCHAR'),
                    ('verify_status', 'VARCHAR'),
                ), source_rows)

                if _fail_after_staging:
                    raise RuntimeError('模拟暂存后故障')

                # 5. Staging integrity checks & metrics materialization before publishing
                fin_count = con.execute(
                    'SELECT count(*) FROM financial_periods WHERE snapshot_id = ?',
                    [snapshot_id],
                ).fetchone()[0]
                if fin_count != len(rows):
                    raise ValueError('暂存区财务行数校验失败')

                fv_count = con.execute(
                    'SELECT count(*) FROM financial_values WHERE snapshot_id = ?',
                    [snapshot_id],
                ).fetchone()[0]
                if fv_count != expected_field_rows:
                    raise ValueError('暂存区财务字段值数量校验失败')

                orphan_companies = con.execute(
                    '''SELECT count(*) FROM financial_periods f
                       LEFT JOIN companies c ON c.company_id = f.company_id
                       WHERE f.snapshot_id = ? AND c.company_id IS NULL''',
                    [snapshot_id],
                ).fetchone()[0]
                if orphan_companies:
                    raise ValueError('暂存区存在未登记公司引用')

                fs_count = con.execute(
                    'SELECT count(*) FROM field_sources WHERE snapshot_id = ?',
                    [snapshot_id],
                ).fetchone()[0]
                if fs_count != expected_field_rows:
                    raise ValueError('暂存区溯源字段数量校验失败')

                _populate_snapshot_metrics(con, snapshot_id)

                orphan_sources = con.execute(
                    '''SELECT count(*) FROM field_sources fs
                       LEFT JOIN sources s ON s.source_id = fs.source_id
                       WHERE fs.snapshot_id = ? AND s.source_id IS NULL''',
                    [snapshot_id],
                ).fetchone()[0]
                if orphan_sources:
                    raise ValueError('暂存区存在未登记来源引用')

                con.execute(
                    "UPDATE snapshots SET status = 'ready' WHERE snapshot_id = ?",
                    [snapshot_id],
                )
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise

        return {
            'snapshot_id': snapshot_id,
            'reused': False,
            'row_count': len(rows),
            'dataset_sha256': dataset_sha256,
            'metadata_sha256': metadata_sha256,
            'stats': stats,
        }

    res = _run_write_with_lock(db_path, _do_import)
    _apply_bound_official_ledgers(
        db_path,
        res['snapshot_id'],
        sample_key=sample_key,
        dataset_sha256=res['dataset_sha256'],
        owner_session=owner_session,
    )
    return res


def _apply_bound_official_ledgers(
    db_path: Path | str,
    snapshot_id: str,
    *,
    sample_key: str | None,
    dataset_sha256: str,
    owner_session: str | None,
) -> None:
    """Automatically apply hash-bound verification ledgers only for trusted official c15 imports."""
    if sample_key != 'c15':
        return
    official_dir = ROOT / 'samples' / 'c15_2021_2024'
    official_csv = official_dir / 'panel.csv'
    official_meta_path = official_dir / 'panel.json'
    if not official_csv.exists() or not official_meta_path.exists():
        return
    if hashlib.sha256(official_csv.read_bytes()).hexdigest() != dataset_sha256:
        return

    official_meta = json.loads(official_meta_path.read_text(encoding='utf-8'))
    if official_meta.get('dataset_sha256') and official_meta['dataset_sha256'] != dataset_sha256:
        return

    docs_root = (ROOT / 'docs').resolve()
    for entry in official_meta.get('verification_ledgers') or []:
        rel_path = str(entry.get('path') or '').strip()
        basis = str(entry.get('basis') or rel_path).strip()
        if not rel_path or not basis:
            continue
        ledger_path = (ROOT / rel_path).resolve()
        if not ledger_path.is_relative_to(docs_root) or not ledger_path.exists():
            continue
        payload = json.loads(ledger_path.read_text(encoding='utf-8'))
        if payload.get('dataset_sha256') != dataset_sha256:
            continue
        with _connect(db_path, read_only=True) as con:
            already = con.execute(
                'SELECT 1 FROM field_verifications WHERE snapshot_id = ? AND basis = ? LIMIT 1',
                [snapshot_id, basis],
            ).fetchone()
        if already is not None:
            continue
        apply_crosscheck_verification(
            db_path,
            snapshot_id,
            payload,
            basis=basis,
            session_id=owner_session,
        )


def _aggregate_field_verifications(
    fv_rows: list[tuple],
    *,
    dataset_sha256: str,
    report_date: date,
    raw_value: str | None,
    raw_unit: str,
) -> dict:
    """Order-independent verification aggregation: any unresolved conflict yields mismatch."""
    manual_ids: list[str] = []
    manual_bases: list[str] = []
    auto_ids: list[str] = []
    auto_bases: list[str] = []
    mismatched_ids: list[str] = []
    mismatched_bases: list[str] = []

    expected_raw = raw_value if raw_value is not None else '__MISSING__'
    for fv_id, fv_rep_date, fv_matched, fv_sha, fv_raw_val, fv_unit, fv_basis in fv_rows:
        if fv_sha != dataset_sha256 or fv_rep_date != report_date:
            continue
        if fv_matched is True and fv_raw_val == expected_raw and fv_unit == raw_unit:
            if str(fv_basis).startswith('auto_check:'):
                auto_ids.append(fv_id)
                auto_bases.append(fv_basis)
            else:
                manual_ids.append(fv_id)
                manual_bases.append(fv_basis)
        elif fv_matched is False:
            mismatched_ids.append(fv_id)
            mismatched_bases.append(fv_basis)

    has_conflict = bool(mismatched_ids)
    if has_conflict:
        verify_status = 'mismatch'
    elif manual_ids:
        verify_status = 'verified'
    elif auto_ids:
        verify_status = 'auto_verified'
    else:
        verify_status = 'declared'

    matched_ids = manual_ids + auto_ids
    matched_bases = manual_bases + auto_bases
    return {
        'verify_status': verify_status,
        'verify_status_zh': VERIFY_STATUS_LABELS_ZH[verify_status],
        'has_conflict': has_conflict,
        'all_ids': matched_ids + mismatched_ids,
        'matched_ids': matched_ids,
        'matched_bases': matched_bases,
        'manual_ids': manual_ids,
        'auto_ids': auto_ids,
        'mismatched_ids': mismatched_ids,
        'mismatched_bases': mismatched_bases,
    }


def apply_crosscheck_verification(
    db_path: Path | str,
    snapshot_id: str,
    crosscheck: Path | str | dict,
    *,
    basis: str = 'docs/annual_crosscheck.json',
    unit: str = '元',
    session_id: str | None = None,
) -> dict:
    """Bind field_sources verify_status to exact report_date, value, and dataset_sha256 records."""
    if isinstance(crosscheck, (Path, str)):
        payload = json.loads(Path(crosscheck).read_text(encoding='utf-8'))
    elif isinstance(crosscheck, dict):
        payload = crosscheck
    else:
        raise ValueError('crosscheck 必须为路径或字典')

    items = payload.get('fields') or []
    now_ts = datetime.now(timezone.utc).replace(tzinfo=None)

    checked = 0
    matched_count = 0
    mismatch_count = 0
    period_mismatched = 0
    invalid_date = 0

    def _apply() -> dict:
        nonlocal checked, matched_count, mismatch_count, period_mismatched, invalid_date
        with _connect(db_path) as con:
            info = _authorize_snapshot(con, snapshot_id, session_id=session_id)
            dataset_sha256 = info['dataset_sha256']

            con.execute('BEGIN TRANSACTION')
            try:
                # G4-2：批量预读，消除逐项 SELECT（此前每项 4–6 次 SQL 往返，是冷导入最大热点）。
                # 主查询按 items 涉及的 code/field 一次取出，建 (code, report_date, field) 内存索引。
                codes = sorted({str(i.get('code', '')).strip() for i in items} - {''})
                fields = sorted({_CROSSCHECK_FIELD_MAP.get(str(i.get('field', '')).strip()) for i in items} - {None})
                main_rows: dict[tuple[str, date, str], tuple] = {}
                years_seen: set[tuple[str, int]] = set()
                if codes and fields:
                    for chunk in (codes[i:i + 200] for i in range(0, len(codes), 200)):
                        rows = con.execute(
                            '''SELECT c.code, fp.report_date, fs.field,
                                      fs.company_id, fs.year, fs.raw_value, fs.raw_unit,
                                      CAST(fv.amount AS VARCHAR), fv.value_state
                               FROM field_sources fs
                               JOIN companies c ON c.company_id = fs.company_id
                               JOIN financial_periods fp
                                 ON fp.snapshot_id = fs.snapshot_id
                                AND fp.company_id = fs.company_id
                                AND fp.year = fs.year
                               JOIN financial_values fv
                                 ON fv.snapshot_id = fs.snapshot_id
                                AND fv.company_id = fs.company_id
                                AND fv.year = fs.year
                                AND fv.field = fs.field
                               WHERE fs.snapshot_id = ? AND c.code IN (SELECT * FROM UNNEST(?))
                                 AND fs.field IN (SELECT * FROM UNNEST(?))''',
                            [snapshot_id, chunk, fields]).fetchall()
                        for code, rep_date, fld, cid, yr, raw_v, raw_u, amt, vstate in rows:
                            main_rows[(code, rep_date, fld)] = (cid, yr, raw_v, raw_u, amt, vstate)
                    yr_rows = con.execute(
                        '''SELECT c.code, fp.year FROM financial_periods fp
                           JOIN companies c ON c.company_id = fp.company_id
                           WHERE fp.snapshot_id = ?''', [snapshot_id]).fetchall()
                    years_seen = {(r[0], int(r[1])) for r in yr_rows}

                # 既有核验行按 (company_id, year, field) 分组预读（顺序与原 ORDER BY 一致），
                # 插入后在内存同步维护。聚合结果只取决于集合成员，与行顺序无关。
                fv_groups: dict[tuple[str, int, str], list[tuple]] = {}
                for vr in con.execute(
                        '''SELECT verification_id, report_date, matched, dataset_sha256,
                                  verified_raw_value, verified_unit, basis, company_id, year, field, verified_at
                           FROM field_verifications WHERE snapshot_id = ?
                           ORDER BY verified_at ASC, verification_id ASC''', [snapshot_id]).fetchall():
                    fv_groups.setdefault((vr[7], int(vr[8]), vr[9]), []).append(vr[:7])

                verification_rows: dict[str, tuple] = {}
                statuses: dict[tuple[str, int, str], str] = {}
                for item in items:
                    std_field = _CROSSCHECK_FIELD_MAP.get(str(item.get('field', '')).strip())
                    if not std_field:
                        continue

                    parsed_date = _parse_strict_iso_date(item.get('date'))
                    if parsed_date is None:
                        invalid_date += 1
                        continue

                    code = str(item.get('code', '')).strip()
                    found = main_rows.get((code, parsed_date, std_field))
                    if found is None:
                        # Period mismatch (e.g., 2022-06-30 vs 2022-12-31) must never verify or pollute existing rows.
                        if (code, parsed_date.year) in years_seen:
                            period_mismatched += 1
                        continue

                    company_id, year, raw_value, raw_unit, amount_val, val_state = found
                    f_report_date = parsed_date
                    if raw_value is None or amount_val is None:
                        if (
                            item.get('value_state') in ('not_separately_reported', 'not_disclosed', 'api_missing')
                            and item.get('report_value') is None
                            and item.get('api_value') is None
                            and 'match' in item
                        ):
                            checked += 1
                            matched = bool(item.get('match')) and (unit == raw_unit)
                            if matched:
                                matched_count += 1
                            else:
                                mismatch_count += 1
                            verified_raw_str = '__MISSING__'
                            verified_amt_str = '0.00'
                        else:
                            continue
                    else:
                        checked += 1
                        try:
                            raw_dec = Decimal(str(raw_value))
                            rep_dec = Decimal(str(item.get('report_value')))
                            api_dec = Decimal(str(item.get('api_value')))
                            values_match = (rep_dec == raw_dec) and (api_dec == raw_dec)
                        except (InvalidOperation, TypeError):
                            values_match = False

                        matched = bool(item.get('match')) and (unit == raw_unit) and values_match
                        if matched:
                            matched_count += 1
                        else:
                            mismatch_count += 1
                        verified_raw_str = str(raw_value)
                        verified_amt_str = str(amount_val)

                    verification_id = _short_hash(f'{snapshot_id}|{company_id}|{year}|{std_field}|{basis}')
                    verification_rows[verification_id] = (
                        verification_id,
                        snapshot_id,
                        dataset_sha256,
                        company_id,
                        year,
                        parsed_date,
                        std_field,
                        verified_raw_str,
                        verified_amt_str,
                        raw_unit,
                        str(item.get('notice_date') or ''),
                        basis,
                        matched,
                        now_ts,
                    )
                    gkey = (company_id, year, std_field)
                    group = [r for r in fv_groups.get(gkey, []) if r[0] != verification_id]
                    group.append((verification_id, parsed_date, matched, dataset_sha256,
                                  verified_raw_str, raw_unit, basis))
                    fv_groups[gkey] = group
                    agg = _aggregate_field_verifications(
                        group,
                        dataset_sha256=dataset_sha256,
                        report_date=f_report_date,
                        raw_value=raw_value,
                        raw_unit=raw_unit,
                    )
                    statuses[gkey] = agg['verify_status']

                # 同一条目重复出现时以最后一次为准，与逐条先删后写的结果一致。
                if verification_rows:
                    con.execute('DELETE FROM field_verifications WHERE verification_id IN (SELECT UNNEST(?))',
                                [list(verification_rows)])
                _bulk_insert(con, 'field_verifications', (
                    ('verification_id', 'VARCHAR'), ('snapshot_id', 'VARCHAR'), ('dataset_sha256', 'VARCHAR'),
                    ('company_id', 'VARCHAR'), ('year', 'INT'), ('report_date', 'DATE'), ('field', 'VARCHAR'),
                    ('verified_raw_value', 'VARCHAR'), ('verified_amount', 'VARCHAR'), ('verified_unit', 'VARCHAR'),
                    ('report_version', 'VARCHAR'), ('basis', 'VARCHAR'), ('matched', 'BOOLEAN'),
                    ('verified_at', 'TIMESTAMP'),
                ), list(verification_rows.values()))
                if statuses:
                    con.execute(
                        '''UPDATE field_sources AS fs SET verify_status = u.status
                           FROM (SELECT UNNEST(CAST(? AS VARCHAR[])) AS company_id, UNNEST(CAST(? AS INT[])) AS year,
                                        UNNEST(CAST(? AS VARCHAR[])) AS field, UNNEST(CAST(? AS VARCHAR[])) AS status) u
                           WHERE fs.snapshot_id = ? AND fs.company_id = u.company_id
                             AND fs.year = u.year AND fs.field = u.field''',
                        [[k[0] for k in statuses], [k[1] for k in statuses], [k[2] for k in statuses],
                         list(statuses.values()), snapshot_id])
                con.execute('COMMIT')
            except Exception:
                con.execute('ROLLBACK')
                raise

        return {
            'snapshot_id': snapshot_id,
            'checked': checked,
            'matched': matched_count,
            'mismatched': mismatch_count,
            'period_mismatched': period_mismatched,
            'invalid_date': invalid_date,
            'basis': basis,
        }

    return run_db_write(db_path, _apply)


def get_snapshot_coverage(
    db_path: Path | str,
    snapshot_id: str,
    session_id: str | None = None,
) -> dict:
    """Return read-only coverage summary frozen within this snapshot."""
    with _connect(db_path, read_only=True) as con:
        info = _authorize_snapshot(con, snapshot_id, session_id=session_id)
        years_rows = con.execute(
            'SELECT DISTINCT year FROM financial_periods WHERE snapshot_id = ? ORDER BY year',
            [snapshot_id],
        ).fetchall()
        years = [int(r[0]) for r in years_rows]
        year_set = set(years)
        adjacent_years = [yr for yr in years if (yr - 1) in year_set and (yr + 1) in year_set]

        industries_by_year: dict[int, list[str]] = {}
        sub_industries_by_year: dict[int, list[str]] = {}
        for yr in years:
            ind_rows = con.execute(
                '''SELECT DISTINCT industry_name
                   FROM financial_periods
                   WHERE snapshot_id = ? AND year = ?
                   ORDER BY industry_name''',
                [snapshot_id, yr],
            ).fetchall()
            industries_by_year[yr] = [r[0] for r in ind_rows]
            sub_rows = con.execute(
                '''SELECT DISTINCT sub_industry
                   FROM financial_periods
                   WHERE snapshot_id = ? AND year = ? AND sub_industry IS NOT NULL
                   ORDER BY sub_industry''',
                [snapshot_id, yr],
            ).fetchall()
            if sub_rows:
                sub_industries_by_year[yr] = [r[0] for r in sub_rows]

        field_set = {
            r[0]
            for r in con.execute(
                '''SELECT DISTINCT field
                   FROM financial_values
                   WHERE snapshot_id = ? AND amount IS NOT NULL''',
                [snapshot_id],
            ).fetchall()
        }
        available_fields = [f for f in ALL_REGISTERED_FIELDS if f in field_set]

        company_count = con.execute(
            'SELECT count(DISTINCT company_id) FROM financial_periods WHERE snapshot_id = ?',
            [snapshot_id],
        ).fetchone()[0]

        comp_period_rows = con.execute(
            '''SELECT c.code, fp.year, fp.display_name, fp.industry_name, fp.sub_industry
               FROM financial_periods fp
               JOIN companies c ON c.company_id = fp.company_id
               WHERE fp.snapshot_id = ?
               ORDER BY c.code, fp.year''',
            [snapshot_id],
        ).fetchall()
        comp_map: dict[str, dict] = {}
        for r_code, r_yr, r_name, r_ind, r_sub in comp_period_rows:
            entry = comp_map.setdefault(
                str(r_code),
                {
                    'code': str(r_code),
                    'name': r_name,
                    'industry': r_ind,
                    'sub_industry': r_sub,
                    'years': [],
                },
            )
            entry['name'] = r_name
            entry['industry'] = r_ind
            if r_sub is not None:
                entry['sub_industry'] = r_sub
            entry['years'].append(int(r_yr))
        companies_list = sorted(comp_map.values(), key=lambda c: c['code'])

    return {
        'snapshot_id': info['snapshot_id'],
        'sample': info['sample_key'] or info['snapshot_id'],
        'sample_key': info['sample_key'],
        'years': years,
        'adjacent_years': adjacent_years,
        'industries_by_year': industries_by_year,
        'sub_industries_by_year': sub_industries_by_year,
        'available_fields': available_fields,
        'company_count': int(company_count),
        'companies': companies_list,
        'unit': info['unit'],
        'scope': info['scope'],
        'industry_standard': info['industry_standard'],
        'industry_version': info['industry_version'],
        'source_summary': info['source_summary'],
        'stats': json.loads(info['stats_json']) if info['stats_json'] else {},
    }


def panel_from_snapshot(
    db_path: Path | str,
    snapshot_id: str,
    year: int,
    industry: str,
    session_id: str | None = None,
) -> tuple[list, dict]:
    """Query aligned t-1, t, t+1 records frozen inside a single snapshot."""
    with _connect(db_path, read_only=True) as con:
        _authorize_snapshot(con, snapshot_id, session_id=session_id)
        selected = con.execute(
            '''SELECT c.code, t.display_name, t.industry_name,
                      b.ar, b.revenue, b.assets,
                      t.ar, t.revenue, t.assets, t.profit,
                      u.assets, u.profit
               FROM financials t
               JOIN companies c ON c.company_id = t.company_id
               LEFT JOIN financials b
                 ON b.snapshot_id = t.snapshot_id AND b.company_id = t.company_id AND b.year = t.year - 1
               LEFT JOIN financials u
                 ON u.snapshot_id = t.snapshot_id AND u.company_id = t.company_id AND u.year = t.year + 1
               WHERE t.snapshot_id = ? AND t.year = ?
               ORDER BY c.code''',
            [snapshot_id, int(year)],
        ).fetchall()

    if not any(row[2] == industry for row in selected):
        raise ValueError('基准年或行业无数据')

    valid, excluded = [], {}
    for code, name, sector, *amounts in selected:
        if sector != industry:
            excluded[code] = f'基准年行业为 {sector}，与所选 {industry} 不符'
            continue
        if None in amounts:
            excluded[code] = '缺相邻年份或必要字段'
            continue
        ar0, rev0, a0, ar, rev, a, profit, a1, profit1 = (Fraction(val) for val in amounts)
        if min(ar0, rev0, a0, a, a1) <= 0:
            excluded[code] = '基期应收、营收或资产非正'
            continue
        gap = 100 * (ar / ar0 - rev / rev0)
        now, later = 200 * profit / (a0 + a), 200 * profit1 / (a + a1)
        valid.append((code, name, gap, now, later))
    return valid, excluded


def run_from_snapshot(
    db_path: Path | str,
    snapshot_id: str,
    year: int = 2023,
    industry: str = '制造业',
    op: str = 'gt',
    threshold_pp: int | float = 0,
    session_id: str | None = None,
) -> dict:
    """Execute 0.1-compatible group comparison against a persisted DuckDB snapshot."""
    if op not in ('gt', 'ge') or type(threshold_pp) not in (int, float):
        raise ValueError('只支持 gt、ge 和数值门槛')
    with _connect(db_path, read_only=True) as con:
        info = _authorize_snapshot(con, snapshot_id, session_id=session_id)
    threshold = Fraction(str(threshold_pp))
    valid, excluded = panel_from_snapshot(db_path, snapshot_id, year, industry, session_id=session_id)
    records = []
    for code, name, gap, now, later in valid:
        observed = gap > threshold if op == 'gt' else gap >= threshold
        records.append(
            dict(
                code=code,
                name=name,
                gap_pp=float(gap),
                roa_pct=float(now),
                next_roa_pct=float(later),
                down=later < now,
                observed=observed,
            )
        )
    groups = []
    for flag in (True, False):
        subset = [r for r in records if r['observed'] == flag]
        k = sum(r['down'] for r in subset)
        groups.append(dict(n=len(subset), down=k, rate=k / len(subset) if subset else None))
    params = dict(year=year, industry=industry, op=op, threshold_pp=threshold_pp)
    result = dict(
        version=RULE_VERSION,
        dataset=info['dataset_sha256'],
        params=params,
        records=records,
        excluded=excluded,
        groups=groups,
    )
    result['id'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]
    return result


def get_field_provenance(
    db_path: Path | str,
    snapshot_id: str,
    code: str,
    year: int | None = None,
    session_id: str | None = None,
) -> list[dict]:
    """Retrieve one summary row per (snapshot, company, year, field) with verification IDs."""
    with _connect(db_path, read_only=True) as con:
        info = _authorize_snapshot(con, snapshot_id, session_id=session_id)
        sql = '''
            SELECT fs.company_id, c.code, f.display_name, fs.year, f.report_date,
                   fs.field, fs.raw_item, fs.raw_value, fs.raw_unit,
                   CAST(fs.unit_multiplier AS VARCHAR), fs.pages,
                   fs.comparative_col, fs.version_basis, fs.verify_status,
                   s.source_type, s.location, fv.value_state
            FROM field_sources fs
            JOIN companies c ON c.company_id = fs.company_id
            JOIN financials f
              ON f.snapshot_id = fs.snapshot_id
             AND f.company_id = fs.company_id
             AND f.year = fs.year
            JOIN sources s ON s.source_id = fs.source_id
            LEFT JOIN financial_values fv
              ON fv.snapshot_id = fs.snapshot_id
             AND fv.company_id = fs.company_id
             AND fv.year = fs.year
             AND fv.field = fs.field
            WHERE fs.snapshot_id = ? AND c.code = ?
        '''
        params: list = [snapshot_id, code]
        if year is not None:
            sql += ' AND fs.year = ?'
            params.append(int(year))
        sql += ' ORDER BY fs.year, fs.field'
        rows = con.execute(sql, params).fetchall()

        fv_sql = '''
            SELECT fv.verification_id, fv.company_id, fv.year, fv.report_date,
                   fv.field, fv.matched, fv.dataset_sha256, fv.verified_raw_value,
                   fv.verified_unit, fv.basis
            FROM field_verifications fv
            JOIN companies c ON c.company_id = fv.company_id
            WHERE fv.snapshot_id = ? AND c.code = ?
        '''
        fv_params: list = [snapshot_id, code]
        if year is not None:
            fv_sql += ' AND fv.year = ?'
            fv_params.append(int(year))
        fv_sql += ' ORDER BY fv.verified_at ASC, fv.verification_id ASC'
        fv_rows = con.execute(fv_sql, fv_params).fetchall()

    fv_by_key: dict[tuple[str, int, str], list[tuple]] = {}
    for fv_id, comp_id, fv_yr, fv_rep_date, fv_field, fv_matched, fv_sha, fv_raw_val, fv_unit, fv_basis in fv_rows:
        key = (comp_id, int(fv_yr), fv_field)
        fv_by_key.setdefault(key, []).append(
            (fv_id, fv_rep_date, fv_matched, fv_sha, fv_raw_val, fv_unit, fv_basis)
        )

    results = []
    for row in rows:
        (
            company_id, r_code, display_name, r_year, f_report_date,
            r_field, raw_item, raw_value, raw_unit, unit_mult,
            pages, comp_col, ver_basis, _raw_status, source_type, location, val_state,
        ) = row

        agg = _aggregate_field_verifications(
            fv_by_key.get((company_id, int(r_year), r_field), []),
            dataset_sha256=info['dataset_sha256'],
            report_date=f_report_date,
            raw_value=raw_value,
            raw_unit=raw_unit,
        )
        zh_status = agg['verify_status_zh']
        if agg['verify_status'] == 'declared' and raw_value is None and val_state in ('api_missing', 'missing'):
            zh_status = '接口缺失，未核对原文'

        results.append(
            {
                'code': r_code,
                'name': display_name,
                'year': r_year,
                'report_date': f_report_date.isoformat(),
                'field': r_field,
                'raw_item': raw_item,
                'raw_value': raw_value,
                'raw_unit': raw_unit,
                'unit_multiplier': unit_mult,
                'pages': pages,
                'comparative_col': comp_col,
                'version_basis': ver_basis,
                'verify_status': agg['verify_status'],
                'verify_status_zh': zh_status,
                'has_conflict': agg['has_conflict'],
                'verification_ids': agg['all_ids'],
                'matched_verification_ids': agg['matched_ids'],
                'mismatched_verification_ids': agg['mismatched_ids'],
                'verification_count': len(agg['matched_ids']),
                'verification_bases': agg['matched_bases'],
                'verification_basis': agg['matched_bases'][0] if agg['matched_bases'] else None,
                'source_type': source_type,
                'location': location,
            }
        )
    return results


def get_field_verifications(
    db_path: Path | str,
    snapshot_id: str,
    *,
    code: str | None = None,
    year: int | None = None,
    field: str | None = None,
    verification_ids: list[str] | None = None,
    session_id: str | None = None,
) -> list[dict]:
    """Retrieve detailed field_verifications records separately from field summaries."""
    if verification_ids is not None and not verification_ids:
        with _connect(db_path, read_only=True) as con:
            _authorize_snapshot(con, snapshot_id, session_id=session_id)
        return []

    with _connect(db_path, read_only=True) as con:
        _authorize_snapshot(con, snapshot_id, session_id=session_id)
        sql = '''
            SELECT fv.verification_id, fv.snapshot_id, fv.dataset_sha256,
                   c.code, fv.year, fv.report_date, fv.field,
                   fv.verified_raw_value, CAST(fv.verified_amount AS VARCHAR),
                   fv.verified_unit, fv.report_version, fv.basis,
                   fv.matched, fv.verified_at
            FROM field_verifications fv
            JOIN companies c ON c.company_id = fv.company_id
            WHERE fv.snapshot_id = ?
        '''
        params: list = [snapshot_id]
        if code is not None:
            sql += ' AND c.code = ?'
            params.append(code)
        if year is not None:
            sql += ' AND fv.year = ?'
            params.append(int(year))
        if field is not None:
            sql += ' AND fv.field = ?'
            params.append(field)
        if verification_ids is not None:
            placeholders = ','.join('?' for _ in verification_ids)
            sql += f' AND fv.verification_id IN ({placeholders})'
            params.extend(verification_ids)
        sql += ' ORDER BY fv.year, fv.field, fv.verified_at, fv.verification_id'
        rows = con.execute(sql, params).fetchall()

    return [
        {
            'verification_id': r[0],
            'snapshot_id': r[1],
            'dataset_sha256': r[2],
            'code': r[3],
            'year': r[4],
            'report_date': r[5].isoformat(),
            'field': r[6],
            'verified_raw_value': r[7],
            'verified_amount': r[8],
            'verified_unit': r[9],
            'report_version': r[10],
            'basis': r[11],
            'matched': bool(r[12]),
            'verified_at': r[13].isoformat(),
        }
        for r in rows
    ]


def save_period_snapshot(db_path, facts):
    """Opt-in B1 side table. Does not migrate or overwrite any existing annual snapshot."""
    from .periods import VERSION, encode, snapshot_id
    payloads = sorted({encode(f) for f in facts})
    if not payloads:
        raise ValueError('期间快照为空')
    key = snapshot_id(payloads)

    def _write() -> None:
        with _connect(db_path) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS period_snapshots_v1 (
                        snapshot_id VARCHAR PRIMARY KEY, schema_version VARCHAR NOT NULL,
                        payloads VARCHAR[] NOT NULL)""")
            con.execute('INSERT INTO period_snapshots_v1 VALUES (?, ?, ?) ON CONFLICT DO NOTHING',
                        [key, VERSION, payloads])

    run_db_write(db_path, _write)  # 与其他写入一样走统一写入口（B0 约定）
    return key


def load_period_snapshot(db_path, key, *, as_of=None, policy='latest'):
    from .periods import VERSION, decode, select_disclosures, snapshot_id
    with _connect(db_path, read_only=True) as con:
        row = con.execute('SELECT schema_version, payloads FROM period_snapshots_v1 WHERE snapshot_id=?',
                          [key]).fetchone()
    if not row:
        raise KeyError(key)
    if row[0] != VERSION or snapshot_id(row[1]) != key:
        raise ValueError('期间快照版本或摘要不符')
    facts = [decode(p) for p in row[1]]
    return facts if as_of is None else select_disclosures(facts, as_of=as_of, policy=policy)
