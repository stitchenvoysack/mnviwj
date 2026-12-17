# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import hashlib


from finance_lab.core import run, verify
from finance_lab.replay import resolve_input
from finance_lab.samples import load_sample


def test_public_sample_and_provenance():
    blob, industry, metadata = load_sample('annual')
    base = run(blob, industry=industry)
    assert not base['excluded']
    assert [(row['code'], row['observed'], row['down']) for row in base['records']] == [
        ('600519', True, False), ('600809', False, True),
    ]
    assert len({(report['code'], year) for report in metadata['reports'] for year in report['covers']}) == 6
    assert metadata['unit'] == '元'
    assert base['dataset'] == hashlib.sha256(blob).hexdigest()
    assert verify(resolve_input(base), base)
