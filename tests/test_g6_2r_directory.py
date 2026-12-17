# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G6-2R：短标题、历次结果折叠、跨页定位与最新成果。"""
from finance_lab.research_directory import (ResearchDirectory, fold_history, quick_index_metadata,
                                            research_index_metadata)


def _peer(year=2025, metric='gross_margin_pct'):
    return {'plan': {'task': 'peer_compare', 'company_code': 'F', 'metric': metric, 'year': year},
            'result': {'groups': [{'target_name': '福特汽车（Ford Motor）'}], 'records': []}}


def test_quick_titles_come_from_confirmed_plan():
    assert quick_index_metadata(_peer()) == {'title': '福特汽车 · 毛利率排名', 'subtitle': '2025'}
    lookup = {'plan': {'task': 'company_lookup', 'company_codes': ['A', 'B'], 'metrics': ['roe'], 'years': [2022, 2024]},
              'result': {'records': [{'code': 'A', 'name': '甲'}, {'code': 'B', 'name': '乙'}]}}
    assert quick_index_metadata(lookup) == {'title': '甲与乙 · ROE', 'subtitle': '2022–2024'}
    assert quick_index_metadata({}) == {'title': '', 'subtitle': ''}


def test_more_than_two_companies_are_counted_in_the_title():
    names = ['甲汽车（A Motor）', '乙', '丙', '丁']
    lookup = {'plan': {'task': 'company_lookup', 'company_codes': list('ABCD'), 'metrics': ['roe'], 'years': [2024]},
              'result': {'records': [{'code': c, 'name': n} for c, n in zip('ABCD', names)]}}
    assert quick_index_metadata(lookup)['title'] == '甲汽车等 4 家 · ROE'

    def compare(n):
        return research_index_metadata({'question': '对比', 'steps': [{'op': 'company_compare', 'args': {'metrics': ['roe'], 'years': [2024]}}],
                                        'results': [{'output': {'companies': [{'name': x} for x in names[:n]]}}]})['title']
    assert compare(4) == '甲汽车等 4 家 · ROE' and compare(2) == '甲汽车与乙 · ROE'


def test_research_title_uses_theme_only_when_metrics_support_it():
    def rec(question, metrics):
        return {'question': question, 'steps': [{'op': 'series', 'args': {'company': 'X', 'metrics': metrics}}],
                'results': [{'output': {}}, {'output': {'name': '博通', 'metrics': [{'points': [{'year': 2022}, {'year': 2025}]}]}}]}
    debt = rec('负债变化', ['total_liabilities', 'short_term_debt', 'long_term_debt'])
    assert research_index_metadata(debt) == {'title': '博通 · 负债结构', 'subtitle': '2022–2025'}
    other = research_index_metadata(rec('负债变化', ['revenue', 'gross_margin_pct', 'roe']))
    assert '负债结构' not in other['title'] and 'gross_margin' not in other['title']


def test_target_entry_is_returned_even_when_it_is_on_a_later_page(tmp_path):
    d = ResearchDirectory(tmp_path / 'd.duckdb')
    pid = d.create_project('s', title='研究', sample='c15')['project_id']
    ids = [d.add_entry('s', pid, kind='quick', question=f'问 {i}', result_id=f'RS_{i}', request_id=f'r{i}',
                       created_at=f'2026-01-01T{i // 60:02d}:{i % 60:02d}:00')['entry_id'] for i in range(110)]
    for n in (1, 50, 51, 80, 110):
        got = d.get('s', pid, entry_id=ids[n - 1])
        assert got['selected_entry']['result_id'] == f'RS_{n - 1}' and got['selected_entry_id'] == ids[n - 1]
    latest = d.get('s', pid)
    assert latest['selected_entry_id'] == ids[-1] and len(latest['outcomes']) == 110 and latest['outcomes'][0]['latest']


def test_history_folds_confirmation_and_keeps_real_attempts():
    def e(i, status, *, q, result=None, parent=None):
        return {'entry_id': f'E{i}', 'kind': 'quick', 'created_at': str(i), 'question': f'问{q}', 'question_id': f'Q{q}',
                'status': status, 'result_id': result, 'run_id': None, 'parent_entry_id': parent, 'summary': ''}
    rows = [e(1, 'awaiting_confirmation', q=1), e(2, 'done', q=1, result='R1', parent='E1'),
            e(3, 'awaiting_confirmation', q=2, parent='E2'), e(4, 'done', q=2, result='R2', parent='E3'),
            e(5, 'failed', q=3, parent='E4')]
    outcomes, attempts = fold_history(rows, 'E4')
    assert [o['entry_id'] for o in outcomes] == ['E4', 'E2'] and outcomes[0]['latest']
    assert outcomes[0]['parent_entry_id'] == 'E2' and outcomes[1]['label'] == '首次提问' and outcomes[0]['label'] == '问2'
    assert [a['entry_id'] for a in attempts] == ['E5']


def test_follow_up_becomes_latest_after_confirmation_and_keeps_user_title(tmp_path):
    d = ResearchDirectory(tmp_path / 'd.duckdb')
    first = d.record('s', kind='quick', question='毛利率', title='甲 · 毛利率', subtitle='2024', sample='c15', status='done',
                     result_id='RS', request_id='a')
    pid = first['project']['project_id']
    d.rename('s', pid, '我的研究', expected_revision=0)
    run = d.record('s', kind='research', question='为什么', title='别的', sample='c15', status='awaiting_confirmation',
                   project_id=pid, run_id='RR', request_id='b')
    assert run['project']['head_entry_id'] == first['entry_id']
    done = d.update_run_status('s', 'RR', 'done', title='别的', subtitle='2021–2025')
    assert done['project']['head_entry_id'] == run['entry_id']
    assert done['project']['title'] == '我的研究' and done['project']['subtitle'] == '2021–2025'


def test_filter_independent_totals(tmp_path):
    d = ResearchDirectory(tmp_path / 'd.duckdb')
    a = d.create_project('s', title='甲', sample='c15')
    d.create_project('s', title='乙', sample='c15')
    d.archive('s', a['project_id'], True, expected_revision=0)
    got = d.list('s', query='没有')
    assert (got['total'], got['all_total'], got['archived_total']) == (0, 2, 1)


def test_follow_up_from_older_result_uses_that_result(tmp_path):
    from fastapi.testclient import TestClient
    from finance_lab.api import create_app

    c = TestClient(create_app(tmp_path / 'api.duckdb'))

    def ask(q, study=None, project=None, entry=None):
        p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': q, 'mode': 'rule', 'study_id': study,
                                          'project_id': project, 'parent_entry_id': entry}).json()
        r = c.post('/api/v1/confirm', json={'sample': 'c15', 'study_id': study, 'project_id': p['project_id'],
                                            'parent_entry_id': p['entry_id'], **{k: p[k] for k in (
                                                'candidate_digest', 'operation_id', 'expected_revision')}})
        assert r.status_code == 200, r.text
        return r.json()

    a = ask('2024年贵州茅台的毛利率在同业中处于什么分位')
    study, project = a['study_id'], a['project_id']
    b = ask('换成ROE', study, project, a['entry_id'])
    assert b['execution']['plan']['metric'] == 'roe'
    old = ask('换成2023年', study, project, a['entry_id'])          # 从第一条接着问：仍是毛利率
    assert (old['execution']['plan']['metric'], old['execution']['plan']['year']) == ('gross_margin_pct', 2023)
    assert old['execution']['parent_plan_id'] == a['execution']['e1']['plan_id']
    new = ask('换成2022年', study, project, b['entry_id'])
    assert new['execution']['plan']['metric'] == 'roe'
    detail = c.get(f'/api/v1/research-projects/{project}').json()
    assert detail['project']['title'] == '贵州茅台 · 毛利率排名' and detail['project']['subtitle'] == '2022'
    by_id = {o['entry_id']: o for o in detail['outcomes']}
    assert by_id[old['entry_id']]['parent_entry_id'] == a['entry_id'] and by_id[new['entry_id']]['parent_entry_id'] == b['entry_id']
    assert len(detail['outcomes']) == 4 and not detail['attempts']
    ex = c.post('/api/v1/export', json={'sample': 'c15', 'study_id': study})
    assert ex.status_code == 200, ex.text
    assert c.post('/api/v1/parse', json={'sample': 'c15', 'question': '换成2021年', 'study_id': study,
                                         'project_id': project, 'parent_entry_id': 'RE_none'}).status_code in (403, 404)


def test_deepening_after_save_as_stays_in_the_research_it_started_from(tmp_path):
    """另存后同一结果在两项研究里都有：从哪一项转深入，就留在哪一项。"""
    from fastapi.testclient import TestClient
    from finance_lab.api import create_app

    c = TestClient(create_app(tmp_path / 'api.duckdb'))
    p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的毛利率在同业中处于什么分位', 'mode': 'rule'}).json()
    a = c.post('/api/v1/confirm', json={'sample': 'c15', 'project_id': p['project_id'], 'parent_entry_id': p['entry_id'], **{
        k: p[k] for k in ('candidate_digest', 'operation_id', 'expected_revision')}}).json()
    rid = a['execution']['e1']['result_id']
    copy = c.post(f"/api/v1/research-projects/{a['project_id']}/save-as", json={'entry_id': a['entry_id']}).json()
    copy_id, copy_entry = copy['project']['project_id'], copy['selected_entry_id']
    assert copy_id != a['project_id']
    url = f'/api/v1/records/{rid}/research'
    assert c.post(url, json={'entry_id': a['entry_id']}).json()['project_id'] == a['project_id']
    assert c.post(url, json={'entry_id': copy_entry}).json()['project_id'] == copy_id
    assert c.post(url).json()['project_id'] == a['project_id']
    assert c.get(f'/api/v1/records/{rid}').json()['project_id'] == a['project_id']
    assert c.post(url, json={'entry_id': 'RE_none'}).status_code == 404
