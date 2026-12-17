# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G3-3 迁移核验。旧执行器仅在测试中作为独立对照。"""
import pytest

from finance_lab.ops.engine import validate_program, OpsValidationError
from finance_lab.ops.compile import compile_task_plan
from finance_lab.ops.confirmed import execute
from finance_lab.ops.equivalence import generate_plans
from finance_lab.ops.panel import Panel
from finance_lab.compat.task_executor import execute_extended_dsl
from finance_lab.samples import load_sample
from finance_lab.storage import RULE_VERSION
from finance_lab.tasks import get_task


@pytest.mark.parametrize('sample', ['c15', 'us_sic3711'])
def test_ops_projection_matches_independent_tasks(sample):
    blob, _, meta = load_sample(sample)
    panel = Panel.from_blob(blob, meta)
    seen = set()
    for plan in generate_plans(panel, sample):
        errors = validate_program(compile_task_plan(plan), panel)
        if errors:
            with pytest.raises(OpsValidationError) as exc:
                execute(plan, get_task(plan['task']), blob, meta, 'general', RULE_VERSION)
            assert exc.value.errors == errors
            continue
        legacy = execute_extended_dsl(plan, blob=blob, db_path=None, snapshot_id=None,
                                       session_id=None, exclude_set=set())
        got, saved = execute(plan, get_task(plan['task']), blob, meta, 'general', RULE_VERSION)
        assert got == legacy, plan
        assert saved['entry']['status'] == 'replayable'
        if plan['task'] in ('screen', 'compare', 'dupont'):
            assert saved['input_values']
            assert all(v['value'] is not None or v['missing_reason'] for v in saved['input_values'])
        seen.add(plan['task'])
    assert seen == {'company_lookup', 'peer_compare', 'screen', 'compare', 'dupont'}


def test_standard_compare_preserves_legacy_id_and_replays():
    from finance_lab.core import run
    from finance_lab.ops.quick_record import verify_entry
    blob, _, meta = load_sample('demo')
    plan = dict(task='compare', year=2023, industry='制造业',
                group_by=dict(metric='ar_minus_revenue_growth_pp', op='gt', threshold_pp=0),
                outcome=dict(metric='roa', horizon=1, event='decrease'), summary='event_rate')
    result, saved = execute(plan, get_task('compare'), blob, meta, 'general', RULE_VERSION, standard=True)
    assert result == run(blob)
    assert verify_entry(saved['entry'], plan, [], result, blob, meta) == []
    result['groups'][0]['down'] += 1
    assert verify_entry(saved['entry'], plan, [], result, blob, meta)


def test_reopen_export_does_not_run_ops(tmp_path, monkeypatch):
    from tests.test_g2_13_export import _quick
    from finance_lab.ops import engine
    from finance_lab.ops.confirmed import read_entry
    from finance_lab.storage import _connect
    from finance_lab.study_service import DuckDBStudyStore, StudyService
    svc, confirmed, blob, meta = _quick(tmp_path, '2024年贵州茅台的毛利率和净利率是多少')
    sid = confirmed['study_id']
    rid = confirmed['execution']['e1']['result_id']
    db = svc.store.db_path
    assert '_ops' not in confirmed['execution']
    monkeypatch.setattr(engine._Runner, '__init__', lambda *a, **kw: pytest.fail('重新运行了 Ops'))
    assert read_entry(db, sid, rid, blob, meta)['status'] == 'replayable'
    assert StudyService(DuckDBStudyStore(db)).export_study('s1', study_id=sid)['zip_bytes']
    with pytest.raises(ValueError):
        read_entry(db, sid, rid, blob, {**meta, 'currency': 'EUR'})
    with _connect(db) as con:
        con.execute("UPDATE quick_ops SET digest = 'bad'")
    with pytest.raises(ValueError):
        read_entry(db, sid, rid, blob, meta)
