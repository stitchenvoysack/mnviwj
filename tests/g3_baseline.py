# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""G3-0：冻结两条执行链的现有行为，作为 G3 各阶段的回归基线。

每个场景在全新的临时数据库里通过 HTTP 接口运行（与页面相同），记录：
- 观测值：规范化后的计划、结果、拒绝原因、缺失项、导出包文件与复算状态（去掉编号、时间等每次不同的字段）；
- 摘要：观测值的 sha256；
- 计数：操作程序执行次数（每次 run_program 计 1）、任务执行器执行次数、模型调用次数；
- 版本：样本哈希、操作集版本、任务版本；耗时只作参考，不参与比较。

场景分两组：clean 只用仓库内可分发样本与手写合成样本，干净克隆即可运行；local 需要本机构建的日韩与
跨市场样本（来源授权未确认，不随仓库分发），缺样本时跳过并写明所缺资料。

生成或刷新基线：PYTHONPATH=. .isolated/bin/python scripts/g3_0_freeze.py
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures'
BASELINE_DIR = FIXTURES / 'g3_baseline'
BASELINE_VERSION = 'g3-0-baseline-v1'

# ---------------------------------------------------------------- 规范化

# 每次运行都会变的字段：编号、时间、修订号、耗时、会话
_VOLATILE_KEYS = {
    'run_id', 'study_id', 'snapshot_id', 'operation_id', 'candidate_digest', 'expected_revision', 'revision',
    'parent_run_id', 'parent_result_id', 'question_id', 'session_id', 'owner_session', 'token', 'progress_token',
    'created_at', 'updated_at', 'started_at', 'finished_at', 'generated_at', 'executed_at', 'at', 'confirmed_at',
    'elapsed_ms', 'duration_ms', 'latency_ms', 'seconds', 'export_sig', 'git_commit', 'zip_bytes', 'plan_id',
    'execution_id', 'claim_id', 'call_id', 'record_digest', 'snapshot_dir', 'path', 'chart_path',
}
_ID_PATTERNS = [
    (re.compile(r'\b(?:ST|RR|RS|SN|PL|EX|CL|OP|CA|QL|RN|SV|AR|MC|DR)_[0-9a-f]{6,}\b'), '<id>'),
    (re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b'), '<uuid>'),
    (re.compile(r'\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?'), '<ts>'),
    (re.compile(r'/tmp/[^\s"\']+|/private/[^\s"\']+|/var/folders/[^\s"\']+'), '<tmp>'),
]


def normalize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: normalize(v) for k, v in sorted(obj.items()) if k not in _VOLATILE_KEYS}
    if isinstance(obj, list):
        return [normalize(v) for v in obj]
    if isinstance(obj, str):
        for pat, rep in _ID_PATTERNS:
            obj = pat.sub(rep, obj)
        return obj
    if isinstance(obj, float):
        return round(obj, 9)
    return obj


def digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


# ---------------------------------------------------------------- 计数

_PAUSED = [False]  # 离线复算导出包时暂停计数：复算不是研究本身的执行


@contextlib.contextmanager
def not_counted():
    old, _PAUSED[0] = _PAUSED[0], True
    try:
        yield
    finally:
        _PAUSED[0] = old


@dataclass
class Counters:
    program_runs: int = 0
    task_runs: int = 0
    model_calls: int = 0

    def as_dict(self) -> dict[str, int]:
        return {'program_runs': self.program_runs, 'task_runs': self.task_runs, 'model_calls': self.model_calls}


@contextlib.contextmanager
def counting():
    """操作程序每次执行都新建一个 _Runner；任务执行器统一经 task_executor.execute_extended_dsl；模型统一经 LLMClient.complete_json。"""
    from finance_lab.compat import task_executor
    from finance_lab.llm_client import LLMClient
    from finance_lab.ops import engine
    cnt = Counters()
    runner_init, task_exec, complete = engine._Runner.__init__, task_executor.execute_extended_dsl, LLMClient.complete_json

    def _runner(self, *a, **kw):
        cnt.program_runs += not _PAUSED[0]
        return runner_init(self, *a, **kw)

    def _task(*a, **kw):
        cnt.task_runs += not _PAUSED[0]
        return task_exec(*a, **kw)

    def _model(self, *a, **kw):
        cnt.model_calls += 1
        return complete(self, *a, **kw)

    with patch.object(engine._Runner, '__init__', _runner), patch.object(task_executor, 'execute_extended_dsl', _task), \
            patch.object(LLMClient, 'complete_json', _model):
        yield cnt


# ---------------------------------------------------------------- 运行环境

@dataclass
class Env:
    client: Any
    tmp: Path
    notes: list[str] = field(default_factory=list)


# G4-5：共享只读样本。c15 预导入一次为模板库（含抽核台账），每个用例复制模板得到
# 独立临时库——写入互不影响，又省去每次约 4 秒的冷导入。模板键绑定样本哈希与规则版本。
_TEMPLATE_CACHE: dict[str, Path] = {}


def _c15_template() -> Path:
    import hashlib
    from finance_lab.samples import load_sample
    from finance_lab.storage import RULE_VERSION, import_snapshot, _connect
    blob, _, meta = load_sample('c15')
    key = f'{hashlib.sha256(blob).hexdigest()}|{RULE_VERSION}'
    if key not in _TEMPLATE_CACHE:
        root = Path(tempfile.mkdtemp(prefix='g4_template_'))
        db = root / 'template.duckdb'
        import_snapshot(db, blob, meta, sample_key='c15')
        with _connect(db) as con:
            con.execute('CHECKPOINT')  # 复制前落盘，模板只读共享
        _TEMPLATE_CACHE[key] = db
    return _TEMPLATE_CACHE[key]


@contextlib.contextmanager
def environment(fake_model=None, extra_patches: list | None = None):
    """全新临时数据库与研究快照目录；fake_model 为假模型服务（不联网）。

    G4-5：以预导入 c15 的模板库为起点（复制即独立库），样本哈希或规则版本变化时自动重建模板。
    """
    from fastapi.testclient import TestClient
    from finance_lab.api import create_app
    tmp = Path(tempfile.mkdtemp(prefix='g3_0_'))
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch('finance_lab.research_store.SNAPSHOT_ROOT', tmp / 'snapshots'))
        for p in extra_patches or []:
            stack.enter_context(p)
        import shutil
        shutil.copyfile(_c15_template(), tmp / 'g3.duckdb')
        app = create_app(tmp / 'g3.duckdb', llm_transport_factory=(lambda cfg: fake_model) if fake_model else None)
        client = TestClient(app)
        if fake_model is not None:
            with patch('finance_lab.llm_client.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
                r = client.put('/api/v1/model-config', json={'source': 'custom', 'base_url': 'https://example.invalid/v1',
                                                              'api_key': 'k', 'model': 'fake'})
            assert r.status_code == 200, r.text
        yield Env(client, tmp)


def _zip_view(content: bytes) -> dict[str, Any]:
    """导出包：文件清单、打包判定与离线复算结果。"""
    from finance_lab.replay import verify_bundle
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        names = sorted(z.namelist())
        man = json.loads(z.read('manifest.json')) if 'manifest.json' in names else {}
    p = Path(tempfile.mkdtemp(prefix='g3_0_zip_')) / 'b.zip'
    p.write_bytes(content)
    with not_counted():
        rep = verify_bundle(p)
    pkg = man.get('data_packaging') or {}
    return {'files': names,
            'packaging': {k: pkg.get(k) for k in ('shareable', 'replay_status', 'denied_sources', 'included_dataset_file')
                          if k in pkg},
            'manifest_replay_status': man.get('replay_status'),
            'replay': {'ok': rep.get('ok'), 'status': rep.get('replay_status') or rep.get('status'),
                       'mismatches': len(rep.get('mismatches') or [])}}


# ---------------------------------------------------------------- 快速回答链

def quick(env: Env, sample: str, question: str, *, export: bool = True) -> dict[str, Any]:
    c = env.client
    p = c.post('/api/v1/parse', json={'sample': sample, 'question': question, 'mode': 'rule'})
    assert p.status_code == 200, p.text
    p = p.json()
    cand = p.get('candidate') or {}
    obs: dict[str, Any] = {'parse': {'status': cand.get('status'), 'plan': cand.get('plan'),
                                     'summary_zh': cand.get('summary_zh'),
                                     'defaults_used': (cand.get('explanation') or {}).get('defaults_used'),
                                     'reason': cand.get('reason') or cand.get('message')}}
    if cand.get('status') not in ('executable', 'executable_with_defaults'):
        return obs
    r = c.post('/api/v1/confirm', json={'sample': sample, 'candidate_digest': p['candidate_digest'],
                                         'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']})
    assert r.status_code == 200, r.text
    r = r.json()
    ex = r['execution']
    sid, rid = r['study_id'], (ex.get('e1') or {}).get('result_id')
    assert rid, '快速回答没有返回结果编号（execution.e1.result_id）'
    obs['execution'] = ex
    a = c.get(f'/api/v1/studies/{sid}/answer/{rid}', params={'sample': sample})
    obs['answer'] = a.json() if a.status_code == 200 else {'http': a.status_code, 'detail': a.json()}
    e = c.get(f'/api/v1/studies/{sid}/evidence/{rid}', params={'sample': sample})
    obs['evidence'] = e.json() if e.status_code == 200 else {'http': e.status_code, 'detail': e.json()}
    if export:
        z = c.get(f'/api/v1/studies/{sid}/export.zip', params={'sample': sample})
        obs['export'] = _zip_view(z.content) if z.status_code == 200 else {'http': z.status_code}
    return obs


# ---------------------------------------------------------------- 深入研究链

def _research_view(rec: dict) -> dict[str, Any]:
    concl = rec.get('conclusion') or {}
    return {
        'status': rec.get('status'), 'engine': rec.get('engine'),
        'understanding': {k: (rec.get('understanding') or {}).get(k)
                          for k in ('source', 'reason', 'intent', 'clarification', 'errors')},
        'steps': [{k: s.get(k) for k in ('op', 'args', 'actor', 'sub_question')} for s in rec.get('steps') or []],
        'results': [{k: r.get(k) for k in ('result_id', 'op', 'output', 'signals', 'currency', 'summary')}
                    for r in rec.get('results') or []],
        'pending': [{k: s.get(k) for k in ('op', 'args')} for s in ((rec.get('pending') or {}).get('steps') or [])],
        'unfinished': rec.get('unfinished'), 'guards': rec.get('guards'),
        'limitations': [{k: x.get(k) for k in ('code', 'addressed')} for x in rec.get('limitations') or []],
        'facts': [f.get('text') for f in concl.get('facts') or []],
        'usage_model_calls': (rec.get('usage') or {}).get('model_calls'),
        'export_limited': (rec.get('snapshot') or {}).get('export_limited'),
        'program_run': {k: (rec.get('program_run') or {}).get(k) for k in ('ops_version', 'dataset', 'program_digest')},
    }


def research_chain(env: Env, sample: str, questions: list[str], *, engine: str | None = 'rule', mode: str = 'auto',
                   export: bool = True) -> list[dict[str, Any]]:
    """依次提问（后一问追问前一问），需要确认时确认；每轮记录研究记录与导出包。"""
    c, parent, out = env.client, None, []
    for q in questions:
        body = {'sample': sample, 'question': q, 'mode': mode, **({'engine': engine} if engine else {}),
                **({'parent_run_id': parent} if parent else {})}
        r = c.post('/api/v1/research/start', json=body)
        if r.status_code != 200:
            out.append({'q': q, 'http': r.status_code, 'detail': r.json()})
            continue
        rec = r.json()
        if rec['status'] == 'awaiting_confirmation':
            r = c.post(f"/api/v1/research/{rec['run_id']}/confirm", json={'expected_revision': rec['revision']})
            assert r.status_code == 200, r.text
            rec = r.json()
        view = {'q': q, **_research_view(rec)}
        if export and rec.get('results'):
            z = c.get(f"/api/v1/research/{rec['run_id']}/export.zip")
            view['export'] = _zip_view(z.content) if z.status_code == 200 else {'http': z.status_code}
        out.append(view)
        if rec['status'] in ('done', 'budget_exhausted', 'needs_clarification', 'cancelled'):
            parent = rec['run_id']
    return out


# ---------------------------------------------------------------- 合成跨市场样本（与 B7 审阅测试同一份）

def xm_patches(tmp: Path) -> list:
    import finance_lab.samples as samples
    from tests.test_g2_13_b7_review import MIXED_META, _mixed_blob
    d = tmp / 'xm' / 'xm_test'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'panel.csv').write_bytes(_mixed_blob())
    (d / 'panel.json').write_text(json.dumps(MIXED_META, ensure_ascii=False), encoding='utf-8')
    return [patch.object(samples, 'XM_ROOT', tmp / 'xm')]


# ---------------------------------------------------------------- 场景

@dataclass
class Scenario:
    id: str
    group: str  # clean | local
    title: str
    samples: list[str]
    run: Callable[[], Any]
    requires: str | None = None  # local 组所需的本机资料


C15_QUICK = [
    ('company_lookup', '2024年贵州茅台的毛利率和净利率是多少'),
    ('peer_compare', '2024年贵州茅台的资产负债率在同业中排第几'),
    ('screen', '2024年毛利率大于60%且资产负债率小于30%的公司有哪些'),
    ('dupont', '贵州茅台2024年ROE变化做杜邦分解'),
    ('compare', '2023年净利率大于20%的公司，次年净利率更容易上升吗'),
]


def _quick_scenario(sample: str, q: str) -> Callable[[], Any]:
    def run():
        with environment() as env:
            return quick(env, sample, q)
    return run


def _research_scenario(sample: str, qs: list[str], **kw) -> Callable[[], Any]:
    def run():
        with environment() as env:
            return research_chain(env, sample, qs, **kw)
    return run


def _xm_quick_and_research() -> Any:
    tmp = Path(tempfile.mkdtemp(prefix='g3_0_xm_'))
    with environment(extra_patches=xm_patches(tmp)) as env:
        return {'quick_amount': quick(env, 'xm_test', '现代汽车2024年营收是多少'),
                'research': research_chain(env, 'xm_test', ['现代汽车2024年营收是多少']),
                'research_ratio': research_chain(env, 'xm_test', ['现代汽车2024年净利率是多少']),
                'research_cross_currency': research_chain(env, 'xm_test', ['丰田汽车和通用汽车 2024 年的营业收入对比']),
                'research_cross_ratio': research_chain(env, 'xm_test', ['丰田汽车和通用汽车 2024 年的净利率对比'])}


def _model_plan() -> Any:
    from tests.test_g1_research import _CROSS, _SERIES_ONE_YEAR, FakeModel, _plan
    fake = FakeModel(planner=[_plan(_SERIES_ONE_YEAR)],
                     reviewer=[{'action': 'add_steps', 'reason': 'R1 只有一个时间点，补同业参照', 'steps': [_CROSS]},
                               {'action': 'finish', 'reason': 'R1、R2 已能回答'}])
    with environment(fake) as env:
        return research_chain(env, 'c15', ['茅台的股东回报到底怎么样，值不值得关注'], engine=None)


def _model_failure() -> Any:
    from finance_lab.llm_client import LLMServiceError
    from tests.test_g1_research import FakeModel
    fake = FakeModel(planner=[LLMServiceError('timeout', '模型服务超时')])
    with environment(fake) as env:
        return research_chain(env, 'c15', ['筛选2024年毛利率高于60%的公司'], engine=None)


def _old_bundles() -> Any:
    """旧版导出包（G2-7 冻结的快答与研究包、B0 冻结包）仍能离线复算。"""
    from finance_lab.replay import verify_bundle
    out = {}
    for d in ('g2_7_frozen', 'b0_frozen'):
        for p in sorted((FIXTURES / d).glob('*.zip')):
            csv = p.with_name(p.name.replace('_bundle.zip', '.csv'))  # 私有样本包不随附数据，按原 CSV 复算
            try:
                rep = verify_bundle(p, csv_path=csv if p.name.endswith('_bundle.zip') and csv.is_file() else None)
            except ValueError as exc:
                rep = {'ok': False, 'status': 'error', 'mismatches': [str(exc)[:60]]}
            out[f'{d}/{p.name}'] = {'ok': rep.get('ok'), 'status': rep.get('replay_status') or rep.get('status'),
                                   'mismatches': len(rep.get('mismatches') or [])}
    return out


def _ops_review_cases() -> Any:
    """B7 审阅中操作层可直接触发的场景（02 03 04 07 08 10），记录校验错误码或输出要点。"""
    from finance_lab.ops import replay_program, run_program, validate_program
    from tests.test_g2_13_b7_review import CUR, DIFF, MIXED_META, _cn, _mixed_blob, _panel, _prog, _q
    from copy import deepcopy
    out: dict[str, Any] = {}

    def check(name, panel, prog):
        errs = validate_program(prog, panel)
        if errs:
            out[name] = {'errors': [(e['step'], e['code']) for e in errs]}
            return
        res = run_program(prog, panel)['results'][-1]
        o = res['output']
        out[name] = {'currency': res.get('currency'), 'signals': [s['code'] for s in res['signals']],
                     'keys': o.get('keys'), 'n': o.get('n'), 'change': o.get('change'),
                     'items': len(o.get('items') or [])}

    mixed, cn = _panel(), _cn()
    s = lambda c, m='revenue': ('series', {'company': c, 'metrics': [m], 'years': [2024]})  # noqa: E731
    check('02_cross_currency_diff', mixed, _prog(s('GM'), s('7203.JP'), DIFF))
    check('02_same_currency_diff', mixed, _prog(s('GM'), s('F'), DIFF))
    check('02_ratio_diff', mixed, _prog(s('GM', 'net_margin'), s('7203.JP', 'net_margin'), DIFF))
    check('03_units_diff', cn, _prog(('cross_section', {'year': 2024, 'metric': 'revenue'}),
                                     ('cross_section', {'year': 2024, 'metric': 'gross_margin_pct'}), DIFF))
    ser = lambda b, ps: ('series', {'company': '002594', 'metrics': ['revenue'], 'period': _q(b, ps)})  # noqa: E731
    check('04_basis_diff', cn, _prog(ser('single', ['2024Q2']), ser('ytd', ['2024Q2']), DIFF))
    for day in ('2017-01-01', '2019-05-01'):
        per = lambda n: {'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': n}, 'as_of': day}  # noqa: E731
        check(f'07_trend_{day}', cn, _prog(('trend', {'company': '002594', 'metric': 'revenue', 'period': per(4)})))
        check(f'07_cross_{day}', cn, _prog(('cross_section', {'metric': 'revenue', 'period': per(1)})))
    cs = ('cross_section', {'peers': {'ref': 'R1'}, 'year': 2024, 'metric': 'revenue'})
    check('10_usd_subset', mixed, _prog(('peer_set', {'codes': ['F', 'GM'], 'year': 2024}), cs))
    check('10_mixed_subset', mixed, _prog(('peer_set', {'codes': ['F', '7203.JP'], 'year': 2024}), cs))
    rec = run_program(_prog(s('7203.JP')), mixed)
    bad = deepcopy(rec)
    bad['results'][0]['currency'] = 'USD'
    alt = deepcopy(MIXED_META)
    alt['company_currency'] = {**CUR, '7203.JP': 'USD'}
    out['08_replay'] = {'clean': replay_program(rec, _mixed_blob(), MIXED_META)['ok'],
                        'tag_tampered': replay_program(bad, _mixed_blob(), MIXED_META)['ok'],
                        'map_tampered': replay_program(rec, _mixed_blob(), alt)['ok']}
    return out


def _local_sample(key: str) -> bool:
    from finance_lab.samples import SAMPLES
    return key in SAMPLES


XM_SIX = ['丰田汽车、现代汽车和通用汽车 2016–2025 年的营业利润率怎么变的？', '换成净利率', '再加上比亚迪', '只看 2020 年以后',
          '截至 2023 年 6 月 30 日，当时能看到哪些数据？', '哪家营收最高？']

SCENARIOS: list[Scenario] = [
    *[Scenario(f'quick_c15_{t}', 'clean', f'快速回答·{t}', ['c15'], _quick_scenario('c15', q)) for t, q in C15_QUICK],
    Scenario('quick_us_sic3711_peer_compare', 'clean', '快速回答·美股同业排名', ['us_sic3711'],
             _quick_scenario('us_sic3711', '2025年特斯拉的毛利率在同业中排第几')),
    Scenario('quick_cn_quarter_unsupported', 'clean', '快速回答·季度问题（应交给深入研究或说明）', ['cn_1858ffc4'],
             _quick_scenario('cn_1858ffc4', '比亚迪2024年第二季度营收')),
    *[Scenario(f'research_c15_{t}', 'clean', f'深入研究·规则·{t}', ['c15'], _research_scenario('c15', [q]))
      for t, q in C15_QUICK],
    Scenario('research_g2_7', 'clean', '深入研究·规则·G2-7 冻结问题', ['cn_1858ffc4'],
             _research_scenario('cn_1858ffc4', ['长安汽车利润为什么下降'])),
    Scenario('research_compare_two', 'clean', '深入研究·规则·两家比较', ['cn_1858ffc4'],
             _research_scenario('cn_1858ffc4', ['比亚迪和长城汽车谁的毛利率更高？'])),
    Scenario('research_us_cash', 'clean', '深入研究·规则·美股现金流', ['us_sic3711'],
             _research_scenario('us_sic3711', ['特斯拉利润增长，钱收回来了吗'])),
    Scenario('vertical_quarter_chain', 'clean', '纵向：第二季度 → 上半年累计 → 加上汽 → 截止日 → 切回年度 → 导出复算',
             ['cn_1858ffc4'], _research_scenario('cn_1858ffc4', ['比亚迪2024年第二季度营收', '改为上半年累计', '再加上上汽集团',
                                                                  '截至2024年10月31日', '切回年度'])),
    Scenario('followups_us', 'clean', '年度追问：再加上、以后、截至某日、哪家最高', ['us_sic3711'],
             _research_scenario('us_sic3711', ['福特和通用汽车 2020–2024 年的净利率', '再加上特斯拉', '只看 2022 年以后',
                                               '截至 2023 年 6 月 30 日，当时能看到哪些数据？', '哪家营收最高？'])),
    Scenario('quarter_parsing', 'clean', '季度问法：列举多季、前三季度、下半年、配对子句', ['cn_1858ffc4'],
             lambda: {q: _research_scenario('cn_1858ffc4', [q], export=False)() for q in (
                 '比亚迪2024年第二、三季度营收', '比亚迪2024年前三季度营收', '比亚迪2024年上半年和下半年的收入分别是多少',
                 '比亚迪2024年上半年累计营收和第二季度净利润分别是多少')}),
    Scenario('xm_synthetic', 'clean', '合成跨市场：跨币种拒绝、受限导出、单公司金额不补跨币种参照', ['xm_test（合成）'],
             _xm_quick_and_research),
    Scenario('model_plan_review', 'clean', '模型路径（假模型）：规划、审视追加、兜底参照', ['c15'], _model_plan),
    Scenario('model_failure', 'clean', '模型故障：保留问题、不改用规则', ['c15'], _model_failure),
    Scenario('old_bundles', 'clean', '旧导出包离线复算', ['tests/fixtures'], _old_bundles),
    Scenario('ops_b7_review', 'clean', 'B7 审阅操作层场景', ['cn_1858ffc4', 'xm_test（合成）'], _ops_review_cases),
    Scenario('local_xm_six_rounds', 'local', '真实跨市场六轮（规则路径）', ['xm_vehicles'],
             _research_scenario('xm_vehicles', XM_SIX), requires='samples/xm/xm_vehicles（本机运行 scripts/build_cross_market.py 构建）'),
    Scenario('local_kr_quarter', 'local', '韩国季度：SK 海力士 2025 年各季度营收', ['kr_ksic_semis'],
             _research_scenario('kr_ksic_semis', ['SK海力士2025年各季度营收']),
             requires='samples/kr/kr_ksic_semis 与 samples/periods/kr_ksic_semis（本机用 OpenDART 密钥构建）'),
    Scenario('local_jp_quarter', 'local', '日本季度：丰田汽车 2023 年各季度营收', ['jp_tse33_transport'],
             _research_scenario('jp_tse33_transport', ['丰田汽车2023年各季度营收']),
             requires='samples/jp/jp_tse33_transport 与 samples/periods/jp_tse33_transport（本机用 EDINET、J-Quants 构建）'),
]


def available(sc: Scenario) -> str | None:
    """返回 None 表示可运行，否则返回缺少的资料。"""
    if sc.group == 'local':
        missing = [k for k in sc.samples if not _local_sample(k)]
        if missing:
            return sc.requires or '、'.join(missing)
    return None


def _versions(samples: list[str]) -> dict[str, Any]:
    from finance_lab.ops.engine import OPS_VERSION
    from finance_lab.samples import SAMPLES, load_sample
    from finance_lab.tasks.registry import list_tasks
    tv = {t.task_id: t.task_version for t in list_tasks()}
    out: dict[str, Any] = {'ops_version': OPS_VERSION, 'task_versions': dict(sorted(tv.items())), 'samples': {}}
    for k in samples:
        if k in SAMPLES:
            blob, _, _ = load_sample(k)
            out['samples'][k] = hashlib.sha256(blob).hexdigest()
    return out


def run_scenario(sc: Scenario) -> dict[str, Any]:
    started = time.perf_counter()
    with counting() as cnt:
        raw = sc.run()
    seconds = round(time.perf_counter() - started, 2)
    obs = normalize(raw)
    return {'id': sc.id, 'group': sc.group, 'title': sc.title, 'digest': digest(obs), 'counts': cnt.as_dict(),
            'versions': _versions(sc.samples), 'seconds': seconds, 'observation': obs}
