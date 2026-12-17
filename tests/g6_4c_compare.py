# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G6-4C 测试专用结果投影：保留展示顺序、精确值、缺失原因和证据，不去除财务字段。"""
import json

_VOLATILE = {'result_id', 'run_id', 'operation_id', 'created_at', 'updated_at', 'generated_at'}


def _project(value):
    if isinstance(value, dict):
        return {key: _project(value[key]) for key in sorted(value) if key not in _VOLATILE}
    if isinstance(value, list):
        return [_project(item) for item in value]
    return value


def result_projection(result):
    return _project({key: result.get(key) for key in ('op', 'args', 'output', 'signals', 'summary', 'currency')})


def first_difference(left, right, path='$'):
    if type(left) is not type(right):
        return path, left, right
    if isinstance(left, dict):
        for key in sorted(set(left) | set(right)):
            if key not in left or key not in right:
                return f'{path}.{key}', left.get(key), right.get(key)
            found = first_difference(left[key], right[key], f'{path}.{key}')
            if found:
                return found
        return None
    if isinstance(left, list):
        if len(left) != len(right):
            return f'{path}.length', len(left), len(right)
        for i, (a, b) in enumerate(zip(left, right)):
            found = first_difference(a, b, f'{path}[{i}]')
            if found:
                return found
        return None
    return None if left == right else (path, left, right)


def assert_same_projection(actual, expected):
    a, b = result_projection(actual), result_projection(expected)
    difference = first_difference(a, b)
    if difference:
        path, left, right = difference
        raise AssertionError(f'{path}: actual={json.dumps(left, ensure_ascii=False)} expected={json.dumps(right, ensure_ascii=False)}')
