# free signals: https://194-242-56-10.sslip.io/m/gh
"""B7-0：币种登记。

所有金额按原币保存（单位为 1 个货币单位），不做汇率换算。这里只负责：
- 把样本元数据或用户输入里的币种写法统一成 ISO 代码；
- 给出中文币种词（显示与核对用），金额统一按「亿 / 万 + 币种词」显示；
- 给出用户写金额门槛时可用的单位及倍数。

新增币种只改 ``CURRENCIES``。
"""
from __future__ import annotations

CURRENCIES: dict[str, dict] = {
    'CNY': {'word': '元', 'aliases': ('元', '人民币', 'rmb', 'cny', '¥'), 'market': 'cn'},
    'USD': {'word': '美元', 'aliases': ('美元', 'usd', 'us$', '$'), 'market': 'us'},
    'JPY': {'word': '日元', 'aliases': ('日元', '円', 'jpy'), 'market': 'jp'},
    'KRW': {'word': '韩元', 'aliases': ('韩元', '원', 'krw'), 'market': 'kr'},
    'GBP': {'word': '英镑', 'aliases': ('英镑', 'gbp', '£'), 'market': 'uk'},
    # B7-6 跨市场样本：各公司原币不同，金额只在单一币种的结果中显示具体币种
    'MIXED': {'word': '原币', 'aliases': ('原币', 'mixed'), 'market': 'xm'},
}
DEFAULT = 'CNY'


def normalize(value: str | None, default: str = DEFAULT) -> str:
    """'USD' / '美元' / 'usd' → 'USD'；无法识别时返回 ``default``。"""
    v = str(value or '').strip().lower()
    if not v:
        return default
    for code, c in CURRENCIES.items():
        if v == code.lower() or v in c['aliases']:
            return code
    return default


def word(code: str | None) -> str:
    """'USD' → '美元'，'CNY' → '元'。"""
    return CURRENCIES.get(normalize(code), CURRENCIES[DEFAULT])['word']


def money_units(code: str | None) -> dict[str, int]:
    """用户写金额门槛时可用的单位 → 倍数（键为小写）。"""
    c = CURRENCIES.get(normalize(code), CURRENCIES[DEFAULT])
    out: dict[str, int] = {'': 1, '亿': 10**8, '万': 10**4, '千': 10**3}
    names = {c['word'].lower(), *c['aliases']}
    if normalize(code) == 'CNY':
        names.discard('¥')
    for n in names:
        out[n] = 1
        for prefix, mult in (('亿', 10**8), ('万', 10**4), ('千', 10**3), ('百万', 10**6), ('十亿', 10**9)):
            out[prefix + n] = mult
    return out


def format_money(v: float, code: str | None) -> str:
    """金额显示：≥1 亿用“亿”，≥1 万用“万”，否则取整；币种词跟在后面。"""
    cur = word(code)
    if abs(v) >= 10**8:
        return f'{v / 1e8:,.2f} 亿{cur}'
    if abs(v) >= 10**4:
        return f'{v / 1e4:,.2f} 万{cur}'
    return f'{v:,.0f} {cur}'
