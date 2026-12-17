"""G1-C 受控操作集：schema 校验、执行、结果编号、充分性信号与离线复算。

一个“操作程序”是若干步骤的列表::

    {"steps": [
        {"id": "R1", "op": "peer_set", "args": {"year": 2024, "industry": "美股·汽车整车（SIC 3711）"}},
        {"id": "R2", "op": "cross_section", "args": {"metric": "roa", "year": 2024,
                                                    "peers": {"ref": "R1"}, "target": "TSLA"}}
    ]}

- 每步输入受 schema 约束（键白名单、类型、指标与公司存在、年份范围、报表模板适用性、引用合法）。
- 每步输出一个带编号的结果：所有数值同时给出浮点值与精确分数，可离线复算并逐项比对。
- 步骤可以用 ``{"ref": "Rk"}`` 引用前面步骤的结果（参照系名单、或比较两个结果）。
- 输出附带程序计算的充分性信号，供研究循环判断“够不够”。

所有数字都由程序计算；模型只能提出程序，不能写入数值。
"""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from fractions import Fraction
from typing import Any, Callable

from .. import semantics as _sem
from ..dictionary import INDICATOR_DICTIONARY, canonical_metric_id, get_metric
from ..stats_engine import DEFAULT_DUPONT_CHAIN_ORDER
from .. import kernels as K
from ..tasks.ranking import exact_quantiles, rank_metric_items
from .panel import Panel

OPS_VERSION = 'g3-ops-v9'
V6_LATE = 'g3-ops-v6-g5-late'  # 仅重放：G5-2 曾用 v6 写入直方图与所选公司分位数
V8_LATE = 'g3-ops-v8-g5-3-late'  # 仅重放：3e0b5c5 的披露视图与截止日平衡面板
G5_FIELD_VERSIONS = frozenset({'g3-ops-v7', 'g3-ops-v8', 'g3-ops-v9', V8_LATE})
# v1：无期末对齐信息；v2：加入期末对齐；v3：加入多公司对比与三个研究专题操作（旧研究包按原版本复算）
SUPPORTED_OPS_VERSIONS = ('g1c-ops-v1', 'g1c-ops-v2', 'g1c-ops-v3', 'g1c-ops-v4', 'g1c-ops-v5', 'g3-ops-v6', 'g3-ops-v7', 'g3-ops-v8', 'g3-ops-v9')
# v4（G2-7）：与快速回答共用指标可用性校验，所需字段在样本中没有数据的指标直接拒绝；计算与输出同 v3
# v5（G2-12 阶段 3）：新增 dupont_gap、metric_pair、threshold_sweep、coverage；已有操作的计算与输出同 v4
# v6（G3）：统一记录与执行。v7（G5-2）：新增可信图表统计与通用分解差值；v6 重放保持原输出
DATA_CHECK_VERSIONS = frozenset({'g1c-ops-v4', 'g1c-ops-v5', 'g3-ops-v6', 'g3-ops-v7', 'g3-ops-v8', 'g3-ops-v9', V6_LATE, V8_LATE})
# G3-1：结果带逐值记录（指标、单位、币种、期间、口径、可得日、准则、证据）与口径摘要的版本
VALUE_VERSIONS = frozenset({'g3-ops-v6', 'g3-ops-v7', 'g3-ops-v8', 'g3-ops-v9', V6_LATE, V8_LATE})
V3_OPS = frozenset({'company_compare', 'cash_quality', 'peer_persistence'})
V5_OPS = frozenset({'dupont_gap', 'metric_pair', 'threshold_sweep', 'coverage'})
MAX_SWEEP_THRESHOLDS = 15
MAX_COVERAGE_COMPANIES = 200
MAX_COMPARE_COMPANIES = 5
MAX_TOPIC_SPAN = 10
MISALIGN_DAYS = 92
MAX_STEPS = 24
SMALL_SAMPLE_N = 5
HIGH_MISSING_SHARE = Fraction(3, 10)
OUTLIER_PCT = 10

_OPS_CMP: dict[str, Callable[[Fraction, Fraction], bool]] = {
    'gt': lambda a, b: a > b,
    'ge': lambda a, b: a >= b,
    'lt': lambda a, b: a < b,
    'le': lambda a, b: a <= b,
}


class OpsValidationError(ValueError):
    def __init__(self, errors: list[dict[str, Any]]):
        self.errors = errors
        super().__init__('；'.join(f"{e.get('step') or '程序'}：{e['message']}" for e in errors))

    def to_dict(self) -> dict[str, Any]:
        return {'code': 'invalid_program', 'message': str(self), 'errors': self.errors}


# ---------------------------------------------------------------- 数值表示

def fstr(v: Fraction | None) -> str | None:
    return None if v is None else f'{v.numerator}/{v.denominator}'


def _histogram_bins(values: list[Fraction], max_bins: int = 10) -> list[dict[str, Any]]:
    """G5-2R3：直方图分箱（后端计算，等宽最多 10 箱，返回边界与频数）。空输入返回空。"""
    if not values:
        return []
    xs = sorted(float(v) for v in values)
    lo, hi = xs[0], xs[-1]
    if hi == lo:
        return [{'lo': lo, 'hi': hi, 'count': len(xs)}]
    n = min(max_bins, max(1, len(xs) // 2))
    step = (hi - lo) / n
    bins = [{'lo': lo + i * step, 'hi': lo + (i + 1) * step, 'count': 0} for i in range(n)]
    for v in xs:
        i = min(int((v - lo) / step), n - 1)
        bins[i]['count'] += 1
    return bins


def num(v: Fraction | None) -> dict[str, Any] | None:    return None if v is None else {'value': float(v), 'fraction': fstr(v)}


def _company_compare_derived(codes: list[str], years: list[int], by_year: list[dict], unit: str) -> dict[str, Any]:
    change_unit = 'pp' if unit == '%' else unit
    entries = {int(e['year']): e for e in by_year}

    def raw(code: str, year: int) -> Fraction | None:
        row = next((r for r in entries.get(year, {}).get('rows') or [] if r['code'] == code), None)
        return Fraction(row['value']['fraction']) if row and row.get('value') else None

    indexed = []
    for code in codes:
        base = raw(code, years[0]) if years else None
        valid = base is not None and base > 0
        indexed.append({
            'code': code, 'available': valid, 'base_year': years[0] if years else None,
            'base_value': num(base), 'reason': None if valid else '共同基期缺失或基期非正，不能计算普通基期指数',
            'points': [{'year': y, 'value': num(100 * raw(code, y) / base) if valid and raw(code, y) is not None else None}
                       for y in years],
        })
    slopes = []
    if len(years) >= 2:
        for code in codes:
            start, end = raw(code, years[0]), raw(code, years[-1])
            slopes.append({'code': code, 'from_year': years[0], 'to_year': years[-1],
                           'from': num(start), 'to': num(end), 'change': num(end - start) if start is not None and end is not None else None,
                           'unit': unit, 'change_unit': change_unit, 'available': start is not None and end is not None})
    latest = None
    if len(codes) == 2 and years:
        start, end = raw(codes[0], years[-1]), raw(codes[1], years[-1])
        latest = {'year': years[-1], 'from_code': codes[0], 'to_code': codes[1], 'from': num(start), 'to': num(end),
                  'difference': num(end - start) if start is not None and end is not None else None,
                  'unit': unit, 'difference_unit': change_unit, 'available': start is not None and end is not None}
    return {'indexed_series': indexed, 'slope_changes': slopes, 'latest_comparison': latest}


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _digest(obj: Any) -> str:
    return hashlib.sha256(_canon(obj).encode('utf-8')).hexdigest()


def _signal(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {'code': code, 'message': message, **extra}


# ---------------------------------------------------------------- 操作 schema

# 参数类型：'int' 'str' 'metric' 'metrics' 'company' 'years' 'order' 'peers' 'ref' 'conditions' 'expr' 'enum:a|b'
OP_SPECS: dict[str, dict[str, Any]] = {
    'peer_set': {
        'zh': '定义比较对象',
        'required': {'year': 'int'},
        'optional': {'industry': 'str', 'codes': 'companies', 'size_near': 'size_near'},
        'produces': 'peers',
        'description': '同行业（industry）、指定名单（codes）或规模相近（size_near: company, metric=revenue|assets, k）三选一；未给时取该年唯一行业。',
    },
    'quarter_series': {
        'zh': '季度走势',
        'required': {'company': 'company', 'metric': 'metric', 'year': 'int',
                     'quarter': 'enum:1|2|3|4|all', 'mode': 'enum:level|ttm|yoy|qoq'},
        'optional': {}, 'produces': 'quarter_series',
        'description': '（旧版，仅供复算 B4 试点的研究）仅限带季度披露的快照。新计划请用 series / company_compare 的 period 参数。',
        'legacy': True,
    },
    'series': {
        'zh': '单公司多指标多年取值',
        'required': {'company': 'company', 'metrics': 'metrics', 'years': 'years'},
        'period_replaces': ('years',),
        'optional': {'period': 'period', 'transform': 'transform', },
        'produces': 'series',
        'description': '最多 6 个指标；逐年取值与相邻年变化（精确分数）。',
    },
    'cross_section': {
        'zh': '某年某指标的同业分布与位置',
        'required': {'metric': 'metric', 'year': 'int'},
        'period_replaces': ('year',),
        'optional': {'period': 'period', 'transform': 'transform', 'peers': 'peers', 'target': 'company', 'order': 'order', 'period_window_days': 'window', 'as_of': 'date'},
        'produces': 'cross_section',
        'description': '中位数、四分位、极值、排名与分位；order 未给时按指标方向取默认（越低越好的指标从低到高）。'
                       '输出各公司该财年的期末日期跨度；period_window_days 只保留期末与目标公司（无目标时与中位期末）相差不超过该天数的公司，'
                       'as_of（YYYY-MM-DD）排除截至当日尚未披露年报的公司；两者都会给出调整前后的样本数与名次。',
    },
    'trend': {
        'zh': '区间变化',
        'required': {'company': 'company', 'metric': 'metric', 'start_year': 'int', 'end_year': 'int'},
        'period_replaces': ('start_year', 'end_year'),
        'optional': {'period': 'period', 'transform': 'transform', },
        'produces': 'trend',
        'description': '期初期末、变化量、变化率、逐年方向与连续增长判断；复合增速为近似值（开方无法精确表示）。',
    },
    'decompose': {
        'zh': '拆解',
        'required': {'company': 'company', 'kind': 'enum:dupont|profit|expense_structure|ccc', 'year': 'int'},
        'optional': {'base_year': 'int', 'chain_order': 'chain_order'},
        'produces': 'decompose',
        'description': 'dupont：杜邦三因子连环替代（base_year→year）；profit：净利润变化 = 营收变化贡献 + 净利率变化贡献；expense_structure：各项成本费用占营收比例；ccc：现金转换周期变化 = Δ应收天数 + Δ存货天数 − Δ应付天数（G5-2B）。',
    },
    'screen': {
        'zh': '多条件筛选',
        'required': {'year': 'int', 'conditions': 'conditions'},
        'optional': {'peers': 'peers', 'sort_by': 'sort_by', 'top_n': 'int', 'period_window_days': 'window', 'as_of': 'date'},
        'produces': 'screen',
        'description': '最多 3 个“且”条件；给出名单与每个条件淘汰了谁；并列名次一并保留。period_window_days、as_of 同 cross_section。',
    },
    'group_compare': {
        'zh': '分组比较',
        'required': {'year': 'int', 'group_by': 'group_by', 'outcome': 'outcome'},
        'optional': {'peers': 'peers', 'summary': 'enum:event_rate|mean_diff', 'permutation_seed': 'int', 'n_permutations': 'int'},
        'produces': 'group_compare',
        'description': '按条件分两组，比较 horizon 年后结果指标的事件比例（Fisher 精确检验）或平均变化（置换检验）。分组指标不得使用未来年份。',
    },
    'derive': {
        'zh': '受控表达式衍生指标',
        'required': {'name': 'str', 'expr': 'expr', 'year': 'int'},
        'optional': {'peers': 'peers', 'role': 'enum:group|outcome'},
        'produces': 'derive',
        'description': '表达式语法同 construct_variable（field/lag/yoy/add/sub/div/mean/consecutive_growth/const）；role=group 时禁止未来年份。',
    },
    'company_compare': {
        'zh': '多家公司同口径对比',
        'required': {'companies': 'compare_companies', 'metrics': 'metrics', 'years': 'years'},
        'period_replaces': ('years',),
        'optional': {'period': 'period', 'transform': 'transform', },
        'produces': 'company_compare',
        'description': '2–5 家公司、1–6 个指标、1–10 个年份逐项对比：各家数值与名次、最高与最低之差；'
                       '检查各公司同一财年的期末日期是否错位。数值与主排名只比较所列公司；行业分位带和行业排名另用每家公司的当期行业全体，并分别标明样本口径。',
    },
    'cash_quality': {
        'zh': '利润与现金流对照',
        'required': {'company': 'company', 'start_year': 'int', 'end_year': 'int'},
        'optional': {},
        'produces': 'cash_quality',
        'description': '逐年对照净利润、经营现金流、应收账款与存货变化、营收与利润增速（最多 10 年）；'
                       '标出现金流与利润背离的年份与幅度、利润增速受低基数影响的年份，列出可替代解释与待查资料。银行业不适用。',
    },
    'peer_persistence': {
        'zh': '相对同行优势的持续性',
        'required': {'company': 'company', 'metric': 'metric', 'start_year': 'int', 'end_year': 'int'},
        'optional': {'peers': 'str'},
        'produces': 'peer_persistence',
        'description': '逐年比较目标公司与同行中位数（同行不含目标公司，peers 为行业名称，默认取目标公司 end_year 所在行业）。'
                       '同时给出逐年样本与固定样本（区间内每年都有数据的同一批公司）两种口径，'
                       '把与同行差距的变化拆成公司自身变化、同行整体变化、样本构成变化三部分，三者精确加总。',
    },
    'dupont_gap': {
        'zh': '两家公司 ROE 差异拆解',
        'required': {'company': 'company', 'base_company': 'company', 'year': 'int'},
        'optional': {'chain_order': 'chain_order'},
        'produces': 'dupont_gap',
        'description': '同一年两家公司的 ROE 差异（company − base_company）按杜邦三因子连环替代拆开：'
                       '从 base_company 出发，依次把净利率、总资产周转率、权益乘数换成 company 的值，各步贡献精确加总等于 ROE 差；'
                       '同时给出逆序替代，主导因素随顺序改变时提示。',
    },
    'metric_pair': {
        'zh': '两个指标的同业截面关系',
        'required': {'x_metric': 'metric', 'y_metric': 'metric', 'year': 'int'},
        'optional': {'peers': 'peers', 'target': 'company'},
        'produces': 'metric_pair',
        'description': '同一年同一批公司的两个指标逐家对齐（两个指标都能算的公司才计入），给出两个中位数与四个象限的公司数，'
                       '以及目标公司所在象限。只描述分布，不计算相关系数，也不做因果判断。',
    },
    'threshold_sweep': {
        'zh': '门槛扫描',
        'required': {'year': 'int', 'metric': 'metric', 'op': 'enum:gt|ge|lt|le', 'thresholds': 'thresholds'},
        'optional': {'peers': 'peers', 'current': 'number'},
        'produces': 'threshold_sweep',
        'description': f'同一个筛选条件在一组门槛上（2–{MAX_SWEEP_THRESHOLDS} 个，升序）各有几家通过、是谁；'
                       '门槛单位与筛选条件相同（百分比指标填百分数）。current 为当前使用的门槛，便于标出。',
    },
    'coverage': {
        'zh': '数据覆盖',
        'required': {'metric': 'metric', 'start_year': 'int', 'end_year': 'int'},
        'optional': {'peers': 'peers', 'companies': 'companies', 'sample_mode': 'enum:dynamic|fixed|balanced',
                     'as_of': 'date', 'include_disclosure': 'bool'},
        'produces': 'coverage',
        'description': f'公司 × 年份的指标可得性矩阵：每格是否能算、算不了的原因，以及每年可算的公司数。'
                       'sample_mode 可选 dynamic 逐年、fixed 固定名单、balanced 各年均有效。'
                       f'companies 指定名单（最多 {MAX_COVERAGE_COMPANIES} 家），否则取 peers 或 end_year 的唯一行业；最多 {MAX_TOPIC_SPAN} 年。'
                       'as_of 按当时披露日过滤年度可用性；include_disclosure=true 时逐公司逐年返回披露状态、版本、来源与会计准则。',
    },
    'diff_results': {
        'zh': '两个结果的精确差值',
        'required': {'base': 'ref', 'target': 'ref'},
        'optional': {},
        'produces': 'diff',
        'description': '同类型结果之间逐项相减：series、cross_section、trend、decompose。',
    },
}

# G5-2R0：decompose 的 kind 枚举与说明从分解方法注册表生成（操作目录、参数校验与执行同源）。
from ..decompose_methods import all_methods as _decompose_methods

OP_SPECS['decompose']['required']['kind'] = 'enum:' + '|'.join(m.kind for m in _decompose_methods())
OP_SPECS['decompose']['description'] = '；'.join(f'{m.kind}：{m.description}' for m in _decompose_methods())

_DIFFABLE = {'series', 'cross_section', 'trend', 'decompose'}
# 在多家公司之间比较、排名、筛选或合计的操作（B7-6 币种检查）
_CROSS_COMPANY_OPS = {'cross_section', 'screen', 'group_compare', 'derive', 'company_compare', 'metric_pair',
                      'threshold_sweep', 'peer_persistence', 'peer_set'}
_GROUP_BY_KEYS = {'metric', 'op', 'threshold'}
_OUTCOME_KEYS = {'metric', 'horizon', 'event'}


def _period_contract_doc() -> dict[str, Any]:
    from ..periods import PERIOD_CONTRACT, PERIOD_ERRORS, MAX_PERIOD_POINTS
    return {
        'version': PERIOD_CONTRACT,
        'ops': [k for k, v in OP_SPECS.items() if v.get('period_replaces')],
        'usage': ('给出 period 时不再给年份参数（period 取代 years / year / start_year+end_year）。'
                  'period = {frequency: annual|quarter, basis, range, alignment, as_of}。'
                  'frequency=annual 时 basis 只能是 reported；quarter 时流量取 single（单季，默认）、ytd（年初至今）或 ttm（滚动四季），'
                  '资产负债等余额只能取 reported（季末）。'
                  f'range = {{type: latest, count: N}}（共同报告日历上最近 N 期，最多 {MAX_PERIOD_POINTS}）| '
                  '{type: span, start: "2024Q1", end: "2025Q4"} | {type: list, periods: ["2025Q2"]}；年度写 "2025"。'
                  'alignment 默认 fiscal（财季），calendar 按自然季度对齐。as_of（YYYY-MM-DD）只用截至当日已披露的数据。'
                  'transform = {type: level|difference|growth_rate, comparison: previous|yoy|base_period, base}；'
                  'growth_rate 是百分比增速，difference 是差额（比率指标为百分点）；比率指标不能算增长率。'
                  'cross_section 只能取一个期间；trend 至少两个期间。'),
        'example': {'op': 'company_compare', 'args': {
            'companies': ['TSLA', 'F'], 'metrics': ['revenue'],
            'period': {'frequency': 'quarter', 'basis': 'single', 'range': {'type': 'latest', 'count': 8}},
            'transform': {'type': 'growth_rate', 'comparison': 'yoy'}}},
        'errors': PERIOD_ERRORS,
    }


# B-42：带内部结构的参数怎么写。操作目录只给类型名，模型猜不出字段名；每条示例都由测试实际校验
ARG_SHAPES: dict[str, dict[str, Any]] = {
    'group_by': {'example': {'metric': 'net_margin', 'op': 'gt', 'threshold': 20},
                 'rule': '三个字段都要有，不能多写。op 只能是 gt/ge/lt/le；threshold 是数值，百分比指标的 20% 写 20'},
    'outcome': {'example': {'metric': 'net_margin', 'horizon': 1, 'event': 'increase'},
                'rule': '三个字段都要有，不能多写。horizon 为 0–3，次年写 1；event 只能是 increase、decrease、change_magnitude'},
    'conditions': {'example': [{'metric': 'gross_margin_pct', 'op': 'gt', 'threshold': 60}, {'metric': 'roe', 'op': 'ge', 'threshold': 15}],
                   'rule': '1–3 个条件，全部同时满足；每个条件的写法与 group_by 相同'},
    'sort_by': {'example': {'metric': 'roe', 'order': 'desc'}, 'rule': 'order 只能是 asc 或 desc'},
    'size_near': {'example': {'company': '公司代码', 'metric': 'revenue', 'k': 5}, 'rule': 'metric 只能是 revenue 或 assets；k 为 1–50'},
    'expr': {'example': {'op': 'div', 'left': {'op': 'field', 'field': 'inventory'}, 'right': {'op': 'field', 'field': 'assets'}, 'scale': 100},
             'rule': '每一层都是带 op 的对象，字段写成 {op: field, field: 字段名, lag: 0}。add/sub/div 用 left、right；'
                     'lag（另加 k）和 yoy 用 arg；mean 用 args 数组。已有指标直接用 metric，不要用 derive 重算'},
    'thresholds': {'example': [10, 20, 30], 'rule': '升序、不重复的数值'},
    'companies': {'example': ['公司代码'], 'rule': '只用 context.companies 中的 code，不写公司名称'},
    'metrics': {'example': ['roe', 'net_margin'], 'rule': '1–6 个 metric_id'},
    'years': {'example': [2022, 2023, 2024], 'rule': '升序、不重复的整数年份'},
    'peers': {'example': {'ref': 'R1'}, 'rule': '引用前面的 peer_set 结果，或直接写行业名称'},
    'ref': {'example': {'ref': 'R2'}, 'rule': '引用前面步骤的结果编号'},
}
ARG_SHAPES['compare_companies'] = ARG_SHAPES['companies']

_SIGNATURE_CACHE: dict[str, list[str]] = {}


def op_signatures() -> list[str]:
    """G5-1 E1：紧凑操作签名。操作名、用途、必填/可选参数与类型（含合法枚举与引用类型），
    删长例子与重复描述。按 OPS_VERSION 缓存静态签名；动态权限仍由 validate_program 逐次判断。
    仅用于 compact_review 提示策略；full 策略继续发送完整 op_catalog。
    """
    if OPS_VERSION not in _SIGNATURE_CACHE:
        out = []
        for name, spec in OP_SPECS.items():
            if spec.get('legacy'):
                continue
            req = ','.join(f'{k}:{v}' for k, v in (spec.get('required') or {}).items())
            opt = ','.join(f'{k}:{v}' for k, v in (spec.get('optional') or {}).items())
            line = f"{name}（{spec['zh']}）"
            if req:
                line += f' 必填[{req}]'
            if opt:
                line += f' 可选[{opt}]'
            if spec.get('produces'):
                line += f" 产出 {spec['produces']}"
            out.append(line)
        _SIGNATURE_CACHE[OPS_VERSION] = out
    return list(_SIGNATURE_CACHE[OPS_VERSION])


def op_catalog() -> dict[str, Any]:
    """供模型与界面使用的操作说明（不含实现细节）。"""
    return {
        'version': OPS_VERSION,
        'max_steps': MAX_STEPS,
        'ops': {
            k: {
                'zh': v['zh'],
                'required': v['required'],
                'optional': v['optional'],
                'description': v['description'],
            }
            for k, v in OP_SPECS.items() if not v.get('legacy')
        },
        'period_contract': _period_contract_doc(),
        'ref_syntax': {'ref': 'R1'},
        'signals': {
            'single_point': '只有一个时间点，无法判断趋势',
            'insufficient_periods': '截止日或所选范围内可用期间不足，不计算变化与趋势',
            'small_sample': f'有效样本少于 {SMALL_SAMPLE_N} 家',
            'high_missing': '缺失比例超过 30%',
            'outlier_target': f'目标公司处于前后 {OUTLIER_PCT}% 的极端位置',
            'target_missing': '目标公司该指标无法计算',
            'inconclusive': '组间差异未得到检验支持',
            'empty_result': '没有公司满足条件',
            'sign_change': '期初值非正，变化率没有意义',
            'fiscal_misaligned': '比较对象的财年期末日期相差超过 92 天',
            'low_base': '上年利润非正或很小，利润增速被低基数放大',
            'sample_changed': '逐年同行样本的构成发生变化',
            'standard_switch': '所取期间内会计准则有切换，前后口径可能不一致',
            'mixed_standards': '比较对象采用不同会计准则',
        },
    }


# ---------------------------------------------------------------- 校验

class _Validator:
    def __init__(self, panel: Panel, template: str, *, check_data: bool = True, allow_legacy: bool = False,
                 version: str = OPS_VERSION):
        self.panel = panel
        self.check_data = check_data
        self.allow_legacy = allow_legacy
        self.version = version
        self.template = _sem.normalize_template(template)
        self.years = set(panel.years)
        self.errors: list[dict[str, Any]] = []
        self.step_id = ''
        self.produced: dict[str, str] = {}
        self.step_args: dict[str, tuple[str, dict]] = {}  # 结果编号 → (操作, 参数)，供引用结果的口径与币种检查

    def err(self, code: str, message: str, **extra: Any) -> None:
        self.errors.append({'step': self.step_id or None, 'code': code, 'message': message, **extra})

    def metric(self, v: Any, key: str) -> str | None:
        if not isinstance(v, str) or canonical_metric_id(v) not in INDICATOR_DICTIONARY:
            self.err('unknown_metric', f'{key} 不是已登记的指标：{v!r}')
            return None
        adm = K.metric_admissible(v, self.template, has_data=self.panel.field_has_data if self.check_data else None)
        if adm['code'] == 'not_applicable':
            self.err('not_applicable', adm['message'], metric=adm['metric_id'], alternatives=adm['alternatives'])
            return None
        if adm['code'] == 'missing_data':
            self.err('missing_data', f'{key}：{adm["message"]}', metric=adm['metric_id'], alternatives=adm['alternatives'],
                     missing_fields=adm['missing_fields'])
            return None
        return adm['metric_id']

    def company(self, v: Any, key: str) -> None:
        if not isinstance(v, str) or not self.panel.has_company(v):
            self.err('unknown_company', f'{key} 不在当前数据集中：{v!r}')

    def year(self, v: Any, key: str) -> None:
        if type(v) is not int:
            self.err('bad_type', f'{key} 必须为整数年份')
        elif v not in self.years:
            self.err('year_out_of_range', f'{key}={v} 不在数据集年份 {min(self.years)}–{max(self.years)} 内')

    def ref(self, v: Any, key: str, kinds: set[str] | None = None) -> str | None:
        if not (isinstance(v, dict) and set(v) == {'ref'} and isinstance(v['ref'], str)):
            self.err('bad_ref', f'{key} 必须写成 {{"ref": "Rk"}}')
            return None
        rid = v['ref']
        if rid not in self.produced:
            self.err('ref_missing', f'{key} 引用了不存在或尚未计算的结果 {rid}')
            return None
        if kinds and self.produced[rid] not in kinds:
            self.err('ref_type', f'{key} 引用的 {rid} 是 {self.produced[rid]} 结果，这里需要 {"/".join(sorted(kinds))}')
            return None
        return rid

    def peers(self, v: Any, key: str) -> None:
        if isinstance(v, dict):
            self.ref(v, key, {'peers'})
        elif isinstance(v, str):
            if v not in self.panel.industries():
                self.err('unknown_industry', f'{key} 行业不存在：{v!r}')
        else:
            self.err('bad_type', f'{key} 必须为行业名称或 {{"ref": "Rk"}}（peer_set 结果）')

    def check_type(self, typ: str, v: Any, key: str, args: dict) -> None:
        if typ == 'int':
            if key.endswith('year'):
                self.year(v, key)
            elif type(v) is not int or v <= 0:
                self.err('bad_type', f'{key} 必须为正整数')
            elif key == 'top_n' and v > 100:
                self.err('bad_value', 'top_n 不能超过 100')
            elif key == 'n_permutations' and not 500 <= v <= 10000:
                self.err('bad_value', 'n_permutations 必须为 500–10000')
        elif typ == 'str':
            if not isinstance(v, str) or not v.strip():
                self.err('bad_type', f'{key} 必须为非空字符串')
            elif key in ('industry', 'peers') and v not in self.panel.industries():
                self.err('unknown_industry', f'行业不存在：{v!r}')
        elif typ == 'metric':
            self.metric(v, key)
        elif typ == 'metrics':
            if not isinstance(v, list) or not v or len(v) > 6:
                self.err('bad_type', f'{key} 必须为 1–6 个指标的数组')
            else:
                for i, m in enumerate(v):
                    self.metric(m, f'{key}[{i}]')
        elif typ == 'company':
            self.company(v, key)
        elif typ == 'companies':
            if not isinstance(v, list) or not v or len(v) > 200:
                self.err('bad_type', f'{key} 必须为非空公司代码数组')
            else:
                for i, c in enumerate(v):
                    self.company(c, f'{key}[{i}]')
        elif typ == 'compare_companies':
            if not isinstance(v, list) or not 2 <= len(v) <= MAX_COMPARE_COMPANIES or len(set(map(str, v))) != len(v):
                self.err('bad_type', f'{key} 必须为 2–{MAX_COMPARE_COMPANIES} 家不重复的公司代码')
            else:
                for i, c in enumerate(v):
                    self.company(c, f'{key}[{i}]')
        elif typ == 'years':
            if (not isinstance(v, list) or not v or len(v) > 20
                    or any(type(y) is not int for y in v)):
                self.err('bad_type', f'{key} 必须为升序不重复的年份整数数组')
            elif v != sorted(set(v)):
                self.err('bad_type', f'{key} 必须为升序不重复的年份数组')
            else:
                for y in v:
                    self.year(y, key)
        elif typ == 'order':
            if v not in ('asc', 'desc'):
                self.err('bad_value', f'{key} 只能是 asc 或 desc')
        elif typ == 'peers':
            self.peers(v, key)
        elif typ == 'ref':
            self.ref(v, key, _DIFFABLE)
        elif typ.startswith('enum:'):
            if v not in typ[5:].split('|'):
                self.err('bad_value', f'{key} 只能是 {typ[5:].replace("|", "、")}')
        elif typ == 'size_near':
            if not isinstance(v, dict) or set(v) - {'company', 'metric', 'k'} or 'company' not in v:
                self.err('bad_type', 'size_near 需要 {company, metric(revenue|assets), k}')
            else:
                self.company(v['company'], 'size_near.company')
                if v.get('metric', 'revenue') not in ('revenue', 'assets'):
                    self.err('bad_value', 'size_near.metric 只能是 revenue 或 assets')
                k = v.get('k', 5)
                if type(k) is not int or not 1 <= k <= 50:
                    self.err('bad_value', 'size_near.k 必须为 1–50 的整数')
        elif typ == 'conditions':
            if not isinstance(v, list) or not 1 <= len(v) <= 3:
                self.err('bad_type', 'conditions 必须为 1–3 个条件（仅支持“且”）')
            else:
                for i, c in enumerate(v):
                    if not isinstance(c, dict) or set(c) != {'metric', 'op', 'threshold'}:
                        self.err('bad_type', f'conditions[{i}] 必须恰好包含 metric、op、threshold')
                        continue
                    self.metric(c['metric'], f'conditions[{i}].metric')
                    if c['op'] not in _OPS_CMP:
                        self.err('bad_value', f'conditions[{i}].op 只能是 gt/ge/lt/le')
                    if type(c['threshold']) not in (int, float) or not math.isfinite(c['threshold']):
                        self.err('bad_type', f'conditions[{i}].threshold 必须为有限数值')
        elif typ == 'sort_by':
            if not isinstance(v, dict) or set(v) - {'metric', 'order'} or 'metric' not in v:
                self.err('bad_type', 'sort_by 需要 {metric, order}')
            else:
                self.metric(v['metric'], 'sort_by.metric')
                if 'order' in v and v['order'] not in ('asc', 'desc'):
                    self.err('bad_value', 'sort_by.order 只能是 asc 或 desc')
        elif typ == 'group_by':
            if not isinstance(v, dict) or set(v) != _GROUP_BY_KEYS:
                self.err('bad_type', 'group_by 必须恰好包含 metric、op、threshold')
            else:
                self.metric(v['metric'], 'group_by.metric')
                if v['op'] not in _OPS_CMP:
                    self.err('bad_value', 'group_by.op 只能是 gt/ge/lt/le')
                if type(v['threshold']) not in (int, float) or not math.isfinite(v['threshold']):
                    self.err('bad_type', 'group_by.threshold 必须为有限数值')
        elif typ == 'outcome':
            if not isinstance(v, dict) or set(v) != _OUTCOME_KEYS:
                self.err('bad_type', 'outcome 必须恰好包含 metric、horizon、event')
            else:
                self.metric(v['metric'], 'outcome.metric')
                if type(v['horizon']) is not int or not 0 <= v['horizon'] <= 3:
                    self.err('bad_value', 'outcome.horizon 必须为 0–3 的整数')
                if v['event'] not in ('decrease', 'increase', 'change_magnitude'):
                    self.err('bad_value', 'outcome.event 只能是 decrease、increase、change_magnitude')
        elif typ == 'chain_order':
            if not isinstance(v, list) or sorted(v) != sorted(DEFAULT_DUPONT_CHAIN_ORDER):
                self.err('bad_value', f'chain_order 必须是 {list(DEFAULT_DUPONT_CHAIN_ORDER)} 的一个排列')
        elif typ == 'window':
            if type(v) is not int or not 1 <= v <= 400:
                self.err('bad_value', f'{key} 必须为 1–400 的整数（天）')
        elif typ == 'bool':
            if type(v) is not bool:
                self.err('bad_type', f'{key} 必须为 true 或 false')
        elif typ == 'date':
            import re as _re
            if not isinstance(v, str) or not _re.fullmatch(r'\d{4}-\d{2}-\d{2}', v):
                self.err('bad_value', f'{key} 必须为 YYYY-MM-DD 格式的日期')
        elif typ == 'number':
            if type(v) not in (int, float) or not math.isfinite(v):
                self.err('bad_type', f'{key} 必须为有限数值')
        elif typ == 'thresholds':
            if (not isinstance(v, list) or not 2 <= len(v) <= MAX_SWEEP_THRESHOLDS
                    or not all(type(x) in (int, float) and math.isfinite(x) for x in v)):
                self.err('bad_type', f'{key} 必须为 2–{MAX_SWEEP_THRESHOLDS} 个有限数值')
            elif [Fraction(str(x)) for x in v] != sorted({Fraction(str(x)) for x in v}):
                self.err('bad_value', f'{key} 必须升序且不重复')
        elif typ in ('period', 'transform'):
            pass  # 依赖指标类型，在 cross_checks 里统一校验
        elif typ == 'expr':
            if not isinstance(v, dict):
                self.err('bad_type', 'expr 必须为表达式对象')
        else:  # pragma: no cover
            self.err('internal', f'未知参数类型 {typ}')

    def step(self, idx: int, step: Any) -> None:
        if not isinstance(step, dict) or set(step) - {'id', 'op', 'args', 'reason'}:
            self.step_id = f'第 {idx + 1} 步'
            self.err('bad_step', '每步只能包含 id、op、args、reason')
            return
        sid = step.get('id')
        self.step_id = sid if isinstance(sid, str) else f'第 {idx + 1} 步'
        if sid != f'R{idx + 1}':
            self.err('bad_id', f'步骤编号必须依次为 R1、R2……，这里应为 R{idx + 1}')
        op = step.get('op')
        if op not in OP_SPECS:
            self.err('unknown_op', f'未知操作 {op!r}，可用：{"、".join(OP_SPECS)}')
            return
        args = step.get('args')
        if not isinstance(args, dict):
            self.err('bad_args', 'args 必须为对象')
            return
        spec = OP_SPECS[op]
        if spec.get('legacy') and not self.allow_legacy:  # G3-7：旧操作只能复算，不再写入新结果
            self.err('legacy_op', f'{op} 是旧版操作，只用于复算旧研究；请改用 series / company_compare 的 period 参数')
            return
        replaced = (spec.get('period_replaces') or ()) if 'period' in args else ()
        if replaced and any(k in args for k in replaced):
            self.err('period_conflict', f'{op} 给了 period，就不要再给 {"、".join(k for k in replaced if k in args)}')
        if 'transform' in args and 'period' not in args:
            self.err('bad_transform', f'{op} 使用 transform 时必须同时给出 period')
        missing = [k for k in spec['required'] if k not in args and k not in replaced]
        unknown = sorted(set(args) - set(spec['required']) - set(spec['optional']))
        if missing:
            self.err('missing_arg', f'{op} 缺少参数：{"、".join(missing)}')
        if unknown:
            self.err('unknown_arg', f'{op} 不接受参数：{"、".join(unknown)}')
        before = len(self.errors)
        for k, typ in {**spec['required'], **spec['optional']}.items():
            if k in args and k not in replaced:
                self.check_type(typ, args[k], k, args)
        if len(self.errors) == before:
            self.cross_checks(op, args)
        if len(self.errors) == before:
            self.currency_checks(op, args)
        if isinstance(sid, str):
            self.produced[sid] = spec['produces']
            self.step_args[sid] = (op, args)

    def ref_codes(self, rid: str) -> list[str] | None:
        """引用的 peer_set 在校验时可确定的成员（size_near 要看数据，返回 None 表示按全部公司算）。"""
        op, args = self.step_args.get(rid, (None, {}))
        return scope_codes(self.panel, op, args, self.ref_codes) if op == 'peer_set' else None

    def period_checks(self, op: str, args: dict) -> None:
        from ..periods import PeriodError, normalize_period, normalize_transform, parse_key
        from ..period_values import metric_kind
        mids = [args['metric']] if 'metric' in args else list(args.get('metrics') or [])
        try:
            freq = (args['period'] or {}).get('frequency') if isinstance(args['period'], dict) else None
            kinds = {metric_kind(m, freq) for m in mids} if freq in ('annual', 'quarter') else {'flow'}
            period = normalize_period(args['period'], kinds=kinds)
            for m in mids:
                normalize_transform(args.get('transform'), period=period, unit=get_metric(m)['unit'])
            if period['frequency'] == 'quarter' and not self.panel.quarter_data:
                raise PeriodError('no_quarter_data', '当前快照没有季度数据，只能按年度查询', 'period.frequency', ['annual'])
            rng = period['range']
            n = {'latest': rng.get('count'), 'list': len(rng.get('periods') or [])}.get(rng['type'])
            if rng['type'] == 'span':
                a, b = (parse_key(rng[k], period['frequency']) for k in ('start', 'end'))
                n = (a[0] * 4 + (a[1] or 0) != b[0] * 4 + (b[1] or 0)) + 1
            if op == 'cross_section' and n != 1:
                raise PeriodError('single_period_only', 'cross_section 只能取一个期间（如 latest 1 或 list 中一期）', 'period.range')
            if op == 'trend' and n == 1:
                raise PeriodError('bad_range', 'trend 至少需要两个期间', 'period.range')
        except PeriodError as exc:
            self.err(exc.code, exc.message, path=exc.path, **({'options': exc.options} if exc.options else {}))

    def currency_checks(self, op: str, args: dict) -> None:
        """B7-6：跨市场样本不做汇率换算。多家公司之间比较、排名、筛选或合计金额时，所涉公司须同一币种；
        比率、增速（transform=growth_rate）不受限。单公司的金额走势不受限。"""
        cur = self.panel.currencies
        if not cur or op not in _CROSS_COMPANY_OPS:
            return
        if op == 'derive':
            self.err('mixed_currency', '跨币种样本不支持自定义表达式：金额不能跨币种运算，请改用已登记的比率或增速指标')
            return
        if ((args.get('transform') or {}).get('type') == 'growth_rate'):
            return
        mids = [args.get(k) for k in ('metric', 'x_metric', 'y_metric')] + list(args.get('metrics') or [])
        mids += [c.get('metric') for c in args.get('conditions') or [] if isinstance(c, dict)]
        mids += [x.get('metric') for k in ('sort_by', 'outcome', 'group_by', 'size_near') if isinstance(x := args.get(k), dict)]
        if op == 'peer_set' and isinstance(args.get('size_near'), dict) and not args['size_near'].get('metric'):
            mids.append('revenue')  # 规模相近默认按营收
        amounts = []
        for m in mids:
            if isinstance(m, str):
                try:
                    if get_metric(canonical_metric_id(m))['unit'] == '元':
                        amounts.append(get_metric(canonical_metric_id(m))['zh_name'])
                except KeyError:
                    pass
        if not amounts:
            return
        codes = scope_codes(self.panel, op, args, self.ref_codes)
        kinds = sorted({cur.get(c, '?') for c in (codes or cur)})
        if len(kinds) > 1:
            from ..fin_values import money_conflict_message
            self.err('mixed_currency', money_conflict_message(amounts, kinds), currencies=kinds)

    def diff_checks(self, args: dict) -> None:
        """diff_results 两侧须是同一种量：同一操作、同一指标（因而同一单位）、同一期间口径与变换、同一参照范围、同一币种。"""
        rb, rt = args['base']['ref'], args['target']['ref']
        (ob, ab), (ot, at) = self.step_args[rb], self.step_args[rt]
        if ob != ot:
            self.err('ref_type', f'只能比较同类型结果：{rb} 是 {ob}，{rt} 是 {ot}')
            return
        mb, mt = _diff_metrics(ob, ab), _diff_metrics(ot, at)
        if ob == 'series':
            common = [m for m in mb if m in mt]
            if not common:
                self.err('diff_mismatch', f'{rb} 与 {rt} 没有相同的指标，不能相减')
                return
            mb = mt = common
        elif mb != mt:
            names = [get_metric(m[0])['zh_name'] if m else '—' for m in (mb, mt)]
            units = {get_metric(m[0])['unit'] if m else '' for m in (mb, mt)}
            kind = '金额与比例' if units >= {'元', '%'} else '不同指标'
            self.err('diff_mismatch', f'{rb} 是{names[0]}，{rt} 是{names[1]}：{kind}不能相减，'
                                      '各自的行业排名也不能当作排名变化。请对同一指标分别取两个年份或两个期间再求差')
            return
        cb, ct = _diff_basis(ab, mb), _diff_basis(at, mt)
        if cb != ct:
            self.err('diff_mismatch', f'{rb} 与 {rt} 的期间口径不同（{_basis_zh(cb)} 与 {_basis_zh(ct)}），'
                                      '不能直接相减；请用同一口径（如都取单季或都取累计）分别计算再求差')
            return
        if ob == 'cross_section' and _canon(ab.get('peers')) != _canon(at.get('peers')):
            sb, st = (scope_codes(self.panel, ob, x, self.ref_codes) for x in (ab, at))
            if sb is None or st is None or sorted(sb) != sorted(st):
                self.err('diff_mismatch', f'{rb} 与 {rt} 的同业范围不同，分位、中位数和排名不可相减；请用同一个同业名单')
                return
        cur = self.panel.currencies
        if ob == 'decompose' and self.version == OPS_VERSION:
            from ..decompose_methods import get_method
            method = get_method(ab.get('kind'))
            amount_names = [method.zh_name] if method.unit == '元' else []
        else:
            amounts = [m for m in mb if get_metric(m)['unit'] == '元']
            amount_names = [get_metric(canonical_metric_id(m))['zh_name'] for m in amounts]
        if (ab.get('transform') or {}).get('type') == 'growth_rate':
            amount_names = []  # 增速是比率，可跨币种比较
        if cur and amount_names:
            kinds = sorted({cur.get(c, '?') for x in (ab, at) for c in (scope_codes(self.panel, ob, x, self.ref_codes) or cur)})
            if len(kinds) > 1:
                from ..fin_values import money_conflict_message
                self.err('mixed_currency', f'{rb} 与 {rt}：' + money_conflict_message(
                    amount_names, kinds, what='相减'), currencies=kinds)

    def cross_checks(self, op: str, args: dict) -> None:
        if op == 'diff_results':
            self.diff_checks(args)
            return
        if 'period' in args and OP_SPECS[op].get('period_replaces'):
            self.period_checks(op, args)
            if op == 'cross_section' and ({'as_of', 'period_window_days'} & set(args)):
                self.err('period_conflict', 'cross_section 给了 period 时，截止日写在 period.as_of，不再用 as_of / period_window_days')
            if op == 'cross_section' and 'peers' not in args and len(self.panel.industries()) != 1:
                self.err('missing_arg', 'cross_section 需要 peers（行业名称或 peer_set 结果）：样本有多个行业')
            return
        if op == 'quarter_series':
            from ..compat.quarter_series import check
            if bad := check(self.panel, args):
                self.err('bad_args', bad)
        if op in ('cross_section', 'screen', 'group_compare', 'derive', 'metric_pair', 'threshold_sweep') and 'peers' not in args:
            if len(self.panel.industries(args['year'])) != 1:
                self.err('missing_arg', f'{op} 需要 peers（行业名称或 peer_set 结果）：该年有多个行业')
        if op == 'peer_set':
            modes = [k for k in ('industry', 'codes', 'size_near') if k in args]
            if len(modes) > 1:
                self.err('bad_args', 'peer_set 只能在 industry、codes、size_near 中选一种')
            if not modes and len(self.panel.industries(args['year'])) != 1:
                self.err('missing_arg', 'peer_set 需要指定 industry：该年有多个行业')
        if op == 'dupont_gap':
            if args['company'] == args['base_company']:
                self.err('bad_value', 'dupont_gap 的 company 与 base_company 必须是两家不同的公司')
            if self.template in ('bank', 'insurance'):
                adm = K.metric_admissible('dupont_roe', self.template)
                if adm['code'] == 'not_applicable':
                    self.err('not_applicable', adm['message'])
        if op == 'metric_pair' and canonical_metric_id(args['x_metric']) == canonical_metric_id(args['y_metric']):
            self.err('bad_value', 'metric_pair 的两个指标必须不同')
        if op == 'coverage':
            if args['start_year'] > args['end_year']:
                self.err('bad_value', 'coverage 的 start_year 不能晚于 end_year')
            elif args['end_year'] - args['start_year'] + 1 > MAX_TOPIC_SPAN:
                self.err('bad_value', f'coverage 最多覆盖 {MAX_TOPIC_SPAN} 年')
            if 'peers' in args and 'companies' in args:
                self.err('bad_args', 'coverage 只能在 peers 与 companies 中选一种')
            elif 'companies' in args and len(args['companies']) > MAX_COVERAGE_COMPANIES:
                self.err('bad_value', f'coverage 最多 {MAX_COVERAGE_COMPANIES} 家公司')
            elif 'peers' not in args and 'companies' not in args and len(self.panel.industries(args['end_year'])) != 1:
                self.err('missing_arg', 'coverage 需要 peers 或 companies：该年有多个行业')
        if op == 'trend' and args['start_year'] >= args['end_year']:
            self.err('bad_value', 'trend 的 start_year 必须早于 end_year')
        if op == 'company_compare' and len(args['years']) > MAX_TOPIC_SPAN:
            self.err('bad_value', f'company_compare 最多 {MAX_TOPIC_SPAN} 个年份')
        if op == 'cash_quality':
            if args['start_year'] > args['end_year']:
                self.err('bad_value', 'cash_quality 的 start_year 不能晚于 end_year')
            elif args['end_year'] - args['start_year'] + 1 > MAX_TOPIC_SPAN:
                self.err('bad_value', f'cash_quality 最多覆盖 {MAX_TOPIC_SPAN} 年')
            if self.template == 'bank':
                self.err('not_applicable', '银行的经营现金流主要随存贷款变动，不适合用来检验利润含金量')
        if op == 'peer_persistence':
            if args['start_year'] >= args['end_year']:
                self.err('bad_value', 'peer_persistence 的 start_year 必须早于 end_year')
            elif args['end_year'] - args['start_year'] + 1 > MAX_TOPIC_SPAN:
                self.err('bad_value', f'peer_persistence 最多覆盖 {MAX_TOPIC_SPAN} 年')
            if 'peers' not in args and not self.panel.industry(args['company'], args['end_year']):
                self.err('missing_arg', f'目标公司 {args["end_year"]} 年没有行业归属，peer_persistence 需要指定 peers（行业名称）')
        if op == 'decompose':
            # G5-2R2：参数校验由注册表驱动（uses_base_year），新增方法不再需要改这里。
            from ..decompose_methods import get_method
            try:
                method = get_method(args.get('kind'))
            except ValueError as exc:
                self.err('bad_value', str(exc))
                method = None
            if method is not None:
                by = args.get('base_year')
                if method.uses_base_year:
                    by = by if by is not None else args['year'] - 1
                    if by >= args['year']:
                        self.err('bad_value', 'base_year 必须早于 year')
                    elif by not in self.years:
                        self.err('year_out_of_range', f'base_year={by} 不在数据集年份内')
                elif 'base_year' in args:
                    self.err('unknown_arg', f'{method.kind} 不需要 base_year')
            if 'chain_order' in args and args['kind'] != 'dupont':
                self.err('unknown_arg', '只有 dupont 拆解接受 chain_order')
        if op == 'group_compare':
            out = args['outcome']
            if out['event'] == 'change_magnitude' and args.get('summary', 'event_rate') != 'mean_diff':
                self.err('bad_args', 'event=change_magnitude 需要 summary=mean_diff')
            if args['year'] + out['horizon'] not in self.years:
                self.err('year_out_of_range', f'结果年份 {args["year"] + out["horizon"]} 不在数据集内')
            gm = canonical_metric_id(args['group_by']['metric'])
            if min(get_metric(gm).get('window_offsets') or [0]) < -10:  # pragma: no cover
                self.err('bad_value', '分组指标窗口异常')
        if self.check_data:
            try:
                self.data_window_checks(op, args)
            except (KeyError, TypeError):  # 参数缺失或类型错误已由前面的检查报告
                pass
        if op == 'derive':
            from ..tools import MAX_EXPR_DEPTH, ToolRunner, _ExprError

            class _E:
                _analyze_expr_ast = ToolRunner._analyze_expr_ast

            try:
                _, _, max_off = _E()._analyze_expr_ast(args['expr'], depth=1, max_depth=MAX_EXPR_DEPTH, active_ids=set(), shift=0)
            except _ExprError as exc:
                self.err('bad_expr', exc.message)
                return
            except (ValueError, TypeError, KeyError) as exc:
                self.err('bad_expr', f'表达式不合法：{exc}')
                return
            if args.get('role', 'group') == 'group' and max_off > 0:
                self.err('lookahead', f'分组变量禁止使用未来年份（+{max_off}）')


    def data_window_checks(self, op: str, args: dict) -> None:
        """v4：单一年份的截面类操作，指标所需的窗口年份须都在样本内；杜邦拆解所需字段须有数据。
        与快速回答的任务校验一致（多年序列允许个别年份缺失，不在此检查）。"""
        pairs: list[tuple[str, int, int]] = []  # (指标, 年份, 前瞻年数)
        if op == 'cross_section':
            pairs.append((args['metric'], args['year'], 0))
        elif op == 'screen':
            ms = [c['metric'] for c in args['conditions']] + ([args['sort_by']['metric']] if args.get('sort_by') else [])
            pairs += [(m, args['year'], 0) for m in ms]
        elif op == 'metric_pair':
            pairs += [(args['x_metric'], args['year'], 0), (args['y_metric'], args['year'], 0)]
        elif op == 'threshold_sweep':
            pairs.append((args['metric'], args['year'], 0))
        elif op == 'group_compare':
            pairs += [(args['group_by']['metric'], args['year'], 0),
                      (args['outcome']['metric'], args['year'], args['outcome']['horizon'])]
        if op == 'series' and isinstance(args.get('metrics'), list) and isinstance(args.get('years'), list) and args['years']:
            for m in args['metrics']:
                if (isinstance(m, str) and canonical_metric_id(m) in INDICATOR_DICTIONARY
                        and all(type(y) is int for y in args['years'])
                        and all(K.missing_window_years(m, y, self.years) for y in args['years'])):
                    mid = canonical_metric_id(m)
                    self.err('missing_data', f'所选年份都缺少计算{get_metric(mid)["zh_name"]}所需的往年数据', metric=mid)
        for m, y, h in pairs:
            if not isinstance(m, str) or canonical_metric_id(m) not in INDICATOR_DICTIONARY:
                continue
            miss = K.missing_window_years(m, y, self.years, horizon=h)
            if miss:
                self.err('missing_data', f'计算 {y} 年{get_metric(canonical_metric_id(m))["zh_name"]}需要 '
                                         f'{"、".join(map(str, miss))} 年数据，样本中没有', metric=canonical_metric_id(m),
                         missing_years=miss)
        if op == 'dupont_gap':
            adm = K.metric_admissible('dupont_roe', self.template, has_data=self.panel.field_has_data)
            if adm['code'] == 'missing_data':
                self.err('missing_data', '杜邦差异拆解：' + adm['message'], missing_fields=adm['missing_fields'])
            miss = sorted({args['year'] - 1, args['year']} - self.years)
            if miss:
                self.err('missing_data', f'杜邦拆解要用平均资产与平均权益，需要 {"、".join(map(str, miss))} 年数据，样本中没有',
                         missing_years=miss)
        if op == 'decompose' and args['kind'] == 'dupont':
            adm = K.metric_admissible('dupont_roe', self.template, has_data=self.panel.field_has_data)
            if adm['code'] == 'missing_data':
                self.err('missing_data', '杜邦拆解：' + adm['message'], missing_fields=adm['missing_fields'])
            by = args.get('base_year', args['year'] - 1)
            miss = sorted({by - 1, by, args['year'] - 1, args['year']} - self.years)
            if miss and by < args['year']:
                self.err('missing_data', f'杜邦拆解要用平均资产与平均权益，需要 {"、".join(map(str, miss))} 年数据，样本中没有',
                         missing_years=miss)


def size_near_codes(panel: Panel, year: int, sn: dict) -> list[str]:
    """规模相近的同业：锚定公司所在行业里，指定字段（默认营收）最接近的 k 家，加上锚定公司本身。"""
    field, k, anchor = sn.get('metric', 'revenue'), sn.get('k', 5), sn['company']
    ind = panel.industry(anchor, year)
    pool = panel.members(year, ind) if ind else []
    av = panel.raw(anchor, field, year)
    if av is None:
        return []
    cand = [(abs(panel.raw(c, field, year) - av), c) for c in pool
            if c != anchor and panel.raw(c, field, year) is not None]
    return sorted([anchor] + [c for _, c in sorted(cand)[:k]])


def scope_codes(panel: Panel, op: str | None, args: dict, ref_codes=None) -> list[str] | None:
    """一步操作实际所涉的公司（G3-1：先按执行时的规则解析引用与成员，再判断可比性）。

    与执行一致：未给同业时取基准年第一个行业，size_near 按数据算出名单。无法确定时返回 None。
    ref_codes(rid) 解析引用的 peer_set。"""
    if not isinstance(args, dict):
        return None
    year = args.get('year') if type(args.get('year')) is int else (max(panel.years) if panel.years else None)
    if year is None:
        return None
    if op == 'peer_set':
        if isinstance(args.get('codes'), list):
            return [c for c in args['codes'] if isinstance(c, str)]
        if isinstance(args.get('size_near'), dict) and isinstance(args['size_near'].get('company'), str):
            try:
                return size_near_codes(panel, year, args['size_near'])
            except (KeyError, TypeError):
                return None
        if isinstance(args.get('industry'), str):
            return panel.members(year, args['industry'])
        inds = panel.industries(year)
        return panel.members(year, inds[0]) if inds else None
    if op == 'diff_results':
        return None
    own = [args.get(k) for k in ('company', 'base_company', 'target')] + list(args.get('companies') or [])
    own = [c for c in own if isinstance(c, str)]
    peers = args.get('peers')
    group: list[str] | None = []
    if isinstance(peers, dict):
        if isinstance(peers.get('codes'), list):
            group = [c for c in peers['codes'] if isinstance(c, str)]
        elif isinstance(peers.get('ref'), str):
            group = ref_codes(peers['ref']) if ref_codes else None
    elif isinstance(peers, str):
        group = panel.members(year, peers)
    elif op in _CROSS_COMPANY_OPS and op != 'company_compare':
        inds = panel.industries(year)  # 与执行一致：未指定时取第一个行业
        group = panel.members(year, inds[0]) if inds else None
    if group is None:
        return None
    return sorted(set(own + group)) or None


def result_currency(panel: Panel, args: dict, op: str | None = None, ref_codes=None) -> str:
    codes = scope_codes(panel, op, args, ref_codes) or list(panel.currencies)
    kinds = {panel.currencies.get(c, '?') for c in codes}
    return kinds.pop() if len(kinds) == 1 else 'MIXED'


def _diff_metrics(op: str, args: dict) -> list[str]:
    if op == 'series':
        return [canonical_metric_id(m) for m in args.get('metrics') or []]
    if op in ('cross_section', 'trend'):
        return [canonical_metric_id(args['metric'])]
    return []


def _diff_basis(args: dict, mids: list[str]) -> tuple:
    """期间口径签名：频率、季度口径、对齐方式、变换。年份或期间本身可以不同。"""
    from ..periods import normalize_period, normalize_transform
    from ..period_values import metric_kind
    tr = args.get('transform')
    if 'period' not in args:
        return ('annual', 'reported', 'fiscal', (tr or {}).get('type', 'level'))
    try:
        p = normalize_period(args['period'], kinds={metric_kind(m) for m in mids[:1]} or {'flow'})
        t = normalize_transform(tr, period=p, unit=get_metric(mids[0])['unit'] if mids else '元')
    except Exception:  # 口径非法时由 period_checks 报告
        p, t = args['period'], tr or {}
    return (p.get('frequency'), p.get('basis'), p.get('alignment'), (t or {}).get('type', 'level'), _canon(t))


def _basis_zh(sig: tuple) -> str:
    zh = {'single': '单季', 'ytd': '年初至今累计', 'ttm': '滚动四季', 'reported': '年报'}
    tz = {'level': '', 'growth_rate': '·增速', 'difference': '·差值'}
    return zh.get(sig[1], str(sig[1])) + tz.get(sig[3], f'·{sig[3]}')


def validate_program(program: Any, panel: Panel, *, template: str = 'general', version: str = OPS_VERSION,
                     replay: bool = False) -> list[dict[str, Any]]:
    """replay 只在复算已保存的记录时为真：G3-1 至 G3-6 也用 g3-ops-v6 写过旧操作，单看版本号分不出新旧。"""
    v = _Validator(panel, template, check_data=version in DATA_CHECK_VERSIONS, allow_legacy=replay or version != OPS_VERSION,
                   version=version)
    if not isinstance(program, dict) or set(program) - {'steps', 'note'} or not isinstance(program.get('steps'), list):
        return [{'step': None, 'code': 'bad_program', 'message': '程序必须为 {"steps": [...]}'}]
    steps = program['steps']
    if not steps:
        return [{'step': None, 'code': 'empty_program', 'message': '程序至少需要一个步骤'}]
    if len(steps) > MAX_STEPS:
        return [{'step': None, 'code': 'too_many_steps', 'message': f'一个程序最多 {MAX_STEPS} 步'}]
    seen: set[str] = set()
    for i, step in enumerate(steps):
        v.step(i, step)
        if isinstance(step, dict):
            key = _canon({'op': step.get('op'), 'args': step.get('args')})
            if key in seen:
                v.err('duplicate_step', '与前面的步骤完全相同，不重复执行')
            seen.add(key)
    return v.errors


# ---------------------------------------------------------------- 执行

class _Runner:
    def __init__(self, panel: Panel, template: str, version: str = OPS_VERSION):
        self.panel = panel
        self.template = template
        self.capture: dict | None = None
        self.version = version
        self.results: dict[str, dict[str, Any]] = {}

    # -- D-01 财年对齐（v2）
    def period_align(self, codes: list[str], year: int, target: str | None, a: dict) -> tuple[list[str], dict[str, Any], list]:
        """返回 (保留的公司, 期末信息, 信号)。v1 不做任何处理以保持旧结果可复算。"""
        if self.version == 'g1c-ops-v1':
            return codes, {}, []
        from datetime import date

        def pe(c: str) -> date | None:
            p = self.panel.period(c, year) or {}
            try:
                return date.fromisoformat(str(p.get('period_end'))[:10])
            except ValueError:
                return None

        if not self.panel.periods:
            info: dict[str, Any] = {'available': False, 'note': '样本没有记录期末日期，无法检查财年是否对齐'}
            if a.get('period_window_days') or a.get('as_of'):
                info['note'] += '；period_window_days / as_of 未生效'
            return codes, info, []
        kept, dropped = list(codes), {}
        if a.get('as_of'):
            cutoff = a['as_of']
            required = [a['metric']] if 'metric' in a else [v['metric'] for v in a.get('conditions', [])]
            if a.get('sort_by'):
                required.append(a['sort_by']['metric'])
            for c in list(kept):
                period = self.panel.period(c, year) or {}
                current = self.version == OPS_VERSION
                filed = (self.panel.field_availability(c, year, required) if current else period.get('filed'))
                if 'field_filed' in period:
                    available = self.panel.field_availability(c, year, required, use_available_at=current)
                    if not available or str(available)[:10] > cutoff:
                        dropped[c] = (f'截至 {cutoff} 尚未披露 {year} 财年所需字段（最晚披露日 {str(available)[:10]}）'
                                      if available else f'截至 {cutoff} 无法确认：{year} 财年所需字段的披露日未知')
                        kept.remove(c)
                        continue
                if not filed or str(filed)[:10] > cutoff:
                    dropped[c] = f'截至 {cutoff} 尚未披露 {year} 财年年报' + (f'（披露日 {str(filed)[:10]}）' if filed else '（披露日未知）')
                    kept.remove(c)
        ref = None
        if a.get('period_window_days'):
            ends = sorted(d for d in (pe(c) for c in kept) if d)
            ref = pe(target) if target and pe(target) else (ends[len(ends) // 2] if ends else None)
            if ref:
                for c in list(kept):
                    d = pe(c)
                    if d is None or abs((d - ref).days) > a['period_window_days']:
                        dropped[c] = (f'期末 {d.isoformat()} 与参照期末 {ref.isoformat()} 相差 {abs((d - ref).days)} 天'
                                      if d else '期末日期未知')
                        kept.remove(c)
        if target and target in dropped:  # 目标公司本身始终保留，便于给出名次
            dropped.pop(target)
            kept = sorted(kept + [target])
        ends = sorted(d for d in (pe(c) for c in kept) if d)
        info = {'available': True,
                'span': {'min': ends[0].isoformat(), 'max': ends[-1].isoformat(), 'days': (ends[-1] - ends[0]).days} if ends else None,
                'target': ({'period_end': (self.panel.period(target, year) or {}).get('period_end'),
                            'filed': (self.panel.period(target, year) or {}).get('filed')} if target else None),
                'reference_period_end': ref.isoformat() if ref else None,
                'window_days': a.get('period_window_days'), 'as_of': a.get('as_of'),
                'n_before': len(codes), 'n_after': len(kept), 'excluded_by_period': dropped}
        sig = []
        if ends and (ends[-1] - ends[0]).days > MISALIGN_DAYS:
            sig.append(_signal('fiscal_misaligned', f'同业各公司 {year} 财年的期末日期从 {ends[0].isoformat()} 到 {ends[-1].isoformat()}，'
                                                    f'相差 {(ends[-1] - ends[0]).days} 天，横向比较前请注意财年错位'))
        return kept, info, sig

    # -- 参照系
    def peer_codes(self, peers: Any, year: int) -> tuple[list[str], str]:
        if isinstance(peers, dict):
            res = self.results[peers['ref']]
            return [m['code'] for m in res['output']['members']], f'{peers["ref"]} 名单'
        if isinstance(peers, str):
            return self.panel.members(year, peers), peers
        inds = self.panel.industries(year)
        return self.panel.members(year, inds[0]), inds[0]

    def nm(self, code: str, year: int | None = None) -> str:
        return self.panel.name(code, year)

    def metric_of(self, code: str, mid: str, year: int):  # 统一内核的取数接口
        value, reason = self.panel.metric(code, mid, year)
        if self.capture is not None:
            self.capture.setdefault('inputs', {})[code, mid, year] = (value, reason)
        return value, reason

    # -- 各操作
    def op_peer_set(self, a: dict) -> tuple[dict, list]:
        year = a['year']
        if 'codes' in a:
            codes = sorted(dict.fromkeys(a['codes']))
            mode, basis = 'list', '指定名单'
            missing_year = [c for c in codes if not self.panel.has_year(c, year)]
            codes = [c for c in codes if c not in missing_year]
        elif 'size_near' in a:
            sn = a['size_near']
            field, k, anchor = sn.get('metric', 'revenue'), sn.get('k', 5), sn['company']
            missing_year = []
            codes = size_near_codes(self.panel, year, sn)
            mode, basis = 'size_near', f'与 {self.nm(anchor, year)} 同行业、{year} 年{get_metric(field)["zh_name"]}最接近的 {k} 家'
        else:
            ind = a.get('industry') or self.panel.industries(year)[0]
            codes = self.panel.members(year, ind)
            mode, basis, missing_year = 'industry', ind, []
        members = [{'code': c, 'name': self.nm(c, year)} for c in codes]
        sig = []
        if len(members) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'比较对象只有 {len(members)} 家', n=len(members)))
        out = {'mode': mode, 'basis': basis, 'year': year, 'n': len(members), 'members': members}
        if missing_year:
            out['dropped_no_data'] = missing_year
        return out, sig

    def op_quarter_series(self, a):
        from ..compat.quarter_series import execute
        return execute(self.panel, a)

    def op_series(self, a: dict) -> tuple[dict, list]:
        if 'period' in a:  # B4-R3：按期间参数计算
            from .period_ops import series as _p, annotate_versions
            return annotate_versions(*_p(self, a))
        code, years = a['company'], a['years']
        metrics_out, sig = [], []
        for m in a['metrics']:
            mid = canonical_metric_id(m)
            pts = []
            points = K.series_points(self.metric_of, code, mid, years)
            if self.capture is not None:
                self.capture[code, mid, tuple(years)] = points
            for k in points:
                p: dict[str, Any] = {'year': k['year'], 'value': num(k['value']), 'reason': k['reason']}
                if k['delta'] is not None:
                    p['delta_from_prev'] = num(k['delta'])
                    p['prev_year'] = k['prev_year']
                    p['direction'] = k['direction']
                pts.append(p)
            avail = [p for p in pts if p['value'] is not None]
            metrics_out.append({'metric_id': mid, 'zh_name': get_metric(mid)['zh_name'], 'unit': get_metric(mid)['unit'],
                                'points': pts, 'available_n': len(avail)})
            if not avail:
                sig.append(_signal('target_missing', f'{get_metric(mid)["zh_name"]}在所选年份都无法计算', metric=mid))
            elif len(avail) == 1:
                sig.append(_signal('single_point', f'{get_metric(mid)["zh_name"]}只有 1 个可用年份，无法判断趋势', metric=mid))
            if avail and len(years) - len(avail) and Fraction(len(years) - len(avail), len(years)) > HIGH_MISSING_SHARE:
                sig.append(_signal('high_missing', f'{get_metric(mid)["zh_name"]}缺失 {len(years) - len(avail)}/{len(years)} 年', metric=mid))
        return {'company': code, 'name': self.nm(code), 'years': years, 'metrics': metrics_out}, sig

    def op_cross_section(self, a: dict) -> tuple[dict, list]:
        if 'period' in a:  # B4-R3：按期间参数计算
            from .period_ops import cross_section as _p, annotate_versions
            return annotate_versions(*_p(self, a))
        mid, year = canonical_metric_id(a['metric']), a['year']
        order = a.get('order') or _sem.default_rank_order(mid)
        codes, basis = self.peer_codes(a.get('peers'), year)
        target = a.get('target')
        if target and target not in codes:
            codes = sorted(codes + [target])
        all_codes = list(codes)
        codes, period_info, period_sig = self.period_align(codes, year, target, a)
        excluded: dict[str, str] = {}
        cs = K.cross_section([(c, self.nm(c, year)) for c in codes], self.metric_of, mid, year, order, excluded=excluded)
        if self.capture is not None:
            self.capture['cross_section'] = cs
            self.capture['excluded'] = excluded
        ranked = cs['ranked']
        out: dict[str, Any] = {
            'metric_id': mid, 'zh_name': get_metric(mid)['zh_name'], 'unit': get_metric(mid)['unit'],
            'year': year, 'basis': basis, 'order': order, 'order_default': 'order' not in a,
            'n': len(ranked), 'excluded': excluded,
            'members': [{'code': r['code'], 'name': r['name'], 'value': num(r['value_frac']), 'rank': r['rank'],
                         'tie_count': r['tie_count'], 'percentile': num(r['percentile_frac']),
                         **({'period_end': (self.panel.period(r['code'], year) or {}).get('period_end')}
                            if period_info.get('available') else {})} for r in ranked],
        }
        sig = list(period_sig)
        if period_info:
            out['periods'] = period_info
            if target and period_info.get('available') and period_info['n_after'] < period_info['n_before']:
                # 调整前的名次，便于对照
                before = []
                for c in all_codes:
                    v, _ = self.panel.metric(c, mid, year)
                    if v is not None:
                        before.append({'code': c, 'name': self.nm(c, year), 'value_frac': v})
                rb = next((r for r in rank_metric_items(before, order=order) if r['code'] == target), None)
                period_info['target_rank_before'] = rb['rank'] if rb else None
                period_info['valid_n_before'] = len(before)
        q = cs['quantiles']
        if ranked:
            out['stats'] = {k: num(v) for k, v in q.items()}
            # G5-2R3：直方图分箱由后端计算；仅在当前版本附加，旧研究包重放时输出不变。
            if self.version in (*G5_FIELD_VERSIONS, V6_LATE):
                out['stats']['histogram'] = _histogram_bins([r['value_frac'] for r in ranked])
        if len(ranked) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'有效样本只有 {len(ranked)} 家', n=len(ranked)))
        total = len(ranked) + len(excluded)
        if total and Fraction(len(excluded), total) > HIGH_MISSING_SHARE:
            sig.append(_signal('high_missing', f'{len(excluded)}/{total} 家无法计算该指标'))
        if target:
            hit = next((r for r in ranked if r['code'] == target), None)
            if hit is None:
                out['target'] = {'code': target, 'name': self.nm(target), 'available': False, 'reason': excluded.get(target)}
                sig.append(_signal('target_missing', f'{self.nm(target)}的{get_metric(mid)["zh_name"]}无法计算：{excluded.get(target)}'))
            else:
                med = q['median']
                out['target'] = {'code': target, 'name': hit['name'], 'available': True, 'value': num(hit['value_frac']),
                                 'rank': hit['rank'], 'tie_count': hit['tie_count'], 'percentile': num(hit['percentile_frac']),
                                 'diff_vs_median': num(hit['value_frac'] - med)}
                pct = hit['percentile_frac']
                if len(ranked) >= SMALL_SAMPLE_N and (pct <= OUTLIER_PCT or pct >= 100 - OUTLIER_PCT):
                    sig.append(_signal('outlier_target', f'{hit["name"]}处于同业{"最高" if pct >= 50 else "最低"}一端（分位 {float(pct):.1f}）'))
        return out, sig

    def op_trend(self, a: dict) -> tuple[dict, list]:
        if 'period' in a:  # B4-R3：按期间参数计算
            from .period_ops import trend as _p, annotate_versions
            return annotate_versions(*_p(self, a))
        code, mid = a['company'], canonical_metric_id(a['metric'])
        y0, y1 = a['start_year'], a['end_year']
        pts = []
        for y in range(y0, y1 + 1):
            v, err = self.panel.metric(code, mid, y)
            pts.append((y, v, err))
        avail = [(y, v) for y, v, _ in pts if v is not None]
        v0, v1 = pts[0][1], pts[-1][1]
        out: dict[str, Any] = {'company': code, 'name': self.nm(code), 'metric_id': mid, 'zh_name': get_metric(mid)['zh_name'],
                               'unit': get_metric(mid)['unit'], 'start_year': y0, 'end_year': y1,
                               'start': num(v0), 'end': num(v1),
                               'points': [{'year': y, 'value': num(v), 'reason': e} for y, v, e in pts]}
        sig = []
        if v0 is None or v1 is None:
            sig.append(_signal('single_point' if len(avail) <= 1 else 'high_missing',
                               f'{y0 if v0 is None else y1} 年无法计算，区间变化不可得'))
            return out, sig
        out['change'] = num(v1 - v0)
        is_pct = get_metric(mid)['unit'] in ('%', 'percentage_point')
        out['change_unit'] = '个百分点' if is_pct else get_metric(mid)['unit']
        if not is_pct:
            if v0 > 0:
                out['change_rate_pct'] = num(100 * (v1 - v0) / v0)
                if v1 > 0:
                    n = y1 - y0
                    out['cagr_pct_approx'] = round((float(v1 / v0) ** (1 / n) - 1) * 100, 6)
            else:
                sig.append(_signal('sign_change', '期初值非正，变化率没有意义'))
        steps = []
        for (ya, va), (yb, vb) in zip(avail, avail[1:]):
            steps.append('increase' if vb > va else 'decrease' if vb < va else 'flat')
        out['yearly_directions'] = steps
        out['consecutive_increase'] = bool(steps) and all(s == 'increase' for s in steps) and len(avail) == len(pts)
        out['consecutive_decrease'] = bool(steps) and all(s == 'decrease' for s in steps) and len(avail) == len(pts)
        out['pattern'] = ('持续上升' if out['consecutive_increase'] else '持续下降' if out['consecutive_decrease']
                          else '有升有降' if len(set(steps) - {'flat'}) > 1 else '基本单向但有持平或缺年')
        if len(avail) < len(pts):
            sig.append(_signal('high_missing', f'区间内 {len(pts) - len(avail)} 个年份无法计算'))
        return out, sig

    def op_decompose(self, a: dict) -> tuple[dict, list]:
        # G5-2R0：分解方法注册表分派。未知 kind 明确报错，不再兜底成 expense_structure。
        from ..decompose_methods import get_method
        method = get_method(a.get('kind'))
        out, sig = method.run(self, a)
        if self.version in G5_FIELD_VERSIONS and out.get('available') and out.get('kind') != 'expense_structure':
            from ..decompose_methods import factor_tree
            tree = factor_tree(out)
            if tree is not None:
                out['factor_tree'] = tree
        return out, sig

    def op_screen(self, a: dict) -> tuple[dict, list]:
        year = a['year']
        codes, basis = self.peer_codes(a.get('peers'), year)
        codes, period_info, period_sig = self.period_align(codes, year, None, a)
        excluded: dict[str, str] = {}
        top_n = a.get('top_n')
        fr = K.screen_funnel([(c, self.nm(c, year)) for c in codes], self.metric_of, a['conditions'], year,
                             sort_by=a.get('sort_by'), top_n=top_n, excluded=excluded)
        eligible, sel, tie_ext = fr['eligible'], fr['selected'], fr['cutoff_tie_extended']
        if self.capture is not None:
            self.capture['screen'] = fr
            self.capture['excluded'] = excluded
        sort_m, sort_o = fr['sort_metric'], fr['sort_order']
        funnel = [{'step': st['step'], 'metric': st['metric'], 'zh_name': get_metric(st['metric'])['zh_name'],
                   'op': st['op'], 'threshold': num(st['threshold']), 'input_count': len(st['input']),
                   'passed_count': len(st['passed']), 'filtered_out_codes': [r['code'] for r in st['failed']]}
                  for st in fr['steps']]
        out = {'year': year, 'basis': basis, 'eligible_n': len(eligible), 'excluded': excluded, 'funnel': funnel,
               'sort_by': {'metric': sort_m, 'order': sort_o}, 'top_n': top_n, 'cutoff_tie_extended': tie_ext,
               'matched_n': len(sel),
               'matched': [{'code': r['code'], 'name': r['name'], 'rank': r['rank'], 'tie_count': r['tie_count'],
                            'values': {m: num(v) for m, v in sorted(r['vals'].items())}} for r in sel]}
        sig = list(period_sig)
        if period_info:
            out['periods'] = period_info
        if not sel:
            sig.append(_signal('empty_result', '没有公司满足全部条件'))
        if len(eligible) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'可参与筛选的公司只有 {len(eligible)} 家', n=len(eligible)))
        total = len(eligible) + len(excluded)
        if total and Fraction(len(excluded), total) > HIGH_MISSING_SHARE:
            sig.append(_signal('high_missing', f'{len(excluded)}/{total} 家因缺数据未参与筛选'))
        return out, sig

    def op_group_compare(self, a: dict) -> tuple[dict, list]:
        year = a['year']
        gb, oc = a['group_by'], a['outcome']
        gm, om = canonical_metric_id(gb['metric']), canonical_metric_id(oc['metric'])
        th = Fraction(str(gb['threshold']))
        horizon, event = oc['horizon'], oc['event']
        summary = a.get('summary', 'event_rate')
        codes, basis = self.peer_codes(a.get('peers'), year)
        excluded: dict[str, str] = {}
        rows = K.outcome_rows([(c, '') for c in codes], self.metric_of, group_metric=gm, op=gb['op'], threshold=th,
                              outcome_metric=om, horizon=horizon, event=event, year=year, excluded=excluded)
        gs = K.group_summary(rows, summary, seed=a.get('permutation_seed', 42), n_permutations=a.get('n_permutations', 2000))
        if self.capture is not None:
            self.capture['compare'] = (rows, gs)
            self.capture['excluded'] = excluded
        groups = [{'in_group': g['in_group'], 'n': g['n'], 'event_count': g['event_count'],
                   'rate': num(Fraction(g['event_count'], g['n'])) if g['n'] else None,
                   'mean_change': num(g['change_sum'] / g['n']) if g['n'] else None, 'codes': g['codes']}
                  for g in gs['groups']]
        out: dict[str, Any] = {'year': year, 'basis': basis, 'group_by': {'metric': gm, 'op': gb['op'], 'threshold': num(th)},
                               'outcome': {'metric': om, 'horizon': horizon, 'event': event}, 'summary': summary,
                               'groups': groups, 'excluded': excluded}
        g0, g1 = groups
        sig = []
        test = gs['test']
        if summary == 'mean_diff':
            out['test'] = {'method': 'permutation_mean_diff', **{k: test.get(k) for k in
                           ('p_value', 'p_value_fraction', 'obs_diff_fraction', 'permutation_seed', 'n_permutations', 'algorithm_version', 'suppressed', 'suppressed_code')}}
            if g0['n'] and g1['n']:
                out['diff'] = num(Fraction(g0['mean_change']['fraction']) - Fraction(g1['mean_change']['fraction']))
        else:
            out['test'] = {'method': 'fisher_exact', **{k: test.get(k) for k in ('p_value', 'p_value_fraction', 'suppressed', 'suppressed_code')}}
            if g0['n'] and g1['n']:
                out['diff_pp'] = num(100 * (Fraction(g0['event_count'], g0['n']) - Fraction(g1['event_count'], g1['n'])))
        if min(g0['n'], g1['n']) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'两组样本为 {g0["n"]} 家与 {g1["n"]} 家，至少一组少于 {SMALL_SAMPLE_N} 家'))
        p = out['test'].get('p_value')
        if p is None or p >= 0.1:
            sig.append(_signal('inconclusive', '组间差异未得到检验支持' + (f'（p={p:.3f}）' if p is not None else '（无法检验）')))
        total = len(rows) + len(excluded)
        if total and Fraction(len(excluded), total) > HIGH_MISSING_SHARE:
            sig.append(_signal('high_missing', f'{len(excluded)}/{total} 家因缺数据未参与比较'))
        return out, sig

    def op_derive(self, a: dict) -> tuple[dict, list]:
        from ..tools import MAX_EXPR_DEPTH, ToolRunner

        class _E:
            _analyze_expr_ast = ToolRunner._analyze_expr_ast
            _eval_expr_ast = ToolRunner._eval_expr_ast

        e = _E()
        unit, offsets, _ = e._analyze_expr_ast(a['expr'], depth=1, max_depth=MAX_EXPR_DEPTH, active_ids=set(), shift=0)
        year = a['year']
        codes, basis = self.peer_codes(a.get('peers'), year)
        vals, excluded = [], {}
        for c in codes:
            v, err = e._eval_expr_ast(a['expr'], self.panel.year_map(c), year, 0)
            if err is not None or v is None:
                excluded[c] = err or '计算失败'
                continue
            vals.append({'code': c, 'name': self.nm(c, year),
                         'value': {'value': bool(v), 'fraction': None} if isinstance(v, bool) else num(Fraction(v))})
        out = {'name': a['name'], 'year': year, 'basis': basis, 'unit': unit, 'role': a.get('role', 'group'),
               'required_years': sorted(year + o for o in offsets), 'n': len(vals), 'values': vals, 'excluded': excluded}
        sig = []
        if len(vals) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'只有 {len(vals)} 家可计算'))
        return out, sig

    # -- G2-3 多公司对比
    def op_company_compare(self, a: dict) -> tuple[dict, list]:
        if 'period' in a:  # B4-R3：按期间参数计算
            from .period_ops import company_compare as _p, annotate_versions
            return annotate_versions(*_p(self, a))
        codes, years = list(a['companies']), a['years']
        sig: list[dict[str, Any]] = []
        metrics_out = []
        for m in a['metrics']:
            mid = canonical_metric_id(m)
            spec = get_metric(mid)
            order = _sem.default_rank_order(mid)
            by_year, missing = [], []
            industry_cache: dict[tuple[str, int], dict[str, Any]] = {}

            def industry_ranked(code: str, year: int) -> dict[str, Any]:
                industry = self.panel.industry(code, year)
                key = (industry, year)
                if key not in industry_cache:
                    members = self.panel.members(year, industry)
                    industry_items, industry_missing = [], []
                    for member in members:
                        value, error = self.panel.metric(member, mid, year)
                        if value is None:
                            industry_missing.append(member)
                        else:
                            industry_items.append({'code': member, 'name': self.nm(member, year), 'value_frac': value})
                    ranked_industry = rank_metric_items(industry_items, order=order)
                    industry_cache[key] = {'industry': industry, 'candidate_n': len(members), 'excluded_n': len(industry_missing),
                                           'ranked': ranked_industry}
                return industry_cache[key]

            for y in years:
                items, miss = [], []
                for c in codes:
                    v, err = self.panel.metric(c, mid, y)
                    if v is None:
                        miss.append({'code': c, 'name': self.nm(c), 'reason': err})
                        missing.append(f'{self.nm(c)} {y} 年')
                    else:
                        items.append({'code': c, 'name': self.nm(c, y), 'value_frac': v})
                ranked = rank_metric_items(items, order=order)
                rows = []
                for r in ranked:
                    row = {'code': r['code'], 'name': r['name'], 'value': num(r['value_frac']), 'rank': r['rank'],
                           'tie_count': r['tie_count']}
                    if self.version in G5_FIELD_VERSIONS:
                        ref = industry_ranked(r['code'], y)
                        ir = next((x for x in ref['ranked'] if x['code'] == r['code']), None)
                        row.update(industry_rank=ir['rank'] if ir else None, industry_tie_count=ir['tie_count'] if ir else None,
                                   industry_n=len(ref['ranked']), industry=ref['industry'])
                    rows.append(row)
                entry: dict[str, Any] = {'year': y, 'n': len(ranked), 'missing': miss, 'rows': rows}
                if self.version == V6_LATE:
                    q = exact_quantiles([r['value_frac'] for r in ranked]) if ranked else None
                    if q:
                        entry['median'] = num(q['median'])
                        entry['q25'] = num(q['q1'])
                        entry['q75'] = num(q['q3'])
                elif self.version in G5_FIELD_VERSIONS:
                    entry['sample'] = {'scope': 'selected_companies', 'label': f'所选 {len(codes)} 家',
                                       'n': len(ranked), 'excluded_n': len(miss)}
                    ref = industry_ranked(codes[0], y)
                    q = exact_quantiles([r['value_frac'] for r in ref['ranked']]) if ref['ranked'] else None
                    entry['reference'] = {'scope': 'industry', 'label': f'{ref["industry"]}行业全体（动态样本）',
                                          'industry': ref['industry'], 'target_code': codes[0],
                                          'target_in_sample': any(r['code'] == codes[0] for r in ref['ranked']),
                                          'sample_mode': 'dynamic', 'n': len(ref['ranked']),
                                          'candidate_n': ref['candidate_n'], 'excluded_n': ref['excluded_n'],
                                          'median': num(q['median']) if q else None,
                                          'q25': num(q['q1']) if q else None, 'q75': num(q['q3']) if q else None}
                if len(ranked) >= 2:
                    by_val = sorted(ranked, key=lambda r: (-r['value_frac'], codes.index(r['code'])))
                    hi, lo = by_val[0], by_val[-1]
                    entry['highest'] = {'code': hi['code'], 'name': hi['name'], 'value': num(hi['value_frac'])}
                    entry['lowest'] = {'code': lo['code'], 'name': lo['name'], 'value': num(lo['value_frac'])}
                    entry['spread'] = num(hi['value_frac'] - lo['value_frac'])
                    entry['all_equal'] = hi['value_frac'] == lo['value_frac']
                by_year.append(entry)
            metric_out = {'metric_id': mid, 'zh_name': spec['zh_name'], 'unit': spec['unit'], 'order': order,
                          'direction': _sem.direction_of(mid), 'by_year': by_year}
            if self.version in G5_FIELD_VERSIONS:
                metric_out.update(_company_compare_derived(codes, years, by_year, spec['unit']))
            metrics_out.append(metric_out)
            if missing:
                sig.append(_signal('target_missing', f'{spec["zh_name"]}无法计算：{"、".join(missing[:6])}'
                                                     + ('等' if len(missing) > 6 else ''), metric=mid))
        periods: dict[str, dict[str, Any]] = {}
        from datetime import date
        for y in years:
            ends = {}
            for c in codes:
                pe = (self.panel.period(c, y) or {}).get('period_end')
                if pe:
                    ends[c] = str(pe)[:10]
            if ends:
                periods[str(y)] = ends
                ds = sorted(date.fromisoformat(d) for d in ends.values())
                if (ds[-1] - ds[0]).days > MISALIGN_DAYS:
                    sig.append(_signal('fiscal_misaligned', f'{y} 财年各公司期末日期从 {ds[0].isoformat()} 到 {ds[-1].isoformat()}，'
                                                            f'相差 {(ds[-1] - ds[0]).days} 天，对比时请注意财年错位'))
        out = {'companies': [{'code': c, 'name': self.nm(c)} for c in codes], 'years': years, 'metrics': metrics_out,
               'periods': periods}
        return out, sig

    # -- G2-3 专题一：利润增长，钱收回来了吗
    _DIVERGENCE = ('negative_ocf', 'ocf_below_profit', 'profit_up_cash_down')
    PENDING_CASH = ('现金流量表补充资料（净利润调节为经营活动现金流量）',
                    '应收账款账龄、主要客户与坏账准备',
                    '存货构成与跌价准备',
                    '非经常性损益与公允价值变动、投资收益明细')

    def op_cash_quality(self, a: dict) -> tuple[dict, list]:
        code, y0, y1 = a['company'], a['start_year'], a['end_year']

        def R(f: str, y: int) -> Fraction | None:
            return self.panel.raw(code, f, y)

        def growth(cur: Fraction | None, prev: Fraction | None) -> Fraction | None:
            return 100 * (cur - prev) / prev if cur is not None and prev is not None and prev > 0 else None

        rows, sig = [], []
        missing_fields: dict[str, list[int]] = {}
        for y in range(y0, y1 + 1):
            cur = {f: R(f, y) for f in ('profit', 'operating_cash_flow', 'revenue', 'ar', 'inventory')}
            prev = {f: R(f, y - 1) for f in cur}
            for f in ('profit', 'operating_cash_flow', 'revenue'):
                if cur[f] is None:
                    missing_fields.setdefault(f, []).append(y)
            p, ocf = cur['profit'], cur['operating_cash_flow']
            row: dict[str, Any] = {'year': y, **{f: num(v) for f, v in cur.items()}}
            if p is not None and ocf is not None:
                row['ocf_minus_profit'] = num(ocf - p)
                row['ocf_to_profit'] = num(ocf / p) if p > 0 else None
            g = {f: growth(cur[f], prev[f]) for f in ('revenue', 'profit', 'ar', 'inventory')}
            for f in g:
                row[f'{f}_growth_pct'] = num(g[f])
            for f in ('profit', 'operating_cash_flow', 'ar', 'inventory'):
                row[f'{f}_change'] = num(cur[f] - prev[f]) if cur[f] is not None and prev[f] is not None else None
            flags = []
            if p is not None and ocf is not None:
                if p > 0:
                    flags.append('negative_ocf' if ocf < 0 else 'ocf_below_profit' if ocf < p else 'ocf_covers_profit')
                elif ocf < p:  # 亏损年份：现金流出比账面亏损还多
                    flags.append('ocf_below_profit')
            if None not in (p, prev['profit'], ocf, prev['operating_cash_flow']) and p > prev['profit'] and ocf < prev['operating_cash_flow']:
                flags.append('profit_up_cash_down')
            if p is not None and prev['profit'] is not None and p > prev['profit'] and (prev['profit'] <= 0 or (g['profit'] or 0) > 100):
                flags.append('low_base')
                sig.append(_signal('low_base', f'{y} 年利润增长受低基数影响（上年净利润'
                                               f'{"非正" if prev["profit"] <= 0 else "基数较低，增速超过 100%"}），增速不宜直接比较', year=y))
            row['flags'] = flags
            if set(flags) & set(self._DIVERGENCE):
                ex = []
                if row['ar_change'] and Fraction(row['ar_change']['fraction']) > 0:
                    faster = g['ar'] is not None and g['revenue'] is not None and g['ar'] > g['revenue']
                    ex.append({'code': 'receivables', 'text': '应收账款增速快于营收，可能是回款放慢或放宽了信用条件' if faster
                               else '应收账款增加，占用了部分现金'})
                if row['inventory_change'] and Fraction(row['inventory_change']['fraction']) > 0:
                    faster = g['inventory'] is not None and g['revenue'] is not None and g['inventory'] > g['revenue']
                    ex.append({'code': 'inventory', 'text': '存货增速快于营收，可能是备货或销售放缓占用了现金' if faster
                               else '存货增加，占用了部分现金'})
                ex.append({'code': 'other', 'text': '预付款、应付款等其他营运资本变化，或公允价值变动、投资收益等非现金收益也会造成差异，现有字段无法区分'})
                row['explanations'] = ex
            rows.append(row)
        both = [r for r in rows if r['profit'] and r['operating_cash_flow']]
        cum: dict[str, Any] = {'years': [r['year'] for r in both]}
        if both:
            cp = sum((Fraction(r['profit']['fraction']) for r in both), Fraction(0))
            co = sum((Fraction(r['operating_cash_flow']['fraction']) for r in both), Fraction(0))
            cum.update(profit=num(cp), operating_cash_flow=num(co), ocf_minus_profit=num(co - cp),
                       ocf_to_profit=num(co / cp) if cp > 0 else None)
        out = {'company': code, 'name': self.nm(code), 'start_year': y0, 'end_year': y1, 'rows': rows, 'cumulative': cum,
               'divergence_years': [r['year'] for r in rows if set(r['flags']) & set(self._DIVERGENCE)],
               'low_base_years': [r['year'] for r in rows if 'low_base' in r['flags']],
               'pending_materials': list(self.PENDING_CASH)}
        for f, ys in missing_fields.items():
            sig.append(_signal('target_missing' if len(ys) == len(rows) else 'high_missing',
                               f'{get_metric(f)["zh_name"]}缺 {len(ys)}/{len(rows)} 年（{"、".join(map(str, ys))}）', metric=f))
        if len(rows) == 1:
            sig.append(_signal('single_point', '只看了一个年份，无法判断背离是否持续'))
        return out, sig

    # -- G2-3 专题三：比同行强在哪里，能持续吗
    def op_peer_persistence(self, a: dict) -> tuple[dict, list]:
        code, mid = a['company'], canonical_metric_id(a['metric'])
        y0, y1 = a['start_year'], a['end_year']
        years = list(range(y0, y1 + 1))
        ind = a.get('peers') or self.panel.industry(code, y1)
        spec = get_metric(mid)
        direction = _sem.direction_of(mid)
        sign = 1 if direction == _sem.HIGHER else -1 if direction == _sem.LOWER else 0
        vals: dict[int, dict[str, Fraction]] = {}
        for y in years:
            vals[y] = {}
            for c in self.panel.members(y, ind):
                if c == code:
                    continue
                v, _ = self.panel.metric(c, mid, y)
                if v is not None:
                    vals[y][c] = v
        fixed = sorted(set.intersection(*(set(vals[y]) for y in years))) if years else []
        rows, sig = [], []
        tv: dict[int, Fraction] = {}
        med_r: dict[int, Fraction] = {}
        med_f: dict[int, Fraction] = {}
        for y in years:
            t, err = self.panel.metric(code, mid, y)
            roll = list(vals[y].values())
            row: dict[str, Any] = {'year': y, 'target': num(t), 'n_rolling': len(roll), 'n_fixed': len(fixed)}
            if t is None:
                row['target_reason'] = err
            else:
                tv[y] = t
            if roll:
                med_r[y] = exact_quantiles(roll)['median']
                row['median_rolling'] = num(med_r[y])
            if fixed:
                med_f[y] = exact_quantiles([vals[y][c] for c in fixed])['median']
                row['median_fixed'] = num(med_f[y])
            if t is not None and y in med_r:
                row['gap_rolling'] = num(t - med_r[y])
                ranked = rank_metric_items([{'code': c, 'name': c, 'value_frac': v} for c, v in vals[y].items()]
                                           + [{'code': code, 'name': code, 'value_frac': t}], order=_sem.default_rank_order(mid))
                hit = next(r for r in ranked if r['code'] == code)
                row['rank_rolling'], row['percentile_rolling'] = hit['rank'], num(hit['percentile_frac'])
                row['ahead'] = None if sign == 0 or t == med_r[y] else sign * (t - med_r[y]) > 0
            if t is not None and y in med_f:
                row['gap_fixed'] = num(t - med_f[y])
            rows.append(row)
        out: dict[str, Any] = {'company': code, 'name': self.nm(code), 'metric_id': mid, 'zh_name': spec['zh_name'],
                               'unit': spec['unit'], 'direction': direction, 'start_year': y0, 'end_year': y1,
                               'basis': ind, 'median_excludes_target': True,
                               'fixed_members': [{'code': c, 'name': self.nm(c)} for c in fixed], 'rows': rows}
        judged = [r for r in rows if r.get('ahead') is not None]
        if sign == 0:
            out['persistence'] = {'pattern': 'no_direction', 'note': '该指标没有公认的好坏方向，只报告高低，不判断强弱'}
        else:
            k = sum(1 for r in judged if r['ahead'])
            out['persistence'] = {'years_judged': len(judged), 'years_ahead': k,
                                  'pattern': ('every_year_ahead' if judged and k == len(judged) else
                                              'every_year_behind' if judged and k == 0 else 'mixed' if judged else 'unknown')}
        if all(y in d for d in (tv, med_r, med_f) for y in (y0, y1)):
            own = tv[y1] - tv[y0]
            peer = med_f[y1] - med_f[y0]
            comp = (med_r[y1] - med_f[y1]) - (med_r[y0] - med_f[y0])
            gap_change = (tv[y1] - med_r[y1]) - (tv[y0] - med_r[y0])
            out['decomposition'] = {'available': True, 'gap_change': num(gap_change), 'own_change': num(own),
                                    'peer_change': num(peer), 'composition_effect': num(comp),
                                    'identity_exact': own - peer - comp == gap_change,
                                    'formula': '差距变化 = 公司自身变化 − 同行整体变化（固定样本中位数） − 样本构成变化（逐年样本与固定样本中位数之差的变化）'}
        else:
            out['decomposition'] = {'available': False, 'reason': '期初或期末缺少目标公司数值或同行中位数'}
            sig.append(_signal('target_missing', f'{self.nm(code)}{spec["zh_name"]}在 {y0} 或 {y1} 年缺数据或同行不足，差距变化无法拆分'))
        missing_years = [r['year'] for r in rows if r['target'] is None]
        if missing_years and out['decomposition']['available']:
            sig.append(_signal('high_missing', f'{self.nm(code)}{spec["zh_name"]}缺 {"、".join(map(str, missing_years))} 年'))
        if len(fixed) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'区间内每年都有数据的同行只有 {len(fixed)} 家', n=len(fixed)))
        ns = [r['n_rolling'] for r in rows]
        if ns and (max(ns) != min(ns) or len(fixed) < min(ns)):
            span = f'逐年同行家数在 {min(ns)}–{max(ns)} 家之间' if max(ns) != min(ns) else f'逐年同行都是 {ns[0]} 家'
            sig.append(_signal('sample_changed', f'{span}，区间内每年都有数据的只有 {len(fixed)} 家；公司进出样本会改变中位数'))
        return out, sig

    # -- G2-12 阶段 3（v5）
    def op_dupont_gap(self, a: dict) -> tuple[dict, list]:
        from ..metrics_engine import evaluate_dupont_roe
        from ..stats_engine import dupont_chain_decomposition

        code, base, year = a['company'], a['base_company'], a['year']
        out: dict[str, Any] = {'company': code, 'name': self.nm(code, year), 'base_company': base,
                               'base_name': self.nm(base, year), 'year': year}
        d1 = evaluate_dupont_roe(self.panel.year_map(code), year)
        d0 = evaluate_dupont_roe(self.panel.year_map(base), year)
        bad = [(nm, d) for nm, d in ((out['base_name'], d0), (out['name'], d1)) if not d.get('ok')]
        if bad:
            out['available'] = False
            out['reason'] = '；'.join(f'{nm}：{d.get("reason") or "杜邦因子缺失"}' for nm, d in bad)
            return out, [_signal('target_missing', f'杜邦差异拆解无法计算：{out["reason"]}')]
        fac = lambda d: {'net_profit_margin_parent': d['net_profit_margin_parent_pct'],
                         'asset_turnover': d['asset_turnover'], 'equity_multiplier': d['equity_multiplier']}
        dec = dupont_chain_decomposition(fac(d0), fac(d1), chain_order=list(a.get('chain_order') or DEFAULT_DUPONT_CHAIN_ORDER))
        out['available'] = True
        for k in ('chain_order', 'reverse_order', 'roe_base_fraction', 'roe_curr_fraction', 'delta_roe_fraction',
                  'base_factors_fraction', 'curr_factors_fraction', 'contributions_fraction',
                  'reverse_contributions_fraction', 'dominant_factors', 'order_sensitive', 'identity_exact'):
            out[k] = deepcopy(dec[k])
        out['roe_base'] = num(Fraction(dec['roe_base_fraction']))
        out['roe_curr'] = num(Fraction(dec['roe_curr_fraction']))
        out['delta_roe'] = num(Fraction(dec['delta_roe_fraction']))
        sig = []
        if dec.get('order_sensitive'):
            sig.append(_signal('order_sensitive', '正序与逆序替代的主导因素不同，归因对顺序敏感'))
        return out, sig

    def op_metric_pair(self, a: dict) -> tuple[dict, list]:
        xm, ym, year = canonical_metric_id(a['x_metric']), canonical_metric_id(a['y_metric']), a['year']
        codes, basis = self.peer_codes(a.get('peers'), year)
        target = a.get('target')
        if target and target not in codes:
            codes = sorted(codes + [target])
        pts, excluded = [], {}
        for c in codes:
            xv, xe = self.metric_of(c, xm, year)
            yv, ye = self.metric_of(c, ym, year)
            if xv is None or yv is None:
                excluded[c] = '；'.join(e for e in (
                    f'{get_metric(xm)["zh_name"]}：{xe}' if xv is None else None,
                    f'{get_metric(ym)["zh_name"]}：{ye}' if yv is None else None) if e)
                continue
            pts.append((c, xv, yv))
        out: dict[str, Any] = {
            'year': year, 'basis': basis, 'n': len(pts), 'excluded': excluded,
            'x': {'metric_id': xm, 'zh_name': get_metric(xm)['zh_name'], 'unit': get_metric(xm)['unit'],
                  'direction': _sem.direction_of(xm)},
            'y': {'metric_id': ym, 'zh_name': get_metric(ym)['zh_name'], 'unit': get_metric(ym)['unit'],
                  'direction': _sem.direction_of(ym)},
        }
        sig = []
        if pts:
            xmed = exact_quantiles([p[1] for p in pts])['median']
            ymed = exact_quantiles([p[2] for p in pts])['median']
            out['x_median'], out['y_median'] = num(xmed), num(ymed)

            def quad(xv: Fraction, yv: Fraction) -> str:
                if xv == xmed or yv == ymed:
                    return 'on_median'
                return ('high' if xv > xmed else 'low') + '_x_' + ('high' if yv > ymed else 'low') + '_y'

            out['points'] = [{'code': c, 'name': self.nm(c, year), 'x': num(xv), 'y': num(yv), 'quadrant': quad(xv, yv)}
                             for c, xv, yv in pts]
            counts = {k: 0 for k in ('high_x_high_y', 'high_x_low_y', 'low_x_high_y', 'low_x_low_y', 'on_median')}
            for p in out['points']:
                counts[p['quadrant']] += 1
            out['quadrant_counts'] = counts
        else:
            out['points'] = []
            sig.append(_signal('empty_result', '没有公司两个指标都能计算'))
        if len(pts) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'两个指标都能计算的公司只有 {len(pts)} 家', n=len(pts)))
        total = len(pts) + len(excluded)
        if total and Fraction(len(excluded), total) > HIGH_MISSING_SHARE:
            sig.append(_signal('high_missing', f'{len(excluded)}/{total} 家缺少至少一个指标'))
        if target:
            hit = next((p for p in out['points'] if p['code'] == target), None)
            out['target'] = ({'code': target, 'name': hit['name'], 'available': True, 'quadrant': hit['quadrant']} if hit
                             else {'code': target, 'name': self.nm(target, year), 'available': False, 'reason': excluded.get(target)})
            if not hit:
                sig.append(_signal('target_missing', f'{self.nm(target, year)}无法计入：{excluded.get(target)}'))
        return out, sig

    def op_threshold_sweep(self, a: dict) -> tuple[dict, list]:
        mid, year, op = canonical_metric_id(a['metric']), a['year'], a['op']
        codes, basis = self.peer_codes(a.get('peers'), year)
        vals, excluded = {}, {}
        for c in codes:
            v, e = self.metric_of(c, mid, year)
            if v is None:
                excluded[c] = e
            else:
                vals[c] = v
        fn = _OPS_CMP[op]
        rows = []
        for t in a['thresholds']:
            tf = Fraction(str(t))
            passed = sorted(c for c, v in vals.items() if fn(v, tf))
            rows.append({'threshold': num(tf), 'passed_count': len(passed), 'passed_codes': passed})
        out: dict[str, Any] = {
            'year': year, 'basis': basis, 'metric_id': mid, 'zh_name': get_metric(mid)['zh_name'],
            'unit': get_metric(mid)['unit'], 'op': op, 'eligible_n': len(vals), 'excluded': excluded, 'rows': rows,
            'names': {c: self.nm(c, year) for c in vals},
        }
        if 'current' in a:
            cf = Fraction(str(a['current']))
            out['current'] = {'threshold': num(cf), 'passed_count': sum(1 for v in vals.values() if fn(v, cf))}
        sig = []
        if len(vals) < SMALL_SAMPLE_N:
            sig.append(_signal('small_sample', f'能计算该指标的公司只有 {len(vals)} 家', n=len(vals)))
        total = len(vals) + len(excluded)
        if total and Fraction(len(excluded), total) > HIGH_MISSING_SHARE:
            sig.append(_signal('high_missing', f'{len(excluded)}/{total} 家无法计算该指标'))
        if rows and all(r['passed_count'] == 0 for r in rows):
            sig.append(_signal('empty_result', '所有门槛下都没有公司通过'))
        return out, sig

    def op_coverage(self, a: dict) -> tuple[dict, list]:
        mid, y0, y1 = canonical_metric_id(a['metric']), a['start_year'], a['end_year']
        years = list(range(y0, y1 + 1))
        as_of = a.get('as_of')
        if a.get('companies'):
            codes, basis = list(dict.fromkeys(a['companies'])), '指定名单'
        else:
            codes, basis = self.peer_codes(a.get('peers'), y1)
        mode = a.get('sample_mode')
        cohort = None
        if mode:
            explicit = bool(a.get('companies')) or isinstance(a.get('peers'), dict)
            cohort = self.panel.cohort(years, mid, mode=mode, companies=codes if explicit else None,
                                       industry=None if explicit else basis,
                                       as_of=as_of if self.version in (OPS_VERSION, V8_LATE) else None,
                                       legacy_balanced=self.version not in (OPS_VERSION, V8_LATE),
                                       use_available_at=self.version == OPS_VERSION)
            codes = cohort['candidates']
            basis += ' · ' + {'fixed': '固定名单', 'balanced': '平衡面板', 'dynamic': '逐年样本'}[mode]
            exclusions = {p['year']: p['excluded'] for p in cohort['periods']}
        rows, per_year = [], {y: 0 for y in years}
        for c in codes:
            cells = []
            for y in years:
                v, e = self.metric_of(c, mid, y)
                if cohort and c in exclusions[y]:
                    v, e = None, exclusions[y][c]
                if as_of and v is not None:
                    filed = self.panel.field_availability(c, y, [mid], use_available_at=self.version == OPS_VERSION)
                    if not filed or filed > as_of:
                        v, e = None, f'截至 {as_of} 尚未披露或披露日期未知'
                ok = v is not None
                per_year[y] += ok
                cell = {'year': y, 'available': ok, **({} if ok else {'reason': e})}
                if a.get('include_disclosure'):
                    if self.version == 'g3-ops-v8':
                        from ..disclosure import legacy_v8_disclosure_entry
                        cell['disclosure'] = legacy_v8_disclosure_entry(self.panel, c, y, as_of)
                    elif self.version == V8_LATE:
                        from ..disclosure import legacy_v8_late_disclosure_entry
                        cell['disclosure'] = legacy_v8_late_disclosure_entry(self.panel, c, y, as_of, metric=mid)
                    else:
                        from ..disclosure import disclosure_entry
                        cell['disclosure'] = disclosure_entry(self.panel, c, y, as_of, metric=mid)
                cells.append(cell)
            rows.append({'code': c, 'name': self.nm(c, y1), 'available_n': sum(x['available'] for x in cells), 'cells': cells})
        total = len(codes) * len(years)
        avail = sum(per_year.values())
        out = {'metric_id': mid, 'zh_name': get_metric(mid)['zh_name'], 'years': years, 'basis': basis,
               'n_companies': len(codes), 'available_cells': avail, 'total_cells': total,
               'per_year': [{'year': y, 'available_n': per_year[y]} for y in years], 'rows': rows}
        if as_of:
            out['as_of'] = as_of
        if a.get('include_disclosure'):
            from ..disclosure import summarize as disclosure_summary
            out['disclosure'] = disclosure_summary([cell['disclosure'] for row in rows for cell in row['cells']],
                                                   legacy_unknown=self.version in ('g3-ops-v8', V8_LATE),
                                                   require_pending=self.version == V8_LATE)
        sig = []
        if cohort:
            out['cohort'] = cohort
        if total and Fraction(total - avail, total) > HIGH_MISSING_SHARE:
            msg = (f'{total - avail}/{total} 个公司年份未纳入所选样本' if cohort else
                   f'{total - avail}/{total} 个公司年份无法计算{get_metric(mid)["zh_name"]}')
            sig.append(_signal('high_missing', msg))
        return out, sig

    def op_diff_results(self, a: dict) -> tuple[dict, list]:
        b, t = self.results[a['base']['ref']], self.results[a['target']['ref']]
        if b['op'] != t['op']:
            raise OpsValidationError([{'step': None, 'code': 'ref_type', 'message': f'只能比较同类型结果：{b["op"]} 与 {t["op"]}'}])
        items: list[dict[str, Any]] = []

        def add(label: str, x: dict | None, y: dict | None) -> None:
            if not isinstance(x, dict) or not isinstance(y, dict) or x.get('fraction') is None or y.get('fraction') is None:
                items.append({'label': label, 'base': x, 'target': y, 'delta': None})
                return
            items.append({'label': label, 'base': x, 'target': y,
                          'delta': num(Fraction(y['fraction']) - Fraction(x['fraction']))})

        bo, to = b['output'], t['output']
        if b['op'] == 'series':
            def pkey(p: dict) -> Any:  # 年度点按年份，期间点按期间键（同一年的多季分开对齐）
                return p.get('key', p.get('year'))
            tm = {m['metric_id']: {pkey(p): p['value'] for p in m['points']} for m in to['metrics']}
            for m in bo['metrics']:
                for p in m['points']:
                    if m['metric_id'] in tm and pkey(p) in tm[m['metric_id']]:
                        add(f"{m['zh_name']}@{p.get('label') or pkey(p)}", p['value'], tm[m['metric_id']][pkey(p)])
        elif b['op'] == 'cross_section':
            for k in ('median', 'q1', 'q3', 'min', 'max'):
                add(f'行业{k}', (bo.get('stats') or {}).get(k), (to.get('stats') or {}).get(k))
            bt, tt = bo.get('target') or {}, to.get('target') or {}
            if bt.get('available') and tt.get('available'):
                add('目标值', bt['value'], tt['value'])
                add('目标分位', bt['percentile'], tt['percentile'])
                items.append({'label': '目标排名', 'base': bt['rank'], 'target': tt['rank'], 'delta': {'value': tt['rank'] - bt['rank'], 'fraction': f"{tt['rank'] - bt['rank']}/1"}})
            add('有效样本数', num(Fraction(bo['n'])), num(Fraction(to['n'])))
        elif b['op'] == 'trend':
            for k in ('start', 'end', 'change', 'change_rate_pct'):
                add(k, bo.get(k), to.get(k))
        elif bo.get('kind') == 'expense_structure' and to.get('kind') == 'expense_structure':
            ti = {i['field']: i for i in to.get('items') or []}
            for i in bo.get('items') or []:
                if i['field'] in ti:
                    add(f"{i['zh_name']}占营收", i.get('share_of_revenue_pct'), ti[i['field']].get('share_of_revenue_pct'))
        else:  # decompose
            if self.version == OPS_VERSION:
                if not bo.get('available') or not to.get('available'):
                    reasons = '；'.join(x for x in (bo.get('reason'), to.get('reason')) if x)
                    raise ValueError('分解结果不可比较：至少一项无法计算' + (f'（{reasons}）' if reasons else ''))
                if (bo.get('kind') or '') != (to.get('kind') or ''):
                    raise ValueError(f'不同分解方法的结果不能直接相减（{bo.get("kind")} vs {to.get("kind")}）')
                if bo.get('method_version') and to.get('method_version') and bo['method_version'] != to['method_version']:
                    raise ValueError(f'分解方法版本不同，不能直接相减（{bo["method_version"]} vs {to["method_version"]}）')
                from ..decompose_methods import get_method
                if get_method(bo.get('kind')).uses_base_year:
                    span_b = bo.get('year') - bo.get('base_year')
                    span_t = to.get('year') - to.get('base_year')
                    if span_b != span_t:
                        raise ValueError(f'分解结果的变化时间跨度不同（{span_b} 年 vs {span_t} 年），不能直接相减；'
                                         '请用相同的 base_year→year 跨度分别计算')
                if (bo.get('unit') or '') != (to.get('unit') or ''):
                    raise ValueError(f'不同单位的结果不能相减（{bo.get("unit")} vs {to.get("unit")}）')
            for k in ('roe_base', 'roe_curr', 'delta_roe', 'profit_change', 'revenue_effect', 'margin_effect'):
                if k in bo or k in to:
                    add(k, bo.get(k), to.get(k))
            if self.version in G5_FIELD_VERSIONS:
                for k in ('ccc_base', 'ccc_curr', 'delta', 'start', 'end'):
                    if k in bo or k in to:
                        add(k, bo.get(k), to.get(k))
                for k in sorted(set((bo.get('contributions') or {}).keys()) | set((to.get('contributions') or {}).keys())):
                    add(f'contributions.{k}', (bo.get('contributions') or {}).get(k), (to.get('contributions') or {}).get(k))
        out = {'base': a['base']['ref'], 'target': a['target']['ref'], 'op': b['op'], 'items': items}
        return out, []


def run_program(program: dict, panel: Panel, *, template: str = 'general', version: str = OPS_VERSION,
                progress=None, prior: list[dict] | None = None, capture: dict | None = None,
                replay: bool = False, record_version: str | None = None) -> dict[str, Any]:
    """version 决定执行契约；内部后期 v6 重放仍用 record_version=g3-ops-v6 计算原摘要。"""
    if version not in (*SUPPORTED_OPS_VERSIONS, V6_LATE, V8_LATE):
        raise OpsValidationError([{'step': None, 'code': 'ops_version', 'message': f'不支持的操作集版本 {version}'}])
    errors = validate_program(program, panel, template=template, version=version, replay=replay)
    if version != OPS_VERSION and isinstance(program, dict):
        for i, st in enumerate(program.get('steps') or []):
            if isinstance(st, dict) and ((st.get('op') in V3_OPS and version in ('g1c-ops-v1', 'g1c-ops-v2'))
                                         or (st.get('op') in V5_OPS and version not in ('g1c-ops-v5', 'g3-ops-v6', 'g3-ops-v7', 'g3-ops-v8', 'g3-ops-v9', V6_LATE, V8_LATE))):
                errors.append({'step': st.get('id') or f'第 {i + 1} 步', 'code': 'ops_version',
                               'message': f'操作 {st["op"]} 在 {version} 中不存在'})
    if errors:
        raise OpsValidationError(errors)
    recorded_version = record_version or version
    runner = _Runner(panel, _sem.normalize_template(template), version)
    runner.capture = capture
    steps_out = []
    # Only independent, exact snapshot matches can be reused. Replay always runs without prior.
    reused = []
    if progress:
        progress.total = len(program['steps'])
        progress.completed = 0
    for step in program['steps']:
        if progress and progress.cancel.is_set():
            program = {**program, 'steps': program['steps'][:len(steps_out)]}
            break
        if progress:
            progress.stage = '计算 · ' + OP_SPECS[step['op']]['zh']
        cached = next((r for r in prior or [] if r['op'] in ('series', 'company_compare', 'cross_section')
                       and r['op'] == step['op'] and r['args'] == step['args']
                       and not isinstance(step['args'].get('peers'), dict)), None)
        if not cached and step['op'] == 'series' and 'period' not in step['args']:
            # A subset with identical years has the same point values and deltas. Recompute if
            # any per-metric signals might need filtering.
            a = step['args']
            for old in prior or []:
                if (old['op'] != 'series' or old['signals'] or 'period' in old['args']
                        or old['args']['company'] != a['company'] or old['args']['years'] != a['years']):
                    continue
                by_metric = {m['metric_id']: m for m in old['output']['metrics']}
                if all(m in by_metric for m in a['metrics']):
                    cached = {**old, 'output': {**old['output'], 'metrics': [by_metric[m] for m in a['metrics']]}}
                    break
        if cached:
            out, sig = deepcopy(cached['output']), deepcopy(cached['signals'])
            reused.append({'result_id': step['id'], 'parent_result_id': cached['result_id']})
        else:
            out, sig = getattr(runner, f'op_{step["op"]}')(step['args'])
        if version in VALUE_VERSIONS:
            from .values import attach
            out, sig = attach(panel, step, out, sig, runner.results)
        body = {'op': step['op'], 'args': deepcopy(step['args']), 'output': out, 'signals': sig}
        res = {'result_id': step['id'], **body, 'reason': step.get('reason'),
               'digest': _digest({**body, 'dataset': panel.dataset_sha256, 'ops_version': recorded_version})}
        if panel.currencies:  # B7-6：跨市场样本，结果标注所涉公司的币种（多币种时为 MIXED，只会是比率类结果）
            if step['op'] == 'diff_results':
                res['currency'] = runner.results[step['args']['target']['ref']].get('currency')
            else:
                res['currency'] = result_currency(
                    panel, step['args'], step['op'],
                    lambda rid: [m['code'] for m in runner.results[rid]['output'].get('members') or []])
        runner.results[step['id']] = res
        steps_out.append(res)
        if progress:
            progress.completed = len(steps_out)
    return {
        **({'reused': reused} if reused else {}),
        'ops_version': recorded_version,
        'dataset': panel.dataset_sha256,
        'template': _sem.normalize_template(template),
        'program': deepcopy(program),
        'program_digest': _digest({'program': program, 'dataset': panel.dataset_sha256, 'ops_version': recorded_version}),
        'results': steps_out,
        'signals': [{'result_id': r['result_id'], **s} for r in steps_out for s in r['signals']],
        # B7 审阅 08：币种不进数据集摘要（来自口径元数据），单独记录，复算时逐家核对
        **({'currencies': dict(sorted(panel.currencies.items()))} if panel.currencies else {}),
    }


def _v6_replay_contract(recorded: dict) -> str:
    """只从完整历史输出识别后期 v6；执行后仍逐项比对原摘要、输出、信号和证据。"""
    for result in recorded.get('results') or []:
        out = result.get('output') or {}
        if result.get('op') == 'cross_section' and 'histogram' in (out.get('stats') or {}):
            return V6_LATE
        if result.get('op') == 'company_compare':
            by_year = [y for m in out.get('metrics') or [] for y in m.get('by_year') or []]
            if any(any(k in y for k in ('median', 'q25', 'q75')) for y in by_year):
                return V6_LATE
    return 'g3-ops-v6'


def _v8_replay_contract(recorded: dict) -> str:
    """按完整历史输出区分 6bbe8c0 与 3e0b5c5 的 v8；无差异输入走任一契约结果相同。"""
    has_disclosure = False
    for result in recorded.get('results') or []:
        out = result.get('output') or {}
        if result.get('op') != 'coverage':
            continue
        if 'disclosure' in out:
            has_disclosure = True
            if 'restatement_pending_n' in (out.get('disclosure') or {}):
                return V8_LATE
        cohort = out.get('cohort') or {}
        if not has_disclosure and cohort.get('mode') == 'balanced':
            effective = [set(p.get('effective') or []) for p in cohort.get('periods') or []]
            common = sorted(set.intersection(*effective)) if effective else []
            if (cohort.get('candidates') or []) == common:
                return V8_LATE
    return 'g3-ops-v8'


def _align_early_v7_diff_order(recorded: dict, fresh: dict, dataset: str) -> list[dict[str, Any]]:
    """早期 v7 的贡献数组顺序不稳定；只允许按历史标签重排完全相同的项目并重算原版本摘要。"""
    errors: list[dict[str, Any]] = []
    fresh_by_id = {r['result_id']: r for r in fresh.get('results') or []}
    for old in recorded.get('results') or []:
        if old.get('op') != 'diff_results' or (old.get('output') or {}).get('op') != 'decompose':
            continue
        new = fresh_by_id.get(old.get('result_id'))
        if new is None:
            continue
        old_items = (old.get('output') or {}).get('items')
        new_items = (new.get('output') or {}).get('items')
        if not isinstance(old_items, list) or not isinstance(new_items, list):
            errors.append({'result_id': old.get('result_id'), 'field': 'items', 'message': '差值结果缺少项目数组'})
            continue
        old_labels = [i.get('label') for i in old_items if isinstance(i, dict)]
        new_labels = [i.get('label') for i in new_items if isinstance(i, dict)]
        if old_labels == new_labels:
            continue
        if len(old_labels) != len(old_items) or len(new_labels) != len(new_items) \
                or any(not isinstance(x, str) for x in old_labels + new_labels) \
                or len(set(old_labels)) != len(old_labels) or len(set(new_labels)) != len(new_labels) \
                or set(old_labels) != set(new_labels):
            errors.append({'result_id': old.get('result_id'), 'field': 'items',
                           'message': '差值项目的因子集合不一致、存在重复项或项目格式错误'})
            continue
        new_by_label = {i['label']: i for i in new_items}
        old_by_label = {i['label']: i for i in old_items}
        if any(_canon(old_by_label[label]) != _canon(new_by_label[label]) for label in old_labels):
            continue
        new['output']['items'] = [deepcopy(new_by_label[label]) for label in old_labels]
        body = {'op': new['op'], 'args': deepcopy(new['args']), 'output': new['output'], 'signals': new['signals']}
        new['digest'] = _digest({**body, 'dataset': dataset, 'ops_version': 'g3-ops-v7'})
    return errors


def _replay_with_contract(recorded: dict, panel: Panel, contract: str) -> dict[str, Any]:
    fresh = run_program(recorded['program'], panel, template=recorded.get('template') or 'general',
                        version=contract, replay=True,
                        record_version='g3-ops-v6' if contract == V6_LATE else recorded['ops_version'])
    mismatches: list[dict[str, Any]] = []
    if recorded.get('ops_version') == 'g3-ops-v7':
        mismatches.extend(_align_early_v7_diff_order(recorded, fresh, panel.dataset_sha256))
    if fresh['program_digest'] != recorded.get('program_digest'):
        mismatches.append({'field': 'program_digest', 'message': '程序摘要不一致'})
    # 文本证据依赖操作类型、结果编号和截止日期，均须来自实际执行过的步骤。
    if [r['result_id'] for r in recorded.get('results') or []] != [r['result_id'] for r in fresh['results']]:
        mismatches.append({'field': 'program_digest', 'message': '结果清单与执行步骤不一致'})
    if 'currencies' in recorded or fresh.get('currencies'):
        old_cur, new_cur = recorded.get('currencies') or {}, fresh.get('currencies') or {}
        for c in sorted(set(old_cur) | set(new_cur)):
            if old_cur.get(c) != new_cur.get(c):
                mismatches.append({'field': 'currency', 'company': c,
                                   'message': f'{c} 的币种与记录不一致（记录 {old_cur.get(c)}，样本 {new_cur.get(c)}）'})
    rec_by_id = {r['result_id']: r for r in recorded.get('results') or []}
    for r in fresh['results']:
        old = rec_by_id.get(r['result_id'])
        if old is None:
            mismatches.append({'result_id': r['result_id'], 'message': '记录中缺少该结果'})
            continue
        if old.get('op') != r['op'] or _canon(old.get('args')) != _canon(r['args']):
            mismatches.append({'result_id': r['result_id'], 'field': 'args', 'message': '操作或参数与重算不一致'})
        if old.get('digest') != r['digest']:
            mismatches.append({'result_id': r['result_id'], 'field': 'digest', 'message': '结果摘要不一致'})
        if old.get('currency') != r.get('currency'):
            mismatches.append({'result_id': r['result_id'], 'field': 'currency',
                               'message': f'结果币种与重算不一致（记录 {old.get("currency")}，重算 {r.get("currency")}）'})
        if _canon(old.get('output')) != _canon(r['output']):
            mismatches.append({'result_id': r['result_id'], 'field': 'output', 'message': '输出与重算不一致'})
        if _canon(old.get('signals')) != _canon(r['signals']):
            mismatches.append({'result_id': r['result_id'], 'field': 'signals', 'message': '充分性信号与重算不一致'})
    return {'ok': not mismatches, 'mismatches': mismatches, 'results_checked': len(fresh['results'])}


def replay_program(recorded: dict, blob: bytes, meta: dict | None = None) -> dict[str, Any]:
    """离线复算：v8 可尝试另一完整契约，但只有严格匹配全部原始结果才接受。"""
    panel = Panel.from_blob(blob, meta)
    if recorded.get('dataset') != panel.dataset_sha256:
        return {'ok': False, 'mismatches': [{'field': 'dataset', 'message': '样本文件与记录的数据集摘要不一致'}]}
    if recorded.get('ops_version') not in SUPPORTED_OPS_VERSIONS:
        return {'ok': False, 'mismatches': [{'field': 'ops_version', 'message': f'操作集版本 {recorded.get("ops_version")} 无法复算'}]}
    if recorded.get('ops_version') == 'g3-ops-v8':
        preferred = _v8_replay_contract(recorded)
        first = _replay_with_contract(recorded, panel, preferred)
        if first['ok']:
            return first
        alternate = V8_LATE if preferred == 'g3-ops-v8' else 'g3-ops-v8'
        second = _replay_with_contract(recorded, panel, alternate)
        return second if second['ok'] else first
    contract = _v6_replay_contract(recorded) if recorded.get('ops_version') == 'g3-ops-v6' else recorded['ops_version']
    return _replay_with_contract(recorded, panel, contract)
