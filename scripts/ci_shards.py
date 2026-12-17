# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G7-0：后端测试分片分配与 JUnit 报告汇总校验（仅依赖标准库）。

用法（仓库根目录）：
    python -m scripts.ci_shards files --shard 1 --total 4
    python -m scripts.ci_shards verify --collected reports/collected.txt --reports reports/shards --total 4
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WEIGHTS_PATH = Path('tests') / 'shard_weights.json'
DEFAULT_WEIGHT = 6.0
SLOWEST_LIMIT = 15

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')
_BANNER_RE = re.compile(r'^={3,}.*={3,}$')
_NODE_ID_RE = re.compile(r'^(?!\s)[^:\r\n]+\.py::.+$')
_SUMMARY_COLLECTED_RE = re.compile(r'\b(\d+)\s+(?:(?:tests?|items?)\s+)?collected\b')
_SUMMARY_ERROR_RE = re.compile(r'\b(\d+)\s+errors?\b')


@dataclass(frozen=True)
class TestTiming:
    """单条测试耗时记录（仅含名称与秒数，不含任何输出或失败详情）。"""

    name: str
    seconds: float
    module: str = ''


@dataclass(frozen=True)
class ShardReport:
    """单个分片的 JUnit XML 汇总结果。"""

    shard: int
    tests: int
    skipped: int
    failures: int
    errors: int
    duration: float
    timings: tuple[TestTiming, ...]


def _normalize_relpath(raw: str) -> str:
    norm = raw.replace('\\', '/')
    while norm.startswith('./'):
        norm = norm[2:]
    return norm


def load_weights(path: Path) -> dict[str, float]:
    """读取分片权重 JSON；校验键为路径字符串、值为非负数字。"""
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'权重文件格式错误，应为 JSON 对象：{path}')
    weights: dict[str, float] = {}
    for key, value in data.items():
        if not isinstance(key, str) or isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f'权重条目无效：{key!r}: {value!r}')
        weights[_normalize_relpath(key)] = float(value)
    return weights


def discover_test_files(root: Path = ROOT) -> list[str]:
    """扫描 tests/**/test_*.py，返回排序后的仓库相对 POSIX 路径。"""
    tests_dir = root / 'tests'
    if not tests_dir.is_dir():
        return []
    found: list[str] = []
    for path in tests_dir.rglob('test_*.py'):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(tests_dir).parts
        if any(part.startswith('.') or part == '__pycache__' for part in rel_parts):
            continue
        found.append(path.relative_to(root).as_posix())
    return sorted(found)


def pack_shards(
    files: Iterable[str],
    weights: dict[str, float],
    total: int,
    default_weight: float = DEFAULT_WEIGHT,
) -> list[list[str]]:
    """按权重降序贪心装箱（最长优先），同权重按路径字典序稳定决胜。

    不在 files 中的权重条目会被自动忽略；未配置权重的文件使用 default_weight。
    """
    if total < 1:
        raise ValueError(f'分片总数必须 >= 1，收到：{total}')
    unique_files = sorted({_normalize_relpath(f) for f in files})
    norm_weights = {_normalize_relpath(k): float(v) for k, v in weights.items()}

    weighted = [(path, norm_weights.get(path, float(default_weight))) for path in unique_files]
    weighted.sort(key=lambda item: (-item[1], item[0]))

    bins: list[list[str]] = [[] for _ in range(total)]
    loads: list[float] = [0.0] * total
    for path, weight in weighted:
        idx = min(range(total), key=lambda i: (round(loads[i], 9), i))
        bins[idx].append(path)
        loads[idx] += weight

    return [sorted(bucket) for bucket in bins]


def shard_files(
    shard: int,
    total: int,
    root: Path = ROOT,
    weights_path: Path | None = None,
) -> list[str]:
    """返回第 shard 个分片（1-based）的测试文件列表。"""
    if total < 1:
        raise ValueError(f'分片总数必须 >= 1，收到：{total}')
    if shard < 1 or shard > total:
        raise ValueError(f'分片编号必须在 1..{total} 之间，收到：{shard}')
    wpath = weights_path if weights_path is not None else root / DEFAULT_WEIGHTS_PATH
    weights = load_weights(wpath) if wpath.is_file() else {}
    discovered = discover_test_files(root)
    return pack_shards(discovered, weights, total)[shard - 1]


def parse_collected(text: str) -> list[str]:
    """稳健读取 `pytest --collect-only -q` 输出中的用例 ID。

    用例 ID 的 [...] 内可能含空格或中文，不能按空白切分；同时排除末尾汇总行和警告段。
    """
    node_ids: list[str] = []
    in_footer = False
    has_error_banner = False
    last_non_empty = ''

    for raw_line in text.splitlines():
        line = _ANSI_RE.sub('', raw_line)
        stripped = line.strip()
        if stripped:
            last_non_empty = stripped
        if _BANNER_RE.match(stripped):
            in_footer = True
            if 'ERROR' in stripped:
                has_error_banner = True
            continue
        if not in_footer and _NODE_ID_RE.match(line):
            node_ids.append(line)

    if has_error_banner:
        raise ValueError('测试收集阶段出现错误，无法继续校验')

    if last_non_empty and not _NODE_ID_RE.match(last_non_empty):
        err_match = _SUMMARY_ERROR_RE.search(last_non_empty)
        if err_match and int(err_match.group(1)) > 0:
            raise ValueError(f'测试收集阶段存在 {err_match.group(1)} 项错误')
        col_match = _SUMMARY_COLLECTED_RE.search(last_non_empty)
        if col_match:
            summary_count = int(col_match.group(1))
            if summary_count != len(node_ids):
                raise ValueError(
                    f'收集清单解析不一致：识别到 {len(node_ids)} 条用例，但汇总行为 {summary_count} 条'
                )

    if not node_ids:
        raise ValueError('收集清单为空，未识别到任何测试用例')
    return node_ids


def count_collected(text: str) -> int:
    """收集到的用例数。"""
    return len(parse_collected(text))


def _module_of(classname: str, modules: set[str]) -> str:
    """JUnit 的 classname 是模块名，测试写在类里时后面还有类名；取能对上的最长模块名。"""
    parts = classname.split('.')
    for n in range(len(parts), 0, -1):
        if '.'.join(parts[:n]) in modules:
            return '.'.join(parts[:n])
    return classname


def _safe_int(raw: str | None) -> int:
    if raw is None or raw == '':
        return 0
    return int(raw)


def _safe_float(raw: str | None) -> float:
    if raw is None or raw == '':
        return 0.0
    return float(raw)


def _format_case_name(testcase: ET.Element) -> str:
    classname = (testcase.attrib.get('classname') or '').replace('\r', ' ').replace('\n', ' ').strip()
    name = (testcase.attrib.get('name') or '').replace('\r', ' ').replace('\n', ' ').strip()
    if classname and name:
        return f'{classname}::{name}'
    return name or classname or '<unnamed>'


def parse_junit_report(shard: int, xml_path: Path) -> ShardReport:
    """解析单个分片的 JUnit XML，仅提取计数与耗时，绝不读取失败文本或捕获输出。"""
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as exc:
        raise ValueError(f'分片 shard-{shard} 的 XML 报告损坏，无法解析：{xml_path.name}') from exc

    root = tree.getroot()
    if root.tag == 'testsuites':
        suites = root.findall('testsuite')
    elif root.tag == 'testsuite':
        suites = [root]
    else:
        raise ValueError(f'分片 shard-{shard} 的 XML 根节点无效：{root.tag}')

    if not suites:
        raise ValueError(f'分片 shard-{shard} 的 XML 报告缺少 testsuite 节点')

    cases: list[ET.Element] = []
    for suite in suites:
        cases.extend(suite.findall('testcase'))

    attr_tests = sum(_safe_int(s.attrib.get('tests')) for s in suites)
    tests = len(cases) if cases else attr_tests

    attr_skipped = sum(_safe_int(s.attrib.get('skipped')) for s in suites)
    elem_skipped = sum(1 for c in cases if c.find('skipped') is not None)
    skipped = max(attr_skipped, elem_skipped)

    attr_failures = sum(_safe_int(s.attrib.get('failures')) for s in suites)
    elem_failures = sum(len(c.findall('failure')) for c in cases)
    failures = max(attr_failures, elem_failures)

    attr_errors = sum(_safe_int(s.attrib.get('errors')) for s in suites)
    elem_errors = sum(len(c.findall('error')) for c in cases)
    errors = max(attr_errors, elem_errors)

    timings = tuple(
        TestTiming(name=_format_case_name(case), seconds=_safe_float(case.attrib.get('time')),
                   module=case.attrib.get('classname') or '')
        for case in cases
    )
    if any('time' in s.attrib for s in suites):
        duration = sum(_safe_float(s.attrib.get('time')) for s in suites)
    else:
        duration = sum(t.seconds for t in timings)

    return ShardReport(
        shard=shard,
        tests=tests,
        skipped=skipped,
        failures=failures,
        errors=errors,
        duration=duration,
        timings=timings,
    )


def find_shard_reports(reports_dir: Path, total: int) -> tuple[dict[int, Path], list[str]]:
    """递归查找 reports_dir 下的 shard-1.xml .. shard-N.xml。"""
    found: dict[int, Path] = {}
    problems: list[str] = []
    for shard in range(1, total + 1):
        target = f'shard-{shard}.xml'
        matches = sorted(p for p in reports_dir.rglob(target) if p.is_file())
        if not matches:
            problems.append(f'缺少分片报告：{target}')
        elif len(matches) > 1:
            problems.append(f'发现重复的分片报告：{target}（共 {len(matches)} 份）')
        else:
            found[shard] = matches[0]
    return found, problems


def verify_reports(collected_path: Path, reports_dir: Path, total: int) -> tuple[bool, list[str], list[str]]:
    """校验收集总数与各分片 JUnit XML，返回 (是否通过, 标准输出行, 错误信息行)。"""
    errors: list[str] = []
    lines: list[str] = []

    if total < 1:
        return False, [], [f'分片总数必须 >= 1，收到：{total}']
    if not collected_path.is_file():
        return False, [], [f'收集清单文件不存在：{collected_path}']
    if not reports_dir.is_dir():
        return False, [], [f'报告目录不存在：{reports_dir}']

    try:
        collected = parse_collected(collected_path.read_text(encoding='utf-8'))
    except ValueError as exc:
        return False, [], [str(exc)]

    collected_count = len(collected)
    found_paths, find_errors = find_shard_reports(reports_dir, total)
    errors.extend(find_errors)

    reports: list[ShardReport] = []
    for shard in range(1, total + 1):
        xml_path = found_paths.get(shard)
        if xml_path is None:
            continue
        try:
            reports.append(parse_junit_report(shard, xml_path))
        except ValueError as exc:
            errors.append(str(exc))

    sum_tests = sum(r.tests for r in reports)
    sum_skipped = sum(r.skipped for r in reports)
    sum_failures = sum(r.failures for r in reports)
    sum_errors = sum(r.errors for r in reports)

    lines.append(
        f'测试汇总：全库收集 {collected_count} 项，分片合计 {sum_tests} 项，'
        f'跳过 {sum_skipped} 项，失败 {sum_failures} 项，错误 {sum_errors} 项'
    )
    lines.append('各分片统计：')
    by_shard = {r.shard: r for r in reports}
    for shard in range(1, total + 1):
        rep = by_shard.get(shard)
        if rep is None:
            lines.append(f'  shard-{shard}: 缺失或解析失败')
        else:
            lines.append(
                f'  shard-{shard}: {rep.tests} 项，跳过 {rep.skipped} 项，'
                f'失败 {rep.failures} 项，错误 {rep.errors} 项，耗时 {rep.duration:.2f}s'
            )

    all_timings = [t for r in reports for t in r.timings]
    all_timings.sort(key=lambda t: (-t.seconds, t.name))
    top_slowest = all_timings[:SLOWEST_LIMIT]
    if top_slowest:
        lines.append(f'最慢测试（前 {len(top_slowest)} 项）：')
        for idx, item in enumerate(top_slowest, start=1):
            lines.append(f'  {idx:2d}. {item.seconds:.2f}s  {item.name}')

    if len(reports) == total and sum_tests != collected_count:
        errors.append(f'用例总数不一致：全库收集 {collected_count} 项，各分片合计 {sum_tests} 项')
    if len(reports) == total:  # 逐文件核对：重复执行不能抵消漏跑
        want = Counter(node.split('.py::', 1)[0].replace('/', '.') for node in collected)
        got = Counter(_module_of(t.module, set(want)) for t in all_timings)
        diff = [f'{m}（应有 {want[m]}，实际 {got[m]}）' for m in sorted(set(want) | set(got)) if want[m] != got[m]]
        if diff:
            errors.append('以下测试文件的用例数不一致：' + '、'.join(diff[:10]) + (f' 等 {len(diff)} 个' if len(diff) > 10 else ''))

    failed_shards = [
        f'shard-{r.shard}（失败 {r.failures}，错误 {r.errors}）'
        for r in reports
        if r.failures > 0 or r.errors > 0
    ]
    if failed_shards:
        errors.append('存在失败或错误的分片：' + '、'.join(failed_shards))

    if not errors:
        lines.append('分片校验通过。')
    return not errors, lines, errors


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='后端测试分片分配与 JUnit 报告汇总校验')
    sub = parser.add_subparsers(dest='command', required=True)

    p_files = sub.add_parser('files', help='输出指定分片的测试文件列表')
    p_files.add_argument('--shard', type=int, required=True, help='分片编号（从 1 开始）')
    p_files.add_argument('--total', type=int, default=4, help='分片总数（默认 4）')
    p_files.add_argument('--root', type=Path, default=ROOT, help='仓库根目录（默认当前仓库）')
    p_files.add_argument('--weights', type=Path, default=None, help='权重 JSON 路径（默认 tests/shard_weights.json）')

    p_verify = sub.add_parser('verify', help='校验各分片 JUnit XML 与全库收集总数')
    p_verify.add_argument('--collected', type=Path, required=True, help='pytest --collect-only -q 输出文件')
    p_verify.add_argument('--reports', type=Path, required=True, help='分片 JUnit XML 所在目录（递归查找）')
    p_verify.add_argument('--total', type=int, default=4, help='分片总数（默认 4）')

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == 'files':
        if args.total < 1 or args.shard < 1 or args.shard > args.total:
            print(
                f'参数无效：要求 1 <= shard <= total，当前 shard={args.shard}, total={args.total}',
                file=sys.stderr,
            )
            return 1
        if args.weights is not None and not args.weights.is_file():
            print(f'权重文件不存在：{args.weights}', file=sys.stderr)
            return 1
        try:
            selected = shard_files(args.shard, args.total, root=args.root, weights_path=args.weights)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        for path in selected:
            print(path)
        return 0

    if args.command == 'verify':
        ok, out_lines, err_lines = verify_reports(args.collected, args.reports, args.total)
        for line in out_lines:
            print(line)
        for line in err_lines:
            print(f'校验失败：{line}', file=sys.stderr)
        return 0 if ok else 1

    return 2


if __name__ == '__main__':
    raise SystemExit(main())
