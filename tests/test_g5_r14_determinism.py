from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIELDS = {
    'revenue': 1000, 'cost_of_revenue': 600, 'sales_expense': 50, 'admin_expense': 40,
    'rd_expense': 30, 'finance_expense': 20, 'operating_profit': 260, 'profit': 100,
    'parent_profit': 90, 'operating_cash_flow': 150, 'cash_for_long_term_assets': 60,
    'assets': 1800, 'current_assets': 500, 'current_liabilities': 300, 'total_liabilities': 900,
    'total_equity': 1000, 'parent_equity': 1000, 'fixed_assets': 200, 'ar': 100,
    'inventory': 150, 'ap': 120, 'short_term_debt': 100, 'long_term_debt': 200,
    'cash': 250, 'goodwill': 50, 'intangible_assets': 30,
}


def build_records():
    import csv
    import io
    from finance_lab.decompose_methods import all_methods
    from finance_lab.ops import Panel, run_program

    buf = io.StringIO()
    fields = sorted(FIELDS)
    writer = csv.writer(buf)
    writer.writerow(['code', 'name', 'industry', 'year', *fields])
    for code, offset in (('A', 0), ('B', 1)):
        for year, multiplier in ((2022, 1), (2023, 2), (2024, 3)):
            writer.writerow([code, code, '测试行业', year, *[base * multiplier + offset for base in FIELDS.values()]])
    blob = buf.getvalue().encode()
    panel = Panel.from_blob(blob, None)
    records = []
    for method in all_methods():
        args = {'kind': method.kind, 'year': 2024}
        if method.uses_base_year:
            args['base_year'] = 2023
        program = {'steps': [
            {'id': 'R1', 'op': 'decompose', 'args': {'company': 'A', **args}},
            {'id': 'R2', 'op': 'decompose', 'args': {'company': 'B', **args}},
            {'id': 'R3', 'op': 'diff_results', 'args': {'base': {'ref': 'R1'}, 'target': {'ref': 'R2'}}},
        ]}
        record = run_program(program, panel)
        assert all(r['output'].get('available') for r in record['results'][:2]), method.kind
        assert record['results'][-1]['output']['items'], method.kind
        records.append(record)
    return blob, records


def main() -> None:
    blob, records = build_records()
    if len(sys.argv) >= 3 and sys.argv[1] == '--replay':
        from finance_lab.ops import replay_program
        old = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
        verdicts = [replay_program(record, blob, None) for record in old]
        assert all(v['ok'] for v in verdicts), [v for v in verdicts if not v['ok']]
    else:
        Path(sys.argv[2]).write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
    print(hashlib.sha256(json.dumps(records, ensure_ascii=False, sort_keys=True).encode()).hexdigest())


def test_all_registered_decompose_methods_are_stable_across_processes(tmp_path):
    script = Path(__file__).resolve()
    digest = None
    for seed in ('1', '2', '3'):
        path = tmp_path / f'seed-{seed}.json'
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=str(ROOT))
        proc = subprocess.run([sys.executable, str(script), '--out', str(path)], env=env,
                              check=True, capture_output=True, text=True)
        current = proc.stdout.strip()
        if digest is not None:
            assert current == digest
            previous = tmp_path / f'seed-{int(seed) - 1}.json'
            subprocess.run([sys.executable, str(script), '--replay', str(previous)], env=env,
                           check=True, capture_output=True, text=True)
        digest = current


if __name__ == '__main__':
    main()
