"""G3-5 统一事实记录与语义复算：逐项篡改后重算文件哈希，仍须在语义核验时发现；缺输入不得标记通过。

两级篡改：
- files：只重算清单里的文件哈希（计划要求的验收口径）；
- deep：另把研究记录摘要、元数据摘要、报告和事实记录一并按篡改后的内容重新生成（更强的篡改者）。
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any, Callable

import pytest

from finance_lab.content_report import render_report
from finance_lab.fact_ledger import LEDGER_VERSION, build_ledger, closure_errors
from finance_lab.replay import verify_bundle
from finance_lab.research import record_digest

J = lambda o: json.dumps(o, ensure_ascii=False, indent=1, sort_keys=True).encode()  # noqa: E731
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


@pytest.fixture(scope='module')
def bundles(tmp_path_factory) -> dict[str, dict[str, bytes]]:
    from tests.g3_baseline import environment
    out = {}
    with environment() as env:
        c = env.client
        p = c.post('/api/v1/parse', json={'sample': 'c15', 'question': '2024年贵州茅台的资产负债率在同业中排第几', 'mode': 'rule'}).json()
        r = c.post('/api/v1/confirm', json={'sample': 'c15', 'candidate_digest': p['candidate_digest'],
                                             'operation_id': p['operation_id'], 'expected_revision': p['expected_revision']}).json()
        out['quick'] = c.get(f"/api/v1/studies/{r['study_id']}/export.zip", params={'sample': 'c15'}).content
        rec = c.post('/api/v1/research/start', json={'sample': 'cn_1858ffc4', 'question': '比亚迪2020-2024年毛利率和净利率怎么变的',
                                                     'engine': 'rule', 'mode': 'auto'}).json()
        assert rec['status'] == 'done' and rec['conclusion']
        out['research'] = c.get(f"/api/v1/research/{rec['run_id']}/export.zip").content
    return {k: _unzip(v) for k, v in out.items()} | {'_dir': str(tmp_path_factory.mktemp('g35'))}


def _unzip(blob: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return {n: z.read(n) for n in z.namelist()}


def _verify(files: dict[str, bytes], where: str) -> dict:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for k, v in files.items():
            z.writestr(k, v)
    p = Path(where) / 'b.zip'
    p.write_bytes(buf.getvalue())
    return verify_bundle(p)


def _rehash_files(fs: dict[str, bytes]) -> None:
    man = json.loads(fs['manifest.json'])
    man['files_sha256'] = {k: sha(v) for k, v in fs.items() if k != 'manifest.json'}
    fs['manifest.json'] = J(man)


def _first(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        if key in obj:
            return obj
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            r = _first(v, key)
            if r is not None:
                return r
    return None


# ---------------------------------------------------------------- 研究包

def _r_value(rec, meta):
    v = rec['results'][0]['output']['values'][0]['value']
    v['value'] += 1
    v['fraction'] = '1/1'


def _r_fact_value(rec, meta):
    f = rec['conclusion']['facts'][0]
    k = next(iter(f['values']))
    f['text'] = f['text'].replace(f['values'][k], '99.99%')
    f['values'][k] = '99.99%'


def _r_currency(rec, meta):
    rec['results'][0]['output']['values'][0]['currency'] = 'USD'


def _r_currency_meta(rec, meta):
    meta['currency'] = 'USD'


def _r_period(rec, meta):
    rec['results'][0]['output']['values'][0]['period'].update(key='2019', label='2019 财年', fiscal_year=2019)


def _r_denominator(rec, meta):
    _first([r['output'] for r in rec['results']], 'n')['n'] += 1


def _r_source_meta(rec, meta):
    meta['source'] = '篡改的来源'


def _r_source_snapshot(rec, meta):
    rec['snapshot']['dataset_version']['sources'] = ['sec_edgar']


def _r_evidence_row(rec, meta):
    rec['results'][0]['output']['values'][0]['evidence'] = ['row:600519:2020']


def _r_snapshot_version(rec, meta):
    rec['snapshot']['dataset_version']['id'] = 'DV-0000000000000000'


def _r_snapshot_id(rec, meta):
    rec['snapshot']['id'] = rec['snapshot']['id'][:-4] + '0000'


def _r_interp_ref(rec, meta):  # 同业位置的解读改为引用单家公司走势的事实
    rec['conclusion']['interpretations'][0]['based_on'] = ['F1']


def _r_fact_ref(rec, meta):
    f = rec['conclusion']['facts'][0]
    f['refs'] = [r.replace('X1', 'X2') for r in f['refs']]
    f['values'] = {k.replace('X1', 'X2'): v for k, v in f['values'].items()}


RESEARCH_TAMPERS: dict[str, Callable] = {
    'value': _r_value, 'fact_value': _r_fact_value, 'currency': _r_currency, 'currency_meta': _r_currency_meta,
    'period': _r_period, 'denominator': _r_denominator, 'source_meta': _r_source_meta,
    'source_snapshot': _r_source_snapshot, 'evidence_row': _r_evidence_row, 'snapshot_version': _r_snapshot_version,
    'snapshot_id': _r_snapshot_id, 'interp_ref': _r_interp_ref, 'fact_ref': _r_fact_ref,
}


def test_research_bundle_untouched_passes(bundles):
    rep = _verify(dict(bundles['research']), bundles['_dir'])
    assert rep['ok'] and rep['semantic_status'] == 'verified', rep['mismatches']
    ledger = json.loads(bundles['research']['facts.json'])
    assert ledger['version'] == LEDGER_VERSION and not closure_errors(ledger)
    assert all(f['value_ids'] and f['results'] for f in ledger['facts'])  # 每条事实都落到数值记录
    assert json.loads(bundles['research']['manifest.json'])['content_versions']['facts'] == LEDGER_VERSION


@pytest.mark.parametrize('level', ['files', 'deep'])
@pytest.mark.parametrize('name', sorted(RESEARCH_TAMPERS))
def test_research_tamper_detected(bundles, name, level):
    fs = dict(bundles['research'])
    rec, meta = json.loads(fs['research.json']), json.loads(fs['data/panel.json'])
    before = json.dumps(meta, sort_keys=True)
    RESEARCH_TAMPERS[name](rec, meta)
    meta_changed = json.dumps(meta, sort_keys=True) != before
    if meta_changed:
        fs['data/panel.json'] = json.dumps(meta, ensure_ascii=False).encode()
    if level == 'deep':
        if meta_changed:
            rec['snapshot']['metadata_sha256'] = sha(json.dumps(meta, ensure_ascii=False, sort_keys=True).encode())
        fs['report.md'] = render_report(rec).encode()
        fs['facts.json'] = J(build_ledger(rec))
        man = json.loads(fs['manifest.json'])
        man['record_digest'] = record_digest(rec)
        fs['manifest.json'] = J(man)
    fs['research.json'] = J(rec)
    _rehash_files(fs)
    rep = _verify(fs, bundles['_dir'])
    assert not rep['ok'], f'{name}/{level} 未被发现'
    assert not any(m.get('field') == 'sha256' for m in rep['mismatches'])  # 是语义核验发现的，不是文件哈希


@pytest.mark.parametrize('edit', ['value_ids', 'author'])
def test_research_fact_ledger_tamper_detected(bundles, edit):
    fs = dict(bundles['research'])
    led = json.loads(fs['facts.json'])
    if edit == 'value_ids':
        led['facts'][0]['value_ids'] = led['facts'][0]['value_ids'][:1]
    else:  # 解读的作者（模型/程序）与已核验事实分开保存，不能改
        i = led['interpretations'][0]
        i['author'] = 'program' if i['author'] == 'model' else 'model'
    fs['facts.json'] = J(led)
    _rehash_files(fs)
    rep = _verify(fs, bundles['_dir'])
    assert not rep['ok'] and any(m['file'] == 'facts.json' for m in rep['mismatches'])
    assert rep['semantic_status'] == 'failed'


@pytest.mark.parametrize('gone', ['report.md', 'facts.json', 'conclusion'])
def test_research_missing_declared_input_is_not_passed(bundles, gone):
    fs = dict(bundles['research'])
    if gone == 'conclusion':
        rec = json.loads(fs['research.json'])
        rec.pop('conclusion')
        fs['research.json'] = J(rec)
        man = json.loads(fs['manifest.json'])
        man['record_digest'] = record_digest(rec)
        fs['manifest.json'] = J(man)
    else:
        fs.pop(gone)
    _rehash_files(fs)
    rep = _verify(fs, bundles['_dir'])
    assert not rep['ok'] and rep['semantic_status'] != 'verified'
    assert any(m['field'] == 'missing_inputs' for m in rep['mismatches'])


# ---------------------------------------------------------------- 快答包

def _q_json(name: str, fn: Callable) -> Callable:
    def edit(fs):
        o = json.loads(fs[name])
        fn(o)
        fs[name] = J(o)
    return edit


def _ops_value(o):
    def walk(x):
        if isinstance(x, dict):
            vals = x.get('values')
            if isinstance(vals, list) and vals and isinstance(vals[0], dict) and 'metric_id' in vals[0]:
                vals[0]['value']['value'] = 0.1
                return True
            return any(walk(v) for v in x.values())
        return isinstance(x, list) and any(walk(v) for v in x)
    assert walk(o)


QUICK_TAMPERS: dict[str, Callable] = {
    'result_value': _q_json('results.json', lambda r: r['results'][0]['result']['groups'][0].__setitem__('median', 1.0)),
    'claim_value': _q_json('claims.json', lambda c: c['verified_claims'][0]['claim'].__setitem__('rank', 1)),
    'claim_recomputed': _q_json('claims.json', lambda c: c['verified_claims'][0]['recomputed'].__setitem__('median', 1.0)),
    'denominator': _q_json('claims.json', lambda c: c['verified_claims'][0]['claim'].__setitem__('n', 35)),
    'period': _q_json('plans.json', lambda p: _first(p, 'year').__setitem__('year', _first(p, 'year')['year'] - 1)),
    'currency': _q_json('dataset.json', lambda m: m.update(currency='USD', unit='美元')),
    'source': _q_json('dataset.json', lambda m: m.__setitem__('source', '篡改的来源')),
    'snapshot': _q_json('claims.json', lambda c: c.__setitem__('snapshot_id', '0000000000000000')),
    'claim_ref': _q_json('claims.json', lambda c: c['verified_claims'][0]['claim'].__setitem__('result_id', 'RS_000000000000')),
    'ops_value': _q_json('ops.json', _ops_value),
}


def test_quick_bundle_untouched_passes(bundles):
    rep = _verify(dict(bundles['quick']), bundles['_dir'])
    assert rep['ok'], rep['mismatches'][:3]


@pytest.mark.parametrize('name', sorted(QUICK_TAMPERS))
def test_quick_tamper_detected_after_rehash(bundles, name):
    fs = dict(bundles['quick'])
    QUICK_TAMPERS[name](fs)
    _rehash_files(fs)
    rep = _verify(fs, bundles['_dir'])
    assert not rep['ok'], f'{name} 未被发现'
    assert not rep['manifest_hash_mismatches']


def test_quick_report_text_tamper_detected(bundles):
    fs = dict(bundles['quick'])
    fs['report.md'] = fs['report.md'].decode().replace('第 7', '第 1', 1).encode()
    _rehash_files(fs)
    assert not _verify(fs, bundles['_dir'])['ok']


@pytest.mark.parametrize('gone', ['dataset.json', 'ops.json', 'evidence.json'])
def test_quick_missing_input_is_not_passed(bundles, gone):
    fs = dict(bundles['quick'])
    fs.pop(gone)
    man = json.loads(fs['manifest.json'])
    man['files_sha256'].pop(gone, None)
    fs['manifest.json'] = J(man)
    assert not _verify(fs, bundles['_dir'])['ok']


def test_quick_ops_metadata_mismatch_is_failure_not_skip():
    from finance_lab.ops.quick_record import QUICK_OPS_FORMAT, verify_ops_file
    ops = {'format': QUICK_OPS_FORMAT, 'meta_sha256': 'x', 'entries': []}
    bad, stats = verify_ops_file(ops, [], [], b'', {'a': 1}, meta_in_bundle=True)
    assert [b['field'] for b in bad] == ['metadata']
    bad, stats = verify_ops_file(ops, [], [], b'', None)
    assert [b['field'] for b in bad] == ['missing_inputs'] and stats.get('skipped')


# ---------------------------------------------------------------- 解读与事实的范围

def test_interpretation_scope_rule():
    from finance_lab.conclusion import scope_errors
    results = [{'result_id': 'R1', 'op': 'series'}, {'result_id': 'R2', 'op': 'cross_section'}]
    cat = {'R1:a': {'metrics': ['gross_margin_pct']}, 'R2:b': {'metrics': ['gross_margin_pct']}}
    assert scope_errors('比亚迪的毛利率处于同业中间一半。', ['R2:b'], cat, results) == []
    assert scope_errors('比亚迪的毛利率处于同业中间一半。', ['R1:a'], cat, results)
    assert scope_errors('比亚迪的净利率较高。', ['R2:b'], cat, results)  # 提到的指标不在依据里
