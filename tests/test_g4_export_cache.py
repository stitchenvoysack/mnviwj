# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G4-2：导出缓存与新鲜度的回归用例。

- 同版本重复导出：build_export_bundle 只构建一次，ZIP 字节一致（跨 HTTP 请求命中）。
- 追加必跑检查后缓存失效（立即更新）。
- 授权变更后旧缓存不可复用。
"""
from __future__ import annotations

from unittest.mock import patch

from tests.g3_baseline import environment


def _quick_study(env):
    c = env.client
    c.post('/api/v1/workspace/reset', json={'sample': 'c15'})  # 每次新研究，避免被当作追问
    p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的资产负债率在同业中排第几', 'mode': 'rule'}).json()
    r = c.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': p['candidate_digest'],
                                        'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']}).json()
    return r['study_id']


def _count_builds(env):
    """对 DuckDBStudyStore.build_export_bundle 计数（StudyService 实例按库复用，patch 类方法）。"""
    from finance_lab.study_service import DuckDBStudyStore
    orig = DuckDBStudyStore.build_export_bundle
    calls = []

    def wrapped(self, *a, **kw):
        calls.append(1)
        return orig(self, *a, **kw)

    return patch.object(DuckDBStudyStore, 'build_export_bundle', wrapped), calls


def test_repeat_export_builds_once_and_identical_zip():
    with environment() as env:
        sid = _quick_study(env)
        p, calls = _count_builds(env)
        with p:
            z1 = env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
            z2 = env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
            md = env.client.get(f'/api/v1/studies/{sid}/report.md', params={'sample': 'c15'})
        assert z1.status_code == z2.status_code == md.status_code == 200
        assert z1.content == z2.content  # 同版本重复导出稳定
        assert len(calls) == 1  # 三个请求只构建一次（export.zip ×2 + report.md 共用同一包）


def test_mandatory_checks_invalidate_cache():
    with environment() as env:
        sid = _quick_study(env)
        p, calls = _count_builds(env)
        with p:
            z1 = env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
            # 运行必跑检查：export_sig 的 mc_ids 变化，缓存必须失效
            mc = env.client.post('/api/v1/mandatory-checks', json={'sample': 'c15', 'study_id': sid})
            assert mc.status_code == 200, mc.text
            z2 = env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
        assert len(calls) == 2  # 初次 + 检查后重建
        assert z2.status_code == 200


def test_policy_change_invalidates_cache():
    with environment() as env:
        sid = _quick_study(env)
        p, calls = _count_builds(env)
        with p:
            env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
            # 同一研究但授权元数据变化（模拟来源授权改判）：不得复用旧包
            from finance_lab.export_policy import cache_key
            orig_key = cache_key

            def changed(meta):
                return orig_key(meta) + '|changed'

            with patch('finance_lab.export_policy.cache_key', changed):
                env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
        assert len(calls) == 2


# ---------------------------------------------------------------- 研究导出缓存（G4-2）

def _research_run(env):
    from tests.g3_baseline import research_chain
    out = research_chain(env, 'c15', ['五粮液2021到2024年净现比和资产负债率'], engine='rule', export=False)
    assert out and out[0].get('status') in ('done', 'budget_exhausted')
    return env.client.get('/api/v1/research').json()['runs'][0]['run_id']


def test_research_export_cached_until_revision_changes():
    import finance_lab.api as api_mod
    with environment() as env:
        rid = _research_run(env)
        orig = api_mod.build_research_bundle
        calls = []

        def wrapped(*a, **kw):
            calls.append(1)
            return orig(*a, **kw)

        with patch.object(api_mod, 'build_research_bundle', wrapped):
            z1 = env.client.get(f'/api/v1/research/{rid}/export.zip')
            z2 = env.client.get(f'/api/v1/research/{rid}/export.zip')
            za = env.client.get(f'/api/v1/research/{rid}/export.zip', params={'variant': 'audit'})
            assert z1.status_code == z2.status_code == za.status_code == 200
            assert z1.content == z2.content
            assert len(calls) == 2  # share 复用一次；audit 变体单独构建

            # 追问（新轮次沿用父研究，父记录本身不变）后原记录导出仍命中；
            # 直接对原研究 confirm/decline 改变修订号时才重建——这里用 decline 分支的等待确认研究验证：
            # 新建一个待确认研究，confirm 后 revision 递增，缓存键随之变化。
            rec = env.client.post('/api/v1/research/start', json={
                'sample': 'c15', 'question': '茅台2022到2024年毛利率怎么变的', 'mode': 'confirm', 'engine': 'rule'}).json()
            rid2 = rec['run_id']
            if rec['status'] == 'awaiting_confirmation':
                env.client.get(f'/api/v1/research/{rid2}/export.zip')
                n_before = len(calls)
                r = env.client.post(f'/api/v1/research/{rid2}/confirm', json={'expected_revision': rec['revision']})
                assert r.status_code == 200, r.text
                env.client.get(f'/api/v1/research/{rid2}/export.zip')
                assert len(calls) > n_before  # 确认后修订号变化，重新构建


def test_research_export_policy_change_invalidates():
    import finance_lab.api as api_mod
    with environment() as env:
        rid = _research_run(env)
        calls = []
        orig = api_mod.build_research_bundle

        def wrapped(*a, **kw):
            calls.append(1)
            return orig(*a, **kw)

        from finance_lab.export_policy import cache_key
        orig_key = cache_key
        with patch.object(api_mod, 'build_research_bundle', wrapped):
            env.client.get(f'/api/v1/research/{rid}/export.zip')
            with patch('finance_lab.export_policy.cache_key', lambda meta: orig_key(meta) + '|changed'):
                env.client.get(f'/api/v1/research/{rid}/export.zip')
        assert len(calls) == 2


# ---------------------------------------------------------------- G4.1 导出缓存双限 LRU

def test_exports_evicted_by_item_limit_and_rebuilt():
    """条目上限：第 3 个研究写入后最旧被淘汰；再次导出旧研究会重建且内容等价。"""
    from finance_lab.study_service import StudyService
    with environment() as env:
        with patch.object(StudyService, '_EXPORT_MAX_ITEMS', 2):
            sids = []
            for _ in range(3):
                sids.append(_quick_study(env))
            p, calls = _count_builds(env)
            with p:
                for sid in sids:
                    env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
                assert len(calls) == 3
                # 最旧的 sid[0] 已被淘汰（LRU 2 条）：再次导出需要重建
                z = env.client.get(f'/api/v1/studies/{sids[0]}/export.zip', params={'sample': 'c15'})
                assert z.status_code == 200
                assert len(calls) == 4
                # 重建 sid[0] 后缓存为 [sid2, sid0]：这两条命中，不再重建
                for sid in (sids[2], sids[0]):
                    env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
                assert len(calls) == 4


def test_exports_evicted_by_byte_budget():
    """字节上限：小包预算下新写入挤掉旧包，缓存字节数不超预算。"""
    from finance_lab.study_service import StudyService
    with environment() as env:
        sid = _quick_study(env)
        with patch.object(StudyService, '_EXPORT_MAX_BYTES', 300_000):
            p, calls = _count_builds(env)
            with p:
                env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
                env.client.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': 'c15'})
                # 单包（zip ~277KB + 报告文本）已超过 300KB 预算：写入即被淘汰，
                # 第二次导出需要重建——字节上限生效，超大包不被强留。
                assert len(calls) == 2

