# free signals: https://194-242-56-10.sslip.io/m/gh
import pytest
from fastapi.testclient import TestClient

from finance_lab import question_log
from finance_lab.api import create_app
from finance_lab.research_directory import ResearchDirectory
from finance_lab.research_migration import migrate_directory


def _outcome(directory, project_id, year, *, status='done', with_run=True):
    run_id = f'RR_{year}' if with_run else None
    qid = question_log.submit(directory.db_path, 's', mode='research', question=f'{year} 年秘密问题', sample='c15', run_id=run_id)
    question_log.update(directory.db_path, qid, status=status)
    entry = directory.add_entry('s', project_id, kind='research', question=f'{year} 年秘密问题', status=status,
                                question_id=qid, run_id=run_id, request_id=f'run:{run_id or qid}',
                                created_at=f'2026-{year - 2020:02d}-01T00:00:00')
    return qid, entry['entry_id']


def _client(db):
    client = TestClient(create_app(db))
    client.cookies.set('fl_session_id', 's')
    return client


def test_hiding_latest_falls_back_without_leaking_and_survives_restart_and_migration(tmp_path):
    db = tmp_path / 'visibility.duckdb'
    directory = ResearchDirectory(db)
    project = directory.create_project('s', title='2022 年秘密问题', sample='c15')
    rows = [_outcome(directory, project['project_id'], year) for year in (2022, 2023, 2024, 2025)]
    client = _client(db)
    assert client.delete('/api/v1/questions/' + rows[1][0]).status_code == 200
    middle = directory.get('s', project['project_id'])
    assert middle['project']['head_entry_id'] == rows[-1][1]
    assert [e['run_id'] for e in middle['entries']] == ['RR_2025', 'RR_2024', 'RR_2022']
    assert directory.list('s', query='2023')['total'] == 0
    assert client.delete('/api/v1/questions/' + rows[-1][0]).status_code == 200

    detail = directory.get('s', project['project_id'])
    assert detail['project']['head_entry_id'] == rows[-2][1]
    assert detail['history_total'] == 2 and len(detail['outcomes']) == 2
    assert all('2023' not in (e['question'] or '') and '2025' not in (e['question'] or '') for e in detail['entries'])
    assert directory.list('s', query='2025')['total'] == 0
    assert directory.entry('s', rows[-1][1]) is None
    assert directory.find_entry('s', run_id='RR_2025') is None
    assert directory.find_by_reference('s', run_id='RR_2025') is None
    with pytest.raises(KeyError):
        directory.save_as('s', rows[-1][1])

    restarted = _client(db)
    assert restarted.get('/api/v1/research-projects/' + project['project_id']).status_code == 200
    assert restarted.get('/api/v1/records/RR_2025').status_code == 404
    assert migrate_directory(db)['added_entries'] == 0
    assert migrate_directory(db)['added_entries'] == 0
    assert directory.get('s', project['project_id'])['project']['head_entry_id'] == rows[-2][1]


def test_unique_hidden_result_disappears_but_failed_attempt_can_be_retried(tmp_path):
    db = tmp_path / 'unique.duckdb'
    directory = ResearchDirectory(db)
    project = directory.create_project('s', title='唯一成果', sample='c15')
    qid, _ = _outcome(directory, project['project_id'], 2025)
    client = _client(db)
    assert client.delete('/api/v1/questions/' + qid).status_code == 200
    assert directory.list('s')['total'] == 0
    assert client.get('/api/v1/research-projects/' + project['project_id']).status_code == 404

    attempted = directory.create_project('s', title='有待处理尝试', sample='c15')
    done_qid, _ = _outcome(directory, attempted['project_id'], 2024)
    failed_qid, failed_entry = _outcome(directory, attempted['project_id'], 2023, status='failed', with_run=False)
    assert client.delete('/api/v1/questions/' + done_qid).status_code == 200
    detail = directory.get('s', attempted['project_id'])
    assert detail['history_total'] == 1 and detail['project']['head_entry_id'] is None
    assert detail['attempts'][0]['entry_id'] == failed_entry and detail['attempts'][0]['status'] == 'failed'
    assert directory.entry('s', failed_entry)['question_id'] == failed_qid


def test_saved_copy_is_independent_but_cannot_reopen_hidden_original_link(tmp_path):
    db = tmp_path / 'copies.duckdb'
    directory = ResearchDirectory(db)
    project = directory.create_project('s', title='原研究', sample='c15')
    qid, entry_id = _outcome(directory, project['project_id'], 2024)
    copied = directory.save_as('s', entry_id)
    client = _client(db)
    assert client.delete('/api/v1/questions/' + qid).status_code == 200
    assert directory.entry('s', entry_id) is None
    assert directory.entry('s', copied['entry_id']) is not None
    assert directory.get('s', copied['project']['project_id'])['selected_entry_id'] == copied['entry_id']
    assert client.get('/api/v1/records/RR_2024').status_code == 404
    assert client.get('/api/v1/research-projects/' + copied['project']['project_id'],
                      params={'entry_id': copied['entry_id']}).status_code == 200


def test_hidden_original_question_cannot_open_copy_and_copy_can_continue(tmp_path):
    db = tmp_path / 'actual_copy.duckdb'
    client = _client(db)
    parsed = client.post('/api/v1/parse', json={
        'sample': 'c15', 'question': '2024年贵州茅台的毛利率是多少', 'mode': 'rule'}).json()
    confirmed = client.post('/api/v1/confirm', json={'sample': 'c15', **{k: parsed[k] for k in (
        'candidate_digest', 'operation_id', 'expected_revision')}}).json()
    result_id = confirmed['execution']['e1']['result_id']
    original_project = confirmed['project_id']
    copied = client.post(f'/api/v1/research-projects/{original_project}/save-as',
                         json={'entry_id': confirmed['entry_id']}).json()
    copy_project = copied['project']['project_id']
    copy_entry = copied['selected_entry_id']
    assert client.delete('/api/v1/questions/' + parsed['question_id']).status_code == 200
    assert client.get('/api/v1/records/' + result_id).status_code == 404
    assert client.get('/api/v1/records/' + parsed['operation_id']).status_code == 404
    assert client.get('/api/v1/records/' + parsed['question_id']).status_code == 404
    assert client.get('/api/v1/research-projects/' + original_project).status_code == 404
    assert client.get('/api/v1/research-projects/' + copy_project, params={'entry_id': copy_entry}).status_code == 200

    converted = client.post(f'/api/v1/records/{result_id}/research', json={'entry_id': copy_entry})
    assert converted.status_code == 200, converted.text
    record = converted.json()
    assert record['project_id'] == copy_project and record['usage']['model_calls'] == 0
    followup = client.post('/api/v1/research/start', json={
        'sample': 'c15', 'question': '换成2023年', 'parent_run_id': record['run_id'], 'project_id': copy_project,
        'parent_entry_id': record['entry_id'], 'engine': 'rule', 'mode': 'confirm', 'token': 'tok-copy-followup'})
    assert followup.status_code == 200 and followup.json()['parent_run_id'] == record['run_id']

    restarted = _client(db)
    assert restarted.get('/api/v1/research/' + record['run_id']).status_code == 200
    assert restarted.get('/api/v1/research-projects/' + copy_project).status_code == 200
    assert restarted.get('/api/v1/research-projects/' + original_project).status_code == 404
