"""G7-0：后端测试分片脚本（scripts/ci_shards.py）与权重表的单元测试。"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts import ci_shards


def _write_junit(
    path: Path,
    cases: list[dict[str, object]],
    *,
    suite_time: float | None = None,
) -> None:
    """构造合成的 pytest 风格 JUnit XML，便于离线校验。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    failures = sum(1 for c in cases if c.get('failure'))
    errors = sum(1 for c in cases if c.get('error'))
    skipped = sum(1 for c in cases if c.get('skipped'))
    total_time = sum(float(c.get('time', 0.1)) for c in cases) if suite_time is None else suite_time

    root = ET.Element('testsuites', {'name': 'pytest tests'})
    suite = ET.SubElement(
        root,
        'testsuite',
        {
            'name': 'pytest',
            'tests': str(len(cases)),
            'errors': str(errors),
            'failures': str(failures),
            'skipped': str(skipped),
            'time': f'{total_time:.3f}',
        },
    )
    for case in cases:
        tc = ET.SubElement(
            suite,
            'testcase',
            {
                'classname': str(case.get('classname', 'tests.test_sample')),
                'name': str(case['name']),
                'time': f'{float(case.get("time", 0.1)):.3f}',
            },
        )
        if case.get('failure'):
            msg, body = case['failure']
            el = ET.SubElement(tc, 'failure', {'message': str(msg)})
            el.text = str(body)
        if case.get('error'):
            msg, body = case['error']
            el = ET.SubElement(tc, 'error', {'message': str(msg)})
            el.text = str(body)
        if case.get('skipped'):
            msg, body = case['skipped']
            el = ET.SubElement(tc, 'skipped', {'type': 'pytest.skip', 'message': str(msg)})
            el.text = str(body)
        if case.get('stdout'):
            el = ET.SubElement(tc, 'system-out')
            el.text = str(case['stdout'])
        if case.get('stderr'):
            el = ET.SubElement(tc, 'system-err')
            el.text = str(case['stderr'])

    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)


def test_repo_every_test_file_in_exactly_one_shard_and_balanced():
    """真实仓库下：每个测试文件恰好落入一个分片，且各片权重满足均衡上限。"""
    discovered = ci_shards.discover_test_files(ci_shards.ROOT)
    assert 'tests/test_ci_shards.py' in discovered

    weights = ci_shards.load_weights(ci_shards.ROOT / ci_shards.DEFAULT_WEIGHTS_PATH)
    shards = [ci_shards.shard_files(i, 4) for i in range(1, 5)]

    flat = [path for bucket in shards for path in bucket]
    assert len(flat) == len(set(flat))
    assert set(flat) == set(discovered)
    assert all(bucket for bucket in shards)

    shard_loads = [sum(weights.get(p, ci_shards.DEFAULT_WEIGHT) for p in bucket) for bucket in shards]
    heaviest = max(shard_loads)
    lightest = min(shard_loads)
    max_single = max(weights.get(p, ci_shards.DEFAULT_WEIGHT) for p in discovered)
    assert heaviest <= max(lightest * 1.25, max_single)


def test_packing_is_deterministic_and_breaks_ties_by_path():
    """打乱输入顺序后分片结果完全一致，同权重文件按路径字典序确定分配。"""
    files = [f'tests/test_{ch}.py' for ch in ('d', 'b', 'a', 'c', 'f', 'e', 'h', 'g')]
    weights = {'tests/test_b.py': 20, 'tests/test_a.py': 20, 'tests/test_c.py': 10, 'tests/test_d.py': 10}

    first = ci_shards.pack_shards(files, weights, total=4)
    second = ci_shards.pack_shards(list(reversed(files)), dict(reversed(list(weights.items()))), total=4)
    assert first == second

    # 权重同为 20 的 test_a 与 test_b 应按路径顺序落入 shard-1、shard-2
    assert 'tests/test_a.py' in first[0]
    assert 'tests/test_b.py' in first[1]


def test_new_unweighted_file_included_and_stale_weight_ignored(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """新增未配权文件与子目录文件都会被纳入，已删除文件的权重条目被忽略。"""
    tests_dir = tmp_path / 'tests'
    (tests_dir / 'sub').mkdir(parents=True)
    for rel in ('test_heavy.py', 'test_mid.py', 'test_brand_new.py', 'sub/test_nested.py'):
        (tests_dir / rel).write_text('def test_ok():\n    assert True\n', encoding='utf-8')

    weights_file = tests_dir / 'shard_weights.json'
    weights_file.write_text(
        json.dumps(
            {
                'tests/test_heavy.py': 40,
                'tests/test_mid.py': 30,
                'tests/test_removed_old.py': 999,
            }
        ),
        encoding='utf-8',
    )

    all_from_cli: list[str] = []
    for idx in range(1, 3):
        rc = ci_shards.main(['files', '--shard', str(idx), '--total', '2', '--root', str(tmp_path)])
        assert rc == 0
        out_lines = [line for line in capsys.readouterr().out.splitlines() if line]
        all_from_cli.extend(out_lines)

    assert sorted(all_from_cli) == [
        'tests/sub/test_nested.py',
        'tests/test_brand_new.py',
        'tests/test_heavy.py',
        'tests/test_mid.py',
    ]
    assert 'tests/test_removed_old.py' not in all_from_cli


def test_balance_rule_respects_single_oversized_file():
    """一般情形最重分片不超过最轻分片 1.25 倍；单文件超过阈值时该文件独占最重分片。"""
    balanced_files = [f'tests/test_{i:02d}.py' for i in range(12)]
    balanced_weights = {f'tests/test_{i:02d}.py': 10 + i * 5 for i in range(12)}
    shards = ci_shards.pack_shards(balanced_files, balanced_weights, total=4)
    loads = [sum(balanced_weights[p] for p in s) for s in shards]
    assert max(loads) <= min(loads) * 1.25

    # 单文件极大时，它单独占一个分片，其余分片承载剩余文件
    skew_weights = {f'tests/test_{i:02d}.py': 10 for i in range(8)}
    skew_weights['tests/test_00.py'] = 500
    skew_shards = ci_shards.pack_shards(list(skew_weights), skew_weights, total=4)
    skew_loads = [sum(skew_weights[p] for p in s) for s in skew_shards]
    assert max(skew_loads) == 500
    assert ['tests/test_00.py'] in skew_shards


@pytest.mark.parametrize(
    'argv',
    [
        ['files', '--shard', '0', '--total', '4'],
        ['files', '--shard', '5', '--total', '4'],
        ['files', '--shard', '-1', '--total', '4'],
        ['files', '--shard', '1', '--total', '0'],
    ],
)
def test_files_invalid_arguments_exit_nonzero(argv: list[str], capsys: pytest.CaptureFixture[str]):
    """越界分片编号或非法总数必须返回非零退出码并输出中文提示。"""
    rc = ci_shards.main(argv)
    assert rc != 0
    assert capsys.readouterr().err.strip()


def test_count_collected_handles_spaces_chinese_and_warnings():
    """含空格、中文与冒号的参数化 ID 正确计数，末尾汇总行和警告段不误计。"""
    text = '\n'.join(
        [
            'tests/test_a.py::test_cn[2024年 贵州茅台 资产负债率]',
            'tests/test_a.py::TestGroup::test_cmp[五粮液 vs 茅台: 2021-2024 对比]',
            'tests/test_b.py::test_spaces[a b c   d]',
            '',
            '=============================== warnings summary ===============================',
            'tests/test_a.py::test_cn[2024年 贵州茅台 资产负债率]',
            '  /repo/finance_lab/core.py:10: DeprecationWarning: sample warning',
            '',
            '-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html',
            '3 tests collected, 1 warning in 0.42s',
        ]
    )
    assert ci_shards.count_collected(text) == 3


def test_verify_passes_on_matching_synthetic_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """递归发现 4 份合成报告、总数匹配且无失败时校验通过，并输出最慢 15 项。"""
    node_ids = [f'tests/test_s{(i % 4) + 1}.py::test_case_{i:02d}[中文 参数 {i}]' for i in range(18)]
    collected = tmp_path / 'collected.txt'
    collected.write_text('\n'.join(node_ids) + '\n\n18 tests collected in 1.23s\n', encoding='utf-8')

    reports_dir = tmp_path / 'reports'
    for shard in range(1, 5):
        cases = []
        for idx in range(shard - 1, 18, 4):
            entry: dict[str, object] = {
                'classname': f'tests.test_s{shard}',
                'name': f'test_case_{idx:02d}[中文 参数 {idx}]',
                'time': float(idx + 1),
            }
            if idx == 0:
                entry['skipped'] = ('缺少样本', 'skip detail')
            cases.append(entry)
        _write_junit(reports_dir / f'shard-report-{shard}' / f'shard-{shard}.xml', cases)

    rc = ci_shards.main(['verify', '--collected', str(collected), '--reports', str(reports_dir), '--total', '4'])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ''
    assert '全库收集 18 项' in captured.out
    assert '分片合计 18 项' in captured.out
    assert '跳过 1 项' in captured.out
    for shard in range(1, 5):
        assert f'shard-{shard}:' in captured.out
    # 18 项中最慢 15 项应为 test_case_17..test_case_03，最快的 test_case_00 不在榜内
    assert 'test_case_17' in captured.out
    assert 'test_case_03' in captured.out
    assert 'test_case_00' not in captured.out
    assert 'skip detail' not in captured.out


def test_verify_fails_on_missing_shard(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """缺少任意分片报告时返回退出码 1 并明确指出缺失文件。"""
    collected = tmp_path / 'collected.txt'
    collected.write_text(
        'tests/test_a.py::test_1\ntests/test_b.py::test_2\n\n2 tests collected in 0.10s\n',
        encoding='utf-8',
    )
    reports_dir = tmp_path / 'reports'
    _write_junit(reports_dir / 'shard-1.xml', [{'name': 'test_1', 'time': 0.2}])

    rc = ci_shards.main(['verify', '--collected', str(collected), '--reports', str(reports_dir), '--total', '2'])
    captured = capsys.readouterr()
    assert rc == 1
    assert 'shard-2.xml' in captured.err


def test_verify_fails_on_count_mismatch(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """各分片用例数之和与全库收集数不一致时返回退出码 1。"""
    collected = tmp_path / 'collected.txt'
    collected.write_text(
        'tests/test_a.py::test_1\ntests/test_a.py::test_2\ntests/test_b.py::test_3\n\n3 tests collected in 0.10s\n',
        encoding='utf-8',
    )
    reports_dir = tmp_path / 'reports'
    _write_junit(reports_dir / 'shard-1.xml', [{'name': 'test_1', 'time': 0.2}])
    _write_junit(reports_dir / 'shard-2.xml', [{'name': 'test_3', 'time': 0.3}])

    rc = ci_shards.main(['verify', '--collected', str(collected), '--reports', str(reports_dir), '--total', '2'])
    captured = capsys.readouterr()
    assert rc == 1
    assert '不一致' in captured.err


def test_verify_fails_on_failure_and_never_prints_failure_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """存在失败或错误时返回退出码 1，且绝不输出失败详情、错误堆栈或捕获输出。"""
    collected = tmp_path / 'collected.txt'
    collected.write_text(
        'tests/test_a.py::test_fail[含 空格]\ntests/test_b.py::test_err\n\n2 tests collected in 0.10s\n',
        encoding='utf-8',
    )
    reports_dir = tmp_path / 'reports'
    secrets = (
        'SECRET_FAIL_MESSAGE_991',
        'SECRET_FAIL_TRACEBACK_992',
        'SECRET_ERR_MESSAGE_993',
        'SECRET_ERR_TRACEBACK_994',
        'SECRET_CAPTURED_STDOUT_995',
        'SECRET_CAPTURED_STDERR_996',
    )
    _write_junit(
        reports_dir / 'sub1' / 'shard-1.xml',
        [
            {
                'classname': 'tests.test_a',
                'name': 'test_fail[含 空格]',
                'time': 1.25,
                'failure': (secrets[0], secrets[1]),
                'stdout': secrets[4],
                'stderr': secrets[5],
            }
        ],
    )
    _write_junit(
        reports_dir / 'sub2' / 'shard-2.xml',
        [
            {
                'classname': 'tests.test_b',
                'name': 'test_err',
                'time': 0.50,
                'error': (secrets[2], secrets[3]),
            }
        ],
    )

    rc = ci_shards.main(['verify', '--collected', str(collected), '--reports', str(reports_dir), '--total', '2'])
    captured = capsys.readouterr()
    assert rc == 1
    assert 'shard-1' in captured.err
    assert 'shard-2' in captured.err
    combined = captured.out + '\n' + captured.err
    for secret in secrets:
        assert secret not in combined
    # 测试名和耗时仍应正常输出
    assert 'tests.test_a::test_fail[含 空格]' in captured.out
    assert '1.25s' in captured.out


def test_verify_duplicate_run_cannot_hide_a_missing_test(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """总数相同但某个文件没有运行（另一个文件跑了两次）时仍须失败；写在类里的测试按模块归属。"""
    collected = tmp_path / 'collected.txt'
    collected.write_text(
        'tests/test_a.py::TestX::test_1\ntests/test_b.py::test_2\n\n2 tests collected in 0.10s\n', encoding='utf-8')
    argv = ['verify', '--collected', str(collected), '--reports', str(tmp_path / 'r'), '--total', '2']
    a = {'name': 'test_1', 'classname': 'tests.test_a.TestX'}
    _write_junit(tmp_path / 'r' / 'shard-1.xml', [a])
    _write_junit(tmp_path / 'r' / 'shard-2.xml', [{'name': 'test_2', 'classname': 'tests.test_b'}])
    assert ci_shards.main(argv) == 0
    capsys.readouterr()
    _write_junit(tmp_path / 'r' / 'shard-2.xml', [a])
    assert ci_shards.main(argv) == 1
    assert 'tests.test_b（应有 1，实际 0）' in capsys.readouterr().err
