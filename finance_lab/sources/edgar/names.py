# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Display names and Chinese aliases for US registrants."""
from __future__ import annotations

import re

# Ticker -> common Chinese names (first is the display name). Covers the G1 evaluation
# industries plus widely known companies; others fall back to the cleaned English name.
US_ZH_ALIASES: dict[str, tuple[str, ...]] = {
    # 汽车
    'TSLA': ('特斯拉',), 'GM': ('通用汽车', '通用'), 'F': ('福特汽车', '福特'), 'RIVN': ('Rivian',),
    'LCID': ('Lucid',), 'PCAR': ('帕卡',), 'OSK': ('奥什科什',), 'FSS': ('联邦信号',),
    # 医药
    'LLY': ('礼来',), 'PFE': ('辉瑞',), 'MRK': ('默沙东', '默克'), 'JNJ': ('强生',), 'ABBV': ('艾伯维',),
    'BMY': ('百时美施贵宝', '施贵宝'), 'AMGN': ('安进',), 'GILD': ('吉利德',), 'ZTS': ('硕腾',),
    'VTRS': ('晖致',), 'REGN': ('再生元',), 'VRTX': ('福泰制药', '福泰'), 'BIIB': ('渤健',),
    'MRNA': ('莫德纳',), 'NVO': ('诺和诺德',),
    # 电力
    'NEE': ('新纪元能源',), 'DUK': ('杜克能源',), 'SO': ('南方电力', '南方公司'), 'D': ('道明尼能源',),
    'AEP': ('美国电力',), 'EXC': ('爱克斯龙', '艾索伦'), 'XEL': ('埃克西尔能源',), 'ED': ('爱迪生联合电气',),
    'PCG': ('太平洋燃气电力',), 'EIX': ('爱迪生国际',), 'ETR': ('安特吉',), 'PPL': ('宾州电力',),
    # 银行
    'JPM': ('摩根大通', '小摩'), 'BAC': ('美国银行', '美银'), 'WFC': ('富国银行', '富国'), 'C': ('花旗集团', '花旗'),
    'USB': ('美国合众银行',), 'PNC': ('PNC 金融',), 'TFC': ('Truist',), 'GS': ('高盛',), 'MS': ('摩根士丹利', '大摩'),
    # 其他常见
    'AAPL': ('苹果',), 'MSFT': ('微软',), 'NVDA': ('英伟达',), 'INTC': ('英特尔',), 'AMD': ('超威半导体', '超威'),
    'KO': ('可口可乐',), 'PEP': ('百事',), 'AMZN': ('亚马逊',), 'GOOGL': ('谷歌', '字母表'), 'META': ('Meta',),
}

_SUFFIX_RE = re.compile(
    r'(?:,?\s+(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llc|lp|n\.?v|s\.?a|ag|holdings?|group|'
    r'the)\.?)+$',
    re.IGNORECASE,
)
_STATE_TAG_RE = re.compile(r'\s*/(?:[A-Za-z]{2,3})/?\s*$|\s*/\s*[A-Z]{2}\s*$')


_US_STATES = frozenset(
    'AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK '
    'OR PA RI SC SD TN TX UT VT VA WA WV WI WY'.split()
)
_KEEP_UPPER = frozenset({'AMD', 'IBM', 'PNC', 'USB', 'US', 'USA', 'AES', 'CMS', 'NRG', 'PPL', 'DTE', 'PG&E'})


_SMALL_WORDS = frozenset({'OF', 'AND', 'THE', 'FOR', 'IN'})
_SPECIAL_CASE = {'Jpmorgan': 'JPMorgan', 'Firstenergy': 'FirstEnergy', 'Nextera': 'NextEra', 'Centerpoint': 'CenterPoint',
                 'Paccar': 'PACCAR', 'Nvidia': 'NVIDIA', 'At&T': 'AT&T', 'Ibm': 'IBM'}


def _title_word(w: str) -> str:
    if w in _KEEP_UPPER:
        return w
    return re.sub(r'[A-Za-z]+', lambda m: m.group(0).capitalize(), w)


def clean_english_name(raw: str) -> str:
    """'FORD MOTOR CO' -> 'Ford Motor'; 'Rivian Automotive, Inc. / DE' -> 'Rivian Automotive'."""
    s = (raw or '').strip()
    s = _STATE_TAG_RE.sub('', s).strip().rstrip(',').strip()
    prev = None
    while prev != s:
        prev = s
        s = _SUFFIX_RE.sub('', s).strip().rstrip(',&').strip()
        s = re.sub(r'\s+(?:&|and)$', '', s, flags=re.IGNORECASE).strip()
    if s.isupper():
        words = s.split()
        # 全大写名称末尾常带注册州缩写（如 US BANCORP DE）
        if len(words) > 2 and words[-1] in _US_STATES:
            words = words[:-1]
        s = ' '.join(_title_word(w) if i == 0 or w not in _SMALL_WORDS else w.lower() for i, w in enumerate(words))
        s = ' '.join(_SPECIAL_CASE.get(w, w) for w in s.split())
    else:
        # 大小写混排的名称里，个别全大写的长单词（如 “BJs RESTAURANTS”）改为首字母大写
        s = ' '.join(_title_word(w) if (i > 0 and w.isupper() and len(w) >= 5 and w not in _KEEP_UPPER) else w for i, w in enumerate(s.split()))
    s = re.sub(r'^the\s+', '', s, flags=re.IGNORECASE)
    return s or raw.strip()


def display_name(ticker: str, raw_name: str) -> str:
    zh = US_ZH_ALIASES.get(ticker.upper())
    en = clean_english_name(raw_name)
    if zh and zh[0] != en:
        return f'{zh[0]}（{en}）'
    return en


_GENERIC_FIRST_WORDS = frozenset(
    {
        'american', 'united', 'general', 'first', 'national', 'federal', 'global', 'international', 'western',
        'southern', 'eastern', 'northern', 'pacific', 'central', 'public', 'consolidated', 'new', 'north', 'south',
    }
)


def aliases_for(ticker: str, raw_name: str) -> tuple[str, ...]:
    out = list(US_ZH_ALIASES.get(ticker.upper(), ()))
    en = clean_english_name(raw_name)
    if en:
        out.append(en)
        first = en.split()[0]
        if len(first) >= 4 and first.lower() not in _GENERIC_FIRST_WORDS:
            out.append(first)
    return tuple(dict.fromkeys(out))
