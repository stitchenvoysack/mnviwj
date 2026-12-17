import json
import pytest
from finance_lab.core import DEMO, run, verify

data = DEMO.read_bytes()


def test_baseline_and_replay():
    r = run(data)
    assert [(g['down'],g['n']) for g in r['groups']] == [(2,3),(1,3)]
    assert [v['gap_pp'] for v in r['records']] == [20,15,5,0,-5,-10]
    assert not r['records'][3]['down']
    assert verify(data,json.loads(json.dumps(r)))


def test_second_run():
    first, second = run(data), run(data, op='ge', threshold_pp=10)
    assert first['dataset'] == second['dataset'] and first['id'] != second['id']
    assert [(g['down'],g['n']) for g in second['groups']] == [(1,2),(2,4)]
    assert [a['name'] for a,b in zip(first['records'],second['records']) if a['observed']!=b['observed']] == ['丙']


@pytest.mark.parametrize('op,n',[('gt',2),('ge',3)])
def test_boundary(op,n):
    assert run(data,op=op,threshold_pp=5)['groups'][0]['n']==n


def test_zero_base():
    assert '001' in run(data.replace(b'2022,100,',b'2022,0,',1))['excluded']


def test_gap():
    assert '001' in run(data.replace(b'2024,145',b'2025,145'))['excluded']


def test_duplicate():
    with pytest.raises(ValueError,match='重复'):
        run(data+data.splitlines()[1])


def test_empty_group():
    assert run(data, threshold_pp=99)['groups'][0]['rate'] is None


def test_altered():
    r=run(data)
    r['groups'][0]['rate']=1
    with pytest.raises(ValueError):
        verify(data,r)


def test_unknown_op():
    with pytest.raises(ValueError):
        run(data,op='sql')


def test_source_contract():
    from finance_lab.schema import validate_mapping
    m = dict(ar='ACCOUNTS_RECE', assets='TOTAL_ASSETS', profit='NETPROFIT',revenue='OPERATE_INCOME')
    assert validate_mapping(m)
    with pytest.raises(ValueError,match='PARENT_NETPROFIT'):
        validate_mapping({**m,'profit':'PARENT_NETPROFIT'})
    with pytest.raises(ValueError,match='TOTAL_OPERATE_INCOME'):
        validate_mapping({**m,'revenue':'TOTAL_OPERATE_INCOME'})


def test_bad_header():
    with pytest.raises(ValueError, match='列名'):
        run(data.replace(b'profit',b'parent_profit'))


def test_baseline_industry():
    assert len(run(data.replace('制造业,2023'.encode(),'运输业,2023'.encode(),1))['records'])==5


def test_import(tmp_path):
    from finance_lab.import_csv import compare
    meta = DEMO.with_suffix('.json')
    assert compare(DEMO,meta,2023,'制造业')['runs'][0]==run(data)
    bad=tmp_path/'bad.json'
    bad.write_text(meta.read_text(encoding='utf-8').replace('净利润','归母净利润'),encoding='utf-8')
    with pytest.raises(ValueError,match='映射'):
        compare(DEMO,bad,2023,'制造业')


def test_different_data():
    new=data.replace(b'130,1100',b'100,1100')
    assert run(data)['dataset']!=run(new)['dataset']
    with pytest.raises(ValueError):
        verify(new,run(data))


def test_comparison_equal_roa():
    assert not run(data)['records'][3]['down']
    assert run(data)['records'][3]['code']=='004'
