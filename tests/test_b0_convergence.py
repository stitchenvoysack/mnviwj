"""B0 acceptance tests: StudyService logic convergence, InMemory/DuckDB parity, single write gate, and 8-thread concurrency."""
from __future__ import annotations

import ast
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

import duckdb
import pytest

import finance_lab.study_service as ss
from finance_lab.samples import load_sample
from finance_lab.storage import get_snapshot_coverage, import_snapshot
from finance_lab.study_service import DuckDBStudyStore, InMemoryStudyStore, StudyService

ROOT = Path(__file__).resolve().parents[1]
_ID_RE = re.compile(r'^(ST|PL|CL|RS|OP)_[0-9a-f]+$')


def _normalize_ids(obj):
    if isinstance(obj, dict):
        return {k: _normalize_ids(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_normalize_ids(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_normalize_ids(v) for v in obj)
    if isinstance(obj, str) and _ID_RE.match(obj):
        prefix = obj.split('_', 1)[0]
        return f'<{prefix}>'
    return obj


def _run_parity_script(svc: StudyService, *, sid_demo: str, ctx_demo: dict, sid_ann: str, ctx_ann: dict) -> dict:
    dk_demo = 'demo|2023|制造业'
    dk_ann = 'annual|2023|白酒样本'

    p_clar = svc.parse_question('s_b0', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='制造业2023年应收比营收至少快 10%，次年ROA更容易下降吗？')
    svc.cancel_candidate('s_b0', snapshot_id=sid_demo, dataset_key=dk_demo)

    svc.parse_question('s_b0', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='制造业2023年应收比营收至少快 10%，次年ROA更容易下降吗？')
    p1 = svc.parse_question('s_b0', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='按百分点算')
    c1 = svc.confirm_and_execute(
        's_b0',
        snapshot_id=sid_demo,
        dataset_key=dk_demo,
        context=ctx_demo,
        candidate_digest=p1['candidate_digest'],
        operation_id=p1['operation_id'],
        expected_revision=p1['expected_revision'],
    )
    t1 = svc.trace_result('s_b0', result_id=c1['execution']['e1']['result_id'])

    # Replay same operation_id -> idempotent
    c1_replay = svc.confirm_and_execute(
        's_b0',
        snapshot_id=sid_demo,
        dataset_key=dk_demo,
        context=ctx_demo,
        candidate_digest=p1['candidate_digest'],
        operation_id=p1['operation_id'],
        expected_revision=p1['expected_revision'],
    )

    p2 = svc.parse_question('s_b0', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='把门槛改成至少20个百分点')
    c2 = svc.confirm_and_execute(
        's_b0',
        snapshot_id=sid_demo,
        dataset_key=dk_demo,
        context=ctx_demo,
        candidate_digest=p2['candidate_digest'],
        operation_id=p2['operation_id'],
        expected_revision=p2['expected_revision'],
    )
    t2 = svc.trace_result('s_b0', result_id=c2['execution']['e1']['result_id'])

    p_bad = svc.parse_question('s_b0', snapshot_id=sid_demo, dataset_key=dk_demo, context=ctx_demo, question='年份改成2019年')
    svc.parse_question('s_b0', snapshot_id=sid_ann, dataset_key=dk_ann, context=ctx_ann, question='应收比营收涨得快的公司，次年ROA更容易下降吗？')
    ws_demo_back = svc.open_workspace('s_b0', snapshot_id=sid_demo, dataset_key=dk_demo)
    exp = svc.export_study('s_b0', study_id=c2['study_id'])

    return _normalize_ids(
        {
            'clar_status': p_clar['candidate']['status'],
            'c1': c1,
            'c1_replay': c1_replay,
            't1': t1,
            'c2': c2,
            't2': t2,
            'bad_status': p_bad['candidate']['status'],
            'ws_demo_back': ws_demo_back,
            'export_revision': exp['revision'],
            'export_result_count': len(exp['result_ids']),
        }
    )


def test_b0_store_parity_across_memory_and_duckdb(tmp_path: Path):
    demo_blob, _, demo_meta = load_sample('demo')
    ann_blob, _, ann_meta = load_sample('annual')

    db_path = tmp_path / 'parity.duckdb'
    sid_demo_db = import_snapshot(db_path, demo_blob, demo_meta, sample_key='demo')['snapshot_id']
    sid_ann_db = import_snapshot(db_path, ann_blob, ann_meta, sample_key='annual')['snapshot_id']
    ctx_demo_db = {**get_snapshot_coverage(db_path, sid_demo_db, session_id='s_b0'), 'sample': 'demo', 'session_id': 's_b0'}
    ctx_ann_db = {**get_snapshot_coverage(db_path, sid_ann_db, session_id='s_b0'), 'sample': 'annual', 'session_id': 's_b0'}
    duck_out = _run_parity_script(
        StudyService(DuckDBStudyStore(db_path)),
        sid_demo=sid_demo_db,
        ctx_demo=ctx_demo_db,
        sid_ann=sid_ann_db,
        ctx_ann=ctx_ann_db,
    )

    mem_store = InMemoryStudyStore(blobs_by_snapshot={sid_demo_db: demo_blob, sid_ann_db: ann_blob})
    mem_out = _run_parity_script(
        StudyService(mem_store),
        sid_demo=sid_demo_db,
        ctx_demo=deepcopy(ctx_demo_db),
        sid_ann=sid_ann_db,
        ctx_ann=deepcopy(ctx_ann_db),
    )

    assert duck_out == mem_out


def test_b0_8thread_same_operation_idempotency_and_concurrent_sessions(tmp_path: Path):
    demo_blob, _, demo_meta = load_sample('demo')
    db_path = tmp_path / 'b0_concurrency.duckdb'
    sid_demo = import_snapshot(db_path, demo_blob, demo_meta, sample_key='demo')['snapshot_id']
    svc = StudyService(DuckDBStudyStore(db_path))

    # 1. 8 threads submit the exact same operation_id concurrently
    ctx_same = {**get_snapshot_coverage(db_path, sid_demo, session_id='same_op'), 'sample': 'demo', 'session_id': 'same_op'}
    parsed = svc.parse_question(
        'same_op',
        snapshot_id=sid_demo,
        dataset_key='demo|2023|制造业',
        context=ctx_same,
        question='制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？',
    )

    def _confirm_same(_i: int) -> dict:
        return svc.confirm_and_execute(
            'same_op',
            snapshot_id=sid_demo,
            dataset_key='demo|2023|制造业',
            context=ctx_same,
            candidate_digest=parsed['candidate_digest'],
            operation_id=parsed['operation_id'],
            expected_revision=parsed['expected_revision'],
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        same_results = list(pool.map(_confirm_same, range(8)))

    assert len(same_results) == 8
    fresh_runs = [r for r in same_results if r['idempotent_replay'] is False]
    replays = [r for r in same_results if r['idempotent_replay'] is True]
    assert len(fresh_runs) == 1 and len(replays) == 7
    result_ids = {r['execution']['e1']['result_id'] for r in same_results}
    assert len(result_ids) == 1
    study_id = same_results[0]['study_id']

    with duckdb.connect(str(db_path), read_only=True) as con:
        assert con.execute('SELECT COUNT(*) FROM plans WHERE study_id = ?', [study_id]).fetchone()[0] == 1
        assert con.execute('SELECT COUNT(*) FROM members WHERE plan_id IN (SELECT plan_id FROM plans WHERE study_id = ?)', [study_id]).fetchone()[0] == 6
        assert con.execute('SELECT COUNT(*) FROM results WHERE result_id = ?', [next(iter(result_ids))]).fetchone()[0] == 1

    # 2. 8 threads execute distinct operations concurrently
    def _run_distinct(i: int) -> str:
        sess = f'worker_{i}'
        ctx = {**get_snapshot_coverage(db_path, sid_demo, session_id=sess), 'sample': 'demo', 'session_id': sess}
        p = svc.parse_question(
            sess,
            snapshot_id=sid_demo,
            dataset_key='demo|2023|制造业',
            context=ctx,
            question='制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？',
        )
        c = svc.confirm_and_execute(
            sess,
            snapshot_id=sid_demo,
            dataset_key='demo|2023|制造业',
            context=ctx,
            candidate_digest=p['candidate_digest'],
            operation_id=p['operation_id'],
            expected_revision=p['expected_revision'],
        )
        tr = svc.trace_result(sess, result_id=c['execution']['e1']['result_id'])
        assert len(tr['members']) == 6
        return c['execution']['e1']['result_id']

    with ThreadPoolExecutor(max_workers=8) as pool:
        distinct_rids = list(pool.map(_run_distinct, range(8)))
    assert len(set(distinct_rids)) == 8


def test_b0_architecture_guards_single_write_gate_and_thin_stores():
    assert not hasattr(InMemoryStudyStore, 'execute_and_commit')
    assert not hasattr(DuckDBStudyStore, 'execute_and_commit')

    ss_src = (ROOT / 'finance_lab' / 'study_service.py').read_text(encoding='utf-8')
    ss_tree = ast.parse(ss_src)
    for node in ast.walk(ss_tree):
        if isinstance(node, ast.ClassDef) and node.name in ('InMemoryStudyStore', 'DuckDBStudyStore'):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Name) and inner.id == 'execute_confirmed_plan':
                    raise AssertionError(f'{node.name} must not call execute_confirmed_plan directly')

    # Verify no bare module-level or helper write _connect sits outside run_db_write / _run_write_with_lock
    for mod_name in ('storage.py', 'evidence.py', 'tools.py', 'study_service.py'):
        src = (ROOT / 'finance_lab' / mod_name).read_text(encoding='utf-8')
        tree = ast.parse(src)

        def _is_read_only_connect(with_node: ast.With) -> bool:
            for item in with_node.items:
                call = item.context_expr
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == '_connect':
                    for kw in call.keywords:
                        if kw.arg == 'read_only' and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            return True
                    return False
            return True

        def _has_run_db_write_call(fn_node: ast.AST) -> bool:
            for n in ast.walk(fn_node):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ('run_db_write', '_run_write_with_lock'):
                    return True
            return False

        # Every top-level / method function containing a write _connect must wrap it in run_db_write
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Only inspect top-level / class-level functions (not inner _op callbacks)
                if node.name.startswith('_') and node.name in ('_op', '_do_import', '_apply', '_create', '_persist_exec', '_check_owner_and_record', '_persist_claim', '_write_call', '_update_chart', '_write', '_clear', '_persist'):
                    continue
                direct_write_connect = False
                for child in ast.walk(node):
                    if isinstance(child, ast.With) and _is_read_only_connect(child) is False:
                        direct_write_connect = True
                        break
                if direct_write_connect:
                    assert _has_run_db_write_call(node), f'{mod_name}:{node.name} opens a write _connect without run_db_write'


@pytest.mark.parametrize('followup', [False, True])
@pytest.mark.parametrize(
    'fault_sql',
    [
        'INSERT INTO study_operations',
        'INSERT OR REPLACE INTO study_state',
        'INSERT OR REPLACE INTO study_drafts',
    ],
)
def test_b0_atomic_rollback_all_fault_points(tmp_path: Path, monkeypatch, followup: bool, fault_sql: str):
    demo_blob, _, demo_meta = load_sample('demo')
    db_path = tmp_path / 'atomic_faults.duckdb'
    sid = import_snapshot(db_path, demo_blob, demo_meta, sample_key='demo')['snapshot_id']
    svc = StudyService(DuckDBStudyStore(db_path))
    ctx = {**get_snapshot_coverage(db_path, sid, session_id='s_atom'), 'sample': 'demo', 'session_id': 's_atom'}
    dk = 'demo|2023|制造业'

    p = svc.parse_question('s_atom', snapshot_id=sid, dataset_key=dk, context=ctx, question='制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？')
    if followup:
        svc.confirm_and_execute(
            's_atom',
            snapshot_id=sid,
            dataset_key=dk,
            context=ctx,
            candidate_digest=p['candidate_digest'],
            operation_id=p['operation_id'],
            expected_revision=p['expected_revision'],
        )
        p = svc.parse_question('s_atom', snapshot_id=sid, dataset_key=dk, context=ctx, question='把门槛改成至少20个百分点')

    def _snapshot_counts() -> dict[str, int]:
        tables = ('studies', 'plans', 'members', 'calls', 'results', 'study_operations', 'study_state', 'study_drafts')
        with ss._connect(db_path, read_only=True) as con:
            return {t: con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in tables}

    ws_before = svc.open_workspace('s_atom', snapshot_id=sid, dataset_key=dk)
    counts_before = _snapshot_counts()

    orig_connect = ss._connect

    @contextmanager
    def _fault_connect(*args, **kwargs):
        with orig_connect(*args, **kwargs) as con:
            class _Proxy:
                def execute(self, sql, *a, **kw):
                    if fault_sql in sql:
                        raise RuntimeError(f'simulated fault at {fault_sql}')
                    return con.execute(sql, *a, **kw)

                def __getattr__(self, item):
                    return getattr(con, item)

            yield _Proxy()

    with monkeypatch.context() as mp:
        mp.setattr(ss, '_connect', _fault_connect)
        with pytest.raises(RuntimeError, match='simulated fault'):
            svc.confirm_and_execute(
                's_atom',
                snapshot_id=sid,
                dataset_key=dk,
                context=ctx,
                candidate_digest=p['candidate_digest'],
                operation_id=p['operation_id'],
                expected_revision=p['expected_revision'],
            )

    assert _snapshot_counts() == counts_before
    ws_after_fail = svc.open_workspace('s_atom', snapshot_id=sid, dataset_key=dk)
    assert ws_after_fail['revision'] == ws_before['revision']
    assert ws_after_fail['last_result_id'] == ws_before['last_result_id']

    # Single retry after transient rollback succeeds cleanly with exactly +1 result
    retried = svc.confirm_and_execute(
        's_atom',
        snapshot_id=sid,
        dataset_key=dk,
        context=ctx,
        candidate_digest=p['candidate_digest'],
        operation_id=p['operation_id'],
        expected_revision=p['expected_revision'],
    )
    assert retried['idempotent_replay'] is False
    assert _snapshot_counts()['results'] == counts_before['results'] + 1


@pytest.mark.parametrize('store_kind', ['memory', 'duckdb'])
def test_b0_delayed_replay_preserves_new_draft(store_kind: str, tmp_path: Path):
    demo_blob, _, demo_meta = load_sample('demo')
    db_path = tmp_path / 'replay_draft.duckdb'
    sid = import_snapshot(db_path, demo_blob, demo_meta, sample_key='demo')['snapshot_id']
    ctx = {**get_snapshot_coverage(db_path, sid, session_id='s_rep'), 'sample': 'demo', 'session_id': 's_rep'}
    store = DuckDBStudyStore(db_path) if store_kind == 'duckdb' else InMemoryStudyStore(blobs_by_snapshot={sid: demo_blob})
    svc = StudyService(store)
    dk = 'demo|2023|制造业'

    q = '制造业2023年应收增速高于营收增速的公司，次年ROA更容易下降吗？'
    pa = svc.parse_question('s_rep', snapshot_id=sid, dataset_key=dk, context=ctx, question=q)
    first = svc.confirm_and_execute(
        's_rep',
        snapshot_id=sid,
        dataset_key=dk,
        context=ctx,
        candidate_digest=pa['candidate_digest'],
        operation_id=pa['operation_id'],
        expected_revision=pa['expected_revision'],
    )

    # Reset workspace, parse B without confirming, then receive delayed replay of A
    svc.reset_workspace('s_rep', dataset_key=dk)
    pb = svc.parse_question('s_rep', snapshot_id=sid, dataset_key=dk, context=ctx, question=q)
    assert pb['operation_id'] != pa['operation_id']

    replayed = svc.confirm_and_execute(
        's_rep',
        snapshot_id=sid,
        dataset_key=dk,
        context=ctx,
        candidate_digest=pa['candidate_digest'],
        operation_id=pa['operation_id'],
        expected_revision=pa['expected_revision'],
    )
    assert replayed['idempotent_replay'] is True
    assert replayed['study_id'] == first['study_id']

    # Active workspace draft B must remain completely intact and confirmable into a new study_id
    ws_b = svc.open_workspace('s_rep', snapshot_id=sid, dataset_key=dk)
    assert (ws_b['pending_candidate'] or {}).get('operation_id') == pb['operation_id']
    confirmed_b = svc.confirm_and_execute(
        's_rep',
        snapshot_id=sid,
        dataset_key=dk,
        context=ctx,
        candidate_digest=pb['candidate_digest'],
        operation_id=pb['operation_id'],
        expected_revision=pb['expected_revision'],
    )
    assert confirmed_b['idempotent_replay'] is False
    assert confirmed_b['study_id'] != first['study_id']
