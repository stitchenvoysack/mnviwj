# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from finance_lab.ops import Panel, validate_program
from finance_lab.samples import load_sample


def test_nested_year_object_is_validation_error_not_unhashable_crash():
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    program = {'steps': [{'id': 'R1', 'op': 'series', 'args': {
        'company': '600519', 'metrics': ['roe'], 'years': [{'year': 2024}]}}]}
    errors = validate_program(program, panel)
    assert errors and errors[0]['code'] == 'bad_type'
    assert '年份整数数组' in errors[0]['message']


def test_continuation_ignores_nested_company_objects_from_rejected_model_plan():
    from finance_lab.continuation import state_of
    record = {'steps': [{'op': 'company_compare', 'args': {
        'companies': [{'code': '600519'}], 'metrics': ['roe'], 'years': [2024]}}]}
    assert state_of(record) is None
    mixed = {'steps': [{'op': 'company_compare', 'args': {
        'companies': ['600519', {'code': '000858'}], 'metrics': ['roe'], 'years': [2024]}}]}
    assert state_of(mixed)['companies'] == ['600519']


def test_non_integer_and_unsorted_years_are_rejected_without_set_type_errors():
    blob, _, meta = load_sample('c15')
    panel = Panel.from_blob(blob, meta)
    for years in ([{'start': 2023, 'end': 2024}], [2024, 2023], [True]):
        program = {'steps': [{'id': 'R1', 'op': 'series', 'args': {
            'company': '600519', 'metrics': ['roe'], 'years': years}}]}
        assert validate_program(program, panel)
