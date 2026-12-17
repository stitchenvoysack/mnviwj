# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""G5-0：各市场样本的字段覆盖与 G5-2A 首批候选指标缺口。

    PYTHONPATH=. .isolated/bin/python scripts/g5_coverage.py

输出 reports/g5/coverage.json 并打印摘要。字段已登记不代表公司实际披露：
逐市场统计字段清单、公司数、年份范围、报表模板，以及 12 个候选指标所需字段的可用性。
"""
from __future__ import annotations

import json
from pathlib import Path

from finance_lab.dataset_reader import read_rows
from finance_lab.samples import SAMPLES, load_sample

# G5-2A 首批 12 项候选指标的直接字段依赖（平均存量另需相邻年份，见计划第四节）
CANDIDATES = {
    '应付账款周转天数': ['ap', 'cost_of_revenue'],
    '营业周期': ['ar', 'inventory', 'revenue', 'cost_of_revenue'],
    '现金转换周期 CCC': ['ar', 'inventory', 'ap', 'revenue', 'cost_of_revenue'],
    '净营运资本': ['current_assets', 'current_liabilities'],
    '自由现金流率': ['operating_cash_flow', 'cash_for_long_term_assets', 'revenue'],
    '经营现金流对资本开支覆盖倍数': ['operating_cash_flow', 'cash_for_long_term_assets'],
    '简化应计比率': ['profit', 'operating_cash_flow', 'assets'],
    '经营现金流资产回报率': ['operating_cash_flow', 'assets'],
    '销售费用率': ['sales_expense', 'revenue'],
    '管理费用率': ['admin_expense', 'revenue'],
    '借款净额': ['short_term_debt', 'long_term_debt', 'cash'],
    '固定资产占比': ['fixed_assets', 'assets'],
}


def main() -> None:
    out = {}
    for k in SAMPLES:
        blob, _, meta = load_sample(k)
        rows = read_rows(blob)
        fields = set(rows.value_fields)
        years = sorted({y for rs in rows.rows.values() for y in rs})
        out[k] = {
            'companies': len(rows.rows), 'rows': rows.row_count,
            'years': [years[0], years[-1]], 'template': (meta or {}).get('statement_template', 'general'),
            'field_count': len(fields), 'fields': sorted(fields),
            'candidate_gaps': {name: sorted(set(req) - fields) for name, req in CANDIDATES.items()},
        }
    dest = Path('reports/g5/coverage.json')
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    for k, v in out.items():
        blocked = [n for n, g in v['candidate_gaps'].items() if g]
        print(f"{k}: {v['companies']} 家 {v['field_count']} 字段 模板 {v['template']}；"
              f"12 候选中 {len(blocked)} 项缺字段")
        for n in blocked:
            print(f"    缺 {v['candidate_gaps'][n]}：{n}")
    print(f'written {dest}')


if __name__ == '__main__':
    main()
