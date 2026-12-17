# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""G1-E 结论层：事实声明逐条核对 + 克制的解读。

事实层
- 程序先从每个结果里整理出“可引用数值清单”（编号如 ``R3:target.value``，附中文标签与显示值）。
- 模型写事实声明时只能引用清单中的编号；程序逐条核对：
  1. 引用存在；
  2. 文本里出现的每个数字（年份除外）都能在所引用的数值中找到，按显示精度一致；
  3. 方向词（高于/低于、上升/下降等）与引用值的大小关系或变化符号一致；
  4. 文本提到的公司确实出现在所引用的结果里；
  5. 不含越界措辞（显著性、因果断言、预测、估值与投资建议）。
- 未通过的声明打回重写（只重写被拒的条目，最多一次）；仍失败的删去并记录原因，不进入最终结论。
- 模型写数字时可写成 ``{R3:target.value}`` 占位，由程序回填显示值并补进引用（G2-13 A4）。

解读层
- 每条解读必须引用至少一条已核对通过的事实；解读里的数字只能来自所引事实；
  措辞限制更严（禁止“必然”“一定”等确定性表述）。界面上标注为“解读”。

没有模型时，程序按结果生成事实与模板化解读，经同一套核对。
"""
from __future__ import annotations

import json
import re

from . import currency as _ccy
from fractions import Fraction
from typing import Any

from .dictionary import delta_unit, get_metric
from .kernels import dupont_contributions
from .direction_check import direction_errors, effect_errors, plain_effect_names
from .findings import robust_claim_errors
from .hypotheses import HEDGE_WORDS, STATUS_ZH as HYP_STATUS_ZH, guard_phrases, unproven_claim_errors
from .llm_client import LLMServiceError
from .writing_guide import WRITING_GUIDE, WRITING_GUIDE_VERSION

CONCLUSION_VERSION = 'g2-13-conclusion-v9'  # v9（B-49）：拆解贡献的正负和抵消关系也核对；v8（G7-4）：没有写数字的涨跌说法也与逐年数值核对；v7（G7-4）：拆解事实补齐解读范围指标（scope_metrics），不改既有 metrics；v6（G3-5）：解读须与所依据事实的指标和比较范围相符； v5：写作指南与核验分开，数字可由程序回填，拦截把经营原因写成结论；v4：附带内容块（blocks）； v2：结论附带程序提取的发现（findings）；v3：发现补齐六类，并拦截无门槛扫描依据的“稳健”说法
# 没有模型参与的结论（快答、规则模式、季度）文字由程序生成，v7 的改动与它们无关；继续记为 v6，已导出的旧包才能逐项重算一致
RULE_CONCLUSION_VERSION = 'g2-13-conclusion-v6'
WRITER_PROMPT_VERSION = 'g2-writer-v6'
MAX_REWRITES = 1  # G2-13 A4：只重写被拒的条目，最多一次，且服从剩余额度

# ---------------------------------------------------------------- 措辞

DISALLOWED_FACT = (
    '显著', 'p<', 'p <', 'p值小于', '统计上', '导致', '引起', '因果', '证明', '因为', '所以', '由于',
    '预计', '预测', '将会', '未来将', '有望', '明年', '后市', '估值', '低估', '高估', '目标价', '买入', '卖出',
    '增持', '减持', '推荐', '值得投资', '投资建议', '必然', '一定会',
)
DISALLOWED_INTERP = DISALLOWED_FACT + ('一定', '肯定', '毫无疑问', '绝对', '必将', '注定')

UP_WORDS = ('上升', '增长', '提高', '提升', '改善', '增加', '扩大', '走高', '回升', '上涨')
DOWN_WORDS = ('下降', '减少', '降低', '下滑', '恶化', '收窄', '走低', '回落', '下跌', '缩小')
HIGHER_WORDS = ('高于', '超过', '大于', '领先', '优于', '多于', '强于')
LOWER_WORDS = ('低于', '少于', '小于', '落后', '弱于', '不及', '逊于')


_NEUTRAL_TERMS = re.compile(r'绝对额|绝对值|绝对数|绝对金额|绝对水平')  # 财务术语，不是语气词


def wording_hits(text: str, words: tuple[str, ...]) -> list[str]:
    low = _NEUTRAL_TERMS.sub('', (text or '').lower())
    return [w for w in words if w.lower() in low]


# ---------------------------------------------------------------- 可引用数值

# ---------------------------------------------------------------- 经营原因（G2-13 A4）
# 财报数字只能说明“数字上来自哪一项”。品牌、提价、渠道、需求、管理等原因不在数据里，
# 不加“可能 / 待验证”就写成解释时拦截。只在出现“原因”提示词的同一句里判断。
CAUSE_CUES = ('得益', '受益', '归因', '归功', '源于', '来自', '由于', '因为', '导致', '造成', '引起', '驱动', '带动',
              '推动', '拉动', '依靠', '依赖', '凭借', '靠', '说明', '反映', '体现', '表明', '证明', '原因')
BUSINESS_CAUSES = ('品牌', '提价', '涨价', '降价', '价格战', '售价', '出厂价', '定价', '产品结构', '高端化', '渠道', '营销',
                   '广告', '市场份额', '市占率', '护城河', '议价', '经销商', '直销', '宏观', '经济环境', '景气', '消费升级',
                   '消费降级', '需求', '销量', '产能', '扩产', '战略', '管理层', '管理能力', '管理水平', '经营管理', '供应链',
                   '原材料', '汇率', '疫情', '竞争', '政策', '技术', '规模效应')
CAUSE_HEDGES = HEDGE_WORDS + ('核实', '未必', '不一定', '尚不清楚', '不能说明', '不说明', '无法说明', '不代表', '并非', '不在财报')
_SENT_RE = re.compile(r'[。；;！!？?\n]')


def cause_claim_errors(text: str) -> list[str]:
    """把财报以外的经营原因写成结论（未加“可能 / 待验证”）时返回错误。

    只看措辞：同一句里同时出现“原因”提示词（得益于、来自、说明……）和财报以外的经营因素（品牌、提价、需求……），
    且没有“可能 / 待验证 / 需要核实”等限定时报错。“来自归母净利率”这类会计拆分不含经营因素，不受影响。
    """
    errs: list[str] = []
    for sent in _SENT_RE.split(_strip_metric_names(text or '')):
        if not sent or any(h in sent for h in CAUSE_HEDGES):
            continue
        cue = next((c for c in CAUSE_CUES if c in sent), None)
        term = next((t for t in BUSINESS_CAUSES if t in sent), None)
        if cue and term:
            errs.append(f'把财报以外的经营原因写成了结论（“{term}”）：财报数字只能说明数字上来自哪一项，'
                        f'经营原因须写成“可能……，需要年报或其他资料核实”')
    return errs


_PLACEHOLDER_RE = re.compile(r'\{\s*([A-Z]\d+:[^{}\s]+?)\s*\}')


def fill_values(text: Any, cat: dict[str, dict[str, Any]]) -> tuple[Any, list[str]]:
    """把文本中的 ``{编号}`` 换成该数值的显示值；返回 (新文本, 用到的编号)。

    显示值已带单位，占位后紧跟的同一单位（如 ``{R1:x}亿元``）去掉，避免重复。未知编号原样保留，由核对报错。
    """
    if not isinstance(text, str) or '{' not in text:
        return text, []
    used: list[str] = []
    parts: list[str] = []
    pos = 0
    for m in _PLACEHOLDER_RE.finditer(text):
        ref = m.group(1)
        if ref not in cat:
            continue  # 未知编号原样保留
        disp = cat[ref]['display']
        parts.append(text[pos:m.start()] + disp)
        pos = m.end()
        unit = re.sub(r'^[-+\d.,]+\s*', '', disp)  # 显示值里的单位部分，如“亿美元”“%”“个百分点”
        rest = text[pos:]
        if unit and rest.lstrip().startswith(unit):
            pos += len(rest) - len(rest.lstrip()) + len(unit)
        if ref not in used:
            used.append(ref)
    parts.append(text[pos:])
    return ''.join(parts), used


_DOUBLE_NEG_RE = re.compile(r'(' + '|'.join(UP_WORDS + DOWN_WORDS) + r')(?:了)?\s*[-−]\s*\d')


def double_negative_errors(text: Any) -> list[str]:
    """方向词后直接跟负数（如“减少 -0.41 个百分点”）意思相反，要求写成绝对值。"""
    m = _DOUBLE_NEG_RE.search(text) if isinstance(text, str) else None
    return [f'“{m.group(1)}”后面跟了负数，意思会反过来：方向已由“{m.group(1)}”表达，数字请写绝对值，'
            f'或改写成“变化为 -x”'] if m else []


def placeholder_errors(text: Any) -> list[str]:
    bad = _PLACEHOLDER_RE.findall(text) if isinstance(text, str) else []
    return [f'引用不存在：{"、".join(bad)}'] if bad else []


def _frac(v: Any) -> Fraction | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, dict):
        if v.get('fraction'):
            return Fraction(v['fraction'])
        if isinstance(v.get('value'), (int, float)):
            return Fraction(str(v['value']))
        return None
    if isinstance(v, int):
        return Fraction(v)
    if isinstance(v, float):
        return Fraction(str(v))
    if isinstance(v, str) and re.fullmatch(r'-?\d+/\d+', v):
        return Fraction(v)
    return None


def _disp(v: Fraction, unit: str, currency: str) -> str:
    if unit == 'boolean_0_1':
        return '是' if v else '否'
    if unit in ('%',):
        return f'{float(v):.2f}%'
    if unit in ('percentage_point', 'pp'):
        return f'{float(v):.2f} 个百分点'
    if unit == '元':
        return _ccy.format_money(float(v), currency)
    if unit == 'int':
        return str(int(v))
    if unit == '天':
        return f'{float(v):.1f} 天'
    return f'{float(v):.4g}'


# G7-4：拆解事实在 scope_errors 中的指标覆盖（仅用于解读范围核对，不改动既有 metrics 字段）。
# expense_change、asset_growth_structure、ocf_profit_gap 仅计算原始金额科目及其差额，没有对应的非原始指标 ID，不登记。
_EXPENSE_STRUCTURE_SCOPE_METRICS: dict[str, str] = {
    'cost_of_revenue': 'cost_of_revenue_pct',
    'sga_expense': 'sga_ratio_pct',
    'sales_expense': 'sales_expense_ratio_pct',
    'admin_expense': 'admin_expense_ratio_pct',
    'rd_expense': 'rd_expense_ratio_pct',
    'finance_expense': 'finance_expense_ratio_pct',
}

_DECOMPOSE_SCOPE_METRICS: dict[str, dict[str, Any]] = {
    'ccc': {
        'level': {'ccc_days'},
        'delta': {'ccc_days'},
        'parts': {
            'ar_turnover_days': {'ccc_days', 'ar_turnover_days'},
            'inventory_turnover_days': {'ccc_days', 'inventory_turnover_days'},
            'ap_turnover_days': {'ccc_days', 'ap_turnover_days'},
        },
    },
    'fcf_change': {
        'level': {'free_cash_flow'},
        'delta': {'free_cash_flow', 'fcf_change'},
        'parts': {
            'ocf': {'free_cash_flow', 'fcf_change'},
            'capex': {'free_cash_flow', 'fcf_change'},
        },
    },
    'roa_two_factor': {
        'level': {'roa'},
        'delta': {'roa'},
        'parts': {
            'margin': {'roa', 'net_margin'},
            'turnover': {'roa', 'asset_turnover'},
        },
    },
    'gross_profit_change': {
        'level': {'gross_profit'},
        'delta': {'gross_profit'},
        'parts': {
            'revenue': {'gross_profit'},
            'gross_margin': {'gross_profit', 'gross_margin_pct'},
        },
    },
    'nwc_change': {
        'level': {'net_working_capital'},
        'delta': {'net_working_capital'},
        'parts': {
            'current_assets': {'net_working_capital'},
            'current_liabilities': {'net_working_capital'},
        },
    },
    'net_borrowings_change': {
        'level': {'net_borrowings'},
        'delta': {'net_borrowings'},
        'parts': {
            'short_term_debt': {'net_borrowings'},
            'long_term_debt': {'net_borrowings'},
            'cash': {'net_borrowings'},
        },
    },
    'inventory_days_change': {
        'level': {'inventory_turnover_days'},
        'delta': {'inventory_turnover_days'},
        'parts': {
            'stock': {'inventory_turnover_days'},
            'denom_inv': {'inventory_turnover_days'},
        },
    },
    'ar_days_change': {
        'level': {'ar_turnover_days'},
        'delta': {'ar_turnover_days'},
        'parts': {
            'stock': {'ar_turnover_days'},
            'denom_inv': {'ar_turnover_days'},
        },
    },
    'rd_change': {
        'parts': {
            'rd_intensity': {'rd_expense_ratio_pct'},
        },
    },
    'operating_profit_bridge': {
        'parts': {
            'gross_profit': {'gross_profit'},
        },
    },
}


def _decompose_scope_metrics(kind: str, path: str) -> set[str] | None:
    spec = _DECOMPOSE_SCOPE_METRICS.get(kind)
    if not spec:
        return None
    if path in ('start', 'end', 'ccc_base', 'ccc_curr'):
        return spec.get('level')
    if path in ('delta', 'unexplained'):
        return spec.get('delta')
    if path.startswith('contributions.'):
        return (spec.get('parts') or {}).get(path[len('contributions.'):])
    return None


def build_catalog(results: list[dict], currency: str = 'CNY') -> dict[str, dict[str, Any]]:
    """把各结果中的关键数值整理成可引用清单。

    每个数值都绑定主体（公司）、报告期、指标与单位：编号 → {value, unit, label, display, names,
    years, metrics, kind}。核验时文本中的每个数字必须对应到这样一个完整的财务事实。
    """
    cat: dict[str, dict[str, Any]] = {}
    default_currency = currency

    def put(rid: str, path: str, raw: Any, unit: str, label: str, names: list[str] | None = None, kind: str = 'level',
            *, years: tuple[int, ...] | list[int] | None = None, metrics: set[str] | list[str] | None = None,
            scope_metrics: set[str] | list[str] | None = None) -> None:
        v = _frac(raw)
        if v is None:
            return
        entry = {'value': v, 'unit': unit, 'label': label, 'display': _disp(v, unit, currency),
                 'names': names or [], 'kind': kind, 'currency': currency,
                 'years': sorted(set(years or [])), 'metrics': sorted(set(metrics or []))}
        if scope_metrics:
            entry['scope_metrics'] = sorted(set(scope_metrics))
        cat[f'{rid}:{path}'] = entry

    from .period_values import period_shaped

    def gap(rid: str, path: str, label: str, names: list[str], reason: str, *, years, metrics, periods=None, m: dict) -> None:
        """B5-3：缺失也是可引用的证据（公司、期间、原因），只能用来说明“无法计算”，不能支撑任何数字。"""
        cat[f'{rid}:{path}'] = {'value': None, 'unit': 'missing', 'label': label, 'display': f'无法计算（{reason}）',
                                'names': names, 'kind': 'missing', 'currency': currency, 'reason': reason,
                                # 原因里提到的基期年份也属于这条缺失证据
                                'years': sorted(set(years) | extract_years(reason)), 'metrics': sorted(set(metrics)),
                                **({'periods': periods} if periods else {}),
                                'basis_zh': m.get('zh_name') or ''}

    def tag(ref: str, labels: list[str], o: dict) -> None:
        """期间结果的数值记下期间 label 与口径，核对时财季、单季/滚动四季、同比/环比要与引用一致。"""
        if ref in cat:
            cat[ref]['periods'] = labels
            cat[ref]['basis_zh'] = o.get('zh_name') or ''
            if '增速' in cat[ref]['basis_zh']:  # “营业收入同比增速”在文中会被识别为年度增速指标，同样接受
                from .period_values import growth_base
                from .dictionary import INDICATOR_DICTIONARY
                extra = [m for mid in cat[ref]['metrics'] for m in INDICATOR_DICTIONARY if growth_base(m) == mid]
                cat[ref]['metrics'] = sorted(set(cat[ref]['metrics']) | set(extra))

    def annual_gaps(rid: str, op: str, o: dict) -> None:
        """B-43：年度结果里某家公司缺数时，也给出带公司名的缺数条目；路径与数值条目分开，不会被当成数值。"""
        cells = []  # (路径, 公司, 年份, 原因, 指标)
        if op == 'cross_section' and (o.get('target') or {}).get('available') is False:
            cells.append(('target', o['target']['name'], o['year'], o['target'].get('reason'), o))
        elif op == 'series':
            cells += [(f'metrics[{i}].points[{j}]', o['name'], p['year'], p.get('reason'), m)
                      for i, m in enumerate(o['metrics']) for j, p in enumerate(m['points']) if p['value'] is None]
        elif op == 'trend':
            cells += [(f'points[{j}]', o['name'], p['year'], p.get('reason'), o)
                      for j, p in enumerate(o.get('points') or []) if p['value'] is None]
        elif op == 'coverage' and len(o['rows']) <= 5:  # 名单很长时只给合计，避免清单过长
            cells += [(f'rows[{i}].cells[{j}]', row['name'], c['year'], c.get('reason'), o)
                      for i, row in enumerate(o['rows']) for j, c in enumerate(row['cells']) if not c['available']]
        for path, name, year, reason, m in cells:
            if reason:
                gap(rid, f'{path}.missing', f'{name} {year} 年{m["zh_name"]}', [name], reason, years=[year], metrics={m['metric_id']}, m=m)

    for r in results:
        rid, op, o = r['result_id'], r['op'], r['output']
        currency = r.get('currency') or default_currency  # B7-6：put/gap 闭包读取当前结果的币种
        if period_shaped(o):
            if op == 'series':
                for i, m in enumerate(o['metrics']):
                    for j, p in enumerate(m['points']):
                        ref = f'metrics[{i}].points[{j}].value'
                        put(rid, ref, p['value'], m['unit'], f'{o["name"]} {p["label"]}{m["zh_name"]}', [o['name']],
                            'change' if o['period']['transform']['type'] != 'level' else 'level',
                            years=[p['fiscal_year']], metrics={m['metric_id']})
                        tag(f'{rid}:{ref}', [p['label']], m)
                        if p['value'] is None and p.get('reason'):
                            gap(rid, ref, f'{o["name"]} {p["label"]}{m["zh_name"]}', [o['name']], p['reason'],
                                years=[p['fiscal_year']], metrics={m['metric_id']}, periods=[p['label']], m=m)
            elif op == 'company_compare':
                for i, m in enumerate(o['metrics']):
                    for j, e in enumerate(m['by_period']):
                        for k, row in enumerate(e['rows']):
                            ref = f'metrics[{i}].by_period[{j}].rows[{k}].value'
                            put(rid, ref, row['value'], m['unit'], f'{row["name"]} {e["label"]}{m["zh_name"]}', [row['name']],
                                'change' if o['period']['transform']['type'] != 'level' else 'level',
                                years=[e['fiscal_year']], metrics={m['metric_id']})
                            tag(f'{rid}:{ref}', [e['label']], m)
                        for k, x in enumerate(e.get('missing') or []):
                            gap(rid, f'metrics[{i}].by_period[{j}].missing[{k}]', f'{x["name"]} {e["label"]}{m["zh_name"]}',
                                [x['name']], x.get('reason') or '无法计算', years=[e['fiscal_year']],
                                metrics={m['metric_id']}, periods=[e['label']], m=m)
            elif op == 'cross_section':
                yr, mids, lab = [o['year']], {o['metric_id']}, o['label']
                for k, zh in (('median', '中位数'), ('q1', '下四分位'), ('q3', '上四分位')):
                    put(rid, f'stats.{k}', (o.get('stats') or {}).get(k), o['unit'], f'{lab}{o["zh_name"]}同业{zh}', years=yr, metrics=mids)
                    tag(f'{rid}:stats.{k}', [lab], o)
                put(rid, 'n', o['n'], 'int', f'{lab}{o["zh_name"]}有效样本家数', years=yr, metrics=mids)
                t = o.get('target') or {}
                if t.get('available'):
                    put(rid, 'target.value', t['value'], o['unit'], f'{t["name"]} {lab}{o["zh_name"]}', [t['name']], years=yr, metrics=mids)
                    tag(f'{rid}:target.value', [lab], o)
                    put(rid, 'target.rank', t['rank'], 'int', f'{t["name"]}{o["zh_name"]}排名（{"从低到高" if o["order"] == "asc" else "从高到低"}）',
                        [t['name']], years=yr, metrics=mids)
                for idx, m in enumerate(o['members']):
                    put(rid, f'members[{idx}].value', m['value'], o['unit'], f'{m["name"]} {lab}{o["zh_name"]}（第 {m["rank"]} 名）',
                        [m['name']], years=yr, metrics=mids)
                    tag(f'{rid}:members[{idx}].value', [lab], o)
            elif op == 'trend':
                nm, mids = [o['name']], {o['metric_id']}
                for j, p in enumerate(o['points']):
                    put(rid, f'points[{j}].value', p['value'], o['unit'], f'{o["name"]} {p["label"]}{o["zh_name"]}', nm,
                        years=[p['fiscal_year']], metrics=mids)
                    tag(f'{rid}:points[{j}].value', [p['label']], o)
                    if p['value'] is None and p.get('reason'):
                        gap(rid, f'points[{j}].value', f'{o["name"]} {p["label"]}{o["zh_name"]}', nm, p['reason'],
                            years=[p['fiscal_year']], metrics=mids, periods=[p['label']], m=o)
                ys = [o['points'][0]['fiscal_year'], o['points'][-1]['fiscal_year']]
                for k, zh, u in (('start', o['start_label'], o['unit']), ('end', o['end_label'], o['unit'])):
                    put(rid, k, o.get(k), u, f'{o["name"]} {zh}{o["zh_name"]}', nm, years=[ys[0] if k == 'start' else ys[1]], metrics=mids)
                    tag(f'{rid}:{k}', [zh], o)
                put(rid, 'change', o.get('change'), delta_unit(o['unit']), f'{o["name"]} {o["zh_name"]} {o["start_label"]}→{o["end_label"]}变化',
                    nm, 'change', years=ys, metrics=mids)
                tag(f'{rid}:change', [o['start_label'], o['end_label']], o)
                put(rid, 'change_rate_pct', o.get('change_rate_pct'), '%', f'{o["name"]} {o["zh_name"]} {o["start_label"]}→{o["end_label"]}变化率',
                    nm, 'change', years=ys, metrics=mids)
                tag(f'{rid}:change_rate_pct', [o['start_label'], o['end_label']], o)
            continue
        annual_gaps(rid, op, o)
        if op == 'peer_set':
            put(rid, 'n', o['n'], 'int', f'{o["year"]} 年比较对象家数', years=[o['year']])
        elif op == 'quarter_series':
            m = o['metrics'][0]
            for j, p in enumerate(m['points']):
                season = '一二三四'[p['quarter']-1]
                label = f'{o["name"]} {p["year"]} 年第{season}季度{m["zh_name"]}'
                put(rid, f'metrics[0].points[{j}].value', p['value'], m['unit'], label,
                    [o['name']], years=[p['year']], metrics=[m['metric_id']])
                if p['value'] is not None:
                    cat[f'{rid}:metrics[0].points[{j}].value']['quarter'] = p['quarter']
        elif op == 'series':
            for i, m in enumerate(o['metrics']):
                mids = {m['metric_id']}
                for j, p in enumerate(m['points']):
                    lab = f'{o["name"]} {p["year"]} 年{m["zh_name"]}'
                    put(rid, f'metrics[{i}].points[{j}].value', p['value'], m['unit'], lab, [o['name']],
                        years=[p['year']], metrics=mids)
                    if p.get('delta_from_prev'):
                        put(rid, f'metrics[{i}].points[{j}].delta_from_prev', p['delta_from_prev'], delta_unit(m['unit']),
                            f'{o["name"]} {m["zh_name"]} {p.get("prev_year")}→{p["year"]} 年变化', [o['name']], 'change',
                            years=[p.get('prev_year') or p['year'], p['year']], metrics=mids)
        elif op == 'cross_section':
            base = f'{o["year"]} 年{o["zh_name"]}同业'
            yr, mids = [o['year']], {o['metric_id']}
            for k, zh in (('median', '中位数'), ('q1', '下四分位'), ('q3', '上四分位'), ('min', '最小值'), ('max', '最大值')):
                put(rid, f'stats.{k}', (o.get('stats') or {}).get(k), o['unit'], f'{base}{zh}', years=yr, metrics=mids)
            put(rid, 'n', o['n'], 'int', f'{base}有效样本家数', years=yr, metrics=mids)
            t = o.get('target') or {}
            if t.get('available'):
                nm = [t['name']]
                put(rid, 'target.value', t['value'], o['unit'], f'{t["name"]} {o["year"]} 年{o["zh_name"]}', nm, years=yr, metrics=mids)
                put(rid, 'target.rank', t['rank'], 'int', f'{t["name"]}{o["zh_name"]}排名（{"从低到高" if o["order"] == "asc" else "从高到低"}）',
                    nm, years=yr, metrics=mids)
                put(rid, 'target.percentile', t['percentile'], 'pp_plain', f'{t["name"]}{o["zh_name"]}分位（0–100）', nm, years=yr, metrics=mids)
                put(rid, 'target.diff_vs_median', t['diff_vs_median'], delta_unit(o['unit']), f'{t["name"]}与中位数之差', nm, 'diff',
                    years=yr, metrics=mids)
            for idx in list(range(min(3, len(o['members'])))) + list(range(max(3, len(o['members']) - 2), len(o['members']))):
                m = o['members'][idx]
                put(rid, f'members[{idx}].value', m['value'], o['unit'], f'{m["name"]} {o["year"]} 年{o["zh_name"]}（第 {m["rank"]} 名）',
                    [m['name']], years=yr, metrics=mids)
        elif op == 'trend':
            nm, mids = [o['name']], {o['metric_id']}
            lab = f'{o["name"]} {o["zh_name"]} {o["start_year"]}→{o["end_year"]}'
            span = [o['start_year'], o['end_year']]
            put(rid, 'start', o.get('start'), o['unit'], f'{o["name"]} {o["start_year"]} 年{o["zh_name"]}', nm, years=[o['start_year']], metrics=mids)
            put(rid, 'end', o.get('end'), o['unit'], f'{o["name"]} {o["end_year"]} 年{o["zh_name"]}', nm, years=[o['end_year']], metrics=mids)
            put(rid, 'change', o.get('change'), delta_unit(o['unit']), f'{lab}变化', nm, 'change', years=span, metrics=mids)
            put(rid, 'change_rate_pct', o.get('change_rate_pct'), '%', f'{lab}变化率', nm, 'change', years=span, metrics=mids)
            if o.get('cagr_pct_approx') is not None:
                put(rid, 'cagr_pct_approx', o['cagr_pct_approx'], '%', f'{lab}年复合增速（近似）', nm, 'change', years=span, metrics=mids)
        elif op == 'decompose' and o.get('available'):
            nm = [o['name']]
            if o['kind'] == 'dupont':
                span = [o['base_year'], o['year']]
                put(rid, 'roe_base', o['roe_base'], '%', f'{o["name"]} {o["base_year"]} 年 ROE', nm, years=[o['base_year']], metrics={'roe', 'dupont_roe'})
                put(rid, 'roe_curr', o['roe_curr'], '%', f'{o["name"]} {o["year"]} 年 ROE', nm, years=[o['year']], metrics={'roe', 'dupont_roe'})
                put(rid, 'delta_roe', o['delta_roe'], 'percentage_point', f'{o["name"]} ROE {o["base_year"]}→{o["year"]} 变化', nm, 'change',
                    years=span, metrics={'roe', 'dupont_roe'})
                labels = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
                fmet = {'net_profit_margin_parent': {'net_margin', 'parent_profit'}, 'asset_turnover': {'asset_turnover'},
                        # G5-2R1：权益乘数已是注册指标，同名因子关联须包含它
                        'equity_multiplier': {'debt_to_assets', 'debt_to_equity', 'equity_multiplier'}}
                for k, v in dupont_contributions(o):
                    put(rid, f'contributions.{k}', v, 'percentage_point', f'{labels.get(k, k)}对 ROE 变化的贡献', nm, 'change',
                        years=span, metrics=fmet.get(k, set()) | {'roe', 'dupont_roe'})
            elif o['kind'] == 'profit':
                b, y = o['base_year'], o['year']
                for k, zh, unit, kind, yrs, mids in (
                    ('profit_base', f'{b} 年净利润', '元', 'level', [b], {'profit'}),
                    ('profit_curr', f'{y} 年净利润', '元', 'level', [y], {'profit'}),
                    ('profit_change', '净利润变化', '元', 'change', [b, y], {'profit'}),
                    ('revenue_effect', '营收变化的贡献', '元', 'change', [b, y], {'revenue', 'profit'}),
                    ('margin_effect', '净利率变化的贡献', '元', 'change', [b, y], {'net_margin', 'profit'}),
                    ('net_margin_base_pct', f'{b} 年净利率', '%', 'level', [b], {'net_margin'}),
                    ('net_margin_curr_pct', f'{y} 年净利率', '%', 'level', [y], {'net_margin'}),
                ):
                    put(rid, k, o.get(k), unit, f'{o["name"]} {zh}', nm, kind, years=yrs, metrics=mids)
            else:
                # G5-2R0：注册表分派（ccc 等）。未知 kind 明确报错，不再兜底成 expense_structure。
                if o['kind'] == 'expense_structure':
                    for i, it in enumerate(o['items']):
                        sm = _EXPENSE_STRUCTURE_SCOPE_METRICS.get(it['field'])
                        put(rid, f'items[{i}].share_of_revenue_pct', it.get('share_of_revenue_pct'), '%',
                            f'{o["name"]} {o["year"]} 年{it["zh_name"]}占营收比', nm, years=[o['year']],
                            metrics={it['field']}, scope_metrics={sm} if sm else None)
                else:
                    from .decompose_methods import get_method
                    kind = o['kind']

                    def _put_decompose(path: str, *a: Any, **kw: Any) -> None:
                        put(rid, path, *a, scope_metrics=_decompose_scope_metrics(kind, path), **kw)

                    get_method(kind).facts(o, _put_decompose)
        elif op == 'screen':
            yr = [o['year']]
            put(rid, 'eligible_n', o['eligible_n'], 'int', f'{o["year"]} 年参与筛选家数', years=yr)
            put(rid, 'matched_n', o['matched_n'], 'int', f'{o["year"]} 年入选家数', years=yr)
            if o.get('funnel'):  # 满足全部条件的家数；带“取前 N 名”时多于入选家数
                put(rid, 'passed_n', o['funnel'][-1]['passed_count'], 'int', f'{o["year"]} 年满足全部条件家数', years=yr)
            for i, f in enumerate(o.get('funnel') or []):  # 门槛可引用，“毛利率高于 60%”才有依据
                put(rid, f'funnel[{i}].threshold', f['threshold'], get_metric(f['metric'])['unit'], f'筛选门槛：{f["zh_name"]}',
                    years=yr, metrics={f['metric']})
            for i, m in enumerate(o['matched'][:SCREEN_LISTED]):
                for mid, v in m['values'].items():
                    put(rid, f'matched[{i}].values.{mid}', v, get_metric(mid)['unit'], f'{m["name"]} {o["year"]} 年{get_metric(mid)["zh_name"]}',
                        [m['name']], years=yr, metrics={mid})
        elif op == 'group_compare':
            om = o['outcome']['metric']
            yrs = [o['year'], o['year'] + o['outcome']['horizon']]
            by = o['group_by']
            put(rid, 'group_by.threshold', by['threshold'], get_metric(by['metric'])['unit'],
                f'{o["year"]} 年分组门槛：{get_metric(by["metric"])["zh_name"]}', years=yrs, metrics={by['metric']})
            for i, g in enumerate(o['groups']):
                gl = '符合条件组' if g['in_group'] else '其余公司'
                put(rid, f'groups[{i}].n', g['n'], 'int', f'{gl}家数', years=yrs)
                put(rid, f'groups[{i}].event_count', g['event_count'], 'int', f'{gl}发生事件家数', years=yrs)
                put(rid, f'groups[{i}].rate', _frac(g.get('rate')) * 100 if g.get('rate') else None, '%', f'{gl}事件比例', years=yrs)
                put(rid, f'groups[{i}].mean_change', g.get('mean_change'), delta_unit(get_metric(om)['unit']),
                    f'{gl}平均变化', kind='change', years=yrs, metrics={om})
            put(rid, 'diff_pp', o.get('diff_pp'), 'percentage_point', '两组事件比例之差', kind='diff', years=yrs)
            put(rid, 'diff', o.get('diff'), delta_unit(get_metric(om)['unit']), '两组平均变化之差', kind='diff', years=yrs, metrics={om})
            put(rid, 'test.p_value', o['test'].get('p_value'), 'plain', '检验 p 值', years=yrs)
        elif op == 'company_compare':
            for i, m in enumerate(o['metrics']):
                mids, u = {m['metric_id']}, m['unit']
                for j, e in enumerate(m['by_year']):
                    yr = [e['year']]
                    for k, row in enumerate(e['rows']):
                        put(rid, f'metrics[{i}].by_year[{j}].rows[{k}].value', row['value'], u,
                            f'{row["name"]} {e["year"]} 年{m["zh_name"]}', [row['name']], years=yr, metrics=mids)
                    if e.get('spread'):
                        put(rid, f'metrics[{i}].by_year[{j}].spread', e['spread'], delta_unit(u),
                            f'{e["year"]} 年{m["zh_name"]}最高（{e["highest"]["name"]}）与最低（{e["lowest"]["name"]}）之差',
                            [e['highest']['name'], e['lowest']['name']], 'diff', years=yr, metrics=mids)
        elif op == 'cash_quality':
            nm = [o['name']]
            fields = (('profit', '净利润', '元', 'level', {'profit'}, False),
                      ('operating_cash_flow', '经营现金流', '元', 'level', {'operating_cash_flow'}, False),
                      ('ocf_minus_profit', '经营现金流减净利润', '元', 'diff', {'operating_cash_flow', 'profit', 'ocf_to_profit'}, False),
                      ('ocf_to_profit', '净现比', 'ratio', 'level', {'ocf_to_profit'}, False),
                      ('revenue', '营业收入', '元', 'level', {'revenue'}, False),
                      ('ar', '应收账款', '元', 'level', {'ar'}, False),
                      ('inventory', '存货', '元', 'level', {'inventory'}, False),
                      ('revenue_growth_pct', '营收增速', '%', 'change', {'revenue', 'revenue_growth_pct'}, True),
                      ('profit_growth_pct', '净利润增速', '%', 'change', {'profit', 'profit_growth_pct'}, True),
                      ('ar_growth_pct', '应收账款增速', '%', 'change', {'ar', 'ar_growth_pct'}, True),
                      ('inventory_growth_pct', '存货增速', '%', 'change', {'inventory'}, True),
                      ('profit_change', '净利润比上年变化', '元', 'change', {'profit'}, True),
                      ('operating_cash_flow_change', '经营现金流比上年变化', '元', 'change', {'operating_cash_flow'}, True),
                      ('ar_change', '应收账款比上年变化', '元', 'change', {'ar'}, True),
                      ('inventory_change', '存货比上年变化', '元', 'change', {'inventory'}, True))
            for j, row in enumerate(o['rows']):
                y = row['year']
                for key, zh, unit, kind, mids, yoy in fields:
                    put(rid, f'rows[{j}].{key}', row.get(key), unit, f'{o["name"]} {y} 年{zh}', nm, kind,
                        years=[y - 1, y] if yoy else [y], metrics=mids)
            cum = o['cumulative']
            for key, zh, unit, kind, mids in (('profit', '累计净利润', '元', 'level', {'profit'}),
                                              ('operating_cash_flow', '累计经营现金流', '元', 'level', {'operating_cash_flow'}),
                                              ('ocf_minus_profit', '累计经营现金流减累计净利润', '元', 'diff', {'operating_cash_flow', 'profit'}),
                                              ('ocf_to_profit', '累计净现比', 'ratio', 'level', {'ocf_to_profit'})):
                put(rid, f'cumulative.{key}', cum.get(key), unit, f'{o["name"]} {o["start_year"]}–{o["end_year"]} 年{zh}', nm, kind,
                    years=cum.get('years') or [], metrics=mids)
        elif op == 'peer_persistence':
            nm, mids, u = [o['name']], {o['metric_id']}, o['unit']
            for j, row in enumerate(o['rows']):
                yr = [row['year']]
                put(rid, f'rows[{j}].target', row.get('target'), u, f'{o["name"]} {row["year"]} 年{o["zh_name"]}', nm, years=yr, metrics=mids)
                put(rid, f'rows[{j}].median_rolling', row.get('median_rolling'), u, f'{row["year"]} 年同行{o["zh_name"]}中位数（逐年样本，不含本公司）',
                    years=yr, metrics=mids)
                put(rid, f'rows[{j}].median_fixed', row.get('median_fixed'), u, f'{row["year"]} 年同行{o["zh_name"]}中位数（固定样本，不含本公司）',
                    years=yr, metrics=mids)
                put(rid, f'rows[{j}].gap_rolling', row.get('gap_rolling'), delta_unit(u), f'{o["name"]} {row["year"]} 年与同行中位数之差', nm, 'diff',
                    years=yr, metrics=mids)
                put(rid, f'rows[{j}].n_rolling', row.get('n_rolling'), 'int', f'{row["year"]} 年同行家数（逐年样本）', years=yr)
            span = [o['start_year'], o['end_year']]
            put(rid, 'n_fixed', len(o['fixed_members']), 'int', '固定样本家数', years=span)
            pers = o['persistence']
            put(rid, 'persistence.years_judged', pers.get('years_judged'), 'int', '可判断的年份数', nm, years=span, metrics=mids)
            put(rid, 'persistence.years_ahead', pers.get('years_ahead'), 'int', '优于同行中位数的年份数', nm, years=span, metrics=mids)
            d = o['decomposition']
            if d.get('available'):
                for key, zh, names in (('gap_change', '与同行中位数差距的变化', nm), ('own_change', '公司自身变化', nm),
                                       ('peer_change', '同行整体变化（固定样本）', []), ('composition_effect', '样本构成变化的影响', [])):
                    put(rid, f'decomposition.{key}', d[key], delta_unit(u), f'{o["start_year"]}→{o["end_year"]} 年{o["zh_name"]}{zh}', names, 'change',
                        years=span, metrics=mids)
        elif op == 'dupont_gap' and o.get('available'):
            yr, names, mids = [o['year']], [o['name'], o['base_name']], {'roe', 'dupont_roe'}
            put(rid, 'roe_base', o['roe_base'], '%', f'{o["base_name"]} {o["year"]} 年 ROE', [o['base_name']], years=yr, metrics=mids)
            put(rid, 'roe_curr', o['roe_curr'], '%', f'{o["name"]} {o["year"]} 年 ROE', [o['name']], years=yr, metrics=mids)
            put(rid, 'delta_roe', o['delta_roe'], 'percentage_point', f'{o["year"]} 年 {o["name"]}与{o["base_name"]}的 ROE 之差',
                names, 'diff', years=yr, metrics=mids)
            labels = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
            fmet = {'net_profit_margin_parent': {'net_margin', 'parent_profit'}, 'asset_turnover': {'asset_turnover'},
                    'equity_multiplier': {'debt_to_assets', 'debt_to_equity'}}
            for k, v in dupont_contributions(o):
                put(rid, f'contributions.{k}', v, 'percentage_point', f'{labels.get(k, k)}对两家 ROE 差异的贡献', names, 'diff',
                    years=yr, metrics=fmet.get(k, set()) | mids)
        elif op == 'metric_pair':
            yr, mids = [o['year']], {o['x']['metric_id'], o['y']['metric_id']}
            put(rid, 'n', o['n'], 'int', f'{o["year"]} 年两个指标都能计算的家数', years=yr, metrics=mids)
            put(rid, 'x_median', o.get('x_median'), o['x']['unit'], f'{o["year"]} 年{o["x"]["zh_name"]}中位数', years=yr, metrics={o['x']['metric_id']})
            put(rid, 'y_median', o.get('y_median'), o['y']['unit'], f'{o["year"]} 年{o["y"]["zh_name"]}中位数', years=yr, metrics={o['y']['metric_id']})
            qz = {'high_x_high_y': f'{o["x"]["zh_name"]}与{o["y"]["zh_name"]}都高于中位数',
                  'high_x_low_y': f'{o["x"]["zh_name"]}高于、{o["y"]["zh_name"]}低于中位数',
                  'low_x_high_y': f'{o["x"]["zh_name"]}低于、{o["y"]["zh_name"]}高于中位数',
                  'low_x_low_y': f'{o["x"]["zh_name"]}与{o["y"]["zh_name"]}都低于中位数'}
            for k, zh in qz.items():
                put(rid, f'quadrant_counts.{k}', (o.get('quadrant_counts') or {}).get(k), 'int', f'{o["year"]} 年{zh}的家数',
                    years=yr, metrics=mids)
            t = o.get('target') or {}
            if t.get('available'):
                i = next(j for j, p in enumerate(o['points']) if p['code'] == t['code'])
                pt = o['points'][i]
                put(rid, f'points[{i}].x', pt['x'], o['x']['unit'], f'{pt["name"]} {o["year"]} 年{o["x"]["zh_name"]}', [pt['name']],
                    years=yr, metrics={o['x']['metric_id']})
                put(rid, f'points[{i}].y', pt['y'], o['y']['unit'], f'{pt["name"]} {o["year"]} 年{o["y"]["zh_name"]}', [pt['name']],
                    years=yr, metrics={o['y']['metric_id']})
        elif op == 'threshold_sweep':
            yr, mids = [o['year']], {o['metric_id']}
            put(rid, 'eligible_n', o['eligible_n'], 'int', f'{o["year"]} 年能计算{o["zh_name"]}的家数', years=yr, metrics=mids)
            sym = {'gt': '高于', 'ge': '不低于', 'lt': '低于', 'le': '不高于'}[o['op']]
            for i, r in enumerate(o['rows']):
                th = _disp(Fraction(r['threshold']['fraction']), o['unit'], currency)
                put(rid, f'rows[{i}].passed_count', r['passed_count'], 'int', f'{o["year"]} 年{o["zh_name"]}{sym} {th} 的家数',
                    years=yr, metrics=mids)
                put(rid, f'rows[{i}].threshold', r['threshold'], o['unit'], f'门槛 {th}', years=yr, metrics=mids)
        elif op == 'coverage':
            span, mids = o['years'], {o['metric_id']}
            put(rid, 'available_cells', o['available_cells'], 'int', f'{o["zh_name"]}可计算的公司年份数', years=span, metrics=mids)
            put(rid, 'total_cells', o['total_cells'], 'int', f'{o["zh_name"]}覆盖矩阵的公司年份总数', years=span, metrics=mids)
            only = f'{COVERAGE_ONLY}{"、".join(x["name"] for x in o["rows"])}，不是全部同业）' if len(o['rows']) <= 5 else ''
            for i, py in enumerate(o['per_year']):
                put(rid, f'per_year[{i}].available_n', py['available_n'], 'int', f'{py["year"]} 年可计算{o["zh_name"]}的家数{only}',
                    years=[py['year']], metrics=mids)
        elif op == 'diff_results':
            for i, it in enumerate(o['items']):
                put(rid, f'items[{i}].delta', it.get('delta'), 'plain', f'{o["target"]} 相对 {o["base"]}：{it["label"]}', kind='diff')
    return cat


SCREEN_LISTED = 30
COVERAGE_ONLY = '（只统计'
_ADDED_REF = re.compile(r':(?:(?:target|.*\])\.missing|funnel\[\d+\]\.threshold|group_by\.threshold|matched\[[1-9]\d+\]\.values\..+)$')


def report_catalog(cat: dict[str, dict[str, Any]], cited: set[str]) -> dict[str, dict[str, Any]]:
    """报告附录列出整份目录，旧包复核时要逐字重现：G7-4 新增的条目只在被正文引用时列出，标签用原来的写法。"""
    return {k: ({**v, 'label': v['label'].split(COVERAGE_ONLY)[0]} if COVERAGE_ONLY in v['label'] else v)
            for k, v in cat.items() if k in cited or not _ADDED_REF.search(k)}


def catalog_for_model(cat: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    return [{'ref': k, 'label': v['label'], 'display': v['display']} for k, v in cat.items()]


# ---------------------------------------------------------------- 数字核对（逐项绑定主体、期间、指标、单位）

_NUM_RE = re.compile(
    r'(?<![A-Za-z\d.])((?:(?<!\d)-)?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?:(?<!\d)-)?\d+(?:\.\d+)?)'
    r'\s*(万亿|亿|万)?\s*(美元|日元|韩元|英镑|元)?\s*(%|个百分点|倍|天|位|家|名|年|次)?'
)
_YEAR_RE = re.compile(r'(?<![\d.])((?:19|20)\d{2})(?=\s*(?:年|财年|[–\-—→~至到、和与及]|$))')
_CLAUSE_RE = re.compile(r'[，。；;！!？?\n]|,(?!\d{3}(?!\d))')  # 千分位逗号不切分
# 负值可以用绝对值表述的语境（“下降 3.2 个百分点”“亏损 18 亿元”“低于中位数 2 个百分点”）
_MAGNITUDE_CUES = DOWN_WORDS + LOWER_WORDS + ('亏损', '净流出', '流出', '负增长', '降幅', '跌幅', '缺口')
# 行业统计值（无公司主体）可出现在提到公司的分句中，前提是分句点明了同业口径
_PEER_CUES = ('同业', '同行', '行业', '中位数', '四分位', '分位', '平均', '最高', '最低', '家', '名单', '组', '样本')

# 引用值的登记单位 → 文本中允许的单位后缀
_UNIT_OK: dict[str, set[str]] = {
    '%': {'%'},
    'percentage_point': {'个百分点'},
    'int': {'', '位', '名', '家', '次'},
    'pp_plain': {''},
    'plain': {'', '倍', '次'},
    '倍': {'', '倍'},
    'ratio': {'', '倍'},
    '次': {'', '次'},
    '天': {'天'},
}


def extract_numbers(text: str) -> list[dict[str, Any]]:
    out = []
    for m in _NUM_RE.finditer(_mask_dates(text)):
        raw, scale_word, cur, unit = m.group(1), m.group(2), m.group(3), m.group(4)
        digits = raw.replace(',', '')
        if unit == '年' or (re.fullmatch(r'(19|20)\d{2}', digits) and not scale_word and not cur
                            and unit not in ('%', '个百分点', '倍', '天', '家')):
            continue  # 年份另行核对
        dec = len(digits.split('.')[1]) if '.' in digits else 0
        scale = {'万亿': 10**12, '亿': 10**8, '万': 10**4}.get(scale_word or '', 1)
        out.append({'raw': m.group(0).strip(), 'value': Fraction(digits) * scale, 'pos': m.start(),
                    'tol': Fraction(1, 2) * Fraction(1, 10**dec) * scale, 'unit': unit or '',
                    'money': bool(scale_word or cur), 'currency': cur,
                    'end': m.end(), 'digits': digits, 'dec': dec, 'scale': scale})
    return out


def _shared_unit_variants(nums: list[dict[str, Any]], text: str) -> list[dict[str, Any] | None]:
    """列举中共用末尾单位的数字（“7.36、11.37、14.19 个百分点”“121.80、118.13 亿元”）：

    没有单位、且后面紧跟顿号与下一个数字的，按下一个数字的单位与量级再读一遍；返回与 ``nums`` 对齐的列表，
    无须改读的位置为 None。只作为补充读法，原读法仍然有效。
    """
    out: list[dict[str, Any] | None] = [None] * len(nums)
    for i in range(len(nums) - 2, -1, -1):
        n, nxt = nums[i], out[i + 1] or nums[i + 1]
        if n['unit'] or n['money'] or not (nxt['unit'] or nxt['money']):
            continue
        if text[n['end']:nums[i + 1]['pos']].strip() != '、':
            continue
        sc = nxt.get('scale', 1)
        out[i] = {**n, 'unit': nxt['unit'], 'money': nxt['money'], 'currency': nxt['currency'], 'scale': sc,
                  'value': Fraction(n['digits']) * sc, 'tol': Fraction(1, 2) * Fraction(1, 10**n['dec']) * sc}
    return out


def extract_years(text: str) -> set[int]:
    return {int(y) for y in _YEAR_RE.findall(_mask_dates(text))}


_DATE_RE = re.compile(r'(?:19|20)\d{2}-\d{1,2}-\d{1,2}|(?:19|20)\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日')


def _mask_dates(text: str | None) -> str:
    """截止日、披露日等具体日期不是数据：同长度遮住，数字与年份核对都跳过（位置不变）。"""
    return _DATE_RE.sub(lambda m: '＿' * len(m.group(0)), text or '')


_YEAR_SPAN_RE = re.compile(r'((?:19|20)\d{2})\s*年?\s*[–\-—~至到]\s*((?:19|20)\d{2})')


def _span_years(text: str) -> set[int]:
    """“2022–2024 年”这类区间包含中间各年（“→”是两端比较，不算区间）。"""
    out: set[int] = set()
    for a, b in _YEAR_SPAN_RE.findall(text or ''):
        a, b = int(a), int(b)
        if a < b <= a + 15:
            out |= set(range(a, b + 1))
    return out


def _unit_ok(num: dict[str, Any], entry: dict[str, Any]) -> bool:
    if entry.get('kind') == 'missing':  # 缺失项不能支撑任何数字
        return False
    unit = entry['unit']
    if unit == '元':
        if num['unit'] not in ('',):
            return False
        if num['currency']:
            want = _ccy.word(entry.get('currency'))
            if num['currency'] != want:
                return False
        return num['money'] or abs(entry['value']) < 10**4
    if num['money']:
        return False
    return num['unit'] in _UNIT_OK.get(unit, {''})


def _value_ok(num: dict[str, Any], v: Fraction, clause: str) -> bool:
    eps = num['tol'] + Fraction(1, 10**9)
    if abs(num['value'] - v) <= eps:
        return True
    # 负值只在明确的“下降/亏损/低于”语境下允许写成绝对值
    return v < 0 < num['value'] and abs(num['value'] + v) <= eps and any(c in clause for c in _MAGNITUDE_CUES)


# “应收账款贡献 -2.5 天”“存货天数 31.6 天”说的是周转天数，但科目名会先被识别成余额（B-30）
_DAYS_OF_BALANCE = {'ar': 'ar_turnover_days', 'inventory': 'inventory_turnover_days', 'ap': 'ap_turnover_days'}
_DAYS_SHORTHAND = {'ar': re.compile(r'应收(?:账款|款项?)?天数'), 'inventory': re.compile(r'存货天数'),
                   'ap': re.compile(r'应付(?:账款|款项?)?天数')}
_BALANCE_WORDS = ('余额', '金额', '账面')
# 同一句话前面写过“贡献”，后面的分句可以省略；但改说水平或变动时，不再当作贡献
_NOT_CONTRIBUTION = re.compile(r'从|由|变化|变动|[增减升降]|延长|缩短|拉长|周转天数为|天数为')
_SENTENCE_END = re.compile(r'[。；;!！?？\n]')


def _days_shorthand(clause: str, metrics: set[str], carried: bool = False) -> dict[str, set[str]]:
    """科目简称在本句中可以指代的周转天数：contribution 只用于现金转换周期拆解的贡献，level 用于其他天数。"""
    raws = set() if any(w in clause for w in _BALANCE_WORDS) else metrics & set(_DAYS_OF_BALANCE)
    contribution = '贡献' in clause or (carried and not _NOT_CONTRIBUTION.search(clause))
    return {'contribution': {_DAYS_OF_BALANCE[m] for m in raws} if contribution else set(),
            'level': {_DAYS_OF_BALANCE[m] for m in raws if _DAYS_SHORTHAND[m].search(clause)}}


def _clause_context(clause: str, company_names: list[str], carried: bool = False) -> dict[str, Any]:
    from .company_resolver import extract_mentioned_metrics

    seen: list[tuple[int, int]] = []
    companies: list[str] = []
    for nm in company_names:  # 长名优先
        pos = clause.find(nm)
        if nm and pos >= 0 and not any(a <= pos < b for a, b in seen):
            seen.append((pos, pos + len(nm)))
            companies.append(nm)
    mentioned = extract_mentioned_metrics(clause, include_raw=True)
    metrics = set(mentioned)
    if 'roe' in metrics:
        metrics.add('dupont_roe')
    # 列举多年数值（“2022–2024 年……依次为 a、b、c”）时，中间年份的数值也属于这句话
    # 季度区间（“2024 年第四季度至 2026 年第三季度”）中间各年也属于这句话
    return {'companies': companies, 'years': extract_years(clause) | _span_years(clause)
            | {y for y, _ in _quarter_seq(clause)}, 'metrics': metrics, 'days': _days_shorthand(clause, metrics, carried),
            'days_order': [_DAYS_OF_BALANCE[m] for m in mentioned if m in _DAYS_OF_BALANCE],
            'peer': any(c in clause for c in _PEER_CUES)}


def _entry_fits(entry: dict[str, Any], ctx: dict[str, Any]) -> bool:
    if ctx['companies']:
        if entry['names']:
            if not any(c in n for c in ctx['companies'] for n in entry['names']):
                return False
        elif not ctx['peer']:
            return False
    if ctx['years'] and entry['years'] and not (set(entry['years']) & ctx['years']):
        return False
    if ctx['metrics'] and entry['metrics'] and not (set(entry['metrics']) & ctx['metrics']):
        # 只有单位为“天”的数值才能由科目简称指代；金额类数值仍按余额指标核对
        part = 'contribution' if 'ccc_days' in (entry.get('scope_metrics') or []) else 'level'
        return entry['unit'] == '天' and bool(set(entry['metrics']) & ctx['days'][part])
    return True


def check_text(text: str, refs: list[str], cat: dict[str, dict[str, Any]], company_names: list[str]) -> list[str]:
    """文本中的每个数字、年份、公司和指标都必须能落到所引用的同一个财务事实上；返回错误说明。"""
    errs: list[str] = []
    entries = [cat[r] for r in refs if r in cat]
    cited_years = {y for e in entries for y in e['years']}
    stray_years = sorted(y for y in extract_years(text) if cited_years and y not in cited_years)
    if stray_years:
        errs.append(f'提到的年份不在所引用的数据中：{"、".join(map(str, stray_years))}')
    cited_names = ' '.join(n for e in entries for n in e['names'])
    whole = _clause_context(text, company_names)
    for nm in whole['companies']:
        if nm not in cited_names:
            errs.append(f'提到的公司“{nm}”不在所引用的结果中（需引用该公司的数值）')
    unmatched: list[str] = []
    pos, carried = 0, False
    for clause in _CLAUSE_RE.split(text):
        ctx = _clause_context(clause, company_names, carried)
        nums = extract_numbers(clause)
        days = ctx['days']
        order = ctx['days_order'] if '分别' in clause and len(ctx['days_order']) == len(nums) else None
        for k, (num, alt) in enumerate(zip(nums, _shared_unit_variants(nums, clause))):
            if order:  # “存货和应收分别为 a、b”：简写按先后顺序逐一对应，防止两个数写反
                ctx['days'] = {part: ids & {order[k]} for part, ids in days.items()}
            if not any(_unit_ok(x, e) and _value_ok(x, e['value'], clause) and _entry_fits(e, ctx)
                       for x in (num, alt) if x is not None for e in entries):
                unmatched.append(num['raw'])
        pos += len(clause) + 1
        ended = bool(_SENTENCE_END.match(text, pos - 1))
        carried = not ended and (carried or '贡献' in clause)
    if unmatched:
        errs.append('数字与所引用的公司、期间、指标或单位对不上：' + '、'.join(unmatched))
    return errs


# ---------------------------------------------------------------- 声明核对

_METRIC_NAMES: list[str] | None = None


def _strip_metric_names(text: str) -> str:
    global _METRIC_NAMES
    if _METRIC_NAMES is None:
        from .dictionary import INDICATOR_DICTIONARY

        names = {n for e in INDICATOR_DICTIONARY.values() for n in [e['zh_name'], *e.get('aliases', [])] if len(n) >= 3}
        _METRIC_NAMES = sorted(names, key=len, reverse=True)
    for n in _METRIC_NAMES:
        if n in text:
            text = text.replace(n, '〔指标〕')
    return text


_Q_TEXT = re.compile(r'(\d{4})\s*(财)?年\s*第?\s*([一二三四1-4])\s*(?:季度|季)|(\d{4})\s*Q([1-4])')
_PERIOD_WORDS = ('单季', '滚动四季', '年初至今', '季末', '同比', '环比')


def _q_of(m) -> tuple[int, int]:
    y, q = (m.group(1), m.group(3)) if m.group(1) else (m.group(4), m.group(5))
    return int(y), int(q) if q.isdigit() else '一二三四'.index(q) + 1


_RANGE_SEP = re.compile(r'^\s*(?:至|到|~|～|—|–|-)\s*$')


def _quarter_seq(s: str) -> list[tuple[int, int]]:
    """按出现顺序列出文中的季度；“2024 年第四季度至 2026 年第三季度”展开为其间每一季。"""
    ms = list(_Q_TEXT.finditer(s))
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(ms):
        a = _q_of(ms[i])
        if i + 1 < len(ms) and _RANGE_SEP.match(s[ms[i].end():ms[i + 1].start()]):
            b = _q_of(ms[i + 1])
            ia, ib = a[0] * 4 + a[1] - 1, b[0] * 4 + b[1] - 1
            if 0 < ib - ia <= 40:
                out += [(k // 4, k % 4 + 1) for k in range(ia, ib + 1)]
                i += 2
                continue
        out.append(a)
        i += 1
    return out


def _quarters_in(s: str) -> set[tuple[int, int]]:
    return set(_quarter_seq(s))


_NO_VERSION = re.compile(r'(?:未|没有|无)(?:附带?|标注|给出|提供)?(?:任何)?(?:版本说明|版本信息|更正标记|修订说明)')
_MISSING_WORDS = re.compile(r'无法计算|无法比较|缺失|缺少|未披露|没有数据|暂无数据|算不出|不可得|空缺|尚未披露|口径不一致')
# 只拦“谁更稳定”这类比较；“比较稳定”“相对稳定”是程度描述（如持续性发现“每年都好于中位数，优势比较稳定”）
_STABLE_RE = re.compile(r'(?:更|(?<!比)较为?|最)(?:为)?(?:稳定|平稳|稳健|不稳定|不稳)|波动(?:幅度)?(?:更|(?<!比)较|最)(?:小|大|低|高|剧烈)'
                        r'|稳定性(?:更|(?<!比)较|最)(?:好|强|高|差|弱|低)|(?:更|(?<!比)较)(?:为)?(?:剧烈|起伏)')
_HEDGE_STABLE = re.compile(r'(?:无法|不能|难以|尚不能|不足以|未能|没有办法|不宜)[^，。；]{0,12}$')


def stability_claim_errors(text: Any) -> list[str]:
    """没有已注册的稳定性统计方法：不能宣称谁更稳定、波动更小（说明“无法判断谁更稳定”不受限）。"""
    if not isinstance(text, str):
        return []
    for m in _STABLE_RE.finditer(text):
        if not _HEDGE_STABLE.search(text[:m.start()]):
            return [f'“{m.group(0)}”需要稳定性统计，当前没有已注册的方法；请列出逐期数值、正负期数或取值范围，不要判断谁更稳定']
    return []


def period_claim_errors(text: str, entries: list[dict]) -> list[str]:
    """期间结果的声明：提到的财季必须在所引用的期间里；单季/滚动四季/年初至今/同比/环比要与引用的口径一致。"""
    errs = []
    labels = ' '.join(l for e in entries for l in e.get('periods') or [])
    cited = _quarters_in(labels)
    stray = sorted(_quarters_in(text) - cited)
    if stray:
        errs.append('提到的季度不在所引用的数据中：' + '、'.join(f'{y} 年第{"一二三四"[q - 1]}季度' for y, q in stray))
    if cited and '财年第' in text and '财年第' not in labels:
        errs.append('所引用的是自然季度，不能写成财年季度')
    # 逐句绑定：句中写了哪个季度，句中的数字就必须来自该季度的引用值（防止把第一季度的数写到第二季度）
    for clause in _CLAUSE_RE.split(text):
        qs = _quarters_in(clause)
        if not qs:
            continue
        pool = [e for e in entries if _quarters_in(' '.join(e.get('periods') or [])) & qs]
        nums = extract_numbers(clause)
        seq = _quarter_seq(clause)
        pairs = list(zip(nums, _shared_unit_variants(nums, clause)))
        vals = [(n, a) for n, a in pairs if n['raw'] not in {str(y) for y, _ in seq}]
        ordered = '依次' in clause and len(seq) == len(vals) > 1
        for k, (num, alt) in enumerate(vals if ordered else pairs):
            cand = pool
            if ordered:  # “依次为”：第 k 个数必须是第 k 个季度的值
                cand = [e for e in pool if seq[k] in _quarters_in(' '.join(e.get('periods') or []))]
            if not any(_unit_ok(x, e) and _value_ok(x, e['value'], clause)
                       for x in (num, alt) if x is not None for e in cand):
                errs.append(f'“{num["raw"]}”不是所写季度的数值')
    bases = ' '.join(e.get('basis_zh') or '' for e in entries)
    for w in _PERIOD_WORDS:
        if w in text and w not in bases:
            errs.append(f'“{w}”与所引用数值的口径不符')
        elif w in bases and w not in text:
            errs.append(f'所引用的数值是{w}口径，声明里必须写明“{w}”')
    return errs


def _period_facts(rid: str, op: str, o: dict, cat: dict, start: int) -> list[dict]:
    """期间结果的程序事实：每家公司每个指标一句，逐期列出（只列能算出的期）。"""
    facts: list[dict] = []

    def add(text: str, refs: list[str]) -> None:
        facts.append({'id': f'F{start + len(facts) + 1}', 'text': text, 'refs': refs})

    def listing(name: str, zh: str, items: list[tuple[str, str]]) -> None:
        items = [(lab, ref) for lab, ref in items if ref in cat and cat[ref]['value'] is not None]
        if not items:
            return
        if len(items) == 1:
            add(f'{name} {items[0][0]}{zh}为 {cat[items[0][1]]["display"]}。', [items[0][1]])
        else:
            add(f'{name}{zh}：' + '，'.join(f'{lab} {cat[ref]["display"]}' for lab, ref in items) + '。',
                [ref for _, ref in items])

    if op == 'series':
        for i, m in enumerate(o['metrics']):
            listing(o['name'], m['zh_name'], [(p['label'], f'{rid}:metrics[{i}].points[{j}].value')
                                              for j, p in enumerate(m['points'])])
    elif op == 'company_compare':
        for i, m in enumerate(o['metrics']):
            for c in o['companies']:
                items = [(e['label'], f'{rid}:metrics[{i}].by_period[{j}].rows[{k}].value')
                         for j, e in enumerate(m['by_period']) for k, row in enumerate(e['rows']) if row['code'] == c['code']]
                listing(c['name'], m['zh_name'], items)
    elif op == 'cross_section':
        t = o.get('target') or {}
        if t.get('available') and f'{rid}:stats.median' in cat:
            add(f'{t["name"]} {o["label"]}{o["zh_name"]}为 {cat[f"{rid}:target.value"]["display"]}，同业中位数为 '
                f'{cat[f"{rid}:stats.median"]["display"]}，在 {o["n"]} 家中排第 {t["rank"]} 位'
                f'（{"从低到高" if o["order"] == "asc" else "从高到低"}）。',
                [f'{rid}:target.value', f'{rid}:stats.median', f'{rid}:n', f'{rid}:target.rank'])
    elif op == 'trend':
        listing(o['name'], o['zh_name'], [(p['label'], f'{rid}:points[{j}].value') for j, p in enumerate(o['points'])])
    return facts


def _counted_event(refs: list[str], results: list[dict]) -> str | None:
    """事实只引用分组比较的家数、比例时，句中的升降说的是所统计的事件（“15 家中有 5 家上升”），须与该事件一致。

    可以同时引用门槛敏感性的家数和门槛。引用了平均变化时不适用，升降仍按变化值的正负核对。
    """
    if any(k.endswith(('.mean_change', ':diff')) for k in refs):
        return None
    rids = {k.split(':')[0] for k in refs}
    cited = [r for r in results if r.get('result_id') in rids]
    groups = [r for r in cited if r.get('op') == 'group_compare']
    if len(cited) != len(rids) or not groups or any(r.get('op') not in ('group_compare', 'threshold_sweep') for r in cited):
        return None
    events = {r['output']['outcome']['event'] for r in groups}
    return events.pop() if len(events) == 1 else None


def verify_fact(fact: Any, cat: dict[str, dict[str, Any]], results: list[dict], company_names: list[str],
                guards: list[dict] | None = None, robust: bool = False, causes: bool = False, direction: int = 0) -> dict[str, Any]:
    """核对一条事实声明；返回 {ok, errors[], numbers_checked}。"""
    errs: list[str] = []
    if not isinstance(fact, dict) or not isinstance(fact.get('text'), str) or not fact['text'].strip():
        return {'ok': False, 'errors': ['声明缺少文本']}
    text = fact['text']
    refs = fact.get('refs')
    if not isinstance(refs, list) or not refs or not all(isinstance(r, str) for r in refs):
        return {'ok': False, 'errors': ['声明必须引用至少一个结果数值（refs）']}
    bad = [r for r in refs if r not in cat]
    if bad:
        errs.append(f'引用不存在：{"、".join(bad)}')
    quarterly = [cat[k] for k in refs if k in cat and cat[k].get('quarter')]
    if quarterly and (len(refs) != 1 or text != f'{quarterly[0]["label"]}为 {quarterly[0]["display"]}。'):
        errs.append('季度声明的财季、口径和数值必须与引用一致')
    periodic = [cat[k] for k in refs if k in cat and cat[k].get('periods')]
    if periodic:
        errs += period_claim_errors(text, periodic)
    rids = {k.split(':')[0] for k in refs}
    noted = [r['output']['version_note'] for r in results if r.get('result_id') in rids and (r.get('output') or {}).get('version_note')]
    if noted and _NO_VERSION.search(text):
        errs.append('所引用的结果附有版本说明：' + noted[0])
    gaps = [cat[k] for k in refs if k in cat and cat[k].get('kind') == 'missing']
    if gaps and not _MISSING_WORDS.search(text):
        errs.append('引用的是缺失项，只能说明无法计算及原因：' + '、'.join(g['label'] for g in gaps[:3]))
    hits = wording_hits(text, DISALLOWED_FACT)
    if hits:
        errs.append(f'含禁止措辞：{"、".join(hits)}')
    errs += check_text(text, refs, cat, company_names)
    errs += unproven_claim_errors(text, guards)
    errs += stability_claim_errors(text)
    if robust:
        errs += robust_claim_errors(text, refs, cat)
    if causes:
        errs += placeholder_errors(text) + cause_claim_errors(text) + double_negative_errors(text)
    if direction:
        errs += direction_errors(text, cat, company_names)
    if direction >= 9:
        errs += effect_errors(text, refs, cat)
    # 方向词（先去掉指标名称本身，如“营收连续三年增长”“营业收入同比增速”中的字样）
    cmp_ = fact.get('compare')
    dir_text = _strip_metric_names(text)
    up, down = wording_hits(dir_text, UP_WORDS), wording_hits(dir_text, DOWN_WORDS)
    hi, lo = wording_hits(dir_text, HIGHER_WORDS), wording_hits(dir_text, LOWER_WORDS)
    rel = None
    if cmp_ is not None:
        if not (isinstance(cmp_, dict) and cmp_.get('left') in cat and cmp_.get('right') in cat):
            errs.append('compare 必须给出 left、right 两个已引用的数值编号')
        else:
            a, b = cat[cmp_['left']]['value'], cat[cmp_['right']]['value']
            if a is None or b is None:
                errs.append('缺失项不能参与比较')
                a = b = 0
            rel = 'gt' if a > b else 'lt' if a < b else 'eq'
            if cmp_['left'] not in refs or cmp_['right'] not in refs:
                errs.append('compare 中的数值必须同时出现在 refs 中')
    signs = {('gt' if cat[r]['value'] > 0 else 'lt' if cat[r]['value'] < 0 else 'eq') for r in refs
             if r in cat and cat[r]['kind'] in ('change', 'diff')}
    if (hi and not lo) or (lo and not hi):
        want = 'gt' if hi else 'lt'
        ok_dir = rel == want or (rel is None and signs == {want})
        if not ok_dir:
            errs.append(f'比较措辞“{(hi or lo)[0]}”与引用数值的大小关系不一致' if rel or signs else
                        f'使用了比较措辞“{(hi or lo)[0]}”，但没有给出 compare 或差值引用')
    if (up and not down) or (down and not up):
        want = 'gt' if up else 'lt'
        event = _counted_event(refs, results)
        ok_dir = rel == want or event == ('increase' if up else 'decrease')
        if not (direction and event in ('increase', 'decrease')):  # v8 起：说的是所统计的事件时，只看事件方向
            ok_dir = ok_dir or (rel is None and want in signs and len(signs) == 1)
        if not ok_dir:
            errs.append(f'变化措辞“{(up or down)[0]}”与引用数值的变化方向不一致' if rel or signs else
                        f'使用了变化措辞“{(up or down)[0]}”，但没有给出 compare 或变化值引用')
    return {'ok': not errs, 'errors': errs, 'numbers_checked': len(extract_numbers(text))}


# G3-5：说“同业/同行位置”的解读，必须依据含同业比较的结果；这些操作只看单家公司自身
_SELF_ONLY_OPS = frozenset({'series', 'quarter_series', 'trend', 'decompose', 'derive', 'cash_quality'})
_PEER_WORDING = re.compile(r'同业|同行|中位数|四分位|四分之一|中间一半|分位')


# 现金转换周期衡量的就是营运资金被占用的天数；这些说法不等于“净营运资本”这个金额指标
_WORKING_CAPITAL_TALK = re.compile(r'(?<!净)营运(?:资本|资金)的?(?:占用|天数|周转|管理|效率)')


# 提问时“盈利能力”默认按 ROA 理解；结论里它是泛称，依据中有任一盈利指标即可（B-44）。写明 ROA 的仍须引用 ROA
_PROFITABILITY = {'gross_margin_pct', 'operating_margin_pct', 'net_margin', 'pretax_margin_pct',
                  'ebitda_margin_pct', 'roa', 'roe', 'dupont_roe'}


_SCOPE_METRIC_ERROR = '解读提到的指标不在所依据的事实中'


def missing_metrics(text: str, refs: list[str], cat: dict[str, dict[str, Any]], *, use_scope_metrics: bool = True) -> list[str]:
    """文字提到、但所引数值都不涉及的非原始指标；引用没有任何指标标注时不判断。"""
    from .company_resolver import extract_mentioned_metrics

    have = {m for ref in refs for m in (cat.get(ref) or {}).get('metrics') or []}
    if use_scope_metrics:
        have |= {m for ref in refs for m in (cat.get(ref) or {}).get('scope_metrics') or []}
        if 'ccc_days' in have:
            text = _WORKING_CAPITAL_TALK.sub('〔资金占用〕', text)
        if have & _PROFITABILITY:
            text = text.replace('盈利能力', '〔盈利〕')
    return [m for m in extract_mentioned_metrics(text, include_raw=False) if m not in have] if have else []


def scope_errors(text: str, refs: list[str], cat: dict[str, dict[str, Any]], results: list[dict],
                 *, use_scope_metrics: bool = True) -> list[str]:
    """解读的比较范围与指标须落在所依据的事实上（引用换成别的事实时能被发现）。"""
    ops = {r.get('result_id'): r.get('op') for r in results or [] if isinstance(r, dict)}
    errs = []
    srcs = set()
    for ref in refs:
        head = str(ref).split(':', 1)[0]
        srcs.add(((cat.get(ref) or {}).get('formula') or {}).get('src') if head.startswith('X') else head)
    used_ops = {ops.get(s) for s in srcs if s}
    if _PEER_WORDING.search(text) and used_ops and used_ops <= _SELF_ONLY_OPS:
        errs.append('解读谈的是同业位置，但所依据的事实只来自单家公司自身的数据')
    # v7 起合并仅用于解读范围核对的 scope_metrics；v6 复算仍只看 metrics。
    # 混合引用“已覆盖指标”和“无对应非原始指标”的条目时，保持已覆盖集合的严格拦截：
    # 家数与纯金额拆解的正确表述不命中 include_raw=False，不会误拒，同时拦住无关派生指标。
    if missing_metrics(text, refs, cat, use_scope_metrics=use_scope_metrics):
        errs.append(_SCOPE_METRIC_ERROR)
    return errs


def verify_interpretation(item: Any, facts_ok: dict[str, dict], cat: dict[str, dict[str, Any]],
                          company_names: list[str] | None = None, guards: list[dict] | None = None,
                          robust: bool = False, causes: bool = False, scope: list[dict] | None = None,
                          use_scope_metrics: bool = True, direction: int = 0) -> dict[str, Any]:
    if not isinstance(item, dict) or not isinstance(item.get('text'), str) or not item['text'].strip():
        return {'ok': False, 'errors': ['解读缺少文本']}
    based = item.get('based_on')
    errs: list[str] = []
    if not isinstance(based, list) or not based:
        return {'ok': False, 'errors': ['解读必须引用至少一条已核对的事实（based_on）']}
    missing = [b for b in based if b not in facts_ok]
    if missing:
        errs.append(f'引用的事实不存在或未通过核对：{"、".join(map(str, missing))}')
    hits = wording_hits(item['text'], DISALLOWED_INTERP)
    if hits:
        errs.append(f'含禁止措辞：{"、".join(hits)}')
    refs = [r for b in based if b in facts_ok for r in facts_ok[b]['refs']]
    errs += [e.replace('数字与所引用', '解读中的数字与所依据事实') for e in check_text(item['text'], refs, cat, company_names or [])]
    errs += unproven_claim_errors(item['text'], guards)
    errs += stability_claim_errors(item['text'])
    if robust:
        errs += robust_claim_errors(item['text'], refs, cat)
    if causes:
        errs += placeholder_errors(item['text']) + cause_claim_errors(item['text']) + double_negative_errors(item['text'])
    if direction:
        errs += direction_errors(item['text'], cat, company_names or [])
    if direction >= 9:
        errs += effect_errors(item['text'], refs, cat)
    if scope is not None:
        errs += scope_errors(item['text'], refs, cat, scope, use_scope_metrics=use_scope_metrics)
    return {'ok': not errs, 'errors': errs}


def verify_plain(item: Any, facts_ok: dict[str, dict], interps_ok: dict[str, dict], cat: dict[str, dict[str, Any]],
                 company_names: list[str] | None = None, guards: list[dict] | None = None,
                 robust: bool = False, causes: bool = False, direction: int = 0) -> dict[str, Any]:
    """大白话总结：可以口语化，但只能依据已核对的事实或解读，数字只能来自所依据的事实。"""
    if not isinstance(item, dict) or not isinstance(item.get('text'), str) or not item['text'].strip():
        return {'ok': False, 'errors': ['大白话缺少文本']}
    text = item['text']
    errs: list[str] = []
    if len(text) > 240:
        errs.append('大白话过长（不超过 240 字）')
    based = item.get('based_on')
    if not isinstance(based, list) or not based:
        return {'ok': False, 'errors': ['大白话必须注明依据（based_on，事实或解读编号）']}
    bad = [b for b in based if b not in facts_ok and b not in interps_ok]
    if bad:
        errs.append(f'依据不存在或未通过核对：{"、".join(map(str, bad))}')
    hits = wording_hits(text, DISALLOWED_INTERP)
    if hits:
        errs.append(f'含禁止措辞：{"、".join(hits)}')
    fact_ids = {b for b in based if b in facts_ok}
    for b in based:
        if b in interps_ok:
            fact_ids |= {x for x in interps_ok[b].get('based_on') or [] if x in facts_ok}
    refs = [r for f in fact_ids for r in facts_ok[f]['refs']]
    errs += [e.replace('数字与所引用', '大白话中的数字与所依据事实') for e in check_text(text, refs, cat, company_names or [])]
    errs += unproven_claim_errors(text, guards)
    errs += stability_claim_errors(text)
    if robust:
        errs += robust_claim_errors(text, refs, cat)
    if causes:
        errs += placeholder_errors(text) + cause_claim_errors(text) + double_negative_errors(text)
    if direction:
        errs += direction_errors(text, cat, company_names or [])
    if direction >= 9:
        errs += effect_errors(text, refs, cat)
    return {'ok': not errs, 'errors': errs}


# ---------------------------------------------------------------- 程序生成（无模型时）

def rule_draft(record: dict, cat: dict[str, dict[str, Any]], findings: list[dict] | None = None,
               *, old_text: bool = False) -> dict[str, Any]:
    facts: list[dict[str, Any]] = []
    interps: list[dict[str, Any]] = []
    # G2-13 A2：先写程序找出的转折、背离与极端值（每个公司与指标只写最近一次转折），再按结果逐项写
    seen_tracks: set[tuple] = set()
    for fd in findings or []:
        if len(facts) >= 4:
            break
        if fd['type'] == 'turning_point' and fd.get('latest'):
            key = (fd['company'], fd['metric'])
            if key in seen_tracks:
                continue
            seen_tracks.add(key)
        elif fd['type'] not in ('divergence', 'outlier', 'pair_gap'):  # 拆解、同行差距、门槛扫描已按结果逐项写，不重复
            # 两家逐年差距（谁每年领先、差距扩大还是缩小）按结果逐项写时只有首尾两年，须单独写（G2-13 A6）
            continue
        if all(r in cat for r in fd['refs']):
            facts.append({'id': f'F{len(facts) + 1}', 'refs': list(fd['refs']), 'text': fd['text'], 'finding': fd['id']})
    cc_seen: dict[tuple, tuple[str, str | None]] = {}
    cc_interp: dict[tuple, int] = {}
    from .period_values import period_shaped
    for r in record.get('results') or []:
        rid, op, o = r['result_id'], r['op'], r['output']
        if period_shaped(o):
            facts += _period_facts(rid, op, o, cat, len(facts))
            continue
        if op == 'quarter_series':
            # 问“各季度”时每个能算出的季度各写一句，按季度先后排列
            for j, p in enumerate(o['metrics'][0]['points']):
                ref = f'{rid}:metrics[0].points[{j}].value'
                if ref in cat:
                    facts.append({'id': f'F{len(facts)+1}', 'refs': [ref],
                                  'text': f'{cat[ref]["label"]}为 {cat[ref]["display"]}。'})
        elif op == 'cross_section' and (o.get('target') or {}).get('available') and o['unit'] != 'boolean_0_1':
            t = o['target']
            med = f'{rid}:stats.median'
            fid = f'F{len(facts) + 1}'
            rel = '高于' if Fraction(t['diff_vs_median']['fraction']) > 0 else '低于' if Fraction(t['diff_vs_median']['fraction']) < 0 else '等于'
            facts.append({'id': fid, 'text': f'{t["name"]} {o["year"]} 年{o["zh_name"]}为 {cat[f"{rid}:target.value"]["display"]}，'
                                             f'{rel}同业中位数 {cat[med]["display"]}，在 {o["n"]} 家中排第 {t["rank"]} 位'
                                             f'（{"从低到高" if o["order"] == "asc" else "从高到低"}）。',
                          'refs': [f'{rid}:target.value', med, f'{rid}:n', f'{rid}:target.rank'],
                          **({'compare': {'left': f'{rid}:target.value', 'right': med}} if rel != '等于' else {})})
            pct = Fraction(t['percentile']['fraction'])
            from . import semantics as _sem
            better_high = _sem.direction_of(o['metric_id']) == _sem.HIGHER
            better_low = _sem.direction_of(o['metric_id']) == _sem.LOWER
            pos = '数值最高的四分之一' if pct >= 75 else '数值最低的四分之一' if pct <= 25 else '中间一半'
            word = ''
            if better_high:
                word = '，属于同业较好水平' if pct >= 75 else '，在同业中偏弱' if pct <= 25 else ''
            elif better_low:
                word = '，属于同业较好水平' if pct <= 25 else '，在同业中偏弱' if pct >= 75 else ''
            interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid],
                            'text': f'{t["name"]}的{o["zh_name"]}处于同业{pos}{word}。'})
        elif (op == 'cross_section' and not old_text and o.get('target') and not o['target'].get('available')
              and f'{rid}:stats.median' in cat):  # 目标公司缺数：直接说明排不了名，不让多年前的走势顶替答案（G7-4）
            named = f'{rid}:target.missing' in cat
            facts.append({'id': f'F{len(facts) + 1}', 'refs': [*([f'{rid}:target.missing'] if named else []), f'{rid}:n', f'{rid}:stats.median'],
                          'text': f'{o["target"]["name"] if named else "所选公司"} {o["year"]} 年{o["zh_name"]}缺少数据，无法排名；'
                                  f'有数据的 {o["n"]} 家同业中位数为 {cat[f"{rid}:stats.median"]["display"]}。'})
        elif op == 'trend' and o.get('change'):
            fid = f'F{len(facts) + 1}'
            ch = Fraction(o['change']['fraction'])
            verb = '上升' if ch > 0 else '下降' if ch < 0 else '持平'
            facts.append({'id': fid, 'text': f'{o["name"]}{o["zh_name"]}从 {o["start_year"]} 年的 {cat[f"{rid}:start"]["display"]}'
                                             f'{verb}到 {o["end_year"]} 年的 {cat[f"{rid}:end"]["display"]}。',
                          'refs': [f'{rid}:start', f'{rid}:end', f'{rid}:change']})
            if o.get('pattern') in ('持续上升', '持续下降'):
                interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid], 'text': f'区间内逐年{o["pattern"][2:]}，走势方向一致。'})
        elif op == 'series':
            for i, m in enumerate(o['metrics']):
                pts = [(j, p) for j, p in enumerate(m['points']) if p['value'] is not None]
                if len(pts) >= 2:
                    (j0, p0), (j1, p1) = pts[0], pts[-1]
                    a, b = f'{rid}:metrics[{i}].points[{j1}].value', f'{rid}:metrics[{i}].points[{j0}].value'
                    v1, v0 = cat[a]['value'], cat[b]['value']
                    verb = '上升' if v1 > v0 else '下降' if v1 < v0 else '持平'
                    facts.append({'id': f'F{len(facts) + 1}', 'refs': [b, a], **({'compare': {'left': a, 'right': b}} if verb != '持平' else {}),
                                  'text': f'{o["name"]}{m["zh_name"]}从 {p0["year"]} 年的 {cat[b]["display"]}{verb}到 {p1["year"]} 年的 {cat[a]["display"]}。'})
                elif len(pts) == 1:
                    j, p = pts[0]
                    ref = f'{rid}:metrics[{i}].points[{j}].value'
                    facts.append({'id': f'F{len(facts) + 1}', 'refs': [ref], 'text': f'{o["name"]} {p["year"]} 年{m["zh_name"]}为 {cat[ref]["display"]}。'})
        elif op == 'decompose' and o.get('available') and o['kind'] == 'dupont':
            fid = f'F{len(facts) + 1}'
            labels = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
            contrib = {k: Fraction(v) for k, v in dupont_contributions(o)}
            delta = Fraction(o['delta_roe_fraction'])
            parts = '，'.join(f'{labels.get(k, k)} {cat[f"{rid}:contributions.{k}"]["display"]}' for k in contrib)
            facts.append({'id': fid, 'refs': [f'{rid}:roe_base', f'{rid}:roe_curr', f'{rid}:delta_roe',
                                              *[f'{rid}:contributions.{k}' for k in contrib]],
                          'text': f'{o["name"]} ROE 从 {o["base_year"]} 年的 {cat[f"{rid}:roe_base"]["display"]}变为 {o["year"]} 年的 '
                                  f'{cat[f"{rid}:roe_curr"]["display"]}，变化 {cat[f"{rid}:delta_roe"]["display"]}；'
                                  f'连环替代的三项贡献：{parts}' + ('，三项相加等于 ROE 的变化。' if o.get('identity_exact') else '。')})
            if not o.get('order_sensitive') and delta:
                same = sorted((k for k in contrib if contrib[k] and (contrib[k] > 0) == (delta > 0)), key=lambda k: -abs(contrib[k]))
                against = [k for k in contrib if contrib[k] and (contrib[k] > 0) != (delta > 0)]
                if same:
                    txt = f'ROE {"上升" if delta > 0 else "下降"}主要由{labels[same[0]]}带动'
                    if against:
                        txt += f'，{"、".join(labels[k] for k in against)}起反向作用'
                    interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid], 'text': txt + '。'})
        elif op == 'dupont_gap' and o.get('available'):
            fid = f'F{len(facts) + 1}'
            labels = {'net_profit_margin_parent': '归母净利率', 'asset_turnover': '总资产周转率', 'equity_multiplier': '权益乘数'}
            contrib = {k: Fraction(v) for k, v in dupont_contributions(o)}
            delta = Fraction(o['delta_roe_fraction'])
            parts = '，'.join(f'{labels.get(k, k)} {cat[f"{rid}:contributions.{k}"]["display"]}' for k in contrib)
            facts.append({'id': fid, 'refs': [f'{rid}:roe_base', f'{rid}:roe_curr', f'{rid}:delta_roe',
                                              *[f'{rid}:contributions.{k}' for k in contrib]],
                          'text': f'{o["year"]} 年{o["name"]} ROE {cat[f"{rid}:roe_curr"]["display"]}，{o["base_name"]} '
                                  f'{cat[f"{rid}:roe_base"]["display"]}，相差 {cat[f"{rid}:delta_roe"]["display"]}；'
                                  f'从{o["base_name"]}逐项替换成{o["name"]}的三项贡献：{parts}'
                                  + ('，三项相加等于 ROE 之差。' if o.get('identity_exact') else '。')})
            if not o.get('order_sensitive') and delta:
                same = sorted((k for k in contrib if contrib[k] and (contrib[k] > 0) == (delta > 0)), key=lambda k: -abs(contrib[k]))
                if same:
                    interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid],
                                    'text': f'{o["name"]}与{o["base_name"]}的 ROE 差异主要来自{labels[same[0]]}。'})
        elif op == 'threshold_sweep' and o['rows']:
            first, last = o['rows'][0], o['rows'][-1]
            facts.append({'id': f'F{len(facts) + 1}',
                          'refs': [f'{rid}:eligible_n', f'{rid}:rows[0].passed_count', f'{rid}:rows[{len(o["rows"]) - 1}].passed_count'],
                          'text': f'{o["year"]} 年 {o["eligible_n"]} 家能计算{o["zh_name"]}；门槛从 '
                                  f'{cat[f"{rid}:rows[0].threshold"]["display"]} 调到 '
                                  f'{cat[f"{rid}:rows[{len(o["rows"]) - 1}].threshold"]["display"]}，'
                                  f'通过的公司从 {first["passed_count"]} 家变为 {last["passed_count"]} 家。'})
        elif op == 'decompose' and o.get('available') and o['kind'] == 'ccc':
            # G5-2R0：CCC 结论与解读，全部引用 Fact Ledger 已登记事实。
            fid = f'F{len(facts) + 1}'
            labels = {'ar_turnover_days': '应收天数', 'inventory_turnover_days': '存货天数', 'ap_turnover_days': '应付天数'}
            c = o['contributions']
            parts = '，'.join(f'{labels[k]} {cat[f"{rid}:contributions.{k}"]["display"]}' for k in labels)
            facts.append({'id': fid, 'refs': [f'{rid}:ccc_base', f'{rid}:ccc_curr', f'{rid}:delta',
                                              *[f'{rid}:contributions.{k}' for k in labels]],
                          'text': f'{o["name"]}现金转换周期从 {o["base_year"]} 年的 {cat[f"{rid}:ccc_base"]["display"]}'
                                  f'变为 {o["year"]} 年的 {cat[f"{rid}:ccc_curr"]["display"]}，'
                                  f'变化 {cat[f"{rid}:delta"]["display"]}；贡献：{parts}'
                                  + ('，三项相加等于现金转换周期的变化。' if o.get('identity_exact') else '。')})
            dom = o.get('dominant_part')
            delta = Fraction(o['delta_fraction'])
            if dom and delta:
                interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid],
                                'text': f'现金转换周期的{"延长" if delta > 0 else "缩短"}主要来自{labels[dom]}的变化'
                                        f'（{cat[f"{rid}:contributions.{dom}"]["display"]}）；这是算术贡献，不代表经营动机。'})
        elif op == 'decompose' and o.get('available') and o['kind'] == 'profit':
            fid = f'F{len(facts) + 1}'
            facts.append({'id': fid, 'refs': [f'{rid}:profit_change', f'{rid}:revenue_effect', f'{rid}:margin_effect'],
                          'text': f'{o["name"]}净利润 {o["base_year"]}→{o["year"]} 年变化 {cat[f"{rid}:profit_change"]["display"]}，'
                                  f'其中营收变化贡献 {cat[f"{rid}:revenue_effect"]["display"]}，净利率变化贡献 {cat[f"{rid}:margin_effect"]["display"]}。'})
            big = 'revenue_effect' if abs(cat[f'{rid}:revenue_effect']['value']) >= abs(cat[f'{rid}:margin_effect']['value']) else 'margin_effect'
            interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid],
                            'text': f'净利润的变化更多来自{"营收规模变化" if big == "revenue_effect" else "净利率变化"}。'})
        elif op == 'screen':
            names = '、'.join(m['name'] for m in o['matched'][:8])
            name_refs = [f'{rid}:matched[{i}].values.{next(iter(m["values"]))}' for i, m in enumerate(o['matched'][:8]) if m['values']]
            passed = o['funnel'][-1]['passed_count'] if o.get('funnel') else o['matched_n']
            if passed > o['matched_n']:
                # 带“取前 N 名”时，满足条件的家数多于保留的家数，两者须分开写（G2-13 盲读 W18/W19 发现：曾把保留数写成满足数）
                sm = (o.get('sort_by') or {}).get('metric')
                order = '从低到高' if (o.get('sort_by') or {}).get('order') == 'asc' else '从高到低'
                head = (f'{o["year"]} 年 {o["eligible_n"]} 家参与筛选，{passed} 家满足全部条件，'
                        f'按{get_metric(sm)["zh_name"] if sm else "排序指标"}{order}保留前 {o["matched_n"]} 家')
                refs = [f'{rid}:eligible_n', f'{rid}:passed_n', f'{rid}:matched_n', *name_refs]
            else:
                head = f'{o["year"]} 年 {o["eligible_n"]} 家参与筛选，{o["matched_n"]} 家满足全部条件'
                refs = [f'{rid}:eligible_n', f'{rid}:matched_n', *name_refs]
            facts.append({'id': f'F{len(facts) + 1}', 'refs': refs,
                          # 名单超过 8 家时只列前 8 家，须写“等”，否则读起来像只有这几家（G2-13 A5 页面检查发现）
                          'text': head + (f'：{names}{"等" if len(o["matched"]) > 8 else ""}。' if names else '。')})
        elif op == 'company_compare':
            from . import semantics as _sem
            for i, m in enumerate(o['metrics']):
                usable = [(j, e) for j, e in enumerate(m['by_year']) if e['rows']]
                if not usable:
                    continue
                picks = [usable[-1]] if len(usable) == 1 else [usable[0], usable[-1]]
                key_cc = (tuple(sorted(x['code'] for x in o['companies'])), m['metric_id'])
                fids, bests = [], []
                for j, e in picks:
                    prior = cc_seen.get((key_cc, e['year']))
                    if prior:
                        fids.append(prior[0])
                        bests.append(prior[1])
                        continue
                    base = f'{rid}:metrics[{i}].by_year[{j}]'
                    vals = '，'.join(f'{r["name"]}为 {cat[f"{base}.rows[{k}].value"]["display"]}' for k, r in enumerate(e['rows']))
                    refs = [f'{base}.rows[{k}].value' for k in range(len(e['rows']))]
                    text = f'{e["year"]} 年{m["zh_name"]}：{vals}'
                    fact: dict[str, Any] = {'id': f'F{len(facts) + 1}', 'refs': refs}
                    if e.get('spread') is not None and not e.get('all_equal'):
                        hi = next(k for k, r in enumerate(e['rows']) if r['code'] == e['highest']['code'])
                        lo = next(k for k, r in enumerate(e['rows']) if r['code'] == e['lowest']['code'])
                        text += f'；最高的{e["highest"]["name"]}高于最低的{e["lowest"]["name"]} {cat[f"{base}.spread"]["display"]}'
                        refs.append(f'{base}.spread')
                        fact['compare'] = {'left': f'{base}.rows[{hi}].value', 'right': f'{base}.rows[{lo}].value'}
                        d = _sem.direction_of(m['metric_id'])
                        bests.append(e['highest']['name'] if d == _sem.HIGHER else e['lowest']['name'] if d == _sem.LOWER else None)
                    else:
                        bests.append(None)
                    if e['missing']:
                        text += '；' + '、'.join(x['name'] for x in e['missing']) + '无法计算'
                    fact['text'] = text + '。'
                    facts.append(fact)
                    fids.append(fact['id'])
                    cc_seen[(key_cc, e['year'])] = (fact['id'], bests[-1])
                if bests and bests[-1]:
                    if len(bests) == 2 and bests[0] == bests[-1]:
                        item = {'based_on': fids, 'text': f'在所比较的公司中，{bests[-1]}的{m["zh_name"]}在期初和期末都是最好的。'}
                    else:
                        item = {'based_on': fids[-1:], 'text': f'在所比较的公司中，{bests[-1]}的{m["zh_name"]}最好。'}
                    if key_cc in cc_interp:  # 同一组公司同一指标：保留覆盖年份更多的解读
                        interps[cc_interp[key_cc]].update(item)
                    else:
                        cc_interp[key_cc] = len(interps)
                        interps.append({'id': f'I{len(interps) + 1}', **item})
        elif op == 'cash_quality':
            cum = o['cumulative']
            if cum.get('profit'):
                refs = [f'{rid}:cumulative.profit', f'{rid}:cumulative.operating_cash_flow']
                text = (f'{o["name"]} {cum["years"][0]}–{cum["years"][-1]} 年累计净利润 {cat[refs[0]]["display"]}，'
                        f'累计经营现金流 {cat[refs[1]]["display"]}')
                if f'{rid}:cumulative.ocf_to_profit' in cat:
                    refs.append(f'{rid}:cumulative.ocf_to_profit')
                    text += f'，累计净现比 {cat[refs[-1]]["display"]}'
                cum_fid = f'F{len(facts) + 1}'
                facts.append({'id': cum_fid, 'refs': refs, 'text': text + '。'})
            else:
                cum_fid = None
            div_fids, level_fids, level_years, dir_fids, dir_years = [], [], [], [], []
            for j, row in enumerate(o['rows']):
                if row['year'] not in o['divergence_years'] or len(div_fids) >= 3:
                    continue
                level = bool({'negative_ocf', 'ocf_below_profit'} & set(row['flags']))
                b = f'{rid}:rows[{j}]'
                fid = f'F{len(facts) + 1}'
                if not level:
                    facts.append({'id': fid, 'refs': [f'{b}.profit_change', f'{b}.operating_cash_flow_change'],
                                  'text': f'{o["name"]} {row["year"]} 年净利润比上年增加 {cat[f"{b}.profit_change"]["display"]}，'
                                          f'经营现金流比上年减少 {cat[f"{b}.operating_cash_flow_change"]["display"].lstrip("-")}。'})
                else:
                    facts.append({'id': fid, 'refs': [f'{b}.profit', f'{b}.operating_cash_flow', f'{b}.ocf_minus_profit'],
                                  'compare': {'left': f'{b}.operating_cash_flow', 'right': f'{b}.profit'},
                                  'text': f'{o["name"]} {row["year"]} 年净利润 {cat[f"{b}.profit"]["display"]}，经营现金流 '
                                          f'{cat[f"{b}.operating_cash_flow"]["display"]}，经营现金流低于净利润 {cat[f"{b}.ocf_minus_profit"]["display"].lstrip("-")}。'})
                div_fids.append(fid)
                (level_fids if level else dir_fids).append(fid)
                (level_years if level else dir_years).append(str(row['year']))
            if level_fids:
                interps.append({'id': f'I{len(interps) + 1}', 'based_on': level_fids,
                                'text': f'{"、".join(level_years)} 年利润没有完全变成现金，需要结合应收账款、存货和现金流量表补充资料进一步核实。'})
            if dir_fids:
                interps.append({'id': f'I{len(interps) + 1}', 'based_on': dir_fids,
                                'text': f'{"、".join(dir_years)} 年经营现金流仍不低于净利润，但与利润反向变化，现金流回落的去向需要进一步核实。'})
            if not o['divergence_years'] and cum_fid and cum.get('ocf_to_profit') and Fraction(cum['ocf_to_profit']['fraction']) >= 1:
                interps.append({'id': f'I{len(interps) + 1}', 'based_on': [cum_fid],
                                'text': '所看区间内没有出现经营现金流低于净利润、或利润增加而现金流减少的年份，利润基本收回了现金。'})
        elif op == 'peer_persistence':
            rows = [(j, r) for j, r in enumerate(o['rows']) if r.get('gap_rolling')]
            if rows:
                j, r = rows[-1]
                t, med = f'{rid}:rows[{j}].target', f'{rid}:rows[{j}].median_rolling'
                g = Fraction(r['gap_rolling']['fraction'])
                rel = '高于' if g > 0 else '低于' if g < 0 else '等于'
                facts.append({'id': f'F{len(facts) + 1}', 'refs': [t, med],
                              **({'compare': {'left': t, 'right': med}} if g else {}),
                              'text': f'{o["name"]} {r["year"]} 年{o["zh_name"]}为 {cat[t]["display"]}，{rel}同行中位数 {cat[med]["display"]}（不含本公司）。'})
            pers = o['persistence']
            if pers.get('years_judged'):
                fid = f'F{len(facts) + 1}'
                facts.append({'id': fid, 'refs': [f'{rid}:persistence.years_judged', f'{rid}:persistence.years_ahead'],
                              'text': f'{o["name"]}的{o["zh_name"]}在可判断的 {pers["years_judged"]} 个年份中，'
                                      f'有 {pers["years_ahead"]} 个年份处在同行中位数的较好一侧。'})
                word = {'every_year_ahead': '每年都好于同行中位数，优势比较稳定',
                        'every_year_behind': '每年都弱于同行中位数，没有看到优势',
                        'mixed': '有的年份好于同行中位数、有的年份不如，优势并不稳定'}.get(pers['pattern'])
                if word:
                    interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid], 'text': f'{o["name"]}的{o["zh_name"]}{word}。'})
            d = o['decomposition']
            if d.get('available'):
                fid = f'F{len(facts) + 1}'
                k = {key: f'{rid}:decomposition.{key}' for key in ('gap_change', 'own_change', 'peer_change', 'composition_effect')}
                facts.append({'id': fid, 'refs': list(k.values()),
                              'text': f'{o["start_year"]}→{o["end_year"]} 年{o["name"]}的{o["zh_name"]}与同行中位数的差距变化 {cat[k["gap_change"]]["display"]}，'
                                      f'拆开看：公司自身变化 {cat[k["own_change"]]["display"]}，同行整体变化 {cat[k["peer_change"]]["display"]}，'
                                      f'样本构成变化的影响 {cat[k["composition_effect"]]["display"]}。'})
                parts = {'own_change': Fraction(d['own_change']['fraction']), 'peer_change': -Fraction(d['peer_change']['fraction']),
                         'composition_effect': -Fraction(d['composition_effect']['fraction'])}
                top = max(parts, key=lambda x: abs(parts[x]))
                own, peer = Fraction(d['own_change']['fraction']), Fraction(d['peer_change']['fraction'])
                gap = Fraction(d['gap_change']['fraction'])
                if own and peer and (own > 0) == (peer > 0) and abs(gap) * 4 < max(abs(own), abs(peer)):
                    interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid],
                                    'text': f'{o["name"]}的{o["zh_name"]}与同行同向变化、幅度接近，相对差距基本稳定。'})
                elif parts[top]:
                    zh = {'own_change': '公司自身的变化', 'peer_change': '同行整体的变化', 'composition_effect': '同行样本构成的变化'}[top]
                    interps.append({'id': f'I{len(interps) + 1}', 'based_on': [fid], 'text': f'{o["zh_name"]}与同行差距的变化主要来自{zh}。'})
        elif op == 'group_compare':
            g0, g1 = o['groups']
            y0, y1 = o['year'], o['year'] + o['outcome']['horizon']
            by, out_zh = get_metric(o['group_by']['metric'])['zh_name'], get_metric(o['outcome']['metric'])['zh_name']
            verb = {'increase': '上升', 'decrease': '下降'}.get(o['outcome']['event'])
            key = 'event_count' if verb else 'mean_change'
            if old_text:  # G7-4 之前的文案，只用于复核旧研究包里的快速回答
                facts.append({'id': f'F{len(facts) + 1}', 'refs': [f'{rid}:groups[{i}].{k}' for i in (0, 1) for k in ('n', 'event_count')],
                              'text': f'符合条件的 {g0["n"]} 家中 {g0["event_count"]} 家发生该事件，其余 {g1["n"]} 家中 {g1["event_count"]} 家发生。'})
            elif all(f'{rid}:groups[{i}].{key}' in cat or not g['n'] for i, g in ((0, g0), (1, g1))):
                if verb:
                    said = [f'有 {g0["event_count"]} 家{verb}', f'有 {g1["event_count"]} 家{verb}']
                else:
                    said = ['平均变化 ' + cat[f'{rid}:groups[{i}].mean_change']['display'] if g['n'] else '' for i, g in ((0, g0), (1, g1))]
                part = [f'{who} {g["n"]} 家{"中" if verb else ""}{x}' if g['n'] else f'没有公司{none}'
                        for who, none, g, x in (('符合条件的', '符合条件', g0, said[0]), ('其余', '不符合条件', g1, said[1]))]
                facts.append({'id': f'F{len(facts) + 1}', 'refs': [r for i in (0, 1) for k in ('n', key) if (r := f'{rid}:groups[{i}].{k}') in cat],
                              'text': f'{y0} 年按{by}分组，看 {y1} 年{out_zh}比 {y0} 年的变化：{part[0]}，{part[1]}。'})
    # G2-4：程序判定为“支持”或“矛盾”的假设，写成依据相应事实的解读；其余状态只进局限说明
    hyp_interps = []
    for h in record.get('hypotheses') or []:
        if h.get('status') not in ('supported', 'contradicted'):
            continue
        rids = {r.split(':')[0] for e in h['supporting'] + h['contradicting'] for r in e['refs']}
        based = [f['id'] for f in facts if any(r.split(':')[0] in rids for r in f['refs'])]
        if not based:
            continue
        if h['status'] == 'supported':
            txt = f'假设“{h["text"]}”得到数据支持，检查过的反证都不成立。'
        elif h.get('premise'):
            txt = f'前提“{h["text"]}”与数据不符，不需要再解释原因。'
        else:
            txt = f'假设“{h["text"]}”与数据不符。'
        item = {'id': f'I{len(interps) + 1}', 'based_on': based[:6], 'text': txt}
        interps.append(item)
        hyp_interps.append(item)
    takeaway = None
    if hyp_interps:
        hs = {h['id']: h for h in record.get('hypotheses') or []}
        prem = [h for h in hs.values() if h.get('premise')]
        sup = [h['text'] for h in hs.values() if h.get('status') == 'supported' and not h.get('premise')]
        con = [h['text'] for h in hs.values() if h.get('status') == 'contradicted' and not h.get('premise')]
        ext = [h['text'] for h in hs.values() if h.get('status') == 'out_of_scope']
        parts = []
        if prem and prem[0].get('status') == 'contradicted':
            parts.append(f'“{prem[0]["text"]}”与数据不符')
        else:
            if prem and prem[0].get('status') == 'supported':
                parts.append(prem[0]['text'])
            if sup:
                parts.append('数据支持的解释：' + '、'.join(sup))
            if con:
                parts.append('与数据不符的解释：' + '、'.join(con))
            if ext:
                parts.append('、'.join(ext) + '需要财报以外的证据才能判断')
        takeaway = {'text': '简单说：' + '；'.join(parts) + '。', 'based_on': [i['id'] for i in hyp_interps]}
    pick = (hyp_interps + [i for i in interps if i not in hyp_interps])[:3]
    if pick and takeaway is None:
        takeaway = {'text': '简单说：' + '；'.join(i['text'].rstrip('。') for i in pick) + '。',
                    'based_on': [i['id'] for i in pick]}
    return {'facts': facts, 'interpretations': interps, 'answers': [], 'plain': {}, 'takeaway': takeaway}


# ---------------------------------------------------------------- 模型撰写

# G2-13 A4：撰写约定（输出格式 + 程序会核对的规则）与写作指南（选材和表达，见 writing_guide.py）分开维护。
# 约定里每一条都有程序核对；指南只影响写得好不好，不影响能否通过。
_WRITER_CONTRACT = """你是财报研究助手的结论撰写模块。你只能根据程序给出的“可引用数值清单”写结论，不能计算新的数字。
只输出一个 JSON 对象：
{"answers": [{"sub_question": "Q1", "facts": ["F1", "F2"], "interpretations": ["I1"], "plain": {"text": "大白话", "based_on": ["F1", "I1"]},
              "figure": "R3"}],
 "takeaway": {"text": "一句话总结", "based_on": ["I1"]},
 "facts": [{"id": "F1", "text": "贵州茅台 2024 年 ROE 为 {R3:target.value}，高于同业中位数 {R3:stats.median}。", "refs": ["R3:target.value", "R3:stats.median"],
            "compare": {"left": "R3:target.value", "right": "R3:stats.median"}}],
 "interpretations": [{"id": "I1", "text": "基于事实的克制归纳", "based_on": ["F1"]}]}
【撰写约定】（每条都由程序核对，不符合的条目会被退回或删去）
1. 数字：请把每个数字都写成 {编号}（如 {R3:target.value}、{X1:turn}），程序会换成带单位的显示值并自动加入 refs，后面不要再写单位。
   列举多年数值时尤其如此：“依次为 {X8:gap_2022}、{X8:gap_2023}、{X8:gap_2024}”，每个数都要有自己的编号。
   自己手写数字时必须与 refs 所列编号的 display 值一致（按显示精度原样写，带上单位），年份除外；不要四舍五入成别的位数，不要自己相加相减；
   百分比（%）与百分点不能混用；拆解的贡献为正表示推高结果，为负表示拉低结果，与总变化方向相反的是抵消项；“减少、下降”等方向词后面写绝对值，不写负数。
2. 比较与方向：写“高于/低于/超过/落后”等比较时必须给出 compare（left 是被描述的对象，right 是参照）；写“上升/下降/增长/减少”时，
   要么给 compare（left 为后一期，right 为前一期），要么引用变化值（如 change、delta、contributions）。
3. 主体：提到的公司必须出现在所引用的结果中；期间与指标以所引用的编号为准。
4. 禁止：显著性措辞、因果断言（导致、引起、因为……所以）、预测（预计、将会、有望）、估值与投资建议（低估、买入、值得投资）。
5. 经营原因：品牌、提价、渠道、需求、竞争、管理、政策等财报以外的因素，不能写成“得益于 / 来自 / 说明”的结论，
   只能写成“可能……，需要年报或其他资料核实”。
6. 证据归属：解读、大白话（answers[].plain）、一句话总结（takeaway）都要用 based_on 注明依据的事实或解读编号，
   其中的数字只能来自所依据的事实；大白话不超过 120 字。每个子问题至少给一条事实；结果不足以回答的子问题给出空 facts，程序会写入局限说明。
   事实总数不超过 20 条。
7. 改写：如果收到 rejected（上轮未通过核对的条目及原因），只改写这些条目——用原编号返回改写后的条目（大白话按其子问题放在 answers 里，
   总结放在 takeaway），无法支持的直接省略；accepted 中已通过的条目不要重复返回。
8. 假设状态：如果给了 hypotheses，只有“支持”的假设能写成数据支持的解释；“矛盾”的要说明与数据不符；
   “证据不足”“超出数据范围”的只能写成“可能”“待验证”并说明缺什么证据；forbidden_claims 中的说法不加“可能/待验证”会被拒绝。
9. 发现：findings 是程序从结果中找出的发现（拐点、贡献和抵消、同行差距、背离、门槛敏感性、异常值、反证、持续性、区间高低点），
   其数值编号（如 X1:turn）可以像 R 编号一样引用。只有引用了门槛敏感性发现的数值，才能说结果“不受门槛影响”或“稳健”；
   反证不是数字事实，按第 8 条写。
10. 图：answers[].figure 可指定该子问题配哪张图，填该子问题事实引用过的结果编号（R…）或发现编号（X…）；不合适的由程序忽略。"""

_WRITER_SYSTEM = _WRITER_CONTRACT + '\n\n' + WRITING_GUIDE


def _clean_items(items: Any, prefix: str) -> list[dict[str, Any]]:
    out = []
    if not isinstance(items, list):
        return out
    for i, it in enumerate(items):
        if isinstance(it, dict):
            it = dict(it)
            it['id'] = str(it.get('id') or f'{prefix}{i + 1}')
            out.append(it)
    return out


def _id_list(raw: Any) -> list[str]:
    """编号列表：模型有时写成单个编号或带编号的对象，统一成字符串列表，其余类型舍弃。"""
    out = []
    for x in raw if isinstance(raw, list) else [raw]:
        x = x.get('id') if isinstance(x, dict) else x
        if isinstance(x, str) and x.strip():
            out.append(x.strip())
    return out


def _normalize_draft(parsed: Any) -> dict[str, Any]:
    """整理模型草稿的数据类型。个别字段写错只影响该条的核对结果，不能让整项研究报错丢失（B-34）。"""
    d = dict(parsed) if isinstance(parsed, dict) else {}

    def with_ids(item: dict, *keys: str) -> dict:
        return {**item, **{k: _id_list(item[k]) for k in keys if item.get(k) is not None}}

    facts = []
    for f in _clean_items(d.get('facts'), 'F'):
        f = with_ids(f, 'refs')
        c = f.get('compare')
        if c is not None and not (isinstance(c, dict) and isinstance(c.get('left'), str) and isinstance(c.get('right'), str)):
            f['compare'] = {}  # 交给事实核对报“compare 必须给出两个编号”
        facts.append(f)
    d['facts'] = facts
    d['interpretations'] = [with_ids(i, 'based_on') for i in _clean_items(d.get('interpretations'), 'I')]
    if d.get('answers') is not None:
        d['answers'] = [with_ids(a, 'facts', 'interpretations') for a in (d['answers'] if isinstance(d['answers'], list) else [])
                        if isinstance(a, dict)]
        for a in d['answers']:
            if isinstance(a.get('plain'), dict):
                a['plain'] = with_ids(a['plain'], 'based_on')
    if isinstance(d.get('takeaway'), dict):
        d['takeaway'] = with_ids(d['takeaway'], 'based_on')
    return d


_UNMATCHED = re.compile(r'^.*对不上：(.+)$')
_STRAY_YEARS = '提到的年份不在所引用的数据中'


def cite_numbers(item: dict, verify: Any, facts: dict[str, dict]) -> dict | None:
    """数字或年份只差引用时，补上含这些数值的已核对事实（最多 3 条）；补完须通过全部核对，否则返回 None。

    对不上的数字所在分句必须写明指标，避免碰巧相同的数值被当成依据。
    """
    from .company_resolver import extract_mentioned_metrics

    def gaps(errors: list[str]) -> int | None:
        n = 0
        for e in errors:
            m = _UNMATCHED.match(e)
            if not m and not e.startswith(_STRAY_YEARS):
                return None  # 有引用以外的问题：不补
            n += e.count('、') + 1
        return n

    errors = verify(item)['errors']
    left = gaps(errors)
    if not left:
        return None
    loose = {x for e in errors if (m := _UNMATCHED.match(e)) for x in m.group(1).split('、')}
    for clause in _CLAUSE_RE.split(item['text']):
        if any(n['raw'] in loose for n in extract_numbers(clause)) and not extract_mentioned_metrics(clause, include_raw=True):
            return None
    for _ in range(3):
        tried = []
        for fid in facts:
            if fid not in item['based_on']:
                cand = {**item, 'based_on': [*item['based_on'], fid]}
                n = gaps(verify(cand)['errors'])
                if n is not None and n < left:
                    tried.append((n, len(tried), cand))
        if not tried:
            return None
        left, _, item = min(tried, key=lambda x: x[:2])
        if not left:
            return item
    return None


def complete_basis(item: dict, facts: dict[str, dict], cat: dict[str, dict[str, Any]],
                   results: list[dict]) -> tuple[dict | None, list[str]]:
    """解读提到的指标不在所引事实中时，补上已核对且含该指标的同公司事实（B-32）。

    返回 (补全引用后的解读, 仍缺的指标名)；有任何指标找不到依据时不补，由模型改写。
    补全只增加依据，不改文字；补全后的解读须重新通过全部核对。
    """
    from .dictionary import INDICATOR_DICTIONARY

    def about(fid: str) -> tuple[set[str], set[str]]:
        es = [cat[x] for x in facts[fid]['refs'] if x in cat]
        return ({m for e in es for k in ('metrics', 'scope_metrics') for m in e.get(k) or []},
                {n for e in es for n in e['names']})

    based = [b for b in item.get('based_on') or [] if b in facts]
    names = {n for b in based for n in about(b)[1]}
    refs = [x for b in based for x in facts[b]['refs']]
    missing = missing_metrics(item['text'], refs, cat)
    added: list[str] = []
    for m in list(missing):
        if any(m in about(b)[0] for b in added):
            continue
        hit = next((f for f in facts if f not in based and m in about(f)[0]
                    and (not names or not about(f)[1] or names & about(f)[1])), None)
        if hit:
            added.append(hit)
    left = [m for m in missing if not any(m in about(b)[0] for b in added)]
    if left or not added:
        return None, [INDICATOR_DICTIONARY[m]['zh_name'] for m in left]
    return {**item, 'based_on': [*item['based_on'], *added]}, []


TAKEAWAY_PROMPT_VERSION = 'g7-takeaway-v2'
_TAKEAWAY_TRIES = 2

_TAKEAWAY_SYSTEM = '''你为一项已完成的财报研究写总述：用一两句话直接回答 question，不超过 120 个字。
输入里的 facts、interpretations、answers 都已核对通过，是你唯一的依据。只输出 JSON：{"text": "总述", "based_on": ["F1", "I2"]}
要求：
1. 只归纳输入里已有的内容，不添加新的判断、原因或背景；没有答案的部分直接说明还不能判断。
2. 能不写数字就不写。要写时从 facts 原文照抄数值和单位，不换算、不四舍五入；同一分句写明年份（如“2024 年”）和指标全称，并把该 fact 编号写进 based_on。
   说某项上升、下降或持平时，写明是从哪一年到哪一年，并与 fact 的起止年份一致；起止年份不同的变化分开写，不能共用一个时间段。
3. based_on 列出用到的全部编号，提到的每个指标都要有对应的 fact。
4. 会计分解只说明变化落在哪一项，不能写成经营原因；hypotheses 中状态不是“支持”的，只能写“可能”“待验证”或“与数据不符”。
5. 不预测、不给投资建议，不使用这些词：%s。
6. 有 rejected 时，按其中的 errors 重写。''' % '、'.join(dict.fromkeys(DISALLOWED_INTERP))


def _write_takeaway(gateway: Any, record: dict, facts: dict[str, dict], interps: dict[str, dict], plains: dict[str, dict],
                    cat: dict[str, dict[str, Any]], verify: Any) -> tuple[dict | None, dict[str, Any]]:
    """结论没有总述时单独请模型写，不占调用额度；与其他总述用同一套核对，另外要求提到的指标都有依据。"""
    from .dictionary import INDICATOR_DICTIONARY

    payload: dict[str, Any] = {
        'question': record['question'],
        'facts': [{'id': f['id'], 'text': f['text']} for f in facts.values()],
        'interpretations': [{'id': i['id'], 'text': i['text']} for i in interps.values()],
        'answers': [p['text'] for p in plains.values()],
        'hypotheses': [{'text': h['text'], 'status': HYP_STATUS_ZH.get(h.get('status'), h.get('status'))}
                       for h in record.get('hypotheses') or []],
    }
    log: dict[str, Any] = {'prompt_version': TAKEAWAY_PROMPT_VERSION, 'calls': 0, 'errors': []}
    for _ in range(_TAKEAWAY_TRIES):
        log['calls'] += 1
        try:
            raw = gateway.call('takeaway', _TAKEAWAY_SYSTEM, payload, TAKEAWAY_PROMPT_VERSION, timeout_s=120, off_budget=True)
        except LLMServiceError as exc:
            log['errors'].append([str(exc)])
            if exc.code not in ('http_error', 'timeout', 'invalid_json'):
                break
            continue
        raw = raw if isinstance(raw, dict) else {}
        if isinstance(raw.get('takeaway'), dict):  # 沿用撰写格式多包了一层
            raw = raw['takeaway']
        tk = {'text': raw.get('text'), 'based_on': _id_list(raw.get('based_on'))}
        tk = cite_numbers(tk, verify, facts) or tk
        errors = list(verify(tk)['errors'])
        if not errors:
            ids = [x for b in tk['based_on'] for x in ([b] if b in facts else interps[b]['based_on'])]
            lack = missing_metrics(tk['text'], [r for f in ids for r in facts[f]['refs']], cat)
            if lack:
                errors = ['提到的指标没有列出依据：' + '、'.join(INDICATOR_DICTIONARY[m]['zh_name'] for m in lack)]
        if not errors:
            return tk, log
        log['errors'].append(errors)
        payload['rejected'] = {'text': tk['text'], 'errors': errors}
    return None, log


def write_conclusion(record: dict, client: Any, company_names: list[str], *, old_text: bool = False) -> dict[str, Any]:
    """生成并核对结论。模型不可用、额度用完或调用失败时退回程序生成的事实与解读。

    ``client`` 应为 ``ModelGateway``（统一计入研究的模型调用额度）；传入裸客户端时仅用于测试。
    """
    from .model_gateway import ModelBudgetExceeded, ModelGateway

    # Quarterly facts use a verified period label, including the calculation basis.
    gateway = None if (record.get('understanding') or {}).get('source') == 'quarter' else client
    if gateway is not None and not hasattr(gateway, 'call'):
        gateway = ModelGateway(gateway, {'budget': {'model_calls': 10**6}})
    results = record.get('results') or []
    currency = record.get('currency') or 'CNY'
    cat = build_catalog(results, currency)
    from .findings import FINDINGS_VERSION, extract_findings, findings_catalog, findings_for_model

    findings = extract_findings(results, currency, record.get('hypotheses'))
    cat.update(findings_catalog(findings, currency))
    guards = guard_phrases(record.get('hypotheses') or [])
    robust = True
    causes = True  # G2-13 A4：拦截把经营原因写成结论
    usage0 = dict((record.get('usage') or {}))
    use_scope_metrics = gateway is not None  # 与版本号一致：v7 起使用补齐的范围指标，v8 起核对涨跌方向，v9 起核对贡献正负
    direction = 9 if use_scope_metrics else 0
    out: dict[str, Any] = {'version': CONCLUSION_VERSION if use_scope_metrics else RULE_CONCLUSION_VERSION, 'source': 'rule', 'attempts': [], 'dropped': [],
                           'facts': [], 'interpretations': [], 'answers': [],
                           'findings': {'version': FINDINGS_VERSION, 'items': findings}}
    draft: dict[str, Any] | None = None
    rejected: list[dict[str, Any]] = []
    if gateway is not None and results and gateway.remaining() <= 0:
        out['budget_note'] = '模型调用额度已用完，结论由程序根据结果生成'
    if gateway is not None and results and gateway.remaining() > 0:
        shown_findings = {f['id'] for f in findings_for_model(findings)}
        payload = {
            'question': record['question'],
            'sub_questions': record.get('sub_questions') or [],
            # 口径和版本说明行（期间结果在末尾）总要给模型，否则模型会以为没有
            'results': [{'result_id': r['result_id'],
                         'summary': (r.get('summary') or [])[:3] + [x for x in (r.get('summary') or [])[3:]
                                                                    if ' 口径：' in x or ' 版本：' in x]}
                        for r in results],
            # 发现的数值只给出交给模型的那几条，避免清单过长
            'citable_values': catalog_for_model({k: v for k, v in cat.items()
                                                 if not k.startswith('X') or k.split(':')[0] in shown_findings}),
            'findings': findings_for_model(findings),
            'limitations': [l['text'] for l in record.get('limitations') or [] if not l.get('addressed')],
        }
        if record.get('hypotheses'):
            payload['hypotheses'] = [{'id': h['id'], 'text': h['text'], 'status': HYP_STATUS_ZH.get(h.get('status'), h.get('status')),
                                      'note': h.get('note'), 'forbidden_claims': h.get('forbidden_claims') or []}
                                     for h in record['hypotheses']]
        kept_f: dict[str, dict] = {}
        kept_i: dict[str, dict] = {}
        kept_p: dict[str, dict] = {}
        kept_t: dict[str, Any] | None = None
        last_t: dict[str, Any] | None = None  # 最近一次给出的总述，落选时留待最后按最终依据再核对
        answers_by_q: dict[str, dict] = {}
        for attempt in range(MAX_REWRITES + 1):
            if attempt:
                # 只重写被拒的条目：已通过的条目作为上下文给出，不再要求重写
                payload['rejected'] = rejected
                if kept_t is None and last_t is None:  # 反正要改写，顺便要回漏写的总述
                    payload['takeaway_missing'] = '还没有总述：请给出 takeaway（一句话回答总问题，注明 based_on）'
                payload['accepted'] = {'facts': [{'id': f['id'], 'text': f['text']} for f in kept_f.values()],
                                       'interpretations': [{'id': i['id'], 'text': i['text']} for i in kept_i.values()],
                                       'plain': sorted(kept_p), 'takeaway': kept_t is not None}
            parsed = None
            for tries in range(2):  # 结论较长，放宽超时；临时网络错误重试一次（重试同样计入额度）
                try:
                    parsed = gateway.call('writer', _WRITER_SYSTEM, plain_effect_names(payload), WRITER_PROMPT_VERSION, timeout_s=120)
                    break
                except ModelBudgetExceeded as exc:
                    out['budget_note'] = f'{exc}；未完成的改写已停止'
                    break
                except LLMServiceError as exc:
                    out['model_error'] = str(exc)
                    if exc.code not in ('http_error', 'timeout') or tries:
                        break
            if parsed is None:
                break
            out.pop('model_error', None)
            parsed = _normalize_draft(parsed)
            facts, interps = parsed['facts'], parsed['interpretations']
            # 数字占位由程序回填（事实的引用自动补上用到的编号）
            n_placeholders = len(_PLACEHOLDER_RE.findall(json.dumps(parsed, ensure_ascii=False)))
            for f in facts:
                f['text'], used = fill_values(f.get('text'), cat)
                if used and isinstance(f.get('refs'), list):
                    f['refs'] = list(f['refs']) + [r for r in used if r not in f['refs']]
                elif used and f.get('refs') is None:
                    f['refs'] = used
            for it in interps:
                it['text'] = fill_values(it.get('text'), cat)[0]
            for a in parsed.get('answers') or []:
                if isinstance(a, dict) and isinstance(a.get('plain'), dict):
                    a['plain'] = {**a['plain'], 'text': fill_values(a['plain'].get('text'), cat)[0]}
            if isinstance(parsed.get('takeaway'), dict):
                parsed['takeaway'] = {**parsed['takeaway'], 'text': fill_values(parsed['takeaway'].get('text'), cat)[0]}
            rejected = []
            for f in facts:
                chk = verify_fact(f, cat, results, company_names, guards=guards, robust=robust, causes=causes, direction=direction)
                if chk['ok']:
                    kept_f[f['id']] = {k: f[k] for k in ('id', 'text', 'refs', 'compare') if k in f}
                else:
                    rejected.append({'id': f['id'], 'text': f.get('text'), 'errors': chk['errors'], 'layer': 'fact'})
            for it in interps:
                chk = verify_interpretation(it, kept_f, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction, scope=results, use_scope_metrics=use_scope_metrics)
                lack: list[str] = []
                if chk['errors'] == [_SCOPE_METRIC_ERROR]:  # 只差引用：能由已核对的事实补上就补，补完重新核对
                    fixed, lack = complete_basis(it, kept_f, cat, results)
                    if fixed:
                        again = verify_interpretation(fixed, kept_f, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction, scope=results, use_scope_metrics=use_scope_metrics)
                        if again['ok']:
                            it, chk = fixed, again
                elif not chk['ok']:
                    fixed = cite_numbers(it, lambda x: verify_interpretation(x, kept_f, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction, scope=results, use_scope_metrics=use_scope_metrics), kept_f)
                    if fixed:
                        it, chk = fixed, {'ok': True, 'errors': []}
                if chk['ok']:
                    kept_i[it['id']] = {k: it[k] for k in ('id', 'text', 'based_on')}
                else:
                    rejected.append({'id': it['id'], 'text': it.get('text'), 'errors': chk['errors'], 'layer': 'interpretation',
                                     **({'missing_metrics': lack} if lack else {})})
            def check_plain(x: dict) -> dict:
                return verify_plain(x, kept_f, kept_i, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction)

            plains: dict[str, dict] = {}
            for a in parsed.get('answers') or []:
                if isinstance(a, dict) and isinstance(a.get('plain'), dict):
                    a['plain'] = cite_numbers(a['plain'], check_plain, kept_f) or a['plain']
                    chk = check_plain(a['plain'])
                    sq = str(a.get('sub_question') or '')
                    if chk['ok']:
                        plains[sq] = {'text': a['plain']['text'], 'based_on': a['plain']['based_on']}
                    else:
                        rejected.append({'id': f'P:{sq}', 'text': a['plain'].get('text'), 'errors': chk['errors'], 'layer': 'plain'})
            if plains:
                kept_p.update(plains)
            tk = parsed.get('takeaway')
            if isinstance(tk, dict) and isinstance(tk.get('text'), str) and tk['text'].strip():
                tk = last_t = cite_numbers(tk, check_plain, kept_f) or tk
                chk = check_plain(tk)
                if chk['ok']:
                    kept_t = {'text': tk['text'], 'based_on': tk['based_on']}
                else:
                    rejected.append({'id': 'TAKEAWAY', 'text': tk.get('text'), 'errors': chk['errors'], 'layer': 'plain'})
            out['attempts'].append({'attempt': attempt + 1, 'facts': len(facts), 'interpretations': len(interps),
                                    'placeholders': n_placeholders,
                                    'rejected': [{'id': r['id'], 'errors': r['errors']} for r in rejected]})
            if isinstance(parsed.get('answers'), list):
                # 改写轮只返回部分子问题：按子问题合并，未提到的沿用上一轮
                for a in parsed['answers']:
                    if isinstance(a, dict):
                        sq = str(a.get('sub_question') or '')
                        prev = answers_by_q.get(sq, {})
                        answers_by_q[sq] = {**prev, **{k: v for k, v in a.items() if v not in (None, [])}} if attempt else a
                out['answers'] = list(answers_by_q.values())
            if not rejected:
                break
        if kept_f:
            # 后一轮改写可能沿用编号改写了某条事实，先前接受的解读、大白话和总结要按最终事实重新核对，
            # 否则保存时通过、复算时不通过（G2-13 冻结基线时发现）
            for iid, it in list(kept_i.items()):
                chk = verify_interpretation(it, kept_f, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction, scope=results, use_scope_metrics=use_scope_metrics)
                if not chk['ok']:
                    kept_i.pop(iid)
                    rejected.append({'id': iid, 'text': it.get('text'), 'errors': chk['errors'], 'layer': 'interpretation'})
            for sq, pl in list(kept_p.items()):
                chk = verify_plain(pl, kept_f, kept_i, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction)
                if not chk['ok']:
                    kept_p.pop(sq)
                    rejected.append({'id': f'P:{sq}', 'text': pl.get('text'), 'errors': chk['errors'], 'layer': 'plain'})
            if kept_t is not None:
                chk = verify_plain(kept_t, kept_f, kept_i, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction)
                if not chk['ok']:
                    rejected.append({'id': 'TAKEAWAY', 'text': kept_t.get('text'), 'errors': chk['errors'], 'layer': 'plain'})
                    kept_t = None
            # 依据可能在后一轮才通过，而总述没有重写：按最终保留的依据再核对一次，依据仍缺的不保留
            if kept_t is None and last_t is not None and verify_plain(last_t, kept_f, kept_i, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction)['ok']:
                kept_t = {'text': last_t['text'], 'based_on': last_t['based_on']}
                rejected = [r for r in rejected if r['id'] != 'TAKEAWAY']
            if kept_t is None:
                kept_t, out['takeaway_writer'] = _write_takeaway(
                    gateway, record, kept_f, kept_i, kept_p, cat,
                    lambda x: verify_plain(x, kept_f, kept_i, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction))
                if kept_t:
                    rejected = [r for r in rejected if r['id'] != 'TAKEAWAY']
            draft = {'facts': list(kept_f.values()), 'interpretations': list(kept_i.values()), 'plain': kept_p, 'takeaway': kept_t}
            out['source'] = 'model'
            out['dropped'] = rejected
    if draft is None:
        draft = rule_draft(record, cat, findings, old_text=old_text)
        draft['facts'] = [f for f in draft['facts'] if verify_fact(f, cat, results, company_names, guards=guards, robust=robust, causes=causes, direction=direction)['ok']]
        ok_ids = {f['id']: f for f in draft['facts']}
        draft['interpretations'] = [i for i in draft['interpretations'] if verify_interpretation(i, ok_ids, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction, scope=results, use_scope_metrics=use_scope_metrics)['ok']]
        ok_i = {i['id']: i for i in draft['interpretations']}
        if draft.get('takeaway') and not verify_plain(draft['takeaway'], ok_ids, ok_i, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction)['ok']:
            draft['takeaway'] = None
        out['answers'] = []
    out['facts'] = draft['facts']
    out['interpretations'] = draft['interpretations']
    out['plain'] = draft.get('plain') or {}
    out['takeaway'] = draft.get('takeaway')
    # 答案只保留已核对通过的事实与解读编号
    fids, iids = {f['id'] for f in out['facts']}, {i['id'] for i in out['interpretations']}
    out['answers'] = [{'sub_question': str(a.get('sub_question') or ''),
                       'facts': [x for x in a.get('facts') or [] if x in fids],
                       'interpretations': [x for x in a.get('interpretations') or [] if x in iids],
                       **({'plain': out['plain'][str(a.get('sub_question') or '')]} if str(a.get('sub_question') or '') in out['plain'] else {}),
                       **({'figure': a['figure']} if isinstance(a.get('figure'), str) and a['figure'] else {})}
                      for a in out['answers']]
    for f in out['facts']:
        f['values'] = {r: cat[r]['display'] for r in f['refs'] if r in cat}
    from .blocks import compose_blocks

    out['blocks'] = compose_blocks(out, record)  # G2-13 A3：页面按内容块组织正文与图表
    u1 = record.get('usage') or {}
    if int(u1.get('model_calls') or 0) > int(usage0.get('model_calls') or 0):  # 发出过撰写请求（含失败）才记录
        out['writer'] = {'prompt_version': WRITER_PROMPT_VERSION, 'guide_version': WRITING_GUIDE_VERSION,
                         'calls': int(u1.get('model_calls') or 0) - int(usage0.get('model_calls') or 0),
                         'latency_ms': round(float(u1.get('latency_ms') or 0) - float(usage0.get('latency_ms') or 0), 1),
                         'prompt_tokens': int(u1.get('prompt_tokens') or 0) - int(usage0.get('prompt_tokens') or 0),
                         'completion_tokens': int(u1.get('completion_tokens') or 0) - int(usage0.get('completion_tokens') or 0)}
    return out


def reverify_conclusion(conclusion: dict, record: dict, company_names: list[str]) -> list[dict[str, Any]]:
    """复算时重新核对最终结论中的每条事实与解读。"""
    cat = build_catalog(record.get('results') or [], record.get('currency') or 'CNY')
    guards = guard_phrases(record.get('hypotheses') or [])
    errs = []
    robust = False
    m = re.match(r'g2-13-conclusion-v(\d+)$', str(conclusion.get('version') or ''))
    ver = int(m.group(1)) if m else 0
    causes = ver >= 5  # v5 起才拦截经营原因与未回填的占位
    scoped = ver >= 6  # v6 起解读须与所依据事实的范围、指标相符（旧版本按原规则核对）
    use_scope_metrics = ver >= 7  # v7 起解读范围核对使用拆解补齐的 scope_metrics（v6 及更早按原规则）
    direction = ver if ver >= 8 else 0  # v8 起核对没有写数字的涨跌说法，v9 起核对贡献正负
    if conclusion.get('findings'):  # g2-13-conclusion-v2 起：发现及其数值也须能从结果重算
        from .findings import FINDINGS_V1, findings_catalog, verify_findings

        stored = conclusion['findings']
        robust = (stored.get('version') or FINDINGS_V1) != FINDINGS_V1  # v2 起才拦截“稳健”说法
        for e in verify_findings(stored, record.get('results') or [], record.get('currency') or 'CNY',
                                 record.get('hypotheses')):
            errs.append({'id': 'FINDINGS', 'errors': [e]})
        cat.update(findings_catalog(stored.get('items') or [], record.get('currency') or 'CNY'))
    ok_facts = {}
    for f in conclusion.get('facts') or []:
        chk = verify_fact(f, cat, record.get('results') or [], company_names, guards=guards, robust=robust, causes=causes, direction=direction)
        if not chk['ok']:
            errs.append({'id': f.get('id'), 'errors': chk['errors']})
        else:
            ok_facts[f['id']] = f
            disp = {r: cat[r]['display'] for r in f['refs'] if r in cat}
            if f.get('values') and f['values'] != disp:
                errs.append({'id': f.get('id'), 'errors': ['引用数值的显示值与重算不一致']})
    ok_interps = {}
    for it in conclusion.get('interpretations') or []:
        chk = verify_interpretation(it, ok_facts, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction,
                                    scope=(record.get('results') or []) if scoped else None,
                                    use_scope_metrics=use_scope_metrics)
        if not chk['ok']:
            errs.append({'id': it.get('id'), 'errors': chk['errors']})
        else:
            ok_interps[it['id']] = it
    for sq, pl in (conclusion.get('plain') or {}).items():
        chk = verify_plain(pl, ok_facts, ok_interps, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction)
        if not chk['ok']:
            errs.append({'id': f'P:{sq}', 'errors': chk['errors']})
    if conclusion.get('takeaway'):
        chk = verify_plain(conclusion['takeaway'], ok_facts, ok_interps, cat, company_names, guards=guards, robust=robust, causes=causes, direction=direction)
        if not chk['ok']:
            errs.append({'id': 'TAKEAWAY', 'errors': chk['errors']})
    # 内容块由事实与解读生成，放在最后核对：某条事实被改时先报这条事实，再报受牵连的内容块
    if conclusion.get('blocks'):  # G2-13 A3 起：内容块须能由结论重新生成
        from .blocks import verify_blocks

        for e in verify_blocks(conclusion['blocks'], conclusion, record):
            errs.append({'id': 'BLOCKS', 'errors': [e]})
    return errs
