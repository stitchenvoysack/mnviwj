# free signals: https://194-242-56-10.sslip.io/m/gh
"""G2-13 盲读答卷：答卷不泄露版本，密钥能解盲，评分汇总按密钥换回新旧版。"""
from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
FROZEN = ROOT / 'tests' / 'fixtures' / 'g2_13_writing' / 'frozen'
_spec = importlib.util.spec_from_file_location('blind_pack', ROOT / 'scripts' / 'g2_13_blind_pack.py')
bp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bp)


def _fake_new(tmp: Path) -> Path:
    """用冻结的旧版造一份“新版”：快速回答加一句话回答，深入研究换成报告正文。"""
    new = tmp / 'new'
    new.mkdir()
    for cid in ('W06', 'W09', 'W16'):
        d = json.loads((FROZEN / f'{cid}.json').read_text('utf-8'))
        d['code_label'] = 'newcode'
        if 'quick' in d and d['quick'].get('execution'):
            d['quick']['answer'] = {'lead': '新版一句话回答。', 'shown_on_page': True}
        for k in ('research_rule', 'research_model'):
            if k in d:
                d[k]['report_body'] = '# 问题\n\n研究编号 RR_x\n\n## 回答\n\n新版报告正文。'
        (new / f'{cid}.json').write_text(json.dumps(d, ensure_ascii=False), 'utf-8')
    return new


def test_pack_hides_version_and_key_unblinds(tmp_path) -> None:
    new = _fake_new(tmp_path)
    out = tmp_path / 'pack'
    assert bp.pack(SimpleNamespace(old=str(FROZEN), new=str(new), out=str(out), seed=1)) == 0
    key = json.loads((out / '_密钥_仅组织者.json').read_text('utf-8'))
    assert set(key['cases']) == {'W06', 'W09', 'W16'}
    for cid, k in key['cases'].items():
        sheet = (out / '答卷' / f'{cid}.md').read_text('utf-8')
        assert 'newcode' not in sheet and '6998019' not in sheet and 'RR_' not in sheet and 'sha256' not in sheet
        a_part = sheet.split('## A', 1)[1].split('## B', 1)[0]
        marker = '新版' if 'W06' == cid else '新版报告正文' if cid == 'W09' else None
        if marker:
            assert (marker in a_part) == (k['A'] == 'new')


def test_score_maps_preferences_back(tmp_path) -> None:
    new = _fake_new(tmp_path)
    out = tmp_path / 'pack'
    bp.pack(SimpleNamespace(old=str(FROZEN), new=str(new), out=str(out), seed=1))
    key = json.loads((out / '_密钥_仅组织者.json').read_text('utf-8'))
    rows = list(csv.reader(open(out / '评分表.csv', encoding='utf-8-sig')))
    sheet = tmp_path / '读者.csv'
    with open(sheet, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(rows[0])
        for r in rows[1:]:  # 每题都选新版；新版三项都能说出，旧版只能说出结论
            new_a = key['cases'][r[0]]['A'] == 'new'
            a, b = (['是', '是', '是'], ['是', '否', '否']) if new_a else (['是', '否', '否'], ['是', '是', '是'])
            w.writerow([r[0], r[1], 'A' if new_a else 'B', *a, *b, 'W06 的 A 写错年份' if r[0] == 'W06' else '', ''])
    res = tmp_path / 'r.md'
    bp.score(SimpleNamespace(key=str(out / '_密钥_仅组织者.json'), sheets=[str(sheet)], out=str(res)))
    text = res.read_text('utf-8')
    assert '新版多数偏好：3 / 3' in text
    assert '| 读者 | 新版 | 3/3 | 3/3 | 3/3 |' in text and '| 读者 | 旧版 | 3/3 | 0/3 | 0/3 |' in text
    assert 'W06（A=' in text and '写错年份' in text
