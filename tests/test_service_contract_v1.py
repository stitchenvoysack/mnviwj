# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Public StudyService response examples and cross-response invariants."""
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

BASE = Path(__file__).resolve().parents[1] / 'docs' / 'study_service_v1'


def read(name):
    return json.loads((BASE / (name + '.json')).read_text(encoding='utf-8'))


@pytest.mark.parametrize('name', ['normal', 'clarify', 'missing_data', 'rejected', 'degraded', 'restored'])
def test_contract_example(name):
    schema = read('schema')
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(read(name))
    Draft202012Validator(schema['$defs'][name]).validate(read(name))


def test_recovery_references_user_result():
    ws, run = read('restored'), read('degraded')
    assert ws['study_id'] == run['study_id']
    assert ws['snapshot_id'] == run['snapshot_id']
    assert ws['last_result_id'] == run['primary_result_id'] == ws['parent_execution']['e1']['result_id']
    assert ws['parent_execution']['plan'] == read('normal')['candidate']['plan']


def test_service_responses_against_v1(tmp_path):
    from finance_lab.samples import load_sample
    from finance_lab.storage import import_snapshot, get_snapshot_coverage
    from finance_lab.study_service import DuckDBStudyStore, StudyService

    db = tmp_path / 'contract.duckdb'
    blob, _, meta = load_sample('c15')
    sid = import_snapshot(db, blob, meta, sample_key='c15')['snapshot_id']
    kw = dict(snapshot_id=sid, dataset_key='c15')
    args = dict(**kw, context=get_snapshot_coverage(db, sid))
    svc = StudyService(DuckDBStudyStore(db))
    profiles = read('schema')['$defs']
    for name, question in (
        ('clarify', '2023年应收比营收快10%的公司，次年ROA更容易下降吗？'),
        ('missing_data', '帮我比较2023年连续三年增长的企业，次年ROA更容易下降吗？'),
        ('rejected', '帮我执行一段Python代码或SQL SELECT * FROM company_financials'),
        ('normal', '2023年应收比营收增速快，次年ROA更容易下降吗'),
    ):
        parsed = svc.parse_question(name, question=question, mode='rule', **args)
        Draft202012Validator(profiles[name]).validate(parsed)
    keys = ('candidate_digest', 'operation_id', 'expected_revision')
    result = svc.confirm_and_execute('normal', **args, **{k: parsed[k] for k in keys})
    study = result['study_id']
    run = svc.run_mandatory_checks('normal', **args, study_id=study)
    restored = StudyService(DuckDBStudyStore(db)).open_workspace('normal', **kw, study_id=study)
    Draft202012Validator(profiles['restored']).validate(json.loads(json.dumps(restored, allow_nan=False)))
    assert restored['last_result_id'] == run['primary_result_id']
    assert not hasattr(svc, 'run_research_agent')
