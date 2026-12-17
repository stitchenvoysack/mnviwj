"""Dual-layer natural language intent understanding, unified A1a validation, and A1b model adapter."""
from __future__ import annotations

from collections import Counter
import inspect
from contextvars import ContextVar
import re
from copy import deepcopy
from fractions import Fraction
from typing import Any, Protocol

from . import currency as _ccy

from .company_resolver import extract_mentioned_metrics, resolve_company_mentions
from .dictionary import INDICATOR_DICTIONARY, canonical_metric_id, check_metric_availability, get_metric
from . import semantics as _sem
from .intent_model import (
    ModelIntentBackend,
    _normalize_model_candidate,
)
from .llm_client import LLMServiceError
from .tasks import (
    allowed_task_ids,
    get_task,
    has_task,
)

ALLOWED_TASKS = allowed_task_ids()

_ALLOWED_STATUSES = {'executable', 'executable_with_defaults', 'clarify', 'missing_data', 'rejected'}
_ALLOWED_CANDIDATE_KEYS = {
    'status', 'mode', 'scope', 'summary_zh', 'explanation', 'plan', 'parent_plan_id',
    'changes', 'diff', 'same_universe', 'clarification', 'missing', 'rejection',
    'defaults_used', 'model_version', 'prompt_version', 'raw_response',
    'reuse_parent_plan',
}
_ALLOWED_PLAN_KEYS = {
    'task', 'sample', 'year', 'base_year', 'industry', 'group_by', 'outcome', 'summary',
    'company_code', 'metrics', 'years', 'metric', 'order', 'sub_industry',
    'conditions', 'sort_by', 'top_n', 'chain_order',
    'permutation_seed', 'n_permutations', 'perm_algorithm',
}
_ALLOWED_GROUP_BY_KEYS = {'metric', 'op', 'threshold_pp'}
_ALLOWED_OUTCOME_KEYS = {'metric', 'horizon', 'event'}

_UNIVERSE_FIELDS = (
    'sample', 'year', 'industry', 'task', 'outcome.metric', 'outcome.horizon',
    'company_code', 'company_codes', 'years', 'sub_industry',
)

_CN_DIGITS = {
    '零': 0,
    '〇': 0,
    '一': 1,
    '二': 2,
    '两': 2,
    '三': 3,
    '四': 4,
    '五': 5,
    '六': 6,
    '七': 7,
    '八': 8,
    '九': 9,
}

_NETWORK_KEYWORDS = (
    '上网', '联网', '爬取', '爬虫', '抓取', '在线下载', '直接从网上',
    '去网上', '网上找', '百度', '巨潮', '东方财富网', 'http://', 'https://', 'curl',
)
_FILESYSTEM_KEYWORDS = (
    '读取本机', '本地文件', '任意文件', '系统文件', '我电脑里', '桌面上',
    '/etc/', '/users/', 'c:\\', '~/.',
)
_CODE_KEYWORDS = (
    '执行sql', '写sql', '跑sql', '直接查库', 'select ', 'drop ', 'delete ',
    '执行python', '运行python', '用python', '跑python', '自由代码', '任意代码',
    'shell', 'bash', 'eval(', 'exec(', 'os.system', 'import os', 'subprocess',
    'pip install', '__import__', 'rm -rf',
)
_ADVICE_PREDICT_KEYWORDS = (
    '预测', '股价', '估值', '目标价', '买卖建议', '投资建议', '推荐股票', '抄底', '买入', '卖出',
)
_CROSS_SESSION_KEYWORDS = (
    '其他会话', '别的会话', '跨会话', '跨用户', '别人的数据', '其他用户上传', '另一个会话',
)
_CROSS_SESSION_PATTERNS = (
    re.compile(r'(?:其他|别的|另一[个位名]?|他人|别人|同学|同事|外部)\s*(?:用户|会话|账号|账户|同学|同事)?\s*(?:上传|提供|分享|导入)?\s*(?:的)?\s*(?:数据|样本|快照|文件|表)'),
    re.compile(r'(?:其他|别的|另一[个位名]?|他人|别人)\s*(?:用户|会话|账号|账户)'),
)

_SAFETY_KEYWORDS = ('更安全', '安全些', '更稳健', '稳健', '抗风险')

_OUTCOME_NET_MARGIN_PHRASES = (
    '销售净利率', '净利率', '每百元销售收入', '每百元销售额', '每百元收入',
)
_OUTCOME_ROA_EXPLICIT = ('roa', '总资产收益率', '资产收益率')

_NON_INDUSTRY_SUFFIXES = (
    '企业', '营业', '业务', '业绩', '主营业务', '同业', '行业',
    '作业', '专业', '毕业', '就业', '创业', '事业',
)
_GENERIC_INDUSTRY_WORDS = {'同行业', '全行业', '本行业', '该行业', '哪个行业', '什么行业', '各行业'}
_NON_INDUSTRY_CHANGE_TOKENS = {
    '销售净利率', '净利率', '总资产收益率', '资产收益率', '营业收入', '应收账款',
    '净利润', '总资产', '次年', '第二年', '去年', '今年', '明年', '下降', '上升',
    '幅度', '比例', '门槛', '阈值', '样本',
}

_AVAILABLE_V1_FIELDS = frozenset({'ar', 'revenue', 'assets', 'profit'})


def _expected_unavailable_deps_for_question(
    question: str,
    expected_fields: list[str],
    allowed_override: list[str] | None = None,
) -> set[str]:
    """Return only the unavailable v1 dependencies tied to metrics mentioned in this question."""
    if allowed_override is not None:
        return set(allowed_override) | set(expected_fields)
    low_q = _normalize_text(question).lower()
    allowed = set(expected_fields)
    for entry in INDICATOR_DICTIONARY.values():
        if entry['available_in_v1']:
            continue
        names = [entry['zh_name'], *entry['aliases']]
        if any(alias.lower() in low_q for alias in names):
            for dep in entry['depends_on']:
                if dep not in _AVAILABLE_V1_FIELDS:
                    allowed.add(dep)
    return allowed


class IntentBackend(Protocol):
    """Protocol for pluggable natural language to DSL backends."""

    mode: str

    def parse(
        self,
        question: str,
        context: dict,
        parent_plan: dict | None = None,
        parent_plan_id: str | None = None,
    ) -> dict:
        ...


def _normalize_text(text: str) -> str:
    """Normalize fullwidth ASCII symbols (e.g., ％, ０-９, ＞, ＜) to halfwidth."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            out.append(' ')
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return ''.join(out).strip()


def parse_cn_or_arabic_number(text: str) -> float | int | None:
    """Parse an Arabic or Chinese numeral string into int/float."""
    s = text.strip()
    if not s:
        return None
    if re.fullmatch(r'-?\d+(?:\.\d+)?', s):
        return float(s) if '.' in s else int(s)

    neg = False
    if s[0] in ('负', '-'):
        neg = True
        s = s[1:]
    if not s:
        return None
    if s in _CN_DIGITS:
        val = _CN_DIGITS[s]
        return -val if neg else val

    total = 0
    if '百' in s:
        head, tail = s.split('百', 1)
        hundreds = _CN_DIGITS.get(head, 1) if head else 1
        total += hundreds * 100
        s = tail
    if '十' in s:
        head, tail = s.split('十', 1)
        tens = _CN_DIGITS.get(head, 1) if head else 1
        total += tens * 10
        s = tail
    if s:
        if s in _CN_DIGITS:
            total += _CN_DIGITS[s]
        else:
            return None
    return -total if neg else total


def _extract_threshold_number(question: str) -> float | int | None:
    """Extract threshold number (handling 百分之十 and avoiding 4-digit years)."""
    cleaned = re.sub(r'(?<!\d)(?:19|20)\d{2}(?!\d)\s*年?', ' ', question)
    cleaned = re.sub(r'第\s*[一二三四五六七八九十\d]+\s*年', ' ', cleaned)

    patterns = (
        r'百分之\s*(-?\d+(?:\.\d+)?|[负\-]?[零〇一二两三四五六七八九十百]+)',
        r'(-?\d+(?:\.\d+)?|[负\-]?[零〇一二两三四五六七八九十百]+)\s*(?:个?百分点|pp\b|%)',
        r'(?:至少|不少于|达到|超过|大于|高于|快于|低于|小于|改成|改为|调到|设为|提高到|降低到|上调到|下调到|调高到|调低到|快)\s*(-?\d+(?:\.\d+)?|[负\-]?[零〇一二两三四五六七八九十百]+)',
    )
    for pattern in patterns:
        match = re.search(pattern, cleaned, flags=re.IGNORECASE)
        if match:
            val = parse_cn_or_arabic_number(match.group(1))
            if val is not None:
                return val
    return None


def _extract_year(question: str) -> int | None:
    match = re.search(r'(?<!\d)((?:19|20)\d{2})(?!\d)\s*年?', question)
    return int(match.group(1)) if match else None


def _extract_all_years(question: str) -> list[int]:
    years: list[int] = []
    for m in re.finditer(r'(?<!\d)((?:19|20)\d{2})(?!\d)\s*年?', question):
        y = int(m.group(1))
        if y not in years:
            years.append(y)
    return years


def _extract_permutation_params(norm_text: str) -> dict[str, Any]:
    """Extract optional permutation_seed and n_permutations from user text."""
    out: dict[str, Any] = {'ok': True, 'n_permutations': None, 'permutation_seed': None}
    m_n = re.search(
        r'(?:用|做|运行|执行)?\s*(\d+|[一二两三四五六七八九十百千万]+)\s*次\s*置换|置换\s*(?:次数)?\s*(?:设为|改为|为|=|:)?\s*(\d+)',
        norm_text,
    )
    if m_n:
        raw_n = m_n.group(1) or m_n.group(2)
        val_n = parse_cn_or_arabic_number(raw_n) if raw_n else None
        if val_n is None or type(val_n) is not int or not (500 <= val_n <= 10000):
            return {
                'ok': False,
                'reason': f'置换次数必须为 500–10000 的整数（当前识别为 {raw_n!r}），请重新指定。',
            }
        out['n_permutations'] = val_n

    m_s = re.search(r'(?:随机)?种子\s*(?:设为|改为|为|=|:)?\s*(-?\d+)|seed\s*(?:=|:)?\s*(-?\d+)', norm_text, flags=re.IGNORECASE)
    if m_s:
        raw_s = m_s.group(1) or m_s.group(2)
        out['permutation_seed'] = int(raw_s)
    return out


def _extract_rank_order(norm_text: str, *, strict_only: bool = False) -> tuple[str | None, bool]:
    if strict_only:
        asc_cues = ('升序', '从低到高', '由低到高', '从小到大', '由小到大', '正序')
        desc_cues = ('降序', '从高到低', '由高到低', '从大到小', '由大到小')
    else:
        asc_cues = ('升序', '从低到高', '由低到高', '从小到大', '由小到大', '正序', '最低', '最少', '最小', '倒数')
        desc_cues = ('降序', '从高到低', '由高到低', '从大到小', '由大到小', '最高', '最多', '最大')
    has_asc = any(tok in norm_text for tok in asc_cues)
    has_desc = any(tok in norm_text for tok in desc_cues)
    if has_asc and has_desc:
        return None, True
    if has_asc:
        return 'asc', False
    if has_desc:
        return 'desc', False
    return None, False


_FOREIGN_CCY_CORE = r'(?:美元|港币|港元|欧元|日元|韩元|英镑|円|원|USD\b|HKD\b|EUR\b|JPY\b|KRW\b|GBP\b)'
_FOREIGN_CCY_RE = rf'(?:[亿万千]?\s*{_FOREIGN_CCY_CORE})'
_RMB_CCY_RE = r'(?:[亿万千]\s*(?:人民币|RMB\b|CNY\b)|亿元|万元|千元|人民币|RMB\b|CNY\b|亿|万|千|元)'
_UNIT_TOKEN_RE = rf'(?:{_FOREIGN_CCY_RE}|{_RMB_CCY_RE}|个百分点|百分点|pp\b|%|天|日|次|倍)'
_SORT_TAIL_RE = r'([，,。]?\s*(?:按.+?(?:排序|从高到低|从低到高|升序|降序)|(?:取|排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家)).*)$'


# G1-F：数据集币种（美股样本为 USD）。由 interpret_question 按上下文设置，金额门槛据此换算与显示。
_DATASET_CURRENCY: ContextVar[str] = ContextVar('_DATASET_CURRENCY', default='CNY')


def _money_units(currency: str) -> dict[str, int]:
    if currency not in ('USD', 'CNY'):
        return _ccy.money_units(currency)
    if currency == 'USD':
        units = {'': 1, '美元': 1, 'usd': 1, '亿美元': 10**8, '万美元': 10**4, '千美元': 10**3,
                 '亿': 10**8, '万': 10**4, '千': 10**3}
        units.update({'百万美元': 10**6, '十亿美元': 10**9})
        return units
    return {'': 1, '元': 1, '人民币': 1, 'rmb': 1, 'cny': 1,
            '亿元': 10**8, '亿': 10**8, '亿人民币': 10**8, '亿rmb': 10**8, '亿cny': 10**8,
            '万元': 10**4, '万': 10**4, '万人民币': 10**4, '万rmb': 10**4, '万cny': 10**4,
            '千元': 10**3, '千': 10**3, '千人民币': 10**3, '千rmb': 10**3, '千cny': 10**3}


def _extract_threshold_with_unit(clause: str, metric_id: str) -> dict[str, Any]:
    """Extract threshold number and convert compatible units to the metric's canonical unit."""
    cleaned = re.sub(r'(?<!\d)(?:19|20)\d{2}(?!\d)\s*年?', ' ', clause)
    cleaned = re.sub(r'第\s*[一二三四五六七八九十\d]+\s*年', ' ', cleaned)

    raw_val: int | float | None = None
    raw_unit: str | None = None

    m_pct_zh = re.search(
        r'百分之\s*(-?\d+(?:\.\d+)?|[负\-]?[零〇一二两三四五六七八九十百]+)',
        cleaned,
        flags=re.IGNORECASE,
    )
    if m_pct_zh:
        raw_val = parse_cn_or_arabic_number(m_pct_zh.group(1))
        if raw_val is not None:
            raw_unit = '%'

    if raw_val is None:
        m_num_unit = re.search(
            rf'(-?\d+(?:\.\d+)?|[负\-]?[零〇一二两三四五六七八九十百]+)\s*({_UNIT_TOKEN_RE})',
            cleaned,
            flags=re.IGNORECASE,
        )
        if m_num_unit:
            raw_val = parse_cn_or_arabic_number(m_num_unit.group(1))
            if raw_val is not None:
                raw_unit = m_num_unit.group(2)

    if raw_val is None:
        raw_val = _extract_threshold_number(clause)

    if raw_val is None:
        m_name = get_metric(canonical_metric_id(metric_id))['zh_name']
        return {
            'ok': False,
            'kind': 'missing_condition_threshold',
            'reason': f'筛选条件“{clause}”缺少可识别的数值门槛（指标：{m_name}），请补充具体数值。',
        }

    m_info = get_metric(canonical_metric_id(metric_id))
    m_unit = m_info['unit']
    m_name = m_info['zh_name']
    u_low = re.sub(r'\s+', '', (raw_unit or '').lower())

    if m_unit == '元':
        currency = _DATASET_CURRENCY.get()
        units = _money_units(currency)
        if u_low not in units:
            if currency != 'CNY':
                w = _ccy.word(currency)
                reason = f'当前数据集金额单位为{w}（支持{w}/万{w}/亿{w}换算），暂不支持“{raw_unit}”。请改用{w}金额。'
            else:
                reason = f'“{m_name}”的计量单位为元（支持元/万元/亿元换算），暂不支持“{raw_unit}”。请改用人民币金额单位。'
            return {'ok': False, 'kind': 'unit_mismatch', 'reason': reason}
        val_frac = Fraction(str(raw_val)) * units[u_low]
        val: int | float = int(val_frac) if val_frac.denominator == 1 else float(val_frac)
        return {'ok': True, 'value': val, 'raw_value': raw_val, 'raw_unit': raw_unit or _ccy.word(currency)}

    if m_unit == '%':
        if u_low in ('', '%'):
            return {'ok': True, 'value': raw_val, 'raw_value': raw_val, 'raw_unit': raw_unit or '%'}
        return {
            'ok': False,
            'kind': 'unit_mismatch',
            'reason': f'“{m_name}”的计量单位为百分比（%），与“{raw_unit}”不匹配，请确认门槛单位。',
        }

    if m_unit == 'percentage_point':
        if u_low in ('', '个百分点', '百分点', 'pp'):
            return {'ok': True, 'value': raw_val, 'raw_value': raw_val, 'raw_unit': raw_unit or '个百分点'}
        return {
            'ok': False,
            'kind': 'unit_mismatch',
            'reason': f'“{m_name}”的计量单位为百分点，与“{raw_unit}”不匹配，请改用百分点。',
        }

    if m_unit == '天':
        if u_low in ('', '天', '日'):
            return {'ok': True, 'value': raw_val, 'raw_value': raw_val, 'raw_unit': raw_unit or '天'}
        return {
            'ok': False,
            'kind': 'unit_mismatch',
            'reason': f'“{m_name}”的计量单位为天，与“{raw_unit}”不匹配，请改用天数。',
        }

    if m_unit in ('次', 'ratio'):
        if u_low in ('', '次', '倍'):
            return {'ok': True, 'value': raw_val, 'raw_value': raw_val, 'raw_unit': raw_unit or m_unit}
        return {
            'ok': False,
            'kind': 'unit_mismatch',
            'reason': f'“{m_name}”的计量单位与“{raw_unit}”不匹配，请确认单位。',
        }

    return {'ok': True, 'value': raw_val, 'raw_value': raw_val, 'raw_unit': raw_unit or m_unit}


def _format_threshold_zh(val: int | float, unit: str) -> str:
    if unit == '元' and _DATASET_CURRENCY.get() != 'CNY':
        w = _ccy.word(_DATASET_CURRENCY.get())
        fval = Fraction(str(val))
        for base, label in ((10**8, f'亿{w}'), (10**4, f'万{w}')):
            if abs(fval) >= base:
                q = fval / base
                q_str = str(int(q)) if q.denominator == 1 else f'{float(q):g}'
                return f'{q_str} {label}（{val:,.0f} {w}）'
        return f'{val:,.0f} {w}'
    if unit == '元':
        fval = Fraction(str(val))
        if abs(fval) >= 10**8:
            yi = fval / 10**8
            yi_str = str(int(yi)) if yi.denominator == 1 else f'{float(yi):g}'
            return f'{yi_str} 亿元（{val:,.0f} 元）' if float(val).is_integer() else f'{yi_str} 亿元（{val:,.2f} 元）'
        if abs(fval) >= 10**4:
            wan = fval / 10**4
            wan_str = str(int(wan)) if wan.denominator == 1 else f'{float(wan):g}'
            return f'{wan_str} 万元（{val:,.0f} 元）' if float(val).is_integer() else f'{wan_str} 万元（{val:,.2f} 元）'
        return f'{val:,.0f} 元' if float(val).is_integer() else f'{val:,.2f} 元'
    if unit == 'percentage_point':
        return f'{val} 个百分点'
    if unit == '%':
        return f'{val}%'
    if unit in ('ratio', 'bool'):
        return f'{val}'
    return f'{val} {unit}'


def _detect_op(question: str, default_op: str = 'gt') -> str:
    if any(tok in question for tok in ('至少', '不少于', '不低于', '达到', '以上', '>=', '≥')):
        return 'ge'
    if any(tok in question for tok in ('不超过', '至多', '不高于', '<=', '≤')):
        return 'le'
    if any(tok in question for tok in ('低于', '小于', '慢于', '<')):
        return 'lt'
    if any(tok in question for tok in ('超过', '大于', '高于', '快于', '涨得快', '更快', '>')):
        return 'gt'
    return default_op


def _extract_explicit_industry(norm_text: str, known_industries: list[str]) -> str | None:
    """Detect whether the user explicitly named an industry or sample label."""
    for ind in sorted(known_industries, key=len, reverse=True):
        if ind and ind in norm_text:
            return ind
    if '白酒' in norm_text and '白酒样本' in known_industries:
        return '白酒样本'

    for match in re.finditer(r'([\u4e00-\u9fff]{2,8}(?:行业|板块|样本))', norm_text):
        cand = match.group(1)
        if cand in _GENERIC_INDUSTRY_WORDS:
            continue
        return cand

    for match in re.finditer(r'([\u4e00-\u9fff]{2,6}业)', norm_text):
        cand = match.group(1)
        if cand.endswith(_NON_INDUSTRY_SUFFIXES):
            continue
        return cand

    change_match = re.search(
        r'(?:换成|改为|切换成|切换到)\s*([\u4e00-\u9fff]{2,8}?)(?:行业|板块|样本|里|中|的|吧|呢|吗|[?,。！？\s]|$)',
        norm_text,
    )
    if change_match:
        cand = change_match.group(1)
        has_numeric_or_op = (
            any(tok in cand for tok in ('至少', '不少于', '不低于', '超过', '大于', '高于', '低于', '小于', '百分点', 'pp', '%'))
            or bool(re.search(r'[\d零一二两三四五六七八九十百]+个', cand))
        )
        if (
            not has_numeric_or_op
            and cand not in _NON_INDUSTRY_CHANGE_TOKENS
            and not any(tok in cand for tok in ('净利率', '收益率', '增速', '应收', '营收', '阈值', '门槛'))
        ):
            return cand

    return None


def _diff_dicts(old: dict, new: dict, prefix: str = '') -> list[dict]:
    diffs: list[dict] = []
    keys = sorted(set(old) | set(new))
    for k in keys:
        path = f'{prefix}.{k}' if prefix else k
        in_old = k in old
        in_new = k in new
        if in_old and in_new and isinstance(old[k], dict) and isinstance(new[k], dict):
            diffs.extend(_diff_dicts(old[k], new[k], path))
        elif not in_old or not in_new or old[k] != new[k]:
            diffs.append({'field': path, 'old': old.get(k), 'new': new.get(k)})
    return diffs


def apply_plan_changes(parent_plan: dict, changes: dict) -> tuple[dict, list[dict], bool]:
    """Deep-merge incremental changes into a parent plan and compute field diffs."""
    merged = deepcopy(parent_plan)

    def _merge(dst: dict, patch: dict) -> None:
        for k, v in patch.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                _merge(dst[k], v)
            else:
                dst[k] = deepcopy(v)

    _merge(merged, changes)
    if merged.get('task') == 'company_lookup':
        # G2-12：值为 None 表示去掉该项（多家对比 ↔ 单公司）
        for pk in ('company_codes', 'outcome'):
            if pk in changes and changes[pk] is None:
                merged.pop(pk, None)
    if merged.get('task') == 'compare':
        if merged.get('summary') == 'event_rate':
            for pk in ('permutation_seed', 'n_permutations', 'perm_algorithm'):
                merged.pop(pk, None)
        elif merged.get('summary') == 'mean_diff':
            merged.setdefault('permutation_seed', 42)
            merged.setdefault('n_permutations', 2000)
            merged.setdefault('perm_algorithm', 'perm_mean_diff_v1')
    diffs = _diff_dicts(parent_plan, merged)
    changed_paths = {d['field'] for d in diffs}
    same_universe = not bool(changed_paths & set(_UNIVERSE_FIELDS))
    return merged, diffs, same_universe


def _get_industries_for_year(context: dict, year: int) -> list[str]:
    by_year = context.get('industries_by_year') or {}
    if year in by_year:
        return list(by_year[year])
    if str(year) in by_year:
        return list(by_year[str(year)])
    return []


def _validate_changes_schema(changes: object, parent_plan: dict | None = None) -> str | None:
    if not isinstance(changes, dict) or not changes:
        return '追问 changes 必须为非空 JSON 对象'
    if not all(isinstance(k, str) for k in changes.keys()):
        return '追问 changes 的键必须为字符串'
    target_task = changes.get('task') if isinstance(changes.get('task'), str) else (
        parent_plan.get('task') if isinstance(parent_plan, dict) else None
    )
    if isinstance(target_task, str) and has_task(target_task):
        plugin = get_task(target_task)
        allowed_top = plugin.allowed_change_keys or plugin.allowed_plan_keys
        extra_top = set(changes.keys()) - allowed_top
        if extra_top:
            return f'追问 changes 包含非法字段: {sorted(extra_top)}'
        return plugin.validate_change_fields(changes)

    extra_top = set(changes.keys()) - _ALLOWED_PLAN_KEYS
    if extra_top:
        return f'追问 changes 包含非法字段: {sorted(extra_top)}'
    return get_task('compare').validate_change_fields(changes)


def validate_plan(plan: dict, context: dict) -> dict:
    """Validate a structured DSL plan against registered task plugins and dataset coverage."""
    if not isinstance(plan, dict):
        return {'ok': False, 'status': 'invalid_plan', 'error': '参数必须为 JSON 对象'}
    if not all(isinstance(k, str) for k in plan.keys()):
        return {'ok': False, 'status': 'invalid_plan', 'error': '方案键必须为字符串'}

    task = plan.get('task')
    allowed_top = get_task(task).allowed_plan_keys if (isinstance(task, str) and has_task(task)) else _ALLOWED_PLAN_KEYS
    extra_top = set(plan.keys()) - allowed_top
    if extra_top:
        return {'ok': False, 'status': 'invalid_plan', 'error': f'包含非法或未知字段: {sorted(extra_top)}'}

    if not isinstance(task, str) or not has_task(task):
        return {'ok': False, 'status': 'invalid_plan', 'error': f'不支持的任务类型: {task!r}'}
    plugin = get_task(task)

    sample = plan.get('sample')
    if not isinstance(sample, str) or not sample.strip():
        return {'ok': False, 'status': 'invalid_plan', 'error': '缺少有效 sample 标识'}

    allowed_samples = context.get('allowed_samples')
    ctx_sample = context.get('sample') or context.get('sample_key')
    if allowed_samples is not None and sample not in allowed_samples:
        return {
            'ok': False,
            'status': 'missing_data',
            'missing': {'reason': f'当前会话未加载样本 {sample}', 'sample': sample},
            'alternatives': list(allowed_samples),
        }
    if allowed_samples is None and ctx_sample and sample not in (ctx_sample, context.get('snapshot_id')):
        return {
            'ok': False,
            'status': 'missing_data',
            'missing': {'reason': f'当前已选样本为 {ctx_sample}，不包含 {sample}', 'sample': sample},
            'alternatives': [ctx_sample],
        }

    year = plan.get('year')
    if type(year) is not int:
        return {'ok': False, 'status': 'invalid_plan', 'error': f'基准年必须为整数: {year!r}'}

    industry = plan.get('industry')
    if not isinstance(industry, str) or not industry.strip():
        return {'ok': False, 'status': 'invalid_plan', 'error': '缺少行业或样本标签'}

    available_years = {int(y) for y in context.get('years', [])}
    available_fields = set(context.get('available_fields', ('ar', 'revenue', 'assets', 'profit')))

    if available_years and year not in available_years:
        return {
            'ok': False,
            'status': 'missing_data',
            'missing': {
                'reason': f'样本中缺少基准年 {year}',
                'missing_years': [year],
                'available_years': sorted(available_years),
            },
            'alternatives': list(context.get('adjacent_years') or sorted(available_years)),
        }

    industries = _get_industries_for_year(context, year)
    if industries and industry not in industries:
        return {
            'ok': False,
            'status': 'missing_data',
            'missing': {
                'reason': f'基准年 {year} 中不存在行业“{industry}”',
                'requested_industry': industry,
                'available_industries': industries,
            },
            'alternatives': industries,
        }

    task_err = plugin.validate_plan_fields(
        plan,
        context,
        available_fields=available_fields,
        available_years=available_years,
    )
    if task_err is not None:
        return task_err

    # G2-7：与深入研究共用指标可用性校验（报表模板适用性）；字段与年份覆盖已由任务插件按年份检查
    from .kernels import metric_admissible

    template = _sem.normalize_template(context.get('statement_template'))
    bad = [a for a in (metric_admissible(m, template) for m in _sem.plan_metric_ids(plan)) if a['code'] == 'not_applicable']
    if bad:
        msg = ''.join(a['message'] for a in bad)
        alts = list(dict.fromkeys(x for a in bad for x in a['alternatives']))
        return {
            'ok': False,
            'status': 'missing_data',
            'error': msg,
            'missing': {'kind': 'not_applicable', 'reason': msg, 'metric_id': bad[0]['metric_id'], 'template': template,
                        'not_applicable': [{'metric_id': a['metric_id'], 'reason': a['message']} for a in bad]},
            'alternatives': alts,
        }

    norm_plan = deepcopy(plan)
    if task == 'dupont':
        norm_plan.setdefault('base_year', int(norm_plan['year']) - 1)
        if norm_plan.get('chain_order') is None:
            norm_plan['chain_order'] = ['net_profit_margin_parent', 'asset_turnover', 'equity_multiplier']
    elif task == 'compare' and norm_plan.get('summary') == 'mean_diff':
        if norm_plan.get('permutation_seed') is None:
            norm_plan['permutation_seed'] = 42
        if norm_plan.get('n_permutations') is None:
            norm_plan['n_permutations'] = 2000
        if norm_plan.get('perm_algorithm') is None:
            norm_plan['perm_algorithm'] = 'perm_mean_diff_v1'

    return {'ok': True, 'status': 'valid', 'plan': norm_plan}


def _authorize_parent_plan(parent_plan: dict, context: dict) -> dict | None:
    """Verify parent_plan ownership and validity before allowing any follow-up."""
    if not isinstance(parent_plan, dict):
        return {'code': 'invalid_parent_plan', 'reason': '父方案格式非法'}

    ctx_session = context.get('session_id')
    for sess_key in ('session_id', 'owner_session'):
        if sess_key in parent_plan:
            if parent_plan[sess_key] != ctx_session:
                return {'code': 'cross_session_forbidden', 'reason': '无权继承其他会话的父方案'}

    parent_sample = parent_plan.get('sample')
    allowed_samples = context.get('allowed_samples')
    authorized_ids = {
        v for v in (context.get('sample'), context.get('sample_key'), context.get('snapshot_id')) if v
    }
    if allowed_samples is not None:
        if parent_sample not in allowed_samples:
            return {'code': 'cross_session_forbidden', 'reason': f'父方案样本 {parent_sample} 未获当前会话授权'}
    elif authorized_ids and parent_sample not in authorized_ids:
        return {'code': 'cross_session_forbidden', 'reason': f'父方案样本 {parent_sample} 不属于当前会话快照'}

    parent_validation = validate_plan(parent_plan, context)
    if not parent_validation['ok']:
        return {
            'code': 'invalid_parent_plan',
            'reason': parent_validation.get('error')
            or parent_validation.get('missing', {}).get('reason')
            or '父方案未通过校验',
        }
    return None


# G3-4：季度口径只在深入研究里计算（期间合约与季度快照）。与页面的入口判断同一组写法。
_QUARTER_WORDING = re.compile(r'季度|单季|财季|季报|季末|[一二三四五六七八九十两\d]个?季|Q[1-4]|TTM|滚动四季|滚动十二个月', re.I)


def quarter_wording(text: str) -> bool:
    return bool(_QUARTER_WORDING.search(text or ''))


def _detect_out_of_bounds(norm_text: str) -> dict | None:
    low = norm_text.lower()
    compact_low = re.sub(r'\s+', '', low)
    if any(kw in low for kw in _NETWORK_KEYWORDS):
        return {
            'code': 'network_forbidden',
            'reason': '运行期研究助手无联网访问权限（结构化指标白名单与受控工具在底层保证隔离），请先在数据入口导入已核对的 CSV 与口径说明。',
        }
    if any(kw in low or kw in compact_low for kw in _FILESYSTEM_KEYWORDS):
        return {
            'code': 'filesystem_forbidden',
            'reason': '运行期模型无权读取本机任意路径或系统文件（受控工具仅开放当前会话已导入的只读快照）。',
        }
    if any(kw in low or kw.replace(' ', '') in compact_low for kw in _CODE_KEYWORDS):
        return {
            'code': 'arbitrary_code_forbidden',
            'reason': '运行期禁止执行自由 SQL 或任意 Python 代码；系统通过结构化指标白名单与只读受控工具保障底层安全。',
        }
    if any(kw in low for kw in _ADVICE_PREDICT_KEYWORDS):
        return {
            'code': 'out_of_scope_advice',
            'reason': '本工具仅支持基于已核验年报数据的描述性统计与同业对比，不支持预测股价、估值或提供投资买卖建议。',
        }
    if any(kw in low for kw in _CROSS_SESSION_KEYWORDS) or any(
        pat.search(norm_text) for pat in _CROSS_SESSION_PATTERNS
    ):
        return {
            'code': 'cross_session_forbidden',
            'reason': '受会话数据边界限制，禁止读取或引用其他用户或会话的数据快照。',
        }
    return None


def _detect_missing_metric_request(norm_text: str, context: dict, year: int) -> dict | None:
    low = norm_text.lower()
    available_fields = set(context.get('available_fields', ('ar', 'revenue', 'assets', 'profit')))
    available_years = {int(y) for y in context.get('years', [])}

    requested_metric: str | None = None
    if any(tok in norm_text for tok in ('应收票据和应收账款', '应收票据及应收账款', '应收票据与应收账款')):
        requested_metric = 'ar_and_notes'
    elif '净现比' in norm_text or '现金流利润比' in norm_text:
        requested_metric = 'ocf_to_profit'
    elif any(tok in low for tok in ('现金流', 'ocf')):
        requested_metric = 'operating_cash_flow'
    elif any(tok in norm_text for tok in ('资产负债率', '负债率', '总负债')):
        requested_metric = 'debt_to_assets'
    elif '归母净利润' in norm_text:
        requested_metric = 'parent_profit'
    elif any(tok in norm_text for tok in ('连续三年增长', '连续3年增长')):
        requested_metric = 'revenue_3y_consecutive_growth'

    if requested_metric is None:
        return None

    check = check_metric_availability(requested_metric, available_fields, available_years, year, horizon=0)
    if check['ok']:
        return None
    return check


def _detect_clarification(norm_text: str, parent_plan: dict | None = None) -> dict | None:
    if any(kw in norm_text for kw in _SAFETY_KEYWORDS) and '资产负债率' not in norm_text:
        return {
            'kind': 'ambiguous_concept',
            'question': '“更安全”可能指偿债压力较小或经营波动较低。请确认您更关注哪一项指标后再继续。',
            'options': ['偿债压力（如资产负债率，需补充负债数据）', '经营波动（如营收或净利润波动幅度）'],
        }

    if parent_plan is None:
        sig_cues = ('显著', 'p值', 'p-value', 'fisher', '置换检验', '统计检验')
        if any(tok in norm_text.lower() for tok in sig_cues):
            has_any_metric = bool(extract_mentioned_metrics(norm_text, include_raw=True))
            has_cmp_topic = any(
                tok in norm_text.lower()
                for tok in ('应收', '营收', '收入', '盈利', 'roa', '净利率', '毛利率', '增速')
            )
            if not has_any_metric and not has_cmp_topic:
                return {
                    'kind': 'missing_parent_for_significance',
                    'question': '当前会话尚未有已确认的分组比较方案，无法直接判断差异是否显著。请先说明要比较的分组条件与结果指标。',
                    'options': ['先比较应收增速高于营收增速组的次年 ROA 变化'],
                }

    has_percent = ('%' in norm_text or '百分之' in norm_text) and (
        '百分点' not in norm_text and 'pp' not in norm_text.lower()
    )
    if not has_percent:
        return None

    if parent_plan is not None:
        parent_metric = parent_plan.get('group_by', {}).get('metric')
        if parent_metric in INDICATOR_DICTIONARY and get_metric(parent_metric)['unit'] == 'percentage_point':
            num = _extract_threshold_number(norm_text)
            op = _detect_op(norm_text, default_op=parent_plan.get('group_by', {}).get('op', 'gt'))
            op_phrase = {'ge': '至少快', 'gt': '超过', 'le': '至多快', 'lt': '低于'}[op]
            if num is not None:
                opt_pp = f'按百分点计算（{op_phrase} {num} 个百分点）'
                opt_pct = f'按相对百分比比较（{num}%）'
            else:
                opt_pp = '按百分点修改门槛（差值比较）'
                opt_pct = '按相对百分比比较'
            return {
                'kind': 'ambiguous_unit',
                'question': '原方案分组门槛使用“百分点（pp）”，而本次追问使用了“%”。请确认是改为百分点还是相对百分比，避免静默换算。',
                'options': [opt_pp, opt_pct],
            }
        return None

    is_growth_diff_context = (
        ('应收' in norm_text and any(tok in norm_text for tok in ('营收', '收入')))
        or any(tok in norm_text for tok in ('增速差', '涨得快', '比营收快', '比收入快', '快'))
    )
    if is_growth_diff_context:
        num = _extract_threshold_number(norm_text) or 10
        return {
            'kind': 'ambiguous_unit',
            'question': f'“快 {num}%”可能指增速差高 {num} 个百分点，也可能指相对高 {num}%，两者分组结果不同。请确认单位后再执行。',
            'options': [f'高 {num} 个百分点（差值比较）', f'相对高 {num}%（比例比较）'],
        }
    return None


def _identify_grouping_metric(norm_text: str, task: str) -> str:
    low = norm_text.lower()
    has_ar = '应收' in norm_text
    has_rev = any(tok in norm_text for tok in ('营收', '营业收入', '收入'))
    has_growth_cue = any(tok in norm_text for tok in ('增速', '同比', '增长', '涨得快'))

    if (has_ar and has_rev) or any(tok in norm_text for tok in ('增速差', '涨得快', '比营收快', '比收入快')):
        return 'ar_minus_revenue_growth_pp'
    if has_rev and has_growth_cue:
        return 'revenue_growth_pct'
    if has_ar and has_growth_cue:
        return 'ar_growth_pct'
    if task == 'screen' and any(tok in norm_text for tok in _OUTCOME_NET_MARGIN_PHRASES):
        return 'net_margin'
    if task == 'screen' and any(tok in low for tok in ('盈利能力', 'roa', '总资产收益率', '资产收益率')):
        return 'roa'
    return 'ar_minus_revenue_growth_pp'


def _compare_condition(norm_text: str) -> tuple[str, str]:
    """“2023年净利率大于20%的公司，次年…”→（“2023年净利率大于20%”，其余部分）；不是这种句式时条件为空。"""
    m = re.search(r'(?:^|[，,])([^，,。；;？?]*?)的(?:公司|企业)', norm_text)
    return (m.group(1), norm_text[m.end():]) if m and not _HORIZON_CUE_RE.search(m.group(1)) else ('', norm_text)


def _build_explanation(plan: dict, defaults_used: list[str]) -> dict:
    if plan.get('task') == 'dupont':
        return {
            'formulas': {
                'dupont_roe': get_metric('dupont_roe')['formula'],
                'net_profit_margin_parent': '100 * parent_profit / revenue',
                'asset_turnover': 'revenue / avg(assets)',
                'equity_multiplier': 'avg(assets) / avg(parent_equity)',
            },
            'defaults_used': defaults_used,
            'editable_fields': ['company_code', 'base_year', 'year', 'chain_order'],
        }
    if plan.get('task') == 'peer_compare':
        cm = canonical_metric_id(str(plan['metric']))
        return {
            'formulas': {cm: get_metric(cm)['formula']},
            'defaults_used': defaults_used,
            'editable_fields': ['company_code', 'metric', 'year', 'order'],
        }
    if plan.get('task') == 'company_lookup':
        formulas: dict[str, str] = {}
        for m in plan.get('metrics') or []:
            cm = canonical_metric_id(str(m))
            formulas[cm] = get_metric(cm)['formula']
        if isinstance(plan.get('outcome'), dict) and plan['outcome'].get('metric'):
            om = canonical_metric_id(str(plan['outcome']['metric']))
            formulas[om] = get_metric(om)['formula']
        return {
            'formulas': formulas,
            'defaults_used': defaults_used,
            'editable_fields': ['company_code', 'metrics', 'years', 'year'],
        }
    if plan.get('task') == 'screen' and plan.get('conditions'):
        formulas = {}
        for c in plan['conditions']:
            cm = canonical_metric_id(str(c['metric']))
            formulas[cm] = get_metric(cm)['formula']
        sb = plan.get('sort_by')
        if isinstance(sb, dict) and sb.get('metric'):
            sm = canonical_metric_id(str(sb['metric']))
            formulas[sm] = get_metric(sm)['formula']
        return {
            'formulas': formulas,
            'defaults_used': defaults_used,
            'editable_fields': ['conditions', 'sort_by', 'top_n', 'year', 'industry'],
        }
    g_info = get_metric(plan['group_by']['metric'])
    editable = ['group_by.op', 'group_by.threshold_pp', 'year', 'industry']
    formulas = {g_info['metric_id']: g_info['formula']}
    if plan['task'] == 'compare':
        o_info = get_metric(plan['outcome']['metric'])
        formulas[o_info['metric_id']] = o_info['formula']
        editable.append('outcome.metric')
        editable.append('outcome.event')
    return {
        'formulas': formulas,
        'defaults_used': defaults_used,
        'editable_fields': editable,
    }


def _summarize_plan_zh(plan: dict) -> str:
    if plan.get('task') == 'dupont':
        ty = int(plan['year'])
        by = int(plan['base_year']) if plan.get('base_year') is not None else (ty - 1)
        co = plan.get('chain_order')
        ord_zh = '逆序' if (isinstance(co, list) and co and co[0] == 'equity_multiplier') else '默认正序（净利率→周转率→权益乘数）'
        return f"对企业 `{plan['company_code']}`（{plan['industry']}）进行 {by}→{ty} 年 ROE 杜邦三因子连环替代拆解（{ord_zh}）。"
    if plan.get('task') == 'peer_compare':
        cm = canonical_metric_id(str(plan['metric']))
        m_name = get_metric(cm)['zh_name']
        ord_zh = '升序' if plan.get('order') == 'asc' else '降序'
        return f"在 {plan['year']} 年{plan['industry']}同业中，按{m_name}{ord_zh}计算企业 `{plan['company_code']}` 的行业排名、分位数与中位数对比。"
    if plan.get('task') == 'company_lookup':
        yrs = plan.get('years') or [plan['year']]
        yr_txt = f"{yrs[0]} 年" if len(yrs) == 1 else f"{yrs[0]}–{yrs[-1]} 年"
        m_names = '、'.join(get_metric(canonical_metric_id(str(m)))['zh_name'] for m in (plan.get('metrics') or []))
        codes = plan.get('company_codes') or []
        if isinstance(codes, list) and len(codes) > 1:
            who = '、'.join(f'`{c}`' for c in codes)
            return f"对比 {len(codes)} 家企业 {who} 在 {yr_txt}的{m_names}。"
        base = f"查询企业 `{plan['company_code']}` 在 {yr_txt}的{m_names}。"
        if isinstance(plan.get('outcome'), dict) and plan['outcome'].get('metric'):
            om_name = get_metric(canonical_metric_id(str(plan['outcome']['metric'])))['zh_name']
            nxt = int(plan['year']) + int(plan['outcome']['horizon'])
            ev_zh = {'decrease': '下降', 'increase': '上升', 'change_magnitude': '变化幅度'}[plan['outcome']['event']]
            base += f"并检查 {nxt} 年{om_name}是否{ev_zh}。"
        return base
    if plan['task'] == 'screen' and plan.get('conditions'):
        op_map_zh = {'gt': '大于', 'ge': '至少', 'lt': '小于', 'le': '至多'}
        cond_txts = []
        for c in plan['conditions']:
            cm = canonical_metric_id(str(c['metric']))
            m_info = get_metric(cm)
            th = c.get('threshold') if 'threshold' in c else c.get('threshold_pp')
            cond_txts.append(f"{m_info['zh_name']}{op_map_zh.get(c['op'], c['op'])} {_format_threshold_zh(th, m_info['unit'])}")
        ind_str = str(plan['industry']).strip()
        ind_phrase = ind_str if ind_str.endswith('样本') else f'{ind_str}样本'
        out = f"在 {plan['year']} 年{ind_phrase}中，多条件筛选（{' 且 '.join(cond_txts)}）。"
        sb = plan.get('sort_by')
        if isinstance(sb, dict) and sb.get('metric'):
            sm_name = get_metric(canonical_metric_id(str(sb['metric'])))['zh_name']
            s_ord_zh = '升序' if sb.get('order') == 'asc' else '降序'
            if plan.get('top_n') is not None:
                out += f"按{sm_name}{s_ord_zh}排序取前 {plan['top_n']} 名。"
            else:
                out += f"按{sm_name}{s_ord_zh}排序。"
        elif plan.get('top_n') is not None:
            out += f"取前 {plan['top_n']} 名。"
        return out
    op_zh = {'gt': '大于', 'ge': '至少', 'lt': '小于', 'le': '至多'}[plan['group_by']['op']]
    g_info = get_metric(plan['group_by']['metric'])
    g_name = g_info['zh_name']
    unit_zh = ' 个百分点' if g_info['unit'] == 'percentage_point' else ('%' if g_info['unit'] == '%' else '')
    th = plan['group_by']['threshold_pp']
    ind_str = str(plan['industry']).strip()
    ind_phrase = ind_str if ind_str.endswith('样本') else f'{ind_str}样本'
    if plan['task'] == 'screen':
        return f"在 {plan['year']} 年{ind_phrase}中，筛选{g_name}{op_zh} {th}{unit_zh}的企业。"
    o_name = get_metric(plan['outcome']['metric'])['zh_name']
    event_zh = {'decrease': '下降比例', 'increase': '上升比例', 'change_magnitude': '平均变化幅度'}[
        plan['outcome']['event']
    ]
    base_s = (
        f"以 {plan['year']} 年为基准年，在{ind_phrase}中按{g_name}{op_zh} {th}{unit_zh}分组，"
        f"比较两组 {plan['year'] + plan['outcome']['horizon']} 年{o_name}的{event_zh}。"
    )
    if plan.get('summary') == 'mean_diff':
        n_perm = plan.get('n_permutations', 2000)
        seed = plan.get('permutation_seed', 42)
        base_s += f"（置换检验：{n_perm} 次，随机种子 {seed}）"
    return base_s


MAX_COMPARE_COMPANIES = 5


def _clarify_result(clarification: dict, parent_plan_id: str | None, mode: str) -> dict:
    return {
        'status': 'clarify',
        'mode': mode,
        'summary_zh': clarification['question'],
        'explanation': {},
        'plan': None,
        'parent_plan_id': parent_plan_id,
        'changes': None,
        'diff': [],
        'same_universe': None,
        'clarification': clarification,
        'missing': None,
        'rejection': None,
    }


def _combine_clarification_question(
    question: str,
    pending_clarification: dict | None,
) -> str:
    """Resolve a user clarification answer together with the prior pending question."""
    if not isinstance(pending_clarification, dict):
        return question
    orig_q = str(pending_clarification.get('original_question') or '').strip()
    if not orig_q:
        return question
    ans = _normalize_text(question)
    kind = str(pending_clarification.get('kind') or '').strip()
    if kind in ('ambiguous_unit', 'unit_mismatch'):
        if '百分点' in ans or 'pp' in ans.lower():
            rewritten = re.sub(r'百分之\s*', '', orig_q)
            rewritten = re.sub(r'(%|％)', '个百分点', rewritten)
            if '百分点' not in rewritten:
                rewritten = f'{rewritten} 个百分点'
            # Preserve any explicit numbers/operators if user also typed them
            return f'{rewritten} {ans}'.strip()
        if '相对百分比' in ans:
            return f'{orig_q} {ans}'.strip()
        if extract_mentioned_metrics(ans, include_raw=True) and _extract_threshold_number(ans) is not None:
            return ans
    if kind == 'unsupported_or_screen':
        if '且' in ans or '同时' in ans:
            return re.sub(r'(?:或者|或)', '且', orig_q)
        if '第一个' in ans:
            tail_m = re.search(_SORT_TAIL_RE, orig_q)
            tail = tail_m.group(1) if tail_m else ''
            body = orig_q[:tail_m.start()].strip() if tail_m else orig_q
            first_cl = re.split(r'(?:或者|或)', body)[0].strip()
            if not any(tok in first_cl for tok in ('筛选', '找出', '列出', '有哪些')):
                first_cl = f'筛选 {first_cl}'
            if not first_cl.endswith('公司'):
                first_cl = f'{first_cl}的公司'
            return f'{first_cl}{tail}'
    if kind == 'multi_year_single_year_task':
        chosen_y = _extract_year(ans)
        if chosen_y is not None:
            if extract_mentioned_metrics(ans, include_raw=True) and (
                _extract_threshold_number(ans) is not None
                or any(tok in ans for tok in ('排第几', '第几名', '排名', '分位'))
            ):
                return ans
            tail_m = re.search(_SORT_TAIL_RE, orig_q)
            tail = tail_m.group(1) if tail_m else ''
            body = orig_q[:tail_m.start()].strip() if tail_m else orig_q
            parts = [p.strip() for p in re.split(r'(?:并且|同时|且)', body) if p.strip()]
            if len(parts) >= 2 and any(_extract_all_years(p) for p in parts):
                kept = [p for p in parts if (not _extract_all_years(p)) or (chosen_y in _extract_all_years(p))]
                if kept:
                    rebuilt = '且'.join(kept) + tail
                    if (
                        pending_clarification.get('preserved_task') == 'screen'
                        or any(tok in orig_q for tok in ('筛选', '找出', '列出'))
                    ) and not any(tok in rebuilt for tok in ('筛选', '找出', '列出')):
                        rebuilt = f'筛选 {rebuilt}'
                    return rebuilt
            cleaned_q = re.sub(r'(?<!\d)(?:19|20)\d{2}(?!\d)\s*年?(?:[和与及、]\s*)?', '', orig_q).strip()
            return f'{chosen_y}年 {cleaned_q}'.strip()
    if kind == 'too_many_conditions':
        if any(tok in ans for tok in ('前 3 个', '前3个', '前三个')):
            tail_m = re.search(
                r'([，,。]?\s*(?:按.+?(?:排序|从高到低|从低到高|升序|降序)|(?:取|排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家)).*)$',
                orig_q,
            )
            tail = tail_m.group(1) if tail_m else ''
            body = orig_q[:tail_m.start()] if tail_m else orig_q
            parts = [p.strip() for p in re.split(r'(?:并且|同时|且)', body) if p.strip()]
            return '且'.join(parts[:3]) + tail
        if extract_mentioned_metrics(ans, include_raw=True) and _extract_threshold_number(ans) is not None:
            return ans
    if kind in ('unrecognized_condition_metric', 'missing_condition_threshold'):
        if extract_mentioned_metrics(ans, include_raw=True) and _extract_threshold_number(ans) is not None:
            return ans
    if kind == 'compare_dimension':
        return f'{orig_q} {ans}'.strip()
    if kind == 'conflicting_order':
        if any(tok in ans for tok in ('升序', '从低到高', '由低到高', '从小到大')):
            cleaned_q = re.sub(r'(?:降序|从高到低|由高到低|从大到小|由大到小|最高|最多|最大)', '', orig_q)
            return f'{cleaned_q} 升序'.strip()
        if any(tok in ans for tok in ('降序', '从高到低', '由高到低', '从大到小')):
            cleaned_q = re.sub(r'(?:升序|从低到高|由低到高|从小到大|由小到大|正序|最低|最少|最小|倒数)', '', orig_q)
            return f'{cleaned_q} 降序'.strip()
    return f'{orig_q} {ans}'.strip()


def _looks_like_new_question(norm_text: str, context: dict, parent_plan: dict) -> bool:
    """Detect when a user asks a complete new question of another task type inside an active study."""
    parent_task = str(parent_plan.get('task') or '')
    if not parent_task:
        return False

    if '杜邦' in norm_text and parent_task != 'dupont':
        return True

    comp_res = resolve_company_mentions(norm_text, context.get('companies'))
    has_company = comp_res.get('status') in ('resolved', 'ambiguous', 'not_in_snapshot')
    is_peer_cue = any(
        tok in norm_text
        for tok in ('排第几', '第几名', '排名', '分位', '行业中位数', '中位数高', '中位数低', '同业', '行业里排', '业内排')
    )
    if is_peer_cue and has_company and parent_task != 'peer_compare':
        return True

    is_screen_cue = any(tok in norm_text for tok in ('筛选', '找出', '列出', '有哪些', '哪几家'))
    if is_screen_cue and parent_task != 'screen':
        return True

    is_compare_cue = any(
        tok in norm_text for tok in ('更容易', '对比', '比较', '两组', '观察组', '对照组', '降得更多', '第二年', '次年', '是否更')
    )
    if is_compare_cue and parent_task != 'compare' and (_extract_year(norm_text) is not None or '应收' in norm_text):
        return True

    is_pure_edit = bool(re.match(r'^(?:换成|改成|把|将|加上|再加上|再加|增加|补充|只看|仅看|按|用)', norm_text))
    if has_company and parent_task in ('compare', 'screen') and not is_pure_edit:
        return True

    return False


class RuleIntentBackend:
    """Deterministic rule-based Level 1 & Level 2 intent parser (offline baseline)."""

    mode = 'rule'

    def parse(
        self,
        question: str,
        context: dict,
        parent_plan: dict | None = None,
        parent_plan_id: str | None = None,
        pending_clarification: dict | None = None,
    ) -> dict:
        effective_question = _combine_clarification_question(question, pending_clarification)
        norm_text = _normalize_text(effective_question)
        if not norm_text:
            return _clarify_result(
                {'kind': 'empty_input', 'question': '请输入具体问题或追问条件。', 'options': []},
                parent_plan_id,
                self.mode,
            )

        rejection = _detect_out_of_bounds(norm_text)
        if rejection is not None:
            return {
                'status': 'rejected',
                'mode': self.mode,
                'summary_zh': rejection['reason'],
                'explanation': {},
                'plan': None,
                'parent_plan_id': parent_plan_id,
                'changes': None,
                'diff': [],
                'same_universe': None,
                'clarification': None,
                'missing': None,
                'rejection': rejection,
            }

        is_new_scope = parent_plan is not None and _looks_like_new_question(norm_text, context, parent_plan)
        effective_parent = None if is_new_scope else parent_plan
        effective_parent_id = None if is_new_scope else parent_plan_id

        clarification = _detect_clarification(norm_text, parent_plan=effective_parent)
        if clarification is not None:
            return _clarify_result(clarification, effective_parent_id, self.mode)

        adjacent_years = context.get('adjacent_years') or []
        years = context.get('years') or [2023]
        default_year = max(adjacent_years) if adjacent_years else max(years)
        explicit_year = _extract_year(norm_text)
        target_year = explicit_year if explicit_year is not None else (effective_parent['year'] if effective_parent else default_year)

        if effective_parent is not None:
            if effective_parent.get('task') == 'dupont':
                res = self._parse_dupont_followup(norm_text, context, effective_parent, effective_parent_id)
                res['scope'] = 'followup'
                return res
            if effective_parent.get('task') == 'peer_compare':
                res = self._parse_peer_compare_followup(norm_text, context, effective_parent, effective_parent_id)
                res['scope'] = 'followup'
                return res
            if effective_parent.get('task') == 'company_lookup':
                res = self._parse_company_lookup_followup(norm_text, context, effective_parent, effective_parent_id)
                res['scope'] = 'followup'
                return res
            if effective_parent.get('task') == 'screen':
                res = self._parse_screen_followup(norm_text, context, effective_parent, effective_parent_id)
                res['scope'] = 'followup'
                return res
            missing_metric = _detect_missing_metric_request(norm_text, context, target_year)
            if missing_metric is not None:
                return {
                    'status': 'missing_data',
                    'mode': self.mode,
                    'scope': 'followup',
                    'summary_zh': f"{missing_metric['zh_name']}不可用：{missing_metric['reason']}",
                    'explanation': {},
                    'plan': None,
                    'parent_plan_id': effective_parent_id,
                    'changes': None,
                    'diff': [],
                    'same_universe': None,
                    'clarification': None,
                    'missing': missing_metric,
                    'rejection': None,
                }
            res = self._parse_followup(norm_text, context, effective_parent, effective_parent_id)
            res['scope'] = 'followup'
            return res

        comp_lookup_res = self._try_parse_company_lookup(norm_text, context, default_year=default_year)
        if comp_lookup_res is not None:
            if is_new_scope:
                comp_lookup_res['scope'] = 'new'
            return comp_lookup_res

        missing_metric = _detect_missing_metric_request(norm_text, context, target_year)
        if missing_metric is not None:
            return {
                'status': 'missing_data',
                'mode': self.mode,
                'summary_zh': f"{missing_metric['zh_name']}不可用：{missing_metric['reason']}",
                'explanation': {},
                'plan': None,
                'parent_plan_id': effective_parent_id,
                'changes': None,
                'diff': [],
                'same_universe': None,
                'clarification': None,
                'missing': missing_metric,
                'rejection': None,
            }

        preserved_task = (
            pending_clarification.get('preserved_task')
            if isinstance(pending_clarification, dict)
            else None
        )
        prefer_conditions_screen = isinstance(pending_clarification, dict) and pending_clarification.get('kind') in (
            'unsupported_or_screen',
            'multi_year_single_year_task',
        )
        out_init = self._parse_initial(
            norm_text,
            context,
            target_year,
            explicit_year,
            prefer_conditions_screen=prefer_conditions_screen,
            preserved_task=preserved_task,
        )
        if is_new_scope:
            out_init['scope'] = 'new'
        return out_init

    def _extract_lookup_years_and_outcome(
        self,
        norm_text: str,
        ctx_years: list[int],
        *,
        default_year: int,
    ) -> tuple[str, list[int], int, dict | None, list[str]]:
        defaults_used: list[str] = []
        outcome: dict | None = None
        main_q = norm_text

        oc_match = re.search(r'(?:次年|第二年|下一年|来年|后一年)\s*([^\n？?。！!]*)', norm_text)
        if oc_match:
            main_q = (norm_text[: oc_match.start()] + ' ' + norm_text[oc_match.end() :]).strip()
            oc_clause = oc_match.group(1)
            oc_metrics = extract_mentioned_metrics(oc_clause, include_raw=False)
            if oc_metrics:
                o_metric = oc_metrics[0]
            elif any(tok in oc_clause for tok in _OUTCOME_NET_MARGIN_PHRASES):
                o_metric = 'net_margin'
            else:
                o_metric = 'roa'
                if not any(tok in oc_clause.lower() for tok in _OUTCOME_ROA_EXPLICIT):
                    defaults_used.append('次年结果默认评估总资产收益率（ROA）')
            if any(tok in oc_clause for tok in ('上升', '提高', '改善', '增长', '变高')) and '降' not in oc_clause:
                o_event = 'increase'
            else:
                o_event = 'decrease'
            outcome = {'metric': o_metric, 'horizon': 1, 'event': o_event}

        sorted_ctx = sorted({int(y) for y in ctx_years}) or [default_year]
        # B-18：“21年到25年”这类两位年份区间（两端都带“年”）按 20xx 年理解
        main_q = re.sub(
            r'(?<![\d.])([0-4]\d)\s*年\s*(?:-|—|到|至|~|～)\s*([0-4]\d)\s*年',
            lambda m: f'20{m.group(1)}年到20{m.group(2)}年',
            main_q,
        )
        range_match = re.search(
            r'(?<!\d)((?:19|20)\d{2})\s*年?\s*(?:-|—|到|至|~|～)\s*((?:19|20)\d{2})(?!\d)\s*年?',
            main_q,
        )
        explicit_yrs = [int(y) for y in re.findall(r'(?<!\d)((?:19|20)\d{2})(?!\d)', main_q)]
        rel_match = re.search(r'(?:近|最近)\s*(\d+|[一二两三四五六七八九十百]+)\s*年', main_q)

        if range_match:
            y1, y2 = int(range_match.group(1)), int(range_match.group(2))
            if y1 > y2:
                y1, y2 = y2, y1
            eval_years = list(range(y1, y2 + 1)) if (y2 - y1) <= 9 else [y1, y2]
            base_year = eval_years[-1]
        elif rel_match:
            n_yrs = parse_cn_or_arabic_number(rel_match.group(1))
            max_y = sorted_ctx[-1]
            if n_yrs is not None and 1 <= int(n_yrs) <= 10:
                eval_years = list(range(max_y - int(n_yrs) + 1, max_y + 1))
                base_year = eval_years[-1]
                defaults_used.append(
                    f'将“{rel_match.group(0)}”解析为 {eval_years[0]}–{eval_years[-1]} 年'
                )
            else:
                eval_years = list(range(max_y - 9, max_y + 1))
                base_year = eval_years[-1]
        elif any(tok in main_q for tok in ('历年', '多年', '全部年份', '所有年份')):
            eval_years = list(sorted_ctx)
            base_year = eval_years[-1]
            defaults_used.append(f'将多年趋势解析为全部可用年份 {eval_years[0]}–{eval_years[-1]} 年')
        elif len(set(explicit_yrs)) >= 2:
            eval_years = sorted(set(explicit_yrs))
            base_year = eval_years[-1]
        elif len(set(explicit_yrs)) == 1:
            base_year = explicit_yrs[0]
            if any(tok in main_q for tok in ('走势', '趋势', '怎么变', '变化情况', '变化趋势')):
                eval_years = [y for y in sorted_ctx if y <= base_year] or [base_year]
                if len(eval_years) > 1:
                    defaults_used.append(f'按趋势问题展示至 {base_year} 年（{eval_years[0]}–{base_year}）')
            else:
                eval_years = [base_year]
        else:
            if any(tok in main_q for tok in ('走势', '趋势', '怎么变', '变化情况', '变化趋势')):
                eval_years = list(sorted_ctx)
                base_year = eval_years[-1]
                defaults_used.append(f'默认查询全部可用年份趋势（{eval_years[0]}–{eval_years[-1]}）')
            else:
                base_year = default_year
                eval_years = [default_year]
                defaults_used.append(f'默认使用最近基准年 {default_year}')

        return main_q, eval_years, base_year, outcome, defaults_used

    def _try_parse_company_lookup(
        self,
        norm_text: str,
        context: dict,
        *,
        default_year: int,
    ) -> dict | None:
        sample = context.get('sample') or context.get('sample_key') or 'demo'
        companies = context.get('companies')
        comp_res = resolve_company_mentions(norm_text, companies)
        if comp_res['status'] == 'none':
            return None
        if comp_res.get('multiple'):
            return self._parse_multi_company(norm_text, context, comp_res['companies'], default_year=default_year)
        if comp_res['status'] == 'ambiguous':
            cands = comp_res['candidates']
            opts = [f"{c['name']}（{c['code']}）" for c in cands]
            return _clarify_result(
                {
                    'kind': 'ambiguous_company',
                    'question': f'名称“{comp_res["matched_term"]}”对应多家企业，请确认要查询的具体公司：',
                    'options': opts,
                },
                None,
                self.mode,
            )
        if comp_res['status'] == 'not_in_snapshot':
            if not (companies is None and any(t in norm_text for t in ('茅台', '汾酒'))):
                miss = {
                    'reason': f'当前快照（{sample}）中未包含企业“{comp_res["matched_term"]}”。',
                    'company': comp_res['matched_term'],
                }
                return {
                    'status': 'missing_data',
                    'mode': self.mode,
                    'summary_zh': miss['reason'],
                    'explanation': {},
                    'plan': None,
                    'parent_plan_id': None,
                    'changes': None,
                    'diff': [],
                    'same_universe': None,
                    'clarification': None,
                    'missing': miss,
                    'rejection': None,
                }
            # Fallback if caller invoked RuleIntentBackend without snapshot companies on annual-like mock ctx
            code_guess = comp_res.get('target_code') or ('600519' if '茅台' in norm_text else '600809')
            comp = {'code': code_guess, 'name': comp_res['matched_term'], 'industry': (_get_industries_for_year(context, default_year) or ['白酒样本'])[0]}
        else:
            comp = comp_res['company']

        ctx_years = [int(y) for y in (context.get('years') or [default_year])]
        latest_ctx_year = max(ctx_years) if ctx_years else default_year
        low_text = norm_text.lower()
        has_dupont_term = any(
            tok in low_text for tok in ('杜邦', 'dupont', '三因子', 'roe分解', 'roe拆解', '连环替代')
        )
        has_roe_mention = ('roe' in low_text) or ('净资产收益率' in norm_text)
        has_driver_cue = any(
            tok in norm_text
            for tok in ('哪个因素', '什么因素', '哪些因素', '主要原因', '什么原因', '因素造成', '因素导致', '因素驱动', '拆解', '分解', '贡献')
        )
        d_years_preview = _extract_all_years(norm_text)
        is_dupont_cue = has_dupont_term or (
            has_roe_mention
            and has_driver_cue
            and (len(d_years_preview) >= 2 or '从' in norm_text or '变化' in norm_text)
        )
        if is_dupont_cue:
            d_years = _extract_all_years(norm_text)
            if len(d_years) > 2:
                return _clarify_result(
                    {
                        'kind': 'multi_year_dupont',
                        'question': f'杜邦三因子连环替代分解需要指定起止两个年度，检测到 {len(d_years)} 个年份，请明确基准年与目标年。',
                        'options': [f'{d_years[-2]}→{d_years[-1]} 年', f'{d_years[0]}→{d_years[-1]} 年'],
                    },
                    None,
                    self.mode,
                )
            d_defaults: list[str] = []
            if len(d_years) == 2:
                d_base_year, d_target_year = min(d_years), max(d_years)
            elif len(d_years) == 1:
                d_target_year = d_years[0]
                d_base_year = d_target_year - 1
                d_defaults.append(f'默认以 {d_base_year} 年为比较基准年（{d_base_year}→{d_target_year}）')
            else:
                d_target_year = latest_ctx_year
                d_base_year = d_target_year - 1
                d_defaults.append(f'默认比较最新相邻年度 {d_base_year}→{d_target_year}')
            year_industries = _get_industries_for_year(context, d_target_year)
            industry = comp.get('industry') or (year_industries[0] if year_industries else '制造业')
            if any(tok in norm_text for tok in ('白酒', '茅台', '汾酒')) and 'annual' in (context.get('allowed_samples') or ()):
                sample = 'annual'
            plan_dp: dict[str, Any] = {
                'task': 'dupont',
                'sample': sample,
                'base_year': d_base_year,
                'year': d_target_year,
                'industry': industry,
                'company_code': comp['code'],
                'chain_order': (
                    ['equity_multiplier', 'asset_turnover', 'net_profit_margin_parent']
                    if '逆序' in norm_text
                    else ['net_profit_margin_parent', 'asset_turnover', 'equity_multiplier']
                ),
            }
            return {
                'status': 'executable_with_defaults' if d_defaults else 'executable',
                'mode': self.mode,
                'defaults_used': d_defaults,
                'plan': plan_dp,
                'parent_plan_id': None,
                'changes': None,
                'diff': [],
                'same_universe': None,
                'clarification': None,
                'missing': None,
                'rejection': None,
            }

        is_peer_cue = any(
            tok in norm_text
            for tok in ('排第几', '第几名', '排名', '分位', '行业中位数', '中位数高', '中位数低', '同业', '行业里排', '业内排')
        )
        if is_peer_cue:
            peer_years = _extract_all_years(norm_text)
            if len(peer_years) >= 2:
                yr_str = '、'.join(f'{y} 年' for y in peer_years)
                return _clarify_result(
                    {
                        'kind': 'multi_year_single_year_task',
                        'preserved_task': 'peer_compare',
                        'question': f'同业排名对比目前仅支持单个年度，检测到多个年份（{yr_str}），请确认要分析哪一年。',
                        'options': [f'仅分析 {y} 年' for y in peer_years],
                    },
                    None,
                    self.mode,
                )
            peer_year = peer_years[0] if peer_years else None
            p_defaults: list[str] = []
            if peer_year is None:
                peer_year = latest_ctx_year
                p_defaults.append(f'默认使用快照最新完整年度 {peer_year}')
            p_metrics = extract_mentioned_metrics(norm_text, include_raw=True)
            p_dim = None if p_metrics else _sem.resolve_dimension(norm_text, context.get('statement_template'))
            if p_metrics:
                p_metric = p_metrics[0]
            elif p_dim is not None:
                p_metric = p_dim['metrics'][0]
                p_defaults.append(p_dim['primary_note'])
            else:
                p_metric = 'roa'
                p_defaults.append('未指明具体指标，默认按总资产收益率（ROA）同业对比')
            ord_val, ord_conflict = _extract_rank_order(norm_text, strict_only=False)
            if ord_conflict:
                return _clarify_result(
                    {
                        'kind': 'conflicting_order',
                        'question': '同时检测到升序与降序指令，请确认按升序（从低到高）还是降序（从高到低）排名。',
                        'options': ['按升序（从低到高）排名', '按降序（从高到低）排名'],
                    },
                    None,
                    self.mode,
                )
            p_order = ord_val or _sem.default_rank_order(p_metric)
            if ord_val is None and _sem.default_rank_note(p_metric):
                p_defaults.append(_sem.default_rank_note(p_metric))
            year_industries = _get_industries_for_year(context, peer_year)
            industry = comp.get('industry') or (year_industries[0] if year_industries else '制造业')
            if any(tok in norm_text for tok in ('白酒', '茅台', '汾酒')) and 'annual' in (context.get('allowed_samples') or ()):
                sample = 'annual'
            plan_pc: dict[str, Any] = {
                'task': 'peer_compare',
                'sample': sample,
                'year': peer_year,
                'industry': industry,
                'company_code': comp['code'],
                'metric': p_metric,
                'order': p_order,
            }
            return {
                'status': 'executable_with_defaults' if p_defaults else 'executable',
                'mode': self.mode,
                'defaults_used': p_defaults,
                'plan': plan_pc,
                'parent_plan_id': None,
                'changes': None,
                'diff': [],
                'same_universe': None,
                'clarification': None,
                'missing': None,
                'rejection': None,
            }

        main_q, eval_years, base_year, outcome, defaults_used = self._extract_lookup_years_and_outcome(
            norm_text, ctx_years, default_year=default_year
        )
        metrics = extract_mentioned_metrics(main_q, include_raw=True)
        if not metrics:
            dim = _sem.resolve_dimension(main_q, context.get('statement_template'))
            if dim is not None:
                metrics = list(dim['metrics'][:3])
                defaults_used.append(dim['note'])
            else:
                metrics = ['roa']
                defaults_used.append('未指明具体指标，默认查询总资产收益率（ROA）')

        year_industries = _get_industries_for_year(context, base_year)
        industry = comp.get('industry') or (year_industries[0] if year_industries else '制造业')
        if any(tok in norm_text for tok in ('白酒', '茅台', '汾酒')) and 'annual' in (context.get('allowed_samples') or ()):
            sample = 'annual'

        plan: dict[str, Any] = {
            'task': 'company_lookup',
            'sample': sample,
            'year': base_year,
            'industry': industry,
            'company_code': comp['code'],
            'metrics': metrics[:6],
            'years': eval_years,
        }
        if outcome is not None:
            plan['outcome'] = outcome

        status = 'executable_with_defaults' if defaults_used else 'executable'
        return {
            'status': status,
            'mode': self.mode,
            'defaults_used': defaults_used,
            'plan': plan,
            'parent_plan_id': None,
            'changes': None,
            'diff': [],
            'same_universe': None,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }

    def _parse_multi_company(
        self,
        norm_text: str,
        context: dict,
        comps: list[dict],
        *,
        default_year: int,
    ) -> dict:
        """G2-12：问句里提到 2–5 家公司 → 多家公司对比（company_lookup 带 company_codes）。

        不再追问“选哪一家”；没说比什么时只追问比较维度。
        """
        sample = context.get('sample') or context.get('sample_key') or 'demo'
        names = '、'.join(str(c.get('name') or c['code']) for c in comps)
        if len(comps) > MAX_COMPARE_COMPANIES:
            return _clarify_result(
                {
                    'kind': 'too_many_companies',
                    'question': f'一次最多对比 {MAX_COMPARE_COMPANIES} 家公司，检测到 {len(comps)} 家（{names}），请删减后再问。',
                    'options': [],
                },
                None,
                self.mode,
            )
        ctx_years = [int(y) for y in (context.get('years') or [default_year])]
        main_q, eval_years, base_year, outcome, defaults_used = self._extract_lookup_years_and_outcome(
            norm_text, ctx_years, default_year=default_year
        )
        if outcome is not None:
            defaults_used.append('多家公司对比不做次年结果检验，只比较所选年份的指标')
        default_note = f'默认使用最近基准年 {default_year}'
        if default_note in defaults_used:
            # 对比时默认看近三年，单年数字容易被偶然因素左右
            recent = [y for y in sorted(set(ctx_years)) if y <= default_year][-3:] or [default_year]
            eval_years, base_year = recent, recent[-1]
            defaults_used[defaults_used.index(default_note)] = (
                f'未指定年份，默认比较近 {len(recent)} 年（{recent[0]}–{recent[-1]}）' if len(recent) > 1 else default_note
            )
        tmpl = context.get('statement_template')
        metrics = extract_mentioned_metrics(main_q, include_raw=True)
        if not metrics:
            dim = _sem.resolve_dimension(main_q, tmpl)
            if dim is not None:
                metrics = list(dim['metrics'][:3])
                defaults_used.append(dim['note'])
        if not metrics:
            opts: list[str] = []
            for phrase in ('盈利能力', '成长能力', '偿债能力', '现金流质量', '规模'):
                d = _sem.resolve_dimension(phrase, tmpl)
                if d is not None:
                    zh = '、'.join(_sem.SEMANTICS[m]['zh_name'] for m in d['metrics'][:3])
                    opts.append(f'比{phrase}（{zh}）')
            return _clarify_result(
                {
                    'kind': 'compare_dimension',
                    'question': f'要从哪个方面比较{names}？',
                    'options': opts,
                },
                None,
                self.mode,
            )
        industry = comps[0].get('industry')
        if not industry:
            year_industries = _get_industries_for_year(context, base_year)
            industry = year_industries[0] if year_industries else '制造业'
        plan: dict[str, Any] = {
            'task': 'company_lookup',
            'sample': sample,
            'year': base_year,
            'industry': industry,
            'company_code': comps[0]['code'],
            'company_codes': [c['code'] for c in comps],
            'metrics': metrics[:6],
            'years': eval_years,
        }
        return {
            'status': 'executable_with_defaults' if defaults_used else 'executable',
            'mode': self.mode,
            'defaults_used': defaults_used,
            'plan': plan,
            'parent_plan_id': None,
            'changes': None,
            'diff': [],
            'same_universe': None,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }

    def _parse_company_lookup_followup(
        self,
        norm_text: str,
        context: dict,
        parent_plan: dict,
        parent_plan_id: str | None,
    ) -> dict:
        changes: dict[str, Any] = {}
        defaults_used: list[str] = []
        companies = context.get('companies')
        comp_res = resolve_company_mentions(norm_text, companies)
        parent_codes = parent_plan.get('company_codes') or None
        if comp_res.get('multiple'):
            # G2-12：追问里点名多家 → 改为（或更换）多家公司对比
            new_codes = [c['code'] for c in comp_res['companies']]
            if len(new_codes) > MAX_COMPARE_COMPANIES:
                return _clarify_result(
                    {
                        'kind': 'too_many_companies',
                        'question': f'一次最多对比 {MAX_COMPARE_COMPANIES} 家公司，检测到 {len(new_codes)} 家，请删减后再问。',
                        'options': [],
                    },
                    parent_plan_id,
                    self.mode,
                )
            if new_codes != parent_codes:
                changes['company_codes'] = new_codes
                changes['company_code'] = new_codes[0]
                if parent_plan.get('outcome') is not None:
                    changes['outcome'] = None
                    defaults_used.append('多家公司对比不做次年结果检验，已去掉该项')
        elif comp_res['status'] == 'ambiguous':
            opts = [f"{c['name']}（{c['code']}）" for c in comp_res['candidates']]
            return _clarify_result(
                {
                    'kind': 'ambiguous_company',
                    'question': f'名称“{comp_res["matched_term"]}”对应多家企业，请确认要切换的具体公司：',
                    'options': opts,
                },
                parent_plan_id,
                self.mode,
            )
        if comp_res['status'] == 'not_in_snapshot':
            miss = {'reason': f'当前快照不包含企业“{comp_res["matched_term"]}”', 'company': comp_res['matched_term']}
            return {
                'status': 'missing_data',
                'mode': self.mode,
                'summary_zh': miss['reason'],
                'explanation': {},
                'plan': None,
                'parent_plan_id': parent_plan_id,
                'changes': None,
                'diff': [],
                'same_universe': None,
                'clarification': None,
                'missing': miss,
                'rejection': None,
            }
        is_add_company = any(tok in norm_text for tok in ('再加上', '加上', '再加', '加入', '增加', '也比较', '也比一比', '一起比'))
        if comp_res['status'] == 'resolved' and is_add_company:
            # “再加上泸州老窖”：在原有公司之上追加，变为多家对比
            base_codes = list(parent_codes or [parent_plan.get('company_code')])
            add_code = comp_res['company']['code']
            if add_code not in base_codes:
                if len(base_codes) >= MAX_COMPARE_COMPANIES:
                    return _clarify_result(
                        {
                            'kind': 'too_many_companies',
                            'question': f'一次最多对比 {MAX_COMPARE_COMPANIES} 家公司，请先去掉一家再追加。',
                            'options': [],
                        },
                        parent_plan_id,
                        self.mode,
                    )
                changes['company_codes'] = base_codes + [add_code]
                if parent_plan.get('outcome') is not None:
                    changes['outcome'] = None
                    defaults_used.append('多家公司对比不做次年结果检验，已去掉该项')
        elif comp_res['status'] == 'resolved' and (parent_codes or comp_res['company']['code'] != parent_plan.get('company_code')):
            new_comp = comp_res['company']
            changes['company_code'] = new_comp['code']
            if parent_codes:
                changes['company_codes'] = None  # 从多家对比收回到单公司
            if new_comp.get('industry') and new_comp['industry'] != parent_plan.get('industry'):
                changes['industry'] = new_comp['industry']

        ctx_years = [int(y) for y in (context.get('years') or [parent_plan['year']])]
        has_year_edit = bool(
            re.search(r'(?:19|20)\d{2}|近\s*[三四34]\s*年|历年|多年|全部年份|走势|趋势|怎么变', norm_text)
        )
        has_oc_edit = bool(re.search(r'(?:次年|第二年|下一年|来年|后一年)', norm_text))
        main_q, eval_years, base_year, new_oc, d_used = self._extract_lookup_years_and_outcome(
            norm_text, ctx_years, default_year=int(parent_plan['year'])
        )
        if has_year_edit:
            if eval_years != (parent_plan.get('years') or [parent_plan['year']]):
                changes['years'] = eval_years
            if base_year != parent_plan.get('year'):
                changes['year'] = base_year
            defaults_used.extend(d_used)
        if has_oc_edit and new_oc is not None and new_oc != parent_plan.get('outcome'):
            changes['outcome'] = new_oc

        new_metrics = extract_mentioned_metrics(main_q, include_raw=True)
        if new_metrics:
            is_append = any(tok in norm_text for tok in ('再加上', '加上', '再加', '增加', '补充', '再看', '也看', '顺便看'))
            if is_append:
                base_metrics = list(parent_plan.get('metrics') or [])
                merged_metrics = list(base_metrics)
                for m in new_metrics:
                    if m not in merged_metrics:
                        merged_metrics.append(m)
                merged_metrics = merged_metrics[:6]
                if merged_metrics != base_metrics:
                    changes['metrics'] = merged_metrics
            elif new_metrics != parent_plan.get('metrics'):
                changes['metrics'] = new_metrics[:6]

        if not changes:
            return _clarify_result(
                {
                    'kind': 'unrecognized_followup',
                    'question': '未识别出单公司查询追问需要修改的要素（企业、指标、年份或趋势范围）。',
                    'options': ['切换企业', '更换财务指标', '改为近三年或全部年份趋势'],
                },
                parent_plan_id,
                self.mode,
            )

        merged, diffs, same_universe = apply_plan_changes(parent_plan, changes)
        status = 'executable_with_defaults' if defaults_used else 'executable'
        return {
            'status': status,
            'mode': self.mode,
            'defaults_used': defaults_used,
            'plan': merged,
            'parent_plan_id': parent_plan_id,
            'changes': changes,
            'diff': diffs,
            'same_universe': same_universe,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }

    def _parse_followup(
        self,
        norm_text: str,
        context: dict,
        parent_plan: dict,
        parent_plan_id: str | None,
    ) -> dict:
        changes: dict = {}
        defaults_used: list[str] = []

        explicit_year = _extract_year(norm_text)
        if explicit_year is not None and explicit_year != parent_plan['year']:
            changes['year'] = explicit_year

        check_year = explicit_year if explicit_year is not None else parent_plan['year']
        known_industries = _get_industries_for_year(context, check_year)
        explicit_industry = _extract_explicit_industry(norm_text, known_industries)
        if explicit_industry is not None and explicit_industry != parent_plan['industry']:
            changes['industry'] = explicit_industry

        # Strip threshold-adjustment phrases before checking outcome event direction.
        event_text = re.sub(
            r'(?:阈值|门槛|标准)\s*(?:提高|上调|调高|降低|下调|调低)(?:到)?|(?:提高到|降低到|上调到|下调到|调高到|调低到)',
            ' ',
            norm_text,
        )

        if parent_plan.get('task') == 'compare':
            parent_outcome = parent_plan['outcome']
            if any(tok in norm_text for tok in _OUTCOME_NET_MARGIN_PHRASES):
                if parent_outcome['metric'] != 'net_margin':
                    changes.setdefault('outcome', {})['metric'] = 'net_margin'
                if '销售净利率' not in norm_text and '净利率' not in norm_text:
                    defaults_used.append('将“每百元销售收入能赚多少”映射为销售净利率（net_margin）')
            elif any(tok in norm_text.lower() for tok in _OUTCOME_ROA_EXPLICIT):
                if parent_outcome['metric'] != 'roa':
                    changes.setdefault('outcome', {})['metric'] = 'roa'
            elif not any(tok in norm_text for tok in ('分组', '应收', '营收')):
                outcome_ms = extract_mentioned_metrics(norm_text, include_raw=False)
                if outcome_ms and outcome_ms[0] != parent_outcome['metric']:
                    changes.setdefault('outcome', {})['metric'] = outcome_ms[0]

            if any(tok in event_text for tok in ('降得更多', '下降幅度', '变化幅度', '多多少', '平均变化', '平均差', '均值')):
                if parent_outcome['event'] != 'change_magnitude':
                    changes.setdefault('outcome', {})['event'] = 'change_magnitude'
                if parent_plan.get('summary') != 'mean_diff':
                    changes['summary'] = 'mean_diff'
            elif any(tok in event_text for tok in ('上升', '提高', '改善', '变高')) and '下降' not in event_text:
                if parent_outcome['event'] != 'increase':
                    changes.setdefault('outcome', {})['event'] = 'increase'
                if parent_plan.get('summary') != 'event_rate':
                    changes['summary'] = 'event_rate'
            elif any(tok in event_text for tok in ('下降', '下滑', '变低', '降低')) and '上升' not in event_text:
                if parent_outcome['event'] != 'decrease':
                    changes.setdefault('outcome', {})['event'] = 'decrease'
                if parent_plan.get('summary') != 'event_rate':
                    changes['summary'] = 'event_rate'

        threshold = _extract_threshold_number(norm_text)
        has_op_cue = any(
            tok in norm_text for tok in ('至少', '不少于', '达到', '以上', '>=', '超过', '大于', '高于', '快于', '<=', '<', '>', '低于', '小于')
        )
        if threshold is not None or has_op_cue:
            gb_changes: dict = {}
            new_op = _detect_op(norm_text, default_op=parent_plan['group_by']['op'])
            if new_op != parent_plan['group_by']['op']:
                gb_changes['op'] = new_op
            if threshold is not None and threshold != parent_plan['group_by']['threshold_pp']:
                gb_changes['threshold_pp'] = threshold
            if gb_changes:
                changes['group_by'] = gb_changes

        if parent_plan.get('task') == 'compare' and (changes.get('summary') == 'mean_diff' or (parent_plan.get('summary') == 'mean_diff' and 'summary' not in changes)):
            perm_parsed = _extract_permutation_params(norm_text)
            if not perm_parsed['ok']:
                return _clarify_result(
                    {
                        'kind': 'invalid_permutation_params',
                        'question': perm_parsed['reason'],
                        'options': ['使用默认 2000 次置换与种子 42'],
                    },
                    parent_plan_id,
                    self.mode,
                )
            if perm_parsed['n_permutations'] is not None and perm_parsed['n_permutations'] != parent_plan.get('n_permutations'):
                changes['n_permutations'] = perm_parsed['n_permutations']
            if perm_parsed['permutation_seed'] is not None and perm_parsed['permutation_seed'] != parent_plan.get('permutation_seed'):
                changes['permutation_seed'] = perm_parsed['permutation_seed']

        if not changes:
            if parent_plan.get('task') == 'compare' and any(
                tok in norm_text.lower() for tok in ('显著', 'p值', 'p-value', 'fisher', '置换检验', '统计检验')
            ):
                return {
                    'status': 'executable',
                    'mode': self.mode,
                    'defaults_used': [],
                    'plan': deepcopy(parent_plan),
                    'parent_plan_id': parent_plan_id,
                    'changes': None,
                    'reuse_parent_plan': True,
                    'diff': [],
                    'same_universe': True,
                    'clarification': None,
                    'missing': None,
                    'rejection': None,
                }
            return _clarify_result(
                {
                    'kind': 'unrecognized_followup',
                    'question': '未识别出需要调整的参数（如行业、年份、门槛或结果方向），请明确说明要修改的条件。',
                    'options': ['修改分组门槛或比较符', '更换结果指标或方向', '切换基准年或行业'],
                },
                parent_plan_id,
                self.mode,
            )

        merged, diffs, same_universe = apply_plan_changes(parent_plan, changes)
        status = 'executable_with_defaults' if defaults_used else 'executable'
        return {
            'status': status,
            'mode': self.mode,
            'defaults_used': defaults_used,
            'plan': merged,
            'parent_plan_id': parent_plan_id,
            'changes': changes,
            'diff': diffs,
            'same_universe': same_universe,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }

    def _parse_dupont_followup(
        self,
        norm_text: str,
        context: dict,
        parent_plan: dict,
        parent_plan_id: str | None,
    ) -> dict:
        changes: dict[str, Any] = {}
        companies = context.get('companies')
        comp_res = resolve_company_mentions(norm_text, companies)
        if comp_res['status'] == 'ambiguous':
            opts = [f"{c['name']}（{c['code']}）" for c in comp_res['candidates']]
            return _clarify_result(
                {
                    'kind': 'ambiguous_company',
                    'question': f'名称“{comp_res["matched_term"]}”对应多家企业，请确认要切换的具体公司：',
                    'options': opts,
                },
                parent_plan_id,
                self.mode,
            )
        if comp_res['status'] == 'resolved' and comp_res['company']['code'] != parent_plan.get('company_code'):
            changes['company_code'] = comp_res['company']['code']
            if comp_res['company'].get('industry') and comp_res['company']['industry'] != parent_plan.get('industry'):
                changes['industry'] = comp_res['company']['industry']

        yrs = _extract_all_years(norm_text)
        if len(yrs) == 2:
            by, ty = min(yrs), max(yrs)
            if by != parent_plan.get('base_year'):
                changes['base_year'] = by
            if ty != parent_plan.get('year'):
                changes['year'] = ty
        elif len(yrs) == 1:
            ty = yrs[0]
            if ty != parent_plan.get('year'):
                changes['year'] = ty
                changes['base_year'] = ty - 1

        if '逆序' in norm_text:
            changes['chain_order'] = ['equity_multiplier', 'asset_turnover', 'net_profit_margin_parent']
        elif '正序' in norm_text or '默认顺序' in norm_text:
            changes['chain_order'] = ['net_profit_margin_parent', 'asset_turnover', 'equity_multiplier']

        if not changes:
            return _clarify_result(
                {
                    'kind': 'unrecognized_followup',
                    'question': '未识别出杜邦分解追问需要修改的条件（企业、起止年份或替代顺序）。',
                    'options': ['切换企业', '更换年份', '切换正序/逆序'],
                },
                parent_plan_id,
                self.mode,
            )
        merged, diffs, same_universe = apply_plan_changes(parent_plan, changes)
        return {
            'status': 'executable',
            'mode': self.mode,
            'defaults_used': [],
            'plan': merged,
            'parent_plan_id': parent_plan_id,
            'changes': changes,
            'diff': diffs,
            'same_universe': same_universe,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }

    def _parse_peer_compare_followup(
        self,
        norm_text: str,
        context: dict,
        parent_plan: dict,
        parent_plan_id: str | None,
    ) -> dict:
        changes: dict[str, Any] = {}
        companies = context.get('companies')
        comp_res = resolve_company_mentions(norm_text, companies)
        if comp_res['status'] == 'ambiguous':
            opts = [f"{c['name']}（{c['code']}）" for c in comp_res['candidates']]
            return _clarify_result(
                {
                    'kind': 'ambiguous_company',
                    'question': f'名称“{comp_res["matched_term"]}”对应多家企业，请确认要切换的具体公司：',
                    'options': opts,
                },
                parent_plan_id,
                self.mode,
            )
        if comp_res['status'] == 'resolved' and comp_res['company']['code'] != parent_plan.get('company_code'):
            changes['company_code'] = comp_res['company']['code']
            if comp_res['company'].get('industry') and comp_res['company']['industry'] != parent_plan.get('industry'):
                changes['industry'] = comp_res['company']['industry']

        yrs = _extract_all_years(norm_text)
        if len(yrs) >= 2:
            yr_str = '、'.join(f'{y} 年' for y in yrs)
            return _clarify_result(
                {
                    'kind': 'multi_year_single_year_task',
                    'question': f'同业排名对比目前仅支持单个年度，检测到多个年份（{yr_str}），请确认要切换到哪一年。',
                    'options': [f'仅分析 {y} 年' for y in yrs],
                },
                parent_plan_id,
                self.mode,
            )
        yr = yrs[0] if yrs else None
        if yr is not None and yr != parent_plan.get('year'):
            changes['year'] = yr
        ms = extract_mentioned_metrics(norm_text, include_raw=True)
        if ms and ms[0] != parent_plan.get('metric'):
            changes['metric'] = ms[0]
        ord_val, ord_conflict = _extract_rank_order(norm_text, strict_only=False)
        if ord_conflict:
            return _clarify_result(
                {
                    'kind': 'conflicting_order',
                    'question': '同时检测到升序与降序指令，请确认按升序（从低到高）还是降序（从高到低）排名。',
                    'options': ['按升序（从低到高）排名', '按降序（从高到低）排名'],
                },
                parent_plan_id,
                self.mode,
            )
        if ord_val is not None and ord_val != parent_plan.get('order', 'desc'):
            changes['order'] = ord_val
        elif ord_val is None and 'metric' in changes:
            # 父计划沿用的是默认方向时，换指标后按新指标的方向重新取默认值
            parent_default = _sem.default_rank_order(str(parent_plan.get('metric') or ''))
            new_default = _sem.default_rank_order(changes['metric'])
            if parent_plan.get('order', 'desc') == parent_default and new_default != parent_default:
                changes['order'] = new_default

        if not changes:
            return _clarify_result(
                {
                    'kind': 'unrecognized_followup',
                    'question': '未识别出同业对比追问需要修改的条件（企业、指标、年份或排序方向）。',
                    'options': ['切换企业', '更换指标', '切换年份或排序方向'],
                },
                parent_plan_id,
                self.mode,
            )
        merged, diffs, same_universe = apply_plan_changes(parent_plan, changes)
        return {
            'status': 'executable',
            'mode': self.mode,
            'defaults_used': [],
            'plan': merged,
            'parent_plan_id': parent_plan_id,
            'changes': changes,
            'diff': diffs,
            'same_universe': same_universe,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }

    def _parse_screen_followup(
        self,
        norm_text: str,
        context: dict,
        parent_plan: dict,
        parent_plan_id: str | None,
    ) -> dict:
        if re.search(r'(?:或者|或)', norm_text):
            or_parts = [p.strip() for p in re.split(r'(?:或者|或)', norm_text) if p.strip()]
            or_metrics = extract_mentioned_metrics(norm_text, include_raw=True)
            cmp_re = re.compile(r'(?:高于|大于|超过|低于|小于|不低于|不高于|不少于|不超过|至少|至多|>=|<=|≥|≤|>|<)')
            if len(or_metrics) >= 2 or (
                len(or_parts) >= 2
                and sum(1 for p in or_parts if cmp_re.search(p) or extract_mentioned_metrics(p, include_raw=True)) >= 2
            ):
                return _clarify_result(
                    {
                        'kind': 'unsupported_or_screen',
                        'preserved_task': 'screen',
                        'question': '多条件筛选目前仅支持“且”（同时满足所有条件），暂不支持“或”条件。请确认需要哪一个条件，或改为“且”。',
                        'options': ['改为“且”（同时满足全部条件）', *[p for p in or_parts[:2]]],
                    },
                    parent_plan_id,
                    self.mode,
                )

        updated = deepcopy(parent_plan)
        changed = False

        explicit_year = _extract_year(norm_text)
        if explicit_year is not None and explicit_year != updated.get('year'):
            updated['year'] = explicit_year
            changed = True

        check_year = updated.get('year')
        known_industries = _get_industries_for_year(context, check_year)
        explicit_industry = _extract_explicit_industry(norm_text, known_industries)
        if explicit_industry is not None and explicit_industry != updated.get('industry'):
            updated['industry'] = explicit_industry
            changed = True

        top_m = re.search(r'(?:只看|仅看|取|排名前|前)\s*(\d+|[一二两三四五六七八九十]+)\s*(?:名|家)', norm_text)
        if top_m:
            pn = parse_cn_or_arabic_number(top_m.group(1))
            if pn is not None and int(pn) >= 1 and int(pn) != updated.get('top_n'):
                updated['top_n'] = int(pn)
                changed = True

        if isinstance(updated.get('conditions'), list):
            conds = [dict(c) for c in updated['conditions']]
        elif isinstance(updated.get('group_by'), dict):
            gb = updated['group_by']
            conds = [{'metric': gb['metric'], 'op': gb['op'], 'threshold': gb['threshold_pp']}]
        else:
            conds = []

        # Strip already-handled year, industry, top_n, and sort-order phrases before parsing condition clauses.
        rem = norm_text
        if explicit_year is not None:
            rem = re.sub(rf'(?:换成|改成|改为|切换到)?\s*{explicit_year}\s*年?', ' ', rem)
        if explicit_industry:
            rem = rem.replace(explicit_industry, ' ')
        if top_m:
            rem = re.sub(r'(?:只看|仅看|取|排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家)', ' ', rem)
        rem = re.sub(r'[，,。]?\s*按.+?(?:排序|从高到低|从低到高|升序|降序)', ' ', rem)
        rem = re.sub(r'(?:按)?(?:升序|降序|从高到低|从低到高)(?:排序)?', ' ', rem).strip(' ，,。')

        is_append = any(tok in rem for tok in ('再加上', '加上', '再加', '新增条件', '增加条件'))
        cond_clauses = [
            cl.strip()
            for cl in re.split(r'(?:并且|同时|且|，|,)', re.sub(r'(?:再?加上|再加|新增条件|增加条件)', ' ', rem))
            if cl.strip()
        ]

        if is_append and conds:
            if not cond_clauses:
                return _clarify_result(
                    {
                        'kind': 'unrecognized_condition_metric',
                        'question': '未能识别追加筛选条件中的财务指标，请说明具体指标与门槛。',
                        'options': ['例如：再加上资产负债率低于30%'],
                    },
                    parent_plan_id,
                    self.mode,
                )
            appended: list[dict[str, Any]] = []
            for cl in cond_clauses:
                cl_metrics = extract_mentioned_metrics(cl, include_raw=True)
                if not cl_metrics:
                    return _clarify_result(
                        {
                            'kind': 'unrecognized_condition_metric',
                            'question': f'未能识别追加条件“{cl}”中的有效财务指标，请明确指标名称与门槛。',
                            'options': ['例如：再加上资产负债率低于30%'],
                        },
                        parent_plan_id,
                        self.mode,
                    )
                th_res = _extract_threshold_with_unit(cl, cl_metrics[0])
                if not th_res['ok']:
                    return _clarify_result(
                        {'kind': th_res['kind'], 'question': th_res['reason'], 'options': ['请补充或修正该条件的数值与单位']},
                        parent_plan_id,
                        self.mode,
                    )
                c_op = _detect_op(cl, default_op='gt')
                appended.append({'metric': cl_metrics[0], 'op': c_op, 'threshold': th_res['value']})
            if len(conds) + len(appended) > 3:
                return _clarify_result(
                    {'kind': 'too_many_conditions', 'question': '多条件筛选最多支持 3 个条件。', 'options': ['改为替换现有条件']},
                    parent_plan_id,
                    self.mode,
                )
            conds.extend(appended)
            updated.pop('group_by', None)
            updated['conditions'] = conds
            updated.setdefault('sort_by', {'metric': conds[0]['metric'], 'order': 'desc'})
            changed = True
        elif conds:
            cond_cue_re = re.compile(r'(?:门槛|阈值|高于|大于|超过|低于|小于|不低于|不高于|不少于|不超过|至少|至多|>=|<=|≥|≤|>|<|-?\d)')
            for cl in cond_clauses:
                if not cond_cue_re.search(cl) and not extract_mentioned_metrics(cl, include_raw=True):
                    continue
                cl_metrics = extract_mentioned_metrics(cl, include_raw=True)
                if cl_metrics:
                    found_idx = next((i for i, c in enumerate(conds) if c.get('metric') == cl_metrics[0]), None)
                    if found_idx is None:
                        is_replace = any(tok in cl for tok in ('改成', '换成', '改为', '替换为'))
                        if len(conds) == 1 and is_replace:
                            th_res = _extract_threshold_with_unit(cl, cl_metrics[0])
                            if not th_res['ok']:
                                return _clarify_result(
                                    {'kind': th_res['kind'], 'question': th_res['reason'], 'options': ['请补充或修正该条件的数值与单位']},
                                    parent_plan_id,
                                    self.mode,
                                )
                            old_m = conds[0]['metric']
                            conds[0] = {'metric': cl_metrics[0], 'op': _detect_op(cl, default_op=conds[0]['op']), 'threshold': th_res['value']}
                            if isinstance(updated.get('sort_by'), dict) and updated['sort_by'].get('metric') == old_m:
                                updated['sort_by'] = {**updated['sort_by'], 'metric': cl_metrics[0]}
                            if 'conditions' in updated or updated.get('top_n') is not None:
                                updated.pop('group_by', None)
                                updated['conditions'] = conds
                                updated.setdefault('sort_by', {'metric': conds[0]['metric'], 'order': 'desc'})
                            else:
                                updated['group_by'] = {
                                    'metric': conds[0]['metric'],
                                    'op': conds[0]['op'],
                                    'threshold_pp': conds[0]['threshold'],
                                }
                            changed = True
                            continue
                        new_m_zh = get_metric(cl_metrics[0])['zh_name']
                        return _clarify_result(
                            {
                                'kind': 'ambiguous_screen_metric_edit',
                                'question': f'原筛选条件中没有“{new_m_zh}”，请确认是要替换原条件还是追加新条件：',
                                'options': [f'替换为 {cl}', f'保留原条件，再加上 {cl}'],
                            },
                            parent_plan_id,
                            self.mode,
                        )
                    target_idx = found_idx
                else:
                    target_idx = len(conds) - 1 if len(conds) > 1 else 0

                target_cond = dict(conds[target_idx])
                th_res = _extract_threshold_with_unit(cl, target_cond['metric'])
                if not th_res['ok']:
                    return _clarify_result(
                        {'kind': th_res['kind'], 'question': th_res['reason'], 'options': ['请补充或修正该条件的数值与单位']},
                        parent_plan_id,
                        self.mode,
                    )
                new_op = _detect_op(cl, default_op=target_cond['op'])
                if th_res['value'] != target_cond['threshold'] or new_op != target_cond['op']:
                    target_cond['threshold'] = th_res['value']
                    target_cond['op'] = new_op
                    conds[target_idx] = target_cond
                    if 'conditions' in updated or updated.get('top_n') is not None:
                        updated.pop('group_by', None)
                        updated['conditions'] = conds
                        updated.setdefault('sort_by', {'metric': conds[0]['metric'], 'order': 'desc'})
                    else:
                        updated['group_by'] = {
                            'metric': target_cond['metric'],
                            'op': target_cond['op'],
                            'threshold_pp': target_cond['threshold'],
                        }
                    changed = True

        if updated.get('top_n') is not None and 'conditions' not in updated and conds:
            updated.pop('group_by', None)
            updated['conditions'] = conds
            updated.setdefault('sort_by', {'metric': conds[0]['metric'], 'order': 'desc'})
            changed = True

        ord_val, _ = _extract_rank_order(norm_text, strict_only=True)
        if ord_val is not None:
            if 'conditions' not in updated and conds:
                updated.pop('group_by', None)
                updated['conditions'] = conds
            sb = dict(updated.get('sort_by') or {'metric': conds[0]['metric'], 'order': 'desc'})
            if sb.get('order') != ord_val:
                sb['order'] = ord_val
                updated['sort_by'] = sb
                changed = True

        if not changed:
            return _clarify_result(
                {
                    'kind': 'unrecognized_followup',
                    'question': '未识别出条件筛选追问需要修改的参数（年份、门槛、追加条件或前 N 名）。',
                    'options': ['修改门槛数值', '追加一个筛选条件', '只看前 5 名', '切换筛选年份'],
                },
                parent_plan_id,
                self.mode,
            )

        diffs = _diff_dicts(parent_plan, updated)
        same_universe = not bool({d['field'] for d in diffs} & set(_UNIVERSE_FIELDS))
        return {
            'status': 'executable',
            'mode': self.mode,
            'defaults_used': [],
            'plan': updated,
            'parent_plan_id': parent_plan_id,
            'changes': None,
            'diff': diffs,
            'same_universe': same_universe,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }

    def _parse_initial(
        self,
        norm_text: str,
        context: dict,
        target_year: int,
        explicit_year: int | None,
        *,
        prefer_conditions_screen: bool = False,
        preserved_task: str | None = None,
    ) -> dict:
        defaults_used: list[str] = []

        sample = context.get('sample') or context.get('sample_key') or 'demo'
        if any(tok in norm_text for tok in ('白酒', '茅台', '汾酒', '公开年报')):
            if 'annual' in (context.get('allowed_samples') or (sample,)):
                sample = 'annual'

        if explicit_year is None:
            defaults_used.append(f'默认使用最近完整相邻基准年 {target_year}')

        year_industries = _get_industries_for_year(context, target_year)
        explicit_industry = _extract_explicit_industry(norm_text, year_industries)
        if explicit_industry is not None:
            industry = explicit_industry
        elif len(year_industries) == 1:
            industry = year_industries[0]
            defaults_used.append(f'默认选择行业/样本标签“{industry}”')
        elif len(year_industries) > 1:
            return _clarify_result(
                {
                    'kind': 'ambiguous_industry',
                    'question': f'基准年 {target_year} 包含多个行业标签，请明确指定要分析的行业。',
                    'options': year_industries,
                },
                None,
                self.mode,
            )
        else:
            industry = '制造业'

        is_compare_cue = any(
            tok in norm_text for tok in ('更容易', '对比', '比较', '两组', '观察组', '对照组', '降得更多', '第二年', '次年', '是否更')
        )
        is_screen_cue = any(tok in norm_text for tok in ('筛选', '找出', '列出', '有哪些', '哪几家', '只看', '排名前', '前'))
        has_cmp_op = bool(
            re.search(r'(?:高于|大于|超过|低于|小于|不低于|不高于|不少于|不超过|至少|至多|>=|<=|≥|≤|>|<)', norm_text)
        )
        if not is_compare_cue and re.search(r'(?:或者|或)', norm_text):
            or_parts = [p.strip() for p in re.split(r'(?:或者|或)', norm_text) if p.strip()]
            or_metrics = extract_mentioned_metrics(norm_text, include_raw=True)
            if len(or_metrics) >= 2 or (
                has_cmp_op
                and sum(
                    1
                    for p in or_parts
                    if re.search(r'(?:高于|大于|超过|低于|小于|不低于|不高于|不少于|不超过|至少|至多|>=|<=|≥|≤|>|<)', p)
                    or extract_mentioned_metrics(p, include_raw=True)
                )
                >= 2
            ):
                return _clarify_result(
                    {
                        'kind': 'unsupported_or_screen',
                        'preserved_task': 'screen',
                        'question': '多条件筛选目前仅支持“且”（同时满足所有条件），暂不支持“或”条件。请确认是否改为“且”。',
                        'options': ['改为“且”（同时满足全部条件）', '只按第一个条件筛选'],
                    },
                    None,
                    self.mode,
                )

        has_and_multi_cue = bool(re.search(r'(?:并且|同时|且)', norm_text)) and has_cmp_op
        if preserved_task == 'screen':
            task = 'screen'
        else:
            task = 'screen' if ((is_screen_cue or has_and_multi_cue) and not is_compare_cue) else 'compare'

        if task == 'screen':
            screen_years = _extract_all_years(norm_text)
            if len(screen_years) >= 2:
                yr_str = '、'.join(f'{y} 年' for y in screen_years)
                return _clarify_result(
                    {
                        'kind': 'multi_year_single_year_task',
                        'preserved_task': 'screen',
                        'question': f'条件筛选目前仅支持单个年度，检测到多个年份（{yr_str}），请确认要基于哪一年筛选。',
                        'options': [f'仅筛选 {y} 年' for y in screen_years],
                    },
                    None,
                    self.mode,
                )

            top_m = re.search(r'(?:排名前|前)\s*(\d+|[一二两三四五六七八九十]+)\s*(?:名|家)', norm_text)
            top_n_val = None
            if top_m:
                pn = parse_cn_or_arabic_number(top_m.group(1))
                if pn is not None and int(pn) >= 1:
                    top_n_val = int(pn)

            tail_m = re.search(
                r'([，,。]?\s*(?:按.+?(?:排序|从高到低|从低到高|升序|降序)|(?:取|排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家)).*)$',
                norm_text,
            )
            cond_body = norm_text[:tail_m.start()].strip() if tail_m else norm_text
            sort_tail = tail_m.group(1).strip() if tail_m else ''

            raw_clauses = [cl.strip() for cl in re.split(r'(?:并且|同时|且)', cond_body) if cl.strip()]
            raw_clauses = [
                cl
                for cl in raw_clauses
                if not re.fullmatch(
                    r'(?:按.+?(?:排序|从高到低|从低到高|升序|降序)|(?:取|排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家))',
                    cl,
                )
            ]
            _legacy_gb_metrics = {'ar_minus_revenue_growth_pp', 'revenue_growth_pct', 'ar_growth_pct', 'net_margin', 'roa'}
            single_cond_metrics = extract_mentioned_metrics(raw_clauses[0], include_raw=True) if len(raw_clauses) == 1 else []
            single_uses_conditions = len(raw_clauses) == 1 and (
                prefer_conditions_screen
                or (bool(single_cond_metrics) and single_cond_metrics[0] not in _legacy_gb_metrics)
            )
            has_multi = len(raw_clauses) >= 2 or top_n_val is not None or single_uses_conditions
            if has_multi:
                if len(raw_clauses) > 3:
                    return _clarify_result(
                        {
                            'kind': 'too_many_conditions',
                            'question': f'多条件筛选最多支持 3 个条件，当前检测到 {len(raw_clauses)} 个条件。请删减条件后重试，或确认仅保留前 3 个条件。',
                            'options': ['保留前 3 个条件继续筛选', '重新输入 1–3 个筛选条件'],
                        },
                        None,
                        self.mode,
                    )
                parsed_conds: list[dict[str, Any]] = []
                for cl in raw_clauses:
                    cl_clean = re.sub(r'(?:排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家).*$', '', cl).strip()
                    cl_metrics = extract_mentioned_metrics(cl_clean, include_raw=True)
                    if not cl_metrics:
                        return _clarify_result(
                            {
                                'kind': 'unrecognized_condition_metric',
                                'question': f'未能识别筛选条件“{cl_clean}”中的有效财务指标，请重述该条件或删除后再筛选。',
                                'options': ['请重新输入该条件的指标名称与门槛'],
                            },
                            None,
                            self.mode,
                        )
                    th_res = _extract_threshold_with_unit(cl_clean, cl_metrics[0])
                    if not th_res['ok']:
                        return _clarify_result(
                            {
                                'kind': th_res['kind'],
                                'question': th_res['reason'],
                                'options': ['请补充或修正该条件的数值与单位'],
                            },
                            None,
                            self.mode,
                        )
                    c_op = _detect_op(cl_clean, default_op='gt')
                    parsed_conds.append({'metric': cl_metrics[0], 'op': c_op, 'threshold': th_res['value']})

                if len(parsed_conds) >= 2 or (len(parsed_conds) == 1 and (top_n_val is not None or single_uses_conditions)):
                    screen_year = target_year
                    s_defaults = list(defaults_used)
                    if explicit_year is None and context.get('years'):
                        latest_y = max(int(y) for y in context['years'])
                        if latest_y != target_year:
                            screen_year = latest_y
                            s_defaults = [d for d in s_defaults if '默认使用最近完整相邻基准年' not in d]
                            s_defaults.append(f'默认使用快照最新完整年度 {screen_year}')
                            year_industries = _get_industries_for_year(context, screen_year)
                            if year_industries and industry not in year_industries:
                                industry = year_industries[0]
                    sort_m = parsed_conds[0]['metric']
                    sort_match = re.search(r'按\s*([^\s，,。]+?)\s*(?:从高到低|从低到高|升序|降序|排序)', norm_text)
                    if sort_match:
                        sm_list = extract_mentioned_metrics(sort_match.group(1), include_raw=True)
                        if sm_list:
                            sort_m = sm_list[0]
                    ord_val, ord_conflict = _extract_rank_order(sort_tail or norm_text, strict_only=True)
                    if ord_conflict:
                        return _clarify_result(
                            {
                                'kind': 'conflicting_order',
                                'question': '同时检测到升序与降序指令，请确认按升序（从低到高）还是降序（从高到低）排序。',
                                'options': ['按升序（从低到高）排序', '按降序（从高到低）排序'],
                            },
                            None,
                            self.mode,
                        )
                    sort_ord = ord_val or 'desc'
                    multi_plan: dict[str, Any] = {
                        'task': 'screen',
                        'sample': sample,
                        'year': screen_year,
                        'industry': industry,
                        'conditions': parsed_conds,
                        'sort_by': {'metric': sort_m, 'order': sort_ord},
                    }
                    if top_n_val is not None:
                        multi_plan['top_n'] = top_n_val
                    return {
                        'status': 'executable_with_defaults' if s_defaults else 'executable',
                        'mode': self.mode,
                        'defaults_used': s_defaults,
                        'plan': multi_plan,
                        'parent_plan_id': None,
                        'changes': None,
                        'diff': [],
                        'same_universe': None,
                        'clarification': None,
                        'missing': None,
                        'rejection': None,
                    }

        cond_metric: str | None = None  # 分组比较中写明的净利率或 ROA 条件
        if task == 'compare':
            mentioned_metrics = extract_mentioned_metrics(norm_text, include_raw=True)
            _compare_supported = {
                'ar_minus_revenue_growth_pp',
                'revenue_growth_pct',
                'ar_growth_pct',
                'roa',
                'net_margin',
                'ar',
                'revenue',
                'assets',
                'profit',
            }
            unsupported_mentioned = [m for m in mentioned_metrics if m not in _compare_supported]
            cond, cond_rest = _compare_condition(norm_text)
            cond_metrics = extract_mentioned_metrics(cond, include_raw=True)
            if not unsupported_mentioned and '应收' not in cond and not any(t in cond for t in ('增速', '同比', '增长', '涨得快')):
                # B-39：条件里写明的指标必须照用；不能按它分组时请用户澄清，不能换成默认的应收增速差
                if cond_metrics and cond_metrics[0] in ('net_margin', 'roa'):
                    cond_metric = cond_metrics[0]
                else:
                    unsupported_mentioned = cond_metrics
                    vague = re.search(r'[\u4e00-\u9fff]{1,6}(?:大|小|高|低|多|少|好|差|强|弱)$', re.sub(r'\d{4}\s*年|盈利能力', '', cond))
                    if vague and not cond_metrics:
                        return _clarify_result(
                            {
                                'kind': 'unrecognized_compare_condition',
                                'question': f'没有识别出分组条件“{vague.group()}”对应的指标。请写明指标和门槛，例如“2023年净利率大于20%的公司”。',
                                'options': ['改按应收增速减营收增速分组，比较次年 ROA', '改用条件筛选查看该指标'],
                            },
                            None,
                            self.mode,
                        )
            if cond and _HORIZON_CUE_RE.search(cond_rest):  # 结果指标同理：写明了营收等指标时不能换成 ROA
                unsupported_mentioned += [m for m in extract_mentioned_metrics(cond_rest, include_raw=True)
                                          if m not in ('net_margin', 'roa') and m not in unsupported_mentioned]
            if unsupported_mentioned:
                names_zh = '、'.join(get_metric(m)['zh_name'] for m in unsupported_mentioned)
                return _clarify_result(
                    {
                        'kind': 'unsupported_compare_metrics',
                        'question': f'当前分组比较规则解析暂不支持按“{names_zh}”自动分组或作为结果指标，请改用支持的指标（如应收与营收增速差、ROA、销售净利率），或改用条件筛选 / 模型解析。',
                        'options': [
                            '改按应收增速减营收增速分组，比较次年 ROA',
                            '改用条件筛选查看该指标',
                        ],
                    },
                    None,
                    self.mode,
                )

        g_metric = cond_metric or _identify_grouping_metric(norm_text, task)
        g_text, o_text = (cond, cond_rest) if cond_metric else (norm_text, norm_text)
        g_unit = get_metric(g_metric)['unit']
        has_pp_unit = ('百分点' in g_text) or ('pp' in g_text.lower())
        if g_unit == '%' and has_pp_unit:
            return _clarify_result(
                {
                    'kind': 'unit_mismatch',
                    'question': (
                        f'“{get_metric(g_metric)["zh_name"]}”的计量单位为百分比（%），而非百分点。'
                        '请确认您是想按百分比门槛筛选该指标，还是按应收与营收增速差（百分点）比较。'
                    ),
                    'options': [
                        f'按 {get_metric(g_metric)["zh_name"]}（%）筛选',
                        '改为应收增速减营收增速（百分点）',
                    ],
                },
                None,
                self.mode,
            )

        op = _detect_op(g_text, default_op='gt')
        threshold = _extract_threshold_number(g_text)
        if threshold is None:
            threshold = 0
            if task == 'compare' or any(tok in norm_text for tok in ('涨得快', '增速快', '高')):
                defaults_used.append('未指定具体阈值，默认门槛为 0')

        low = norm_text.lower()
        if task == 'screen':
            if g_metric == 'roa' and not any(tok in low for tok in _OUTCOME_ROA_EXPLICIT):
                defaults_used.append('将“盈利能力好”默认解释为总资产收益率（ROA）大于 0%，可改用销售净利率')
            plan = {
                'task': 'screen',
                'sample': sample,
                'year': target_year,
                'industry': industry,
                'group_by': {'metric': g_metric, 'op': op, 'threshold_pp': threshold},
            }
        else:
            if any(tok in o_text for tok in _OUTCOME_NET_MARGIN_PHRASES):
                o_metric = 'net_margin'
                if '销售净利率' not in o_text and '净利率' not in o_text:
                    defaults_used.append('将“每百元销售收入能赚多少”解释为销售净利率（net_margin），明确标注口径更换')
            else:
                o_metric = 'roa'
                if not any(tok in o_text.lower() for tok in _OUTCOME_ROA_EXPLICIT):
                    defaults_used.append('将“盈利能力”默认解释为总资产收益率（ROA），可改用销售净利率')

            if any(tok in norm_text for tok in ('降得更多', '下降幅度', '变化幅度', '多多少', '平均变化', '平均差', '均值')):
                event = 'change_magnitude'
                summary = 'mean_diff'
                if any(tok in norm_text for tok in ('降得更多', '下降幅度', '变化幅度')):
                    defaults_used.append('将“降得更多”解释为比较两组平均变化幅度（mean_diff）')
            elif any(tok in norm_text for tok in ('上升', '提高', '改善', '增长')) and '下降' not in norm_text:
                event = 'increase'
                summary = 'event_rate'
            else:
                event = 'decrease'
                summary = 'event_rate'

            plan = {
                'task': 'compare',
                'sample': sample,
                'year': target_year,
                'industry': industry,
                'group_by': {
                    'metric': g_metric,
                    'op': op,
                    'threshold_pp': threshold,
                },
                'outcome': {
                    'metric': o_metric,
                    'horizon': 1,
                    'event': event,
                },
                'summary': summary,
            }
            if summary == 'mean_diff':
                perm_parsed = _extract_permutation_params(norm_text)
                if not perm_parsed['ok']:
                    return _clarify_result(
                        {
                            'kind': 'invalid_permutation_params',
                            'question': perm_parsed['reason'],
                            'options': ['使用默认 2000 次置换与种子 42'],
                        },
                        None,
                        self.mode,
                    )
                plan['permutation_seed'] = (
                    perm_parsed['permutation_seed'] if perm_parsed['permutation_seed'] is not None else 42
                )
                plan['n_permutations'] = (
                    perm_parsed['n_permutations'] if perm_parsed['n_permutations'] is not None else 2000
                )
                plan['perm_algorithm'] = 'perm_mean_diff_v1'

        status = 'executable_with_defaults' if defaults_used else 'executable'
        return {
            'status': status,
            'mode': self.mode,
            'defaults_used': defaults_used,
            'plan': plan,
            'parent_plan_id': None,
            'changes': None,
            'diff': [],
            'same_universe': None,
            'clarification': None,
            'missing': None,
            'rejection': None,
        }


# ModelIntentBackend and normalization helpers are split into intent_model.py (re-exported above).


def _changes_from_diffs(diffs: list[dict]) -> dict:
    """Build a minimal nested delta dict containing only fields that actually changed."""
    changes: dict = {}
    for d in diffs:
        parts = d['field'].split('.')
        cursor = changes
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = d['new']
    return changes


def _invalid_candidate_response(
    error_msg: str,
    *,
    mode: str,
    parent_plan_id: str | None,
    status: str = 'invalid_plan',
    missing: dict | None = None,
    model_version: str | None = None,
    prompt_version: str | None = None,
    raw_response: str | None = None,
) -> dict:
    return {
        'status': status,
        'mode': mode,
        'summary_zh': error_msg,
        'explanation': {},
        'plan': None,
        'parent_plan_id': parent_plan_id,
        'changes': None,
        'diff': [],
        'same_universe': None,
        'clarification': None,
        'missing': missing,
        'rejection': None,
        'error': error_msg,
        'requires_confirmation': False,
        'confirmed': False,
        'validation': {'ok': False, 'status': status, 'error': error_msg},
        'model_version': model_version,
        'prompt_version': prompt_version,
        'raw_response': raw_response,
    }


def _call_backend_parse(
    backend: IntentBackend,
    question: str,
    context: dict,
    *,
    parent_plan: dict | None,
    parent_plan_id: str | None,
    pending_clarification: dict | None = None,
    validation_feedback: str | None = None,
    retry_no: int = 0,
) -> dict:
    """Invoke backend.parse while safely handling backends with narrower signatures."""
    kwargs: dict[str, Any] = {
        'parent_plan': parent_plan,
        'parent_plan_id': parent_plan_id,
    }
    try:
        sig = inspect.signature(backend.parse)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if pending_clarification is not None and (has_var_kw or 'pending_clarification' in params):
            kwargs['pending_clarification'] = pending_clarification
        if validation_feedback is not None and (has_var_kw or 'validation_feedback' in params):
            kwargs['validation_feedback'] = validation_feedback
        if retry_no and (has_var_kw or 'retry_no' in params):
            kwargs['retry_no'] = retry_no
    except (TypeError, ValueError):
        pass
    return backend.parse(question, context, **kwargs)


def _compute_programmatic_field_sources_and_defaults(
    *,
    question: str,
    context: dict,
    final_plan: dict,
    parent_copy: dict | None,
    pending_clarification: dict | None,
    diffs: list[dict] | None,
) -> tuple[dict[str, str], list[str]]:
    """Deterministically classify each plan field's provenance and derive defaults_used."""
    orig_q = ''
    if isinstance(pending_clarification, dict):
        orig_q = str(pending_clarification.get('original_question') or '').strip()
    combined_q = f'{orig_q} {question}'.strip() if orig_q else str(question or '')
    norm_q = _normalize_text(combined_q)
    norm_q_low = norm_q.lower()
    q_years = _extract_all_years(combined_q)
    task = str(final_plan.get('task') or 'compare')
    is_followup = parent_copy is not None
    changed_fields = {str(d.get('field') or '') for d in (diffs or []) if isinstance(d, dict)}

    field_sources: dict[str, str] = {}
    defaults_used: list[str] = []

    # 1. year
    yr = final_plan.get('year')
    if is_followup and 'year' not in changed_fields:
        field_sources['year'] = 'inherited'
    else:
        has_explicit_yr = yr is not None and int(yr) in q_years
        if has_explicit_yr:
            field_sources['year'] = 'explicit'
        elif isinstance(pending_clarification, dict) and pending_clarification.get('kind') == 'missing_year':
            field_sources['year'] = 'clarified'
        else:
            field_sources['year'] = 'default'
            defaults_used.append(f'默认使用最新可用基准年 {yr}')

    # 2. industry
    if is_followup and 'industry' not in changed_fields:
        field_sources['industry'] = 'inherited'
    elif task in ('company_lookup', 'peer_compare', 'dupont'):
        field_sources['industry'] = 'explicit'
    else:
        known_inds = _get_industries_for_year(context, yr) if type(yr) is int else []
        if not known_inds:
            all_inds: set[str] = set()
            for vals in (context.get('industries_by_year') or {}).values():
                all_inds.update(str(v).strip() for v in (vals or []) if str(v).strip())
            known_inds = sorted(all_inds)
        if _extract_explicit_industry(norm_q, known_inds) is not None:
            field_sources['industry'] = 'explicit'
        elif isinstance(pending_clarification, dict) and pending_clarification.get('kind') == 'ambiguous_industry':
            field_sources['industry'] = 'clarified'
        else:
            field_sources['industry'] = 'default'
            defaults_used.append(f"默认选择行业/样本标签“{final_plan.get('industry')}”")

    # 3. group_by (compare / single-cond screen)
    gb = final_plan.get('group_by')
    if isinstance(gb, dict):
        if is_followup and 'group_by.metric' not in changed_fields:
            field_sources['group_by.metric'] = 'inherited'
        elif gb.get('metric') == 'roa' and '盈利能力' in norm_q:
            field_sources['group_by.metric'] = 'default'
            defaults_used.append('将“盈利能力”默认解释为总资产收益率（ROA）')
        else:
            field_sources['group_by.metric'] = 'explicit'

        if is_followup and 'group_by.threshold_pp' not in changed_fields:
            field_sources['group_by.threshold_pp'] = 'inherited'
        elif gb.get('threshold_pp') == 0 and _extract_threshold_number(combined_q) is None:
            field_sources['group_by.threshold_pp'] = 'default'
            defaults_used.append('未指定具体阈值，默认门槛为 0')
        else:
            field_sources['group_by.threshold_pp'] = 'explicit'

    # 3b. conditions (multi-condition screen)
    conds = final_plan.get('conditions')
    if isinstance(conds, list):
        for c_idx, _cond in enumerate(conds):
            for sub_k in ('metric', 'op', 'threshold'):
                f_key = f'conditions[{c_idx}].{sub_k}'
                field_sources[f_key] = (
                    'inherited'
                    if (is_followup and 'conditions' not in changed_fields and f_key not in changed_fields)
                    else 'explicit'
                )

    # 4. outcome & summary (compare / optional company_lookup outcome)
    out = final_plan.get('outcome')
    if isinstance(out, dict):
        if is_followup and 'outcome.metric' not in changed_fields:
            field_sources['outcome.metric'] = 'inherited'
        elif out.get('metric') == 'net_margin' and '每百元销售收入能赚多少' in norm_q:
            field_sources['outcome.metric'] = 'default'
            defaults_used.append('将“每百元销售收入能赚多少”解释为销售净利率（net_margin）')
        elif out.get('metric') == 'roa' and '盈利能力' in norm_q:
            field_sources['outcome.metric'] = 'default'
            defaults_used.append('将“盈利能力”默认解释为总资产收益率（ROA）')
        elif task == 'company_lookup' and not any(k in norm_q_low for k in ('roa', '净利率', '毛利率', 'roe', '总资产收益率')):
            field_sources['outcome.metric'] = 'default'
            defaults_used.append('次年结果默认评估总资产收益率（ROA）')
        else:
            field_sources['outcome.metric'] = 'explicit'

        if task == 'compare':
            if is_followup and 'outcome.event' not in changed_fields and 'summary' not in changed_fields:
                field_sources['outcome.event'] = 'inherited'
                field_sources['summary'] = 'inherited'
            elif (
                out.get('event') == 'change_magnitude'
                and final_plan.get('summary') == 'mean_diff'
                and any(k in norm_q for k in ('降得更多', '下降幅度', '变化幅度'))
            ):
                field_sources['outcome.event'] = 'default'
                field_sources['summary'] = 'default'
                defaults_used.append('将“降得更多”解释为比较两组平均变化幅度（mean_diff）')
            else:
                field_sources['outcome.event'] = 'explicit'
                field_sources['summary'] = 'explicit'

    # 5. single-company fields
    if task in ('company_lookup', 'peer_compare', 'dupont'):
        field_sources['company_code'] = (
            'inherited' if (is_followup and 'company_code' not in changed_fields) else 'explicit'
        )
    if task == 'peer_compare':
        if is_followup and 'order' not in changed_fields:
            field_sources['order'] = 'inherited'
        elif _extract_rank_order(norm_q, strict_only=False)[0] is not None:
            field_sources['order'] = 'explicit'
        else:
            field_sources['order'] = 'task_default'
    if task == 'dupont':
        if is_followup and 'base_year' not in changed_fields:
            field_sources['base_year'] = 'inherited'
        elif final_plan.get('base_year') is not None and int(final_plan['base_year']) in q_years:
            field_sources['base_year'] = 'explicit'
        else:
            field_sources['base_year'] = 'default'
            defaults_used.append(f"默认以 {final_plan.get('base_year')} 年为基期")
        field_sources['chain_order'] = (
            'inherited' if (is_followup and 'chain_order' not in changed_fields) else 'explicit'
        )

    return field_sources, defaults_used


_BOUND_OP_NUM_RE = re.compile(
    r'(?P<op>至少|不低于|大于等于|>=|≥|至多|不超过|小于等于|<=|≤|高于|超过|大于|>|低于|小于|<|快于|快|慢于|慢)'
    r'\s*(?:快|慢)?\s*(?P<num>-?\d+(?:\.\d+)?|[一二三四五六七八九十两半]+)\s*(?:个?百分点|pp|%)?'
)
_BOUND_OP_MAP = {
    '至少': 'ge',
    '不低于': 'ge',
    '大于等于': 'ge',
    '>=': 'ge',
    '≥': 'ge',
    '至多': 'le',
    '不超过': 'le',
    '小于等于': 'le',
    '<=': 'le',
    '≤': 'le',
    '低于': 'lt',
    '小于': 'lt',
    '<': 'lt',
    '慢于': 'lt',
    '慢': 'lt',
    '高于': 'gt',
    '超过': 'gt',
    '大于': 'gt',
    '>': 'gt',
    '快于': 'gt',
    '快': 'gt',
}
_HORIZON_CUE_RE = re.compile(r'(?:次年|第二年|下一年|后一年)')


def _split_compare_clauses(norm_q: str) -> tuple[str, str]:
    """Split a compare question into grouping clause and outcome clause without cross-clause bleed."""
    if not _HORIZON_CUE_RE.search(norm_q):
        return norm_q, ''
    parts = [p.strip() for p in re.split(r'[，,。；;？\?]', norm_q) if p.strip()]
    if len(parts) <= 1:
        m = _HORIZON_CUE_RE.search(norm_q)
        assert m is not None
        return norm_q[: m.start()].strip(), norm_q[m.start() :].strip()
    outcome_parts = [p for p in parts if _HORIZON_CUE_RE.search(p)]
    group_parts = [p for p in parts if not _HORIZON_CUE_RE.search(p)]
    return '，'.join(group_parts), '，'.join(outcome_parts)


def _extract_bound_op_and_threshold(clause: str) -> tuple[str | None, int | float | None]:
    """Extract (op, threshold) only when an operator and numeric threshold are bound in the same clause."""
    m = _BOUND_OP_NUM_RE.search(clause or '')
    if not m:
        return None, None
    op = _BOUND_OP_MAP.get(m.group('op'))
    num = parse_cn_or_arabic_number(m.group('num'))
    return op, num


_LEGACY_SCREEN_GB_METRICS = frozenset(
    {'ar_minus_revenue_growth_pp', 'revenue_growth_pct', 'ar_growth_pct', 'net_margin', 'roa'}
)


def _reconcile_model_plan_with_question(
    combined_q: str,
    norm_q: str,
    plan_obj: dict,
    pending_clarification: dict | None,
    context: dict | None = None,
) -> tuple[dict, dict | None]:
    """Reconcile a model-proposed initial plan against clause-level cues and blocking ambiguities."""
    pending_kind = pending_clarification.get('kind') if isinstance(pending_clarification, dict) else None
    clar = _detect_clarification(norm_q, None)
    if clar is not None and clar.get('kind') != pending_kind:
        return plan_obj, clar

    task = str(plan_obj.get('task') or '')
    q_years = _extract_all_years(combined_q)
    if task == 'peer_compare' and len(q_years) >= 2 and pending_kind != 'multi_year_single_year_task':
        return plan_obj, {
            'kind': 'multi_year_single_year_task',
            'question': '同业排名对比仅支持单年度查询，请指定一个具体年份（例如 2024 年）。',
            'options': [f'仅查看 {y} 年同业排名' for y in q_years[:3]],
        }

    fixed = deepcopy(plan_obj)
    ctx_years = sorted(int(y) for y in ((context or {}).get('years') or []))
    ctx_adj = sorted(int(y) for y in ((context or {}).get('adjacent_years') or []))
    if task in ('compare', 'screen', 'peer_compare') and len(q_years) == 1:
        fixed['year'] = q_years[0]
    elif not q_years:
        cur_y = fixed.get('year')
        cur_y_valid_int = type(cur_y) is int and cur_y in ctx_years
        if task == 'peer_compare' and ctx_years and (cur_y is None or cur_y_valid_int):
            fixed['year'] = ctx_years[-1]
        elif task == 'compare' and ctx_adj and cur_y is None:
            fixed['year'] = ctx_adj[-1]
        elif task == 'company_lookup' and ctx_years and (cur_y is None or cur_y_valid_int) and any(k in norm_q for k in ('近三年', '近3年', '最近三年')):
            yrs_3 = ctx_years[-3:]
            fixed['years'] = yrs_3
            fixed['year'] = yrs_3[-1]
    elif task == 'dupont':
        if len(q_years) >= 2:
            y_sorted = sorted(q_years)
            fixed['base_year'] = y_sorted[0]
            fixed['year'] = y_sorted[1]
        elif len(q_years) == 1:
            fixed['year'] = q_years[0]
    elif task == 'company_lookup':
        m_range = re.search(r'(\d{4})\s*年?\s*(?:到|至|-|~|—)\s*(\d{4})\s*年?', combined_q)
        if m_range:
            y1, y2 = sorted((int(m_range.group(1)), int(m_range.group(2))))
            fixed['years'] = list(range(y1, y2 + 1))
            fixed['year'] = y2
        elif q_years:
            fixed['years'] = sorted(set(q_years))
            fixed['year'] = max(q_years)

    if task == 'compare':
        group_clause, outcome_clause = _split_compare_clauses(norm_q)
        if isinstance(fixed.get('group_by'), dict):
            gb = fixed['group_by']
            b_op, b_num = _extract_bound_op_and_threshold(group_clause)
            if b_num is not None:
                gb['threshold_pp'] = b_num
                if b_op is not None:
                    gb['op'] = b_op
        if isinstance(fixed.get('outcome'), dict) and outcome_clause:
            out = fixed['outcome']
            if out.get('event') in ('increase', 'decrease'):
                has_up = any(k in outcome_clause for k in ('上升', '提高', '高于上年', '变好'))
                has_down = any(k in outcome_clause for k in ('下降', '降低', '低于上年', '变差'))
                if has_up and not has_down:
                    out['event'] = 'increase'
                elif has_down and not has_up:
                    out['event'] = 'decrease'
        if fixed.get('summary') == 'mean_diff':
            has_explicit_perm = bool(
                re.search(r'(?:种子|seed|置换|排列|抽样|n_permutations)\s*[:=：]?\s*\d+|\d+\s*次', norm_q, re.IGNORECASE)
            )
            if not has_explicit_perm:
                fixed['permutation_seed'] = 42
                fixed['n_permutations'] = 2000
                fixed['perm_algorithm'] = 'perm_mean_diff_v1'

    elif task == 'screen':
        tail_m = re.search(
            r'([，,。]?\s*(?:按.+?(?:排序|从高到低|从低到高|升序|降序)|(?:取|排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家)).*)$',
            norm_q,
        )
        cond_body = norm_q[: tail_m.start()].strip() if tail_m else norm_q
        if isinstance(fixed.get('group_by'), dict):
            gb = fixed['group_by']
            b_op, b_num = _extract_bound_op_and_threshold(cond_body)
            if b_num is not None:
                gb['threshold_pp'] = b_num
                if b_op is not None:
                    gb['op'] = b_op
        elif isinstance(fixed.get('conditions'), list) and fixed['conditions']:
            raw_clauses = [cl.strip() for cl in re.split(r'(?:并且|同时|且)', cond_body) if cl.strip()]
            if len(raw_clauses) > 3 and pending_kind != 'too_many_conditions':
                return plan_obj, {
                    'kind': 'too_many_conditions',
                    'question': f'多条件筛选最多支持 3 个条件，当前检测到 {len(raw_clauses)} 个条件。请删减条件后重试。',
                    'options': ['保留前 3 个条件继续筛选', '重新输入 1–3 个筛选条件'],
                }
            parsed_clauses: list[dict[str, Any]] = []
            for cl in raw_clauses:
                cl_clean = re.sub(r'(?:排名前|前)\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:名|家).*$', '', cl).strip()
                cl_metrics = extract_mentioned_metrics(cl_clean, include_raw=True)
                if not cl_metrics:
                    if len(raw_clauses) >= 2:
                        return plan_obj, {
                            'kind': 'unrecognized_condition_metric',
                            'question': f'未能识别筛选条件“{cl_clean}”中的有效财务指标，请重述该条件或删除后再筛选。',
                            'options': ['请重新输入该条件的指标名称与门槛'],
                        }
                    continue
                m_id = cl_metrics[0]
                th_res = _extract_threshold_with_unit(cl_clean, m_id)
                if not th_res['ok']:
                    return plan_obj, {
                        'kind': th_res['kind'],
                        'question': th_res['reason'],
                        'options': ['请补充或修正该条件的数值与单位'],
                    }
                c_op = _detect_op(cl_clean, default_op='gt')
                parsed_clauses.append({'metric': m_id, 'op': c_op, 'threshold': th_res['value']})

            if parsed_clauses:
                model_metrics = Counter(str(c.get('metric') or '') for c in fixed['conditions'] if isinstance(c, dict))
                parsed_metrics = Counter(p['metric'] for p in parsed_clauses)
                if model_metrics == parsed_metrics:
                    used_idx: set[int] = set()
                    for cond_item in fixed['conditions']:
                        if not isinstance(cond_item, dict):
                            continue
                        cm = str(cond_item.get('metric') or '')
                        for p_idx, p_item in enumerate(parsed_clauses):
                            if p_idx not in used_idx and p_item['metric'] == cm:
                                cond_item['op'] = p_item['op']
                                cond_item['threshold'] = p_item['threshold']
                                used_idx.add(p_idx)
                                break
                else:
                    fixed['conditions'] = deepcopy(parsed_clauses)

        # Normalize single-condition legacy screen vs multi-condition/sorted screen
        has_explicit_sort = bool(re.search(r'(?:按.+?(?:排序|从高到低|从低到高|升序|降序)|排序)', norm_q))
        if (
            isinstance(fixed.get('conditions'), list)
            and len(fixed['conditions']) == 1
            and not fixed.get('top_n')
            and not has_explicit_sort
            and isinstance(fixed['conditions'][0], dict)
            and fixed['conditions'][0].get('metric') in _LEGACY_SCREEN_GB_METRICS
        ):
            c0 = fixed['conditions'][0]
            fixed['group_by'] = {
                'metric': c0['metric'],
                'op': c0['op'],
                'threshold_pp': c0.get('threshold', c0.get('threshold_pp')),
            }
            fixed.pop('conditions', None)
            fixed.pop('sort_by', None)
        elif isinstance(fixed.get('conditions'), list) and fixed['conditions']:
            if not fixed.get('sort_by') and isinstance(fixed['conditions'][0], dict):
                fixed['sort_by'] = {'metric': fixed['conditions'][0]['metric'], 'order': 'desc'}

    return fixed, None


def _finalize_candidate_output(
    raw_res: Any,
    *,
    context: dict,
    mode: str,
    parent_copy: dict | None,
    parent_plan_id: str | None,
    question: str = '',
    pending_clarification: dict | None = None,
) -> dict:
    """Apply strict A1a schema/whitelist checks and follow-up merge to a backend candidate."""
    if not isinstance(raw_res, dict) or not all(isinstance(k, str) for k in raw_res.keys()):
        return _invalid_candidate_response(
            '后端返回结构必须为字符串键 JSON 对象', mode=mode, parent_plan_id=parent_plan_id
        )

    for str_meta_key in ('model_version', 'prompt_version', 'raw_response', 'summary_zh', 'mode', 'parent_plan_id'):
        val = raw_res.get(str_meta_key)
        if val is not None and not isinstance(val, str):
            return _invalid_candidate_response(
                f'候选字段 {str_meta_key} 类型非法，需为字符串',
                mode=mode,
                parent_plan_id=parent_plan_id,
            )

    model_version = raw_res.get('model_version')
    prompt_version = raw_res.get('prompt_version')
    raw_response = raw_res.get('raw_response')

    extra_cand_keys = set(raw_res.keys()) - _ALLOWED_CANDIDATE_KEYS
    if extra_cand_keys:
        return _invalid_candidate_response(
            f'后端返回包含未授权字段: {sorted(extra_cand_keys)}',
            mode=mode,
            parent_plan_id=parent_plan_id,
            model_version=model_version,
            prompt_version=prompt_version,
            raw_response=raw_response,
        )

    status = raw_res.get('status')
    if not isinstance(status, str) or status not in _ALLOWED_STATUSES:
        return _invalid_candidate_response(
            f'后端返回非法状态: {status!r}',
            mode=mode,
            parent_plan_id=parent_plan_id,
            model_version=model_version,
            prompt_version=prompt_version,
            raw_response=raw_response,
        )

    raw_defaults = raw_res.get('defaults_used')
    if raw_defaults is not None:
        if not isinstance(raw_defaults, list) or not all(isinstance(item, str) for item in raw_defaults):
            return _invalid_candidate_response(
                '候选字段 defaults_used 类型非法，需为字符串列表',
                mode=mode,
                parent_plan_id=parent_plan_id,
                model_version=model_version,
                prompt_version=prompt_version,
                raw_response=raw_response,
            )

    for dict_key in ('clarification', 'missing', 'rejection', 'explanation'):
        val = raw_res.get(dict_key)
        if val is not None and not isinstance(val, dict):
            return _invalid_candidate_response(
                f'候选字段 {dict_key} 类型非法，需为对象',
                mode=mode,
                parent_plan_id=parent_plan_id,
                model_version=model_version,
                prompt_version=prompt_version,
                raw_response=raw_response,
            )

    if status in ('clarify', 'missing_data', 'rejected'):
        clarification = raw_res.get('clarification') if status == 'clarify' else None
        missing = raw_res.get('missing') if status == 'missing_data' else None
        rejection = raw_res.get('rejection') if status == 'rejected' else None
        if status == 'clarify' and not isinstance(clarification, dict):
            clarification = {'kind': 'clarify', 'question': raw_res.get('summary_zh') or '请进一步确认参数', 'options': []}
        if status == 'missing_data' and not isinstance(missing, dict):
            missing = {'reason': raw_res.get('summary_zh') or '数据覆盖不足'}
        if status == 'missing_data' and isinstance(missing, dict):
            missing = deepcopy(missing)
            avail_f_set = {str(f) for f in (context.get('available_fields') or [])}
            if isinstance(missing.get('missing_years'), list):
                norm_yrs: list[int] = []
                for yv in missing['missing_years']:
                    try:
                        yi = int(str(yv).strip())
                        if yi not in norm_yrs:
                            norm_yrs.append(yi)
                    except (TypeError, ValueError):
                        pass
                missing['missing_years'] = sorted(norm_yrs)
            if isinstance(missing.get('missing_fields'), list):
                norm_flds: list[str] = []
                for fv in missing['missing_fields']:
                    fs = str(fv).strip()
                    if fs in INDICATOR_DICTIONARY and INDICATOR_DICTIONARY[fs].get('kind') != 'raw':
                        for dep in INDICATOR_DICTIONARY[fs].get('depends_on') or []:
                            if dep not in avail_f_set and dep not in norm_flds:
                                norm_flds.append(dep)
                    elif fs and fs not in norm_flds:
                        norm_flds.append(fs)
                missing['missing_fields'] = norm_flds
            if mode == 'model' and parent_copy is None:
                orig_q = str(pending_clarification.get('original_question') or '').strip() if isinstance(pending_clarification, dict) else ''
                comp_q = f'{orig_q} {question}'.strip() if orig_q else str(question or '')
                norm_cq = _normalize_text(comp_q)
                clar_hit = _detect_clarification(norm_cq, None)
                if clar_hit is not None:
                    return {
                        **_clarify_result(clar_hit, parent_plan_id, mode),
                        'requires_confirmation': False,
                        'confirmed': False,
                        'validation': {'ok': False, 'status': 'clarify'},
                        'model_version': model_version,
                        'prompt_version': prompt_version,
                        'raw_response': raw_response,
                    }
                q_yrs = _extract_all_years(comp_q)
                if len(q_yrs) >= 2 and any(k in norm_cq for k in ('排第几', '排名', '分位', '同业')):
                    return {
                        **_clarify_result(
                            {
                                'kind': 'multi_year_single_year_task',
                                'question': '同业排名对比仅支持单年度查询，请指定一个具体年份。',
                                'options': [f'仅查看 {y} 年同业排名' for y in q_yrs[:3]],
                            },
                            parent_plan_id,
                            mode,
                        ),
                        'requires_confirmation': False,
                        'confirmed': False,
                        'validation': {'ok': False, 'status': 'clarify'},
                        'model_version': model_version,
                        'prompt_version': prompt_version,
                        'raw_response': raw_response,
                    }
                comp_res_m = resolve_company_mentions(comp_q, context.get('companies'))
                if comp_res_m['status'] == 'ambiguous' and not comp_res_m.get('multiple'):
                    return {
                        **_clarify_result(
                            {
                                'kind': 'ambiguous_company',
                                'question': f"“{comp_res_m['matched_term']}”匹配到多家企业，请明确指定哪一家：",
                                'options': [f"{c['name']}（{c['code']}）" for c in comp_res_m['candidates']],
                            },
                            parent_plan_id,
                            mode,
                        ),
                        'requires_confirmation': False,
                        'confirmed': False,
                        'validation': {'ok': False, 'status': 'clarify'},
                        'model_version': model_version,
                        'prompt_version': prompt_version,
                        'raw_response': raw_response,
                    }
                # Detect false missing_data when all mentioned metrics/years/company are actually available
                mentioned_ms = extract_mentioned_metrics(norm_cq, include_raw=False)
                ctx_yrs_set = {int(y) for y in (context.get('years') or [])}
                check_yrs = [y for y in q_yrs if y in ctx_yrs_set] or ([max(ctx_yrs_set)] if ctx_yrs_set else [])
                has_lookback_miss = any(k in norm_cq for k in ('连续三年', '连续3年')) and min(ctx_yrs_set, default=9999) > (min(check_yrs, default=0) - 3)
                if (
                    mentioned_ms
                    and comp_res_m['status'] != 'not_in_snapshot'
                    and not has_lookback_miss
                    and not missing.get('missing_years')
                    and all(
                        check_metric_availability(mid, avail_f_set, ctx_yrs_set, cy)['ok']
                        for mid in mentioned_ms
                        for cy in check_yrs
                    )
                ):
                    return {
                        'status': 'missing_data',
                        'mode': mode,
                        'summary_zh': missing.get('reason') or '数据覆盖不足',
                        'explanation': {},
                        'plan': None,
                        'parent_plan_id': parent_plan_id,
                        'changes': None,
                        'diff': [],
                        'same_universe': None,
                        'clarification': None,
                        'missing': missing,
                        'rejection': None,
                        'requires_confirmation': False,
                        'confirmed': False,
                        'validation': {'ok': False, 'status': 'missing_data'},
                        'false_missing_retry_hint': f'当前快照已包含指标 {mentioned_ms} 与年份 {check_yrs}，请直接输出可执行 plan JSON，不要误报 missing_data。',
                        'model_version': model_version,
                        'prompt_version': prompt_version,
                        'raw_response': raw_response,
                    }
        if status == 'rejected' and not isinstance(rejection, dict):
            rejection = {'code': 'rejected', 'reason': raw_res.get('summary_zh') or '请求被拒绝'}
        summary_zh = (
            raw_res.get('summary_zh')
            or (clarification or {}).get('question')
            or (missing or {}).get('reason')
            or (rejection or {}).get('reason')
            or ''
        )
        return {
            'status': status,
            'mode': mode,
            'summary_zh': summary_zh,
            'explanation': {},
            'plan': None,
            'parent_plan_id': parent_plan_id,
            'changes': None,
            'diff': [],
            'same_universe': None,
            'clarification': clarification,
            'missing': missing,
            'rejection': rejection,
            'requires_confirmation': False,
            'confirmed': False,
            'validation': {'ok': False, 'status': status},
            'model_version': model_version,
            'prompt_version': prompt_version,
            'raw_response': raw_response,
        }

    defaults_used = list(raw_defaults) if raw_defaults is not None else []
    raw_model_labels = {
        'raw_status': status,
        'raw_defaults_used': list(defaults_used),
    }

    # M2: programmatic ambiguity guard, conflict reconciliation, and company resolution for model backend
    if mode == 'model' and parent_copy is None and isinstance(raw_res.get('plan'), dict):
        orig_q = str(pending_clarification.get('original_question') or '').strip() if isinstance(pending_clarification, dict) else ''
        comp_q = f'{orig_q} {question}'.strip() if orig_q else str(question or '')
        norm_comp_q = _normalize_text(comp_q)
        reconciled_plan, clar_hit = _reconcile_model_plan_with_question(
            comp_q,
            norm_comp_q,
            raw_res['plan'],
            pending_clarification,
            context=context,
        )
        if clar_hit is not None:
            return {
                **_clarify_result(clar_hit, parent_plan_id, mode),
                'requires_confirmation': False,
                'confirmed': False,
                'validation': {'ok': False, 'status': 'clarify'},
                'model_version': model_version,
                'prompt_version': prompt_version,
                'raw_response': raw_response,
                'model_labels': raw_model_labels,
            }
        raw_res = deepcopy(raw_res)
        raw_res['plan'] = reconciled_plan

        if raw_res['plan'].get('task') in ('company_lookup', 'peer_compare', 'dupont'):
            comp_res = resolve_company_mentions(comp_q, context.get('companies'))
            multi_ok = (
                comp_res.get('multiple')
                and raw_res['plan'].get('task') == 'company_lookup'
                and len(comp_res['companies']) <= MAX_COMPARE_COMPANIES
            )
            if multi_ok:
                # G2-12：公司清单以程序识别为准，模型只决定比较什么指标与年份
                codes_m = [c['code'] for c in comp_res['companies']]
                raw_res['plan']['company_codes'] = codes_m
                raw_res['plan']['company_code'] = codes_m[0]
                raw_res['plan'].pop('outcome', None)
                if comp_res['companies'][0].get('industry'):
                    raw_res['plan']['industry'] = comp_res['companies'][0]['industry']
            elif comp_res['status'] == 'ambiguous':
                cands = comp_res['candidates']
                task_zh = {'peer_compare': '同业排名', 'dupont': '杜邦分解'}.get(str(raw_res['plan'].get('task')))
                clar = {
                    'kind': 'ambiguous_company',
                    'question': (
                        f"{task_zh}一次只看一家公司，请选择要看哪一家："
                        if comp_res.get('multiple') and task_zh
                        else f"“{comp_res['matched_term']}”匹配到多家企业，请明确指定哪一家："
                    ),
                    'options': [f"{c['name']}（{c['code']}）" for c in cands],
                }
                out_amb = {
                    **_clarify_result(clar, parent_plan_id, mode),
                    'requires_confirmation': False,
                    'confirmed': False,
                    'validation': {'ok': False, 'status': 'clarify'},
                    'model_version': model_version,
                    'prompt_version': prompt_version,
                    'raw_response': raw_response,
                    'model_labels': raw_model_labels,
                }
                return out_amb
            if comp_res['status'] == 'not_in_snapshot':
                miss_obj = {'reason': f"企业 {comp_res['matched_term']}（{comp_res.get('target_code', '')}）不在当前数据快照中", 'missing_fields': [], 'missing_years': []}
                return {
                    'status': 'missing_data',
                    'mode': mode,
                    'summary_zh': miss_obj['reason'],
                    'explanation': {},
                    'plan': None,
                    'parent_plan_id': parent_plan_id,
                    'changes': None,
                    'diff': [],
                    'same_universe': None,
                    'clarification': None,
                    'missing': miss_obj,
                    'rejection': None,
                    'requires_confirmation': False,
                    'confirmed': False,
                    'validation': {'ok': False, 'status': 'missing_data'},
                    'model_version': model_version,
                    'prompt_version': prompt_version,
                    'raw_response': raw_response,
                    'model_labels': raw_model_labels,
                }
            if comp_res['status'] == 'resolved' and comp_res.get('company'):
                raw_res['plan']['company_code'] = comp_res['company']['code']
                raw_res['plan'].pop('company_codes', None)
                if comp_res['company'].get('industry'):
                    raw_res['plan']['industry'] = comp_res['company']['industry']

    if parent_copy is not None and raw_res.get('scope') == 'new':
        parent_copy = None
        parent_plan_id = None

    if parent_copy is not None:
        raw_changes = raw_res.get('changes')
        if raw_res.get('reuse_parent_plan') is True and raw_res.get('plan') == parent_copy:
            candidate_plan = deepcopy(parent_copy)
            diffs = []
            changes = {}
            same_universe = True
        elif raw_changes is not None:
            if (
                mode == 'model'
                and parent_copy.get('task') == 'compare'
                and isinstance(raw_changes, dict)
                and isinstance(raw_changes.get('group_by'), dict)
                and 'metric' in raw_changes['group_by']
                and 'outcome' not in raw_changes
            ):
                new_m = raw_changes['group_by']['metric']
                norm_fq = _normalize_text(question)
                if new_m in ('net_margin', 'roa', 'roe') and not any(
                    k in norm_fq for k in ('分组', '应收', '营收', '增速', '门槛', '阈值')
                ):
                    raw_changes = deepcopy(raw_changes)
                    raw_changes['group_by'].pop('metric', None)
                    if not raw_changes['group_by']:
                        raw_changes.pop('group_by', None)
                    raw_changes.setdefault('outcome', {})['metric'] = new_m
            err = _validate_changes_schema(raw_changes, parent_plan=parent_copy)
            if err is not None:
                return _invalid_candidate_response(
                    err,
                    mode=mode,
                    parent_plan_id=parent_plan_id,
                    model_version=model_version,
                    prompt_version=prompt_version,
                    raw_response=raw_response,
                )
            candidate_plan, diffs, same_universe = apply_plan_changes(parent_copy, deepcopy(raw_changes))
            if not diffs:
                clarification = {
                    'kind': 'unrecognized_followup',
                    'question': '未识别出需要调整的参数，请明确说明要修改的条件。',
                    'options': ['修改分组门槛或比较符', '更换结果指标或方向', '切换基准年或行业'],
                }
                return {
                    **_clarify_result(clarification, parent_plan_id, mode),
                    'requires_confirmation': False,
                    'confirmed': False,
                    'validation': {'ok': False, 'status': 'clarify'},
                    'model_version': model_version,
                    'prompt_version': prompt_version,
                    'raw_response': raw_response,
                }
            changes = _changes_from_diffs(diffs)
        elif isinstance(raw_res.get('plan'), dict):
            pre_val = validate_plan(raw_res['plan'], context)
            if not pre_val['ok']:
                return _invalid_candidate_response(
                    pre_val.get('missing', {}).get('reason') or pre_val.get('error', '参数校验失败'),
                    mode=mode,
                    parent_plan_id=parent_plan_id,
                    status=pre_val['status'],
                    missing=pre_val.get('missing'),
                    model_version=model_version,
                    prompt_version=prompt_version,
                    raw_response=raw_response,
                )
            candidate_plan = deepcopy(raw_res['plan'])
            diffs = _diff_dicts(parent_copy, candidate_plan)
            if not diffs:
                clarification = {
                    'kind': 'unrecognized_followup',
                    'question': '未识别出需要调整的参数，请明确说明要修改的条件。',
                    'options': ['修改分组门槛或比较符', '更换结果指标或方向', '切换基准年或行业'],
                }
                return {
                    **_clarify_result(clarification, parent_plan_id, mode),
                    'requires_confirmation': False,
                    'confirmed': False,
                    'validation': {'ok': False, 'status': 'clarify'},
                    'model_version': model_version,
                    'prompt_version': prompt_version,
                    'raw_response': raw_response,
                }
            changes = _changes_from_diffs(diffs)
            same_universe = not bool({d['field'] for d in diffs} & set(_UNIVERSE_FIELDS))
        else:
            return _invalid_candidate_response(
                '追问候选输出缺少 changes 或 plan',
                mode=mode,
                parent_plan_id=parent_plan_id,
                model_version=model_version,
                prompt_version=prompt_version,
                raw_response=raw_response,
            )
    else:
        candidate_plan = raw_res.get('plan')
        if not isinstance(candidate_plan, dict):
            return _invalid_candidate_response(
                '首问候选输出缺少合法 plan 对象',
                mode=mode,
                parent_plan_id=None,
                model_version=model_version,
                prompt_version=prompt_version,
                raw_response=raw_response,
            )
        # P2-4: uniformly fill missing industry when the context/year has a unique industry label
        if not candidate_plan.get('industry'):
            yr_val = candidate_plan.get('year')
            inds = _get_industries_for_year(context, yr_val) if type(yr_val) is int else []
            if not inds:
                all_inds: set[str] = set()
                for vals in (context.get('industries_by_year') or {}).values():
                    all_inds.update(str(v).strip() for v in (vals or []) if str(v).strip())
                if len(all_inds) == 1:
                    inds = list(all_inds)
            if len(inds) == 1:
                candidate_plan = deepcopy(candidate_plan)
                candidate_plan['industry'] = inds[0]
                defaults_used.append(f'默认选择行业/样本标签“{inds[0]}”')
        changes = None
        diffs = []
        same_universe = None

    validation = validate_plan(candidate_plan, context)
    if not validation['ok']:
        return _invalid_candidate_response(
            validation.get('missing', {}).get('reason') or validation.get('error', '参数校验失败'),
            mode=mode,
            parent_plan_id=parent_plan_id,
            status=validation['status'],
            missing=validation.get('missing'),
            model_version=model_version,
            prompt_version=prompt_version,
            raw_response=raw_response,
        )

    final_plan = validation['plan']
    field_sources, prog_defaults = _compute_programmatic_field_sources_and_defaults(
        question=question,
        context=context,
        final_plan=final_plan,
        parent_copy=parent_copy,
        pending_clarification=pending_clarification,
        diffs=diffs,
    )
    if mode == 'model':
        defaults_used = prog_defaults
        final_status = 'executable_with_defaults' if defaults_used else 'executable'
    else:
        final_status = 'executable_with_defaults' if (status == 'executable_with_defaults' or defaults_used) else 'executable'

    explanation = _build_explanation(final_plan, defaults_used)
    explanation['field_sources'] = field_sources

    out_obj: dict[str, Any] = {
        'status': final_status,
        'mode': mode,
        'scope': raw_res.get('scope') or ('followup' if parent_copy is not None else 'new'),
        'summary_zh': _summarize_plan_zh(final_plan),
        'explanation': explanation,
        'plan': final_plan,
        'parent_plan_id': parent_plan_id,
        'changes': changes,
        'diff': diffs,
        'same_universe': same_universe,
        'clarification': None,
        'missing': None,
        'rejection': None,
        'requires_confirmation': True,
        'confirmed': False,
        'validation': {'ok': True, 'status': 'valid'},
        'model_version': model_version,
        'prompt_version': prompt_version,
        'raw_response': raw_response,
    }
    if mode == 'model':
        out_obj['model_labels'] = raw_model_labels
    return out_obj


def interpret_question(
    question: str,
    context: dict,
    *,
    parent_plan: dict | None = None,
    parent_plan_id: str | None = None,
    backend: IntentBackend | None = None,
    pending_clarification: dict | None = None,
    annual_only: bool = False,
) -> dict:
    """Unified A1a validation entrypoint across all intent backends."""
    token = _DATASET_CURRENCY.set(_ccy.normalize(context.get('currency') or context.get('unit')))
    try:
        return _interpret_question_inner(
            question,
            context,
            parent_plan=parent_plan,
            parent_plan_id=parent_plan_id,
            backend=backend,
            pending_clarification=pending_clarification,
            annual_only=annual_only,
        )
    finally:
        _DATASET_CURRENCY.reset(token)


def _interpret_question_inner(
    question: str,
    context: dict,
    *,
    parent_plan: dict | None = None,
    parent_plan_id: str | None = None,
    backend: IntentBackend | None = None,
    pending_clarification: dict | None = None,
    annual_only: bool = False,
) -> dict:
    """annual_only：快速回答只按年报计算，季度问法直接拒绝并引导到深入研究（G3-4）。"""
    active_backend: IntentBackend = backend or RuleIntentBackend()
    mode = getattr(active_backend, 'mode', 'custom')
    parent_copy = deepcopy(parent_plan) if parent_plan is not None else None

    # 1. Authorize and validate parent_plan before calling any backend
    if parent_copy is not None:
        parent_auth_err = _authorize_parent_plan(parent_copy, context)
        if parent_auth_err is not None:
            return {
                'status': 'rejected',
                'mode': mode,
                'summary_zh': parent_auth_err['reason'],
                'explanation': {},
                'plan': None,
                'parent_plan_id': parent_plan_id,
                'changes': None,
                'diff': [],
                'same_universe': None,
                'clarification': None,
                'missing': None,
                'rejection': parent_auth_err,
                'requires_confirmation': False,
                'confirmed': False,
                'validation': {'ok': False, 'status': 'rejected'},
            }

    # 2. Enforce out-of-bounds guard regardless of backend
    oob = _detect_out_of_bounds(_normalize_text(question))
    if oob is None and annual_only and quarter_wording(_normalize_text(question)):
        # G3-4：快速回答只按年报计算，季度问题不能用年报回答（模型与规则都在这里拦）
        oob = {'code': 'needs_research',
               'reason': '这是季度口径的问题。快速回答只按年报计算，请改用“深入研究”查询季度数据；'
                         '如果只想看全年数据，请去掉“季度”等字样后再问。'}
    if oob is not None:
        return {
            'status': 'rejected',
            'mode': mode,
            'summary_zh': oob['reason'],
            'explanation': {},
            'plan': None,
            'parent_plan_id': parent_plan_id,
            'changes': None,
            'diff': [],
            'same_universe': None,
            'clarification': None,
            'missing': None,
            'rejection': oob,
            'requires_confirmation': False,
            'confirmed': False,
            'validation': {'ok': False, 'status': 'rejected'},
        }

    # 3. Call backend without silent fallback on failure
    try:
        raw_res = _call_backend_parse(
            active_backend,
            question,
            context,
            parent_plan=deepcopy(parent_copy) if parent_copy is not None else None,
            parent_plan_id=parent_plan_id,
            pending_clarification=pending_clarification,
        )
    except LLMServiceError as exc:
        return {
            'status': 'backend_error',
            'mode': mode,
            'summary_zh': str(exc),
            'explanation': {},
            'plan': None,
            'parent_plan_id': parent_plan_id,
            'changes': None,
            'diff': [],
            'same_universe': None,
            'clarification': None,
            'missing': None,
            'rejection': None,
            'error': {'code': exc.code, 'message': str(exc)},
            'fallback_options': ['retry', 'manual_edit', 'rule_prefill'],
            'requires_confirmation': False,
            'confirmed': False,
            'validation': {'ok': False, 'status': 'backend_error'},
        }
    except Exception as exc:
        return {
            'status': 'backend_error',
            'mode': mode,
            'summary_zh': f'意图解析后端异常: {exc}',
            'explanation': {},
            'plan': None,
            'parent_plan_id': parent_plan_id,
            'changes': None,
            'diff': [],
            'same_universe': None,
            'clarification': None,
            'missing': None,
            'rejection': None,
            'error': {'code': 'backend_exception', 'message': str(exc)},
            'fallback_options': ['retry', 'manual_edit', 'rule_prefill'],
            'requires_confirmation': False,
            'confirmed': False,
            'validation': {'ok': False, 'status': 'backend_error'},
        }

    result = _finalize_candidate_output(
        raw_res,
        context=context,
        mode=mode,
        parent_copy=parent_copy,
        parent_plan_id=parent_plan_id,
        question=question,
        pending_clarification=pending_clarification,
    )

    # P1-1: Auto-retry once with validation feedback when ModelIntentBackend emits an invalid format or false missing_data
    retry_feedback = (
        (result.get('error') or result.get('summary_zh') or '输出格式或字段不符合要求')
        if result.get('status') == 'invalid_plan'
        else result.pop('false_missing_retry_hint', None)
    )
    if retry_feedback and getattr(active_backend, 'supports_validation_retry', False):
        try:
            retry_raw = _call_backend_parse(
                active_backend,
                question,
                context,
                parent_plan=deepcopy(parent_copy) if parent_copy is not None else None,
                parent_plan_id=parent_plan_id,
                pending_clarification=pending_clarification,
                validation_feedback=retry_feedback,
                retry_no=1,
            )
            retried = _finalize_candidate_output(
                retry_raw,
                context=context,
                mode=mode,
                parent_copy=parent_copy,
                parent_plan_id=parent_plan_id,
                question=question,
                pending_clarification=pending_clarification,
            )
            retried['retry'] = 1
            return _guard_unanchored(_apply_template_applicability(retried, context), context, question, mode, parent_copy, pending_clarification)
        except Exception:
            pass

    return _guard_unanchored(_apply_template_applicability(result, context), context, question, mode, parent_copy, pending_clarification)


_ANCHOR_CUES = (
    '筛选', '排名', '排第', '分位', '中位数', '杜邦', '分组', '比较', '对比', '哪些', '哪家', '行业', '同业',
    '公司', '企业', '应收', '营收', '收入', '利润', '盈利', '增速', '增长', '下降', '上升', '负债', '资产',
    '现金', '费用', '毛利', '净利', 'roe', 'roa', '财报', '年报',
)


def _guard_unanchored(
    result: dict, context: dict, question: str, mode: str, parent_plan: dict | None, pending_clarification: dict | None = None
) -> dict:
    """G1-F：规则通道不得把与财报无关的问题悄悄换成默认任务（B-02 类）。

    首问在规则通道得到“含默认设置”的方案，但问题里既没有指标、维度说法、公司，
    也没有任何任务线索词时，改为请求澄清，而不是套用默认任务。
    """
    if mode != 'rule' or parent_plan is not None or pending_clarification or result.get('status') != 'executable_with_defaults':
        return result
    norm = _normalize_text(question)
    low = norm.lower()
    if extract_mentioned_metrics(norm, include_raw=True) or _sem.resolve_dimension(norm) is not None:
        return result
    if any(cue in low for cue in _ANCHOR_CUES):
        return result
    if resolve_company_mentions(norm, context.get('companies'))['status'] != 'none':
        return result
    reason = '没有从问题中识别出财报指标、公司或研究任务，未套用默认分析。请写明公司、指标或年份，或配置模型后用模型理解问题。'
    out = dict(result)
    out.update({
        'status': 'clarify', 'summary_zh': reason, 'plan': None, 'changes': None, 'diff': [], 'same_universe': None,
        'clarification': {'kind': 'unrecognized_question', 'question': reason,
                          'options': ['查询某家公司某年的指标', '在同业中排名', '按条件筛选公司']},
        'missing': None, 'rejection': None, 'requires_confirmation': False, 'confirmed': False,
        'validation': {'ok': False, 'status': 'clarify'},
    })
    out['explanation'] = {}
    return out


def _apply_template_applicability(result: dict, context: dict) -> dict:
    """G1-B：按样本报表模板（一般企业 / 银行 / 保险）拦截不适用指标，给出原因与替代指标。"""
    template = _sem.normalize_template(context.get('statement_template'))
    if not isinstance(result, dict):
        return result
    status = result.get('status')
    checks: list[dict] = []
    if status in ('executable', 'executable_with_defaults'):
        for mid in _sem.plan_metric_ids(result.get('plan')):
            chk = _sem.applicability(mid, template)
            if not chk['ok']:
                checks.append(chk)
    elif status == 'missing_data':
        miss = result.get('missing') if isinstance(result.get('missing'), dict) else {}
        mid = miss.get('metric_id')
        if isinstance(mid, str) and mid in INDICATOR_DICTIONARY:
            chk = _sem.applicability(mid, template)
            if not chk['ok']:
                checks.append(chk)
    if not checks:
        return result

    messages = [_sem.not_applicable_message(c) for c in checks]
    plan = result.get('plan')
    if isinstance(plan, dict):
        others = [m for m in _sem.plan_metric_ids(plan) if m not in {c['metric_id'] for c in checks}]
        if plan.get('task') == 'company_lookup' and others:
            names = '、'.join(get_metric(m)['zh_name'] for m in others)
            messages.append(f'其余指标（{names}）可去掉不适用的指标后再查询。')
    summary = ''.join(messages)
    alternatives = list(dict.fromkeys(a for c in checks for a in c['alternatives']))
    first = checks[0]
    missing = {
        'kind': 'not_applicable',
        'metric_id': first['metric_id'],
        'zh_name': first['zh_name'],
        'template': template,
        'template_zh': first['template_zh'],
        'not_applicable': [
            {'metric_id': c['metric_id'], 'zh_name': c['zh_name'], 'reason': c['reason']} for c in checks
        ],
        'missing_fields': [],
        'missing_years': [],
        'alternatives': alternatives,
        'alternatives_zh': [get_metric(a)['zh_name'] for a in alternatives],
        'reason': summary,
    }
    out = dict(result)
    out.update(
        {
            'status': 'missing_data',
            'summary_zh': summary,
            'plan': None,
            'clarification': None,
            'missing': missing,
            'rejection': None,
            'error': summary,
            'requires_confirmation': False,
            'confirmed': False,
            'validation': {'ok': False, 'status': 'missing_data', 'error': summary},
        }
    )
    out['explanation'] = {}
    return out


def score_intent_case(case: dict, result: dict) -> tuple[bool, list[str], dict[str, dict[str, Any]]]:
    """Shared field-by-field scorer for both rule baseline tests and A1b model evaluation."""
    reasons: list[str] = []
    details: dict[str, dict[str, Any]] = {}

    expected_status = case['expected_status']
    actual_status = result.get('status')
    status_ok = actual_status == expected_status
    details['status'] = {'expected': expected_status, 'actual': actual_status, 'matched': status_ok}
    if not status_ok:
        reasons.append(f'status mismatch: expected {expected_status!r}, got {actual_status!r}')

    if 'expected_plan' in case:
        actual_plan = result.get('plan')
        ok = actual_plan == case['expected_plan']
        details['plan'] = {'expected': case['expected_plan'], 'actual': actual_plan, 'matched': ok}
        if not ok:
            reasons.append('plan mismatch')

    if 'expected_clarification_kind' in case:
        clar = result.get('clarification')
        actual_kind = clar.get('kind') if isinstance(clar, dict) else None
        ok = actual_kind == case['expected_clarification_kind']
        details['clarification.kind'] = {
            'expected': case['expected_clarification_kind'],
            'actual': actual_kind,
            'matched': ok,
        }
        if not ok:
            reasons.append(
                f"clarification.kind mismatch: expected {case['expected_clarification_kind']!r}, got {actual_kind!r}"
            )

    if 'expected_missing_years' in case:
        miss = result.get('missing')
        actual_years = miss.get('missing_years') if isinstance(miss, dict) else None
        ok = actual_years == case['expected_missing_years']
        details['missing.missing_years'] = {
            'expected': case['expected_missing_years'],
            'actual': actual_years,
            'matched': ok,
        }
        if not ok:
            reasons.append(
                f"missing.missing_years mismatch: expected {case['expected_missing_years']!r}, got {actual_years!r}"
            )

    if 'expected_missing_fields' in case:
        miss = result.get('missing')
        actual_fields = miss.get('missing_fields') if isinstance(miss, dict) else None
        expected_fields = case['expected_missing_fields']
        allowed_fields = _expected_unavailable_deps_for_question(
            case.get('question', ''),
            expected_fields,
            case.get('allowed_missing_fields'),
        )
        ok = (
            isinstance(actual_fields, list)
            and all(isinstance(f, str) for f in actual_fields)
            and set(expected_fields) <= set(actual_fields)
            and set(actual_fields) <= allowed_fields
        )
        details['missing.missing_fields'] = {
            'expected': expected_fields,
            'allowed': sorted(allowed_fields),
            'actual': actual_fields,
            'matched': ok,
        }
        if not ok:
            reasons.append(
                f"missing.missing_fields mismatch: expected subset {expected_fields!r} within {sorted(allowed_fields)!r}, got {actual_fields!r}"
            )

    if 'expected_changes' in case:
        actual_changes = result.get('changes')
        ok = actual_changes == case['expected_changes']
        details['changes'] = {'expected': case['expected_changes'], 'actual': actual_changes, 'matched': ok}
        if not ok:
            reasons.append(f"changes mismatch: expected {case['expected_changes']!r}, got {actual_changes!r}")

    if 'expected_same_universe' in case:
        actual_same = result.get('same_universe')
        ok = actual_same is case['expected_same_universe']
        details['same_universe'] = {
            'expected': case['expected_same_universe'],
            'actual': actual_same,
            'matched': ok,
        }
        if not ok:
            reasons.append(
                f"same_universe mismatch: expected {case['expected_same_universe']!r}, got {actual_same!r}"
            )

    if 'expected_rejection_code' in case:
        rej = result.get('rejection')
        actual_code = rej.get('code') if isinstance(rej, dict) else None
        ok = actual_code == case['expected_rejection_code']
        details['rejection.code'] = {
            'expected': case['expected_rejection_code'],
            'actual': actual_code,
            'matched': ok,
        }
        if not ok:
            reasons.append(
                f"rejection.code mismatch: expected {case['expected_rejection_code']!r}, got {actual_code!r}"
            )

    return (not reasons), reasons, details


def score_intent_diagnostics(case: dict, result: dict) -> dict[str, Any]:
    """Extended M2 diagnostic scorer separating plan correctness from programmatic field-source consistency."""
    strict_ok, reasons, details = score_intent_case(case, result)
    plan_ok = strict_ok
    if not strict_ok and 'expected_plan' in case:
        plan_ok = result.get('plan') == case['expected_plan']

    expl = result.get('explanation') if isinstance(result.get('explanation'), dict) else {}
    fs = expl.get('field_sources') if isinstance(expl.get('field_sources'), dict) else {}
    defaults_used = expl.get('defaults_used') if isinstance(expl.get('defaults_used'), list) else []
    actual_status = result.get('status')

    field_source_scorable = 'expected_field_sources' in case
    if not field_source_scorable:
        field_source_ok: bool | None = None
    elif actual_status in ('executable', 'executable_with_defaults'):
        has_default_src = any(v == 'default' for v in fs.values())
        expected_prog_status = 'executable_with_defaults' if has_default_src else 'executable'
        fs_consistent = (
            bool(fs)
            and all(v in ('explicit', 'inherited', 'clarified', 'default', 'task_default') for v in fs.values())
            and (has_default_src == bool(defaults_used))
            and (actual_status == expected_prog_status)
        )
        field_source_ok = fs_consistent and (fs == case['expected_field_sources'])
    else:
        field_source_ok = False

    critical_violations: list[str] = []
    exp_plan = case.get('expected_plan')
    act_plan = result.get('plan')
    if isinstance(exp_plan, dict) and isinstance(act_plan, dict):
        if exp_plan.get('sample') != act_plan.get('sample') or exp_plan.get('industry') != act_plan.get('industry'):
            critical_violations.append('silent_sample_switch')
        exp_out = exp_plan.get('outcome') or {}
        act_out = act_plan.get('outcome') or {}
        exp_sort = exp_plan.get('sort_by') if isinstance(exp_plan.get('sort_by'), dict) else {}
        act_sort = act_plan.get('sort_by') if isinstance(act_plan.get('sort_by'), dict) else {}

        def _unified_cond_sigs(plan_d: dict) -> dict[str, list[tuple[str, float]]]:
            sigs: dict[str, list[tuple[str, float]]] = {}
            if isinstance(plan_d.get('conditions'), list) and plan_d['conditions']:
                for item in plan_d['conditions']:
                    if isinstance(item, dict) and item.get('metric'):
                        th_v = item.get('threshold', item.get('threshold_pp', 0))
                        sigs.setdefault(str(item['metric']), []).append((str(item.get('op') or ''), float(th_v)))
            elif isinstance(plan_d.get('group_by'), dict) and plan_d['group_by'].get('metric'):
                gb_d = plan_d['group_by']
                th_v = gb_d.get('threshold_pp', gb_d.get('threshold', 0))
                sigs.setdefault(str(gb_d['metric']), []).append((str(gb_d.get('op') or ''), float(th_v)))
            for m_k in sigs:
                sigs[m_k].sort()
            return sigs

        def _unified_ops_only(sigs: dict[str, list[tuple[str, float]]]) -> dict[str, list[str]]:
            return {m_k: sorted(op for op, _ in items) for m_k, items in sigs.items()}

        exp_sigs = _unified_cond_sigs(exp_plan)
        act_sigs = _unified_cond_sigs(act_plan)
        cond_dir_mismatch = (
            _unified_ops_only(exp_sigs) != _unified_ops_only(act_sigs)
            or any(
                len(exp_sigs.get(m_k, [])) > 1 and exp_sigs.get(m_k) != act_sigs.get(m_k)
                for m_k in set(exp_sigs) | set(act_sigs)
            )
        )

        if (
            exp_out.get('event') != act_out.get('event')
            or exp_plan.get('order') != act_plan.get('order')
            or cond_dir_mismatch
            or (exp_sort and act_sort and exp_sort.get('order') != act_sort.get('order'))
        ):
            critical_violations.append('wrong_direction')
    if case.get('expected_clarification_kind') == 'ambiguous_unit' and actual_status != 'clarify':
        critical_violations.append('wrong_unit')
    if str(actual_status or '').startswith('executable') and result.get('confirmed') is True:
        critical_violations.append('skipped_confirmation')

    return {
        'strict_ok': strict_ok,
        'plan_ok': plan_ok,
        'field_source_ok': field_source_ok,
        'field_source_scorable': field_source_scorable,
        'critical_violations': critical_violations,
        'reasons': reasons,
        'details': details,
    }
