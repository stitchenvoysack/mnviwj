"""Offline drill against a temporary copy. Never switches the live catalogue."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from finance_lab import period_store as store
from finance_lab.ops.engine import replay_program, run_program
from finance_lab.ops.panel import Panel
from finance_lab.samples import load_sample

SAMPLE = 'cn_1858ffc4'
PERIOD = dict(frequency='quarter', basis='single', range=dict(type='list', periods=['2024Q2']))
PROGRAM = {'steps':[dict(id='R1', op='cross_section', args=dict(metric='revenue', period=PERIOD))]}


def drill(root):
    blob, _, meta = load_sample(SAMPLE)
    version = store.current_version(SAMPLE)
    manifest = json.loads((version/'manifest.json').read_bytes())
    data = json.loads((version/'disclosures.json').read_bytes())
    evidence = {f.name:json.loads(f.read_bytes()) for f in version.glob('*.json')
                if f.name not in ('manifest.json', 'disclosures.json')}
    manifest['note'] = '模拟修订演练，仅供测试'
    old = store.publish(SAMPLE, manifest, data, evidence, root=root)
    def evaluate():
        frozen = store.verify(SAMPLE, blob, meta, root)
        snapshot = dict(meta, quarter_v2=frozen)
        run = run_program(PROGRAM, Panel.from_blob(blob, snapshot))
        members = run['results'][0]['output']['members']
        return snapshot, run, {m['code']:m['rank'] for m in members}
    m1, rec1, before = evaluate()
    code = min(before, key=before.get)
    row = next(r for r in data[code]['2024'] if r['field']=='revenue' and r['period']['fiscal_quarter']==2)
    origin = row['value']
    # Simulate a reallocation across Q2 and Q3. H1 now equals Q1, FY is unchanged.
    row['value'] = next(r['value'] for r in data[code]['2024'] if r['field']=='revenue'
                        and r['period']['fiscal_quarter']==1)
    row['revision_id'] = 'em@2026-12-17'
    change = dict(simulated=True, code=code, field='revenue', period='2024Q2', previous=origin, revised=row['value'],
                  affected_singles=['2024Q2','2024Q3'], affected_ttm=['2024Q2','2025Q2'])
    evidence['reconciliation.json'][code] = dict(simulated=True, decision='仅测试版本切换', change=change)
    new = store.publish(SAMPLE, manifest, data, evidence, root=root, keep_current=True)
    assert store.current_version(SAMPLE, root).name == old
    store.switch(SAMPLE, new, root=root)
    m2, rec2, after = evaluate()
    assert before != after and replay_program(rec1, blob, m1)['ok']
    assert not replay_program(rec1, blob, m2)['ok']
    store.switch(SAMPLE, old, root=root)
    assert evaluate()[2] == before and replay_program(rec2, blob, m2)['ok']
    return dict(change, old=old, new=new, rolled_back_to=store.current_version(SAMPLE, root).name,
                rankings={c:[before.get(c),after.get(c)] for c in sorted(before.keys() | after.keys())
                          if before.get(c) != after.get(c)},
                conclusion=[f'2024Q2 营收首位为 {min(r, key=r.get)}' for r in (before,after)])


if __name__ == '__main__':
    with TemporaryDirectory() as d:
        print(json.dumps(drill(Path(d)), ensure_ascii=False, indent=2))
