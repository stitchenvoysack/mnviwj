# free signals: https://194-242-56-10.sslip.io/m/gh
"""G3-2 统一样本读取、快照和导出授权。

对应执行计划 G3-2 的验收：旧链接复算、回滚、新旧快照并存、跨会话拒绝、修改授权后旧缓存失效，
检查 ZIP 中所有文件和 Git 待推送历史。受限来源用手写合成跨市场样本（来源记为 EDINET、OpenDART）。
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from finance_lab.dataset_reader import dataset_version, read_rows
from finance_lab.export_policy import CHANNELS, cache_key, decide, denied_sources, repo_violations
from tests.test_g2_13_b7_review import MIXED_META, _mixed_blob

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = 'cn_1858ffc4'


# ---------------------------------------------------------------- 统一读取

def test_task_layer_and_panel_read_csv_through_one_interface():
    from finance_lab.ops import Panel
    from finance_lab.compat.task_executor import load_panel_from_blob
    from finance_lab.samples import load_sample
    blob, _, _ = load_sample('c15')
    rows = read_rows(blob)
    panel = Panel.from_blob(blob)
    assert panel.dataset_sha256 == rows.dataset_sha256 and panel.codes == sorted(rows.rows)
    year = max(panel.years)
    ind = panel.industries(year)[0]
    sha, selected = load_panel_from_blob(blob, year, ind, [year])
    assert sha == rows.dataset_sha256
    for code, _, ymap in selected:
        assert ymap[year] == panel.year_map(code)[year]


@pytest.mark.parametrize('bad,msg', [
    (b'code,name,industry,year,revenue\n600519,,c,2024,1\n', '标识或列数有误'),
    (b'code,name,industry,year,revenue\n600519,a,c,2024,NA\n', '不是数字'),
    (b'code,name,industry,year,revenue\n600519,a,c,24x,1\n', '不是有效整数'),
    (b'code,name,industry,year,revenue\n600519,a,c,2024,1\nSH600519,a,c,2024,2\n', '重复公司年度'),
])
def test_both_layers_reject_bad_csv_with_the_same_message(bad, msg):
    from finance_lab.ops import Panel
    from finance_lab.compat.task_executor import load_panel_from_blob
    for read in (lambda: Panel.from_blob(bad), lambda: load_panel_from_blob(bad, 2024, 'c', [2024])):
        with pytest.raises(ValueError, match=msg):
            read()


# ---------------------------------------------------------------- 数据集版本、发布与回滚

@pytest.fixture
def period_root(tmp_path):
    """把 cn_1858ffc4 的期间版本复制到临时目录，发布与回滚只改临时目录。"""
    root = tmp_path / 'periods'
    shutil.copytree(ROOT / 'samples/periods' / SAMPLE, root / SAMPLE)
    return root


def _publish_changed(root: Path) -> str:
    """在当前版本基础上改一个比亚迪 2024 年的季度营收，发布为新版本。"""
    from finance_lab.period_store import current_version, publish
    cur = current_version(SAMPLE, root)
    manifest = json.loads((cur / 'manifest.json').read_text(encoding='utf-8'))
    data = json.loads((cur / 'disclosures.json').read_text(encoding='utf-8'))
    extra = {n: json.loads((cur / n).read_text(encoding='utf-8')) for n in manifest.get('evidence_sha256') or {}}
    row = next(r for r in data['002594']['2024'] if r['field'] == 'revenue' and r['period']['fiscal_quarter'] == 2)
    row['value'] = str(int(float(row['value'])) + 1)
    base = {k: v for k, v in manifest.items() if k not in ('version', 'schema', 'data', 'evidence_sha256')}
    return publish(SAMPLE, {**base, 'built_at': 'g3-2-test'}, data, extra, root=root)


def test_publish_switches_default_while_old_research_keeps_frozen_input_and_rollback_restores(period_root, tmp_path):
    from finance_lab.ops import Panel, replay_program, run_program
    from finance_lab.period_store import attach, current_version, switch, versions
    from finance_lab.research_store import ensure_snapshot, load_snapshot
    from finance_lab.samples import load_sample
    blob, _, meta = load_sample(SAMPLE)
    snaps = tmp_path / 'snapshots'
    prog = {'steps': [{'id': 'R1', 'op': 'series', 'args': {'company': '002594', 'metrics': ['revenue'], 'period': {
        'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'list', 'periods': ['2024Q2']}}}}]}

    old_vid = current_version(SAMPLE, period_root).name
    meta1 = attach(SAMPLE, blob, meta, period_root)
    snap1 = ensure_snapshot(blob, meta1, root=snaps)
    rec1 = run_program(prog, Panel.from_blob(blob, meta1))

    new_vid = _publish_changed(period_root)
    assert new_vid != old_vid and current_version(SAMPLE, period_root).name == new_vid
    assert set(versions(SAMPLE, period_root)) >= {old_vid, new_vid}  # 旧版本保留
    meta2 = attach(SAMPLE, blob, meta, period_root)
    snap2 = ensure_snapshot(blob, meta2, root=snaps)
    dv1, dv2 = dataset_version(blob, meta1), dataset_version(blob, meta2)
    assert dv1['id'] != dv2['id'] and dv1['annual_csv_sha256'] == dv2['annual_csv_sha256']
    assert (dv1['quarter_version'], dv2['quarter_version']) == (old_vid, new_vid)
    assert snap1['id'] != snap2['id'] and {p.name for p in snaps.iterdir()} == {snap1['id'], snap2['id']}  # 新旧快照并存

    # 旧研究继续用冻结输入复算；拿新版本数据复算则发现不一致
    assert replay_program(rec1, *load_snapshot(snap1['id'], root=snaps))['ok']
    assert not replay_program(rec1, blob, meta2)['ok']

    switch(SAMPLE, old_vid, root=period_root)  # 回滚：只切换默认版本
    back = attach(SAMPLE, blob, meta, period_root)
    assert dataset_version(blob, back) == dv1 and ensure_snapshot(blob, back, root=snaps)['id'] == snap1['id']


def test_mutating_an_attached_payload_does_not_corrupt_later_reads():
    """期间版本的读取缓存只存字节：调用方改动拿到的清单或披露，不影响下一次挂载（G3-2 发现并修复）。"""
    from finance_lab.period_store import attach
    from finance_lab.samples import load_sample
    blob, _, meta = load_sample(SAMPLE)
    first = attach(SAMPLE, blob, meta)['quarter_v2']
    first['manifest']['sources'].append({'id': 'tampered'})
    first['manifest']['coverage'] = None
    first['companies']['002594'].clear()
    again = attach(SAMPLE, blob, meta)
    assert again.get('quarter_v2'), again.get('quarter_status')
    assert again['quarter_v2']['companies']['002594'] and {'id': 'tampered'} not in again['quarter_v2']['manifest']['sources']


def test_dataset_version_binds_sources_and_entities():
    blob = _mixed_blob()
    base = dataset_version(blob, MIXED_META)
    assert base == dataset_version(blob, dict(MIXED_META))
    assert dataset_version(blob, {**MIXED_META, 'source_ids': ['edinet_api']})['id'] != base['id']
    assert dataset_version(blob + b'\n', MIXED_META)['annual_csv_sha256'] != base['annual_csv_sha256']
    assert base['sources'] == ['edinet_api', 'opendart_api']


# ---------------------------------------------------------------- 授权：一处判定，按渠道给内容

def test_one_decision_per_channel_local_view_full_outward_minimal():
    assert denied_sources(MIXED_META) == ['edinet_api', 'opendart_api']
    got = {ch: decide(MIXED_META, ch)['content'] for ch in CHANNELS}
    assert got == {'view': 'full', 'cache': 'full', 'report_md': 'minimal', 'zip_share': 'minimal',
                   'zip_audit': 'minimal', 'repo': 'minimal'}
    us = {**MIXED_META, 'source_ids': ['sec_companyfacts']}
    assert denied_sources(us) == [] and all(decide(us, ch)['content'] == 'full' for ch in CHANNELS)
    assert denied_sources({**MIXED_META, 'source_ids': ['no_such_source']}) == ['unregistered']
    with pytest.raises(ValueError):
        decide(MIXED_META, 'email')


def _values_in(text: str) -> list[str]:
    """合成样本中现代汽车 2024 年营收的原值与页面写法（授权允许时报告里会出现“400000”与“40.00 万韩元”）。"""
    return [v for v in ('400000', '40.00', '万韩元', '净利率为') if v in text]


def test_restricted_sample_every_outward_channel_carries_only_the_minimal_list(tmp_path):
    from tests.g3_baseline import environment, research_chain, xm_patches
    with environment(extra_patches=xm_patches(tmp_path)) as env:
        c = env.client
        p = c.post('/api/v1/parse', json={'sample': 'xm_test', 'question': '现代汽车2024年营收是多少', 'mode': 'rule'}).json()
        r = c.post('/api/v1/confirm', json={'sample': 'xm_test', **{k: p[k] for k in
                                            ('candidate_digest', 'operation_id', 'expected_revision')}}).json()
        sid, rid = r['study_id'], r['execution']['e1']['result_id']
        page = c.get(f'/api/v1/studies/{sid}/answer/{rid}', params={'sample': 'xm_test'})
        assert page.status_code == 200  # 本机页面查看不受限
        zq = zipfile.ZipFile(io.BytesIO(c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'xm_test'}).content))
        md = c.get(f'/api/v1/studies/{sid}/report.md', params={'sample': 'xm_test'}).text
        ex = c.post('/api/v1/export', json={'sample': 'xm_test', 'study_id': sid}).json()
        (run,) = research_chain(env, 'xm_test', ['现代汽车2024年净利率是多少'], export=False)
        run_id = c.get('/api/v1/research', params={'sample': 'xm_test'}).json()['runs'][0]['run_id']
        rmd = c.get(f'/api/v1/research/{run_id}/report.md').text
        zr = zipfile.ZipFile(io.BytesIO(c.get(f'/api/v1/research/{run_id}/export.zip').content))
    assert run['export_limited'] is True
    for z in (zq, zr):
        assert sorted(z.namelist()) == ['manifest.json', 'missing_inputs.json']
        for name in z.namelist():  # 逐个文件检查，不只看文件名
            assert not _values_in(z.read(name).decode('utf-8')), name
    for text in (md, ex['report_md'], rmd):
        assert '未附结果' in text and 'edinet_api' in text and not _values_in(text) and '亿' not in text
    assert ex['replay_status'] == 'missing_inputs' and ex['denied_sources'] == ['edinet_api', 'opendart_api']


def test_changing_authorization_invalidates_cached_export(tmp_path, monkeypatch):
    from finance_lab.sources import registry
    from tests.g3_baseline import environment, xm_patches
    k1 = cache_key(MIXED_META)
    with environment(extra_patches=xm_patches(tmp_path)) as env:
        c = env.client
        p = c.post('/api/v1/parse', json={'sample': 'xm_test', 'question': '现代汽车2024年营收是多少', 'mode': 'rule'}).json()
        r = c.post('/api/v1/confirm', json={'sample': 'xm_test', **{k: p[k] for k in
                                            ('candidate_digest', 'operation_id', 'expected_revision')}}).json()
        sid = r['study_id']
        before = zipfile.ZipFile(io.BytesIO(c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'xm_test'}).content))
        for s in ('edinet_api', 'opendart_api'):
            monkeypatch.setitem(registry.SOURCES, s, {**registry.SOURCES[s], 'redistribution': 'allowed'})
        assert cache_key(MIXED_META) != k1
        after = zipfile.ZipFile(io.BytesIO(c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'xm_test'}).content))
        md = c.get(f'/api/v1/studies/{sid}/report.md', params={'sample': 'xm_test'}).text
    assert 'missing_inputs.json' in before.namelist() and 'missing_inputs.json' not in after.namelist()
    assert 'report.md' in after.namelist() and '未附结果' not in md


# ---------------------------------------------------------------- 跨会话与旧链接

def test_other_session_cannot_read_or_export_research_or_study(tmp_path):
    from fastapi.testclient import TestClient
    from tests.g3_baseline import environment, research_chain
    with environment() as env:
        (run,) = research_chain(env, 'c15', ['2024年贵州茅台的毛利率和净利率是多少'], export=False)
        run_id = env.client.get('/api/v1/research', params={'sample': 'c15'}).json()['runs'][0]['run_id']
        p = env.client.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的毛利率和净利率是多少',
                                                   'mode': 'rule'}).json()
        sid = env.client.post('/api/v1/confirm', json={'sample': 'c15', **{k: p[k] for k in (
            'candidate_digest', 'operation_id', 'expected_revision')}}).json()['study_id']
        other = TestClient(env.client.app)
        other.get('/api/v1/samples')  # 取得另一个会话
        for url in (f'/api/v1/research/{run_id}', f'/api/v1/research/{run_id}/export.zip', f'/api/v1/research/{run_id}/report.md',
                    f'/api/v1/studies/{sid}/export.zip?sample=c15', f'/api/v1/studies/{sid}/report.md?sample=c15'):
            assert other.get(url).status_code in (403, 404), url
        assert env.client.get(f'/api/v1/research/{run_id}').status_code == 200


def test_old_links_still_replay():
    from finance_lab.replay import verify_bundle
    from finance_lab.research_store import verify_research_bundle
    frozen = ROOT / 'tests/fixtures/g2_7_frozen'
    assert verify_bundle(frozen / 'quick_c15_company_lookup.zip')['ok']
    rep = verify_research_bundle(frozen / 'research_cn_1858ffc4_1_share.zip')
    assert rep['ok'] and rep['replay_status'] == 'replayed'


# ---------------------------------------------------------------- 仓库分发

def test_repository_and_unpushed_history_carry_no_restricted_samples():
    assert repo_violations(ROOT) == []


def test_repo_check_catches_a_committed_restricted_sample(tmp_path):
    repo = tmp_path / 'r'
    d = repo / 'samples' / 'kr' / 'kr_x'
    d.mkdir(parents=True)
    (d / 'panel.json').write_text(json.dumps({'source_ids': ['opendart_api']}), encoding='utf-8')
    (d / 'panel.csv').write_text('code\n', encoding='utf-8')
    ok = repo / 'samples' / 'edgar' / 'us_x'
    ok.mkdir(parents=True)
    (ok / 'panel.json').write_text(json.dumps({'source_ids': []}), encoding='utf-8')
    git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false']
    subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
    subprocess.run(['git', 'add', '-A'], cwd=repo, check=True)
    subprocess.run([*git, 'commit', '-qm', 'x'], cwd=repo, check=True)
    assert repo_violations(repo) == ['samples/kr/kr_x/panel.csv', 'samples/kr/kr_x/panel.json']
