# free signals: https://194-242-56-10.sslip.io/m/gh
"""SEC SIC industries: Chinese labels, statement templates and member listing."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from ..base import SourceError
from .client import EdgarClient

# Statement template decides which metrics make sense (G1-B 行业适用性).
SIC_INDUSTRIES: dict[str, dict[str, str]] = {
    '2834': {'zh': '医药制剂', 'template': 'general'},
    '2836': {'zh': '生物制品', 'template': 'general'},
    '3711': {'zh': '汽车整车', 'template': 'general'},
    '3714': {'zh': '汽车零部件', 'template': 'general'},
    '4911': {'zh': '电力', 'template': 'general'},
    '4931': {'zh': '电力与其他公用事业', 'template': 'general'},
    '3674': {'zh': '半导体', 'template': 'general'},
    '7372': {'zh': '软件', 'template': 'general'},
    '2080': {'zh': '饮料', 'template': 'general'},
    '2086': {'zh': '瓶装与罐装软饮料', 'template': 'general'},
    '6021': {'zh': '国民商业银行', 'template': 'bank'},
    '6022': {'zh': '州立商业银行', 'template': 'bank'},
    '6331': {'zh': '财产与意外险', 'template': 'insurance'},
    # 扩充：常见美股行业
    '1311': {'zh': '原油与天然气开采', 'template': 'general'},
    '2911': {'zh': '石油炼制', 'template': 'general'},
    '2000': {'zh': '食品制造', 'template': 'general'},
    '2844': {'zh': '化妆品与个护用品', 'template': 'general'},
    '2821': {'zh': '塑料与合成树脂', 'template': 'general'},
    '3312': {'zh': '钢铁', 'template': 'general'},
    '3571': {'zh': '电子计算机', 'template': 'general'},
    '3576': {'zh': '计算机通信设备', 'template': 'general'},
    '3663': {'zh': '无线与广播通信设备', 'template': 'general'},
    '3721': {'zh': '飞机制造', 'template': 'general'},
    '3841': {'zh': '外科与医疗器械', 'template': 'general'},
    '3845': {'zh': '电子医疗设备', 'template': 'general'},
    '4011': {'zh': '铁路运输', 'template': 'general'},
    '4512': {'zh': '航空客运', 'template': 'general'},
    '4813': {'zh': '电信服务', 'template': 'general'},
    '4924': {'zh': '天然气分销', 'template': 'general'},
    '4941': {'zh': '供水', 'template': 'general'},
    '5331': {'zh': '综合零售', 'template': 'general'},
    '5411': {'zh': '食品杂货零售', 'template': 'general'},
    '5812': {'zh': '餐饮', 'template': 'general'},
    '5961': {'zh': '电商与邮购零售', 'template': 'general'},
    '7011': {'zh': '酒店与汽车旅馆', 'template': 'general'},
    '7370': {'zh': '计算机编程与数据处理', 'template': 'general'},
    '7374': {'zh': '数据处理与托管', 'template': 'general'},
    '8062': {'zh': '综合医院', 'template': 'general'},
    '6311': {'zh': '人寿保险', 'template': 'insurance'},
}

_NS = {'a': 'http://www.w3.org/2005/Atom'}
MAX_PAGES = 40


def industry_label(sic: str, sic_description: str | None = None) -> str:
    info = SIC_INDUSTRIES.get(sic)
    name = info['zh'] if info else (sic_description or '行业')
    return f'美股·{name}（SIC {sic}）'


def statement_template(sic: str) -> str:
    if sic in SIC_INDUSTRIES:
        return SIC_INDUSTRIES[sic]['template']
    if sic.startswith('60') or sic.startswith('61') or sic.startswith('62'):
        return 'bank'
    if sic.startswith('63') or sic.startswith('64'):
        return 'insurance'
    return 'general'


def parse_listing(body: bytes) -> tuple[list[dict], bool]:
    """Parse one browse-edgar atom page -> ([{cik, name, sic}], has_next)."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise SourceError('bad_response', 'SEC 行业列表无法解析') from exc
    out = []
    for entry in root.findall('a:entry', _NS):
        info = entry.find('a:content/a:company-info', _NS)
        if info is None:
            continue
        cik = (info.findtext('a:cik', default='', namespaces=_NS) or '').strip()
        if not cik.isdigit():
            continue
        out.append(
            {
                'cik': int(cik),
                'name': (info.findtext('a:name', default='', namespaces=_NS) or '').strip(),
                'sic': (info.findtext('a:sic', default='', namespaces=_NS) or '').strip(),
            }
        )
    has_next = any(l.get('rel') == 'next' for l in root.findall('a:link', _NS))
    return out, has_next


def list_sic_companies(client: EdgarClient, sic: str) -> tuple[list[dict], list[dict]]:
    """All EDGAR registrants with this SIC code that have filed a 10-K; returns (companies, fetch records)."""
    if not re.fullmatch(r'\d{4}', sic):
        raise SourceError('bad_sic', f'SIC 代码应为 4 位数字：{sic!r}')
    companies: dict[int, dict] = {}
    records = []
    start = 0
    for _ in range(MAX_PAGES):
        body, meta = client.sic_listing_page(sic, start)
        records.append({k: meta[k] for k in ('url', 'fetched_at', 'sha256')})
        page, has_next = parse_listing(body)
        for c in page:
            companies.setdefault(c['cik'], c)
        if not has_next or not page:
            break
        start += 100
    return sorted(companies.values(), key=lambda c: c['cik']), records
