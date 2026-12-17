"""G3-2：导出授权的唯一判定（快速回答、深入研究、Markdown、ZIP、审计包、缓存、仓库分发共用）。

按来源登记表（sources/registry.py）判断样本所用来源能否转发，再按渠道给出允许的内容：

| 渠道 | 去向 | 来源转发授权未确认时 |
|---|---|---|
| view | 本机页面查看 | 完整内容（数据不离开本机） |
| cache | 本机导出缓存 | 缓存键含授权判定，授权变化后旧缓存失效 |
| report_md | 下载的 Markdown 报告 | 最小清单：来源、哈希与补齐说明，不含数值与结论 |
| zip_share / zip_audit | 导出包（分享版、审计版） | 只有 missing_inputs.json 与 manifest.json |
| repo | 随仓库分发（git） | 样本与季度披露不得入库，不得出现在待推送历史 |

本机查看与外发的区别只在这里定义；调用方不要自行判断来源。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

CHANNELS = ('view', 'cache', 'report_md', 'zip_share', 'zip_audit', 'repo')
OUTWARD = frozenset({'report_md', 'zip_share', 'zip_audit', 'repo'})
POLICY_VERSION = 'g3-export-policy-v1'


def denied_sources(metadata: dict | None) -> list[str]:
    """样本（年度来源与季度披露）中转发授权未确认的来源编号；未登记的来源记为 unregistered。"""
    from .sources.registry import LEGACY_SOURCE_IDS, SOURCES
    meta = metadata or {}
    q = meta.get('quarter_v2')
    annual_ids = set(meta.get('source_ids') or [])  # B7：韩国、日本年报来源也要核对转发授权
    if not q:
        denied = [sid for sid in sorted(annual_ids) if SOURCES.get(sid, {}).get('redistribution') not in ('allowed', 'restricted')]
        return [s if s in SOURCES else 'unregistered' for s in denied]
    manifest = q['manifest']
    ids = {s.get('id', '') for s in manifest.get('sources', [])}
    rows = [r for years in q['companies'].values() for group in years.values() for r in group]
    ids.update(LEGACY_SOURCE_IDS.get(r.get('source', ''), r.get('source', '')) for r in rows)
    ids |= annual_ids
    if manifest.get('market') == 'cn':
        ids.add('em_yearly')
    denied = [sid for sid in sorted(ids) if SOURCES.get(sid, {}).get('redistribution') not in ('allowed', 'restricted')]
    if denied or not rows:
        return [s if s in SOURCES else 'unregistered' for s in denied] or ['unregistered']
    return []


def decide(metadata: dict | None, channel: str) -> dict[str, Any]:
    """某个渠道允许的内容：content 为 full（完整）或 minimal（最小清单）。"""
    if channel not in CHANNELS:
        raise ValueError(f'未知导出渠道 {channel}')
    denied = denied_sources(metadata)
    minimal = bool(denied) and channel in OUTWARD
    return {'policy': POLICY_VERSION, 'channel': channel, 'content': 'minimal' if minimal else 'full',
            'denied_sources': denied, 'local_only': bool(denied),
            'note': (f'来源转发授权未确认（{"、".join(denied)}），只能在本机查看；'
                     '外发内容只含来源、哈希与补齐说明') if denied else ''}


def cache_key(metadata: dict | None) -> str:
    """导出缓存键的授权部分：来源授权或登记表变化后，旧缓存不再命中。"""
    from .sources.registry import SOURCES
    denied = denied_sources(metadata)
    used = sorted(set((metadata or {}).get('source_ids') or []) | set(denied))
    reg = {s: (SOURCES.get(s) or {}).get('redistribution') for s in used}
    return json.dumps({'policy': POLICY_VERSION, 'denied': denied, 'registry': reg}, sort_keys=True)


def minimal_report_md(metadata: dict | None, *, kind: str, ident: str) -> str:
    """外发 Markdown 的最小清单（与受限导出包的 missing_inputs.json 同一内容）。"""
    from .research_store import missing_inputs_payload
    denied = denied_sources(metadata)
    p = missing_inputs_payload(metadata, denied, kind=kind)
    lines = [f'# {kind} {ident}：未附结果', '',
             f'本{kind}所用来源的转发授权尚未确认（{"、".join(denied)}），下载的报告不含数值、排名与结论；'
             '请在本机页面查看完整结果。', '',
             f'- 口径元数据 SHA-256：`{p["metadata_sha256"]}`',
             f'- 复算状态：{p["status"]}', f'- 说明：{p["instructions"]}']
    if p['locators']:
        lines += ['', '## 公开定位', ''] + [f'- {x}' for x in p['locators']]
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- 仓库分发

def _sample_dirs(root: Path) -> list[Path]:
    return sorted({p.parent for p in (root / 'samples').rglob('panel.json')})


def repo_violations(root: Path) -> list[str]:
    """仓库中（已跟踪文件与尚未推送的提交）出现转发授权未确认的样本文件。没有上游时只查已跟踪文件。"""
    def git(*args: str) -> list[str]:
        r = subprocess.run(['git', *args], cwd=root, capture_output=True, text=True)
        return r.stdout.splitlines() if r.returncode == 0 else []

    restricted: list[str] = []
    for d in _sample_dirs(root):
        try:
            meta = json.loads((d / 'panel.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if denied_sources(meta):
            restricted.append(str(d.relative_to(root)) + '/')
    from .sources.registry import SOURCES
    for mp in sorted((root / 'samples' / 'periods').glob('*/versions/*/manifest.json')):
        try:
            man = json.loads(mp.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        ids = {str(x.get('id', '')) for x in man.get('sources') or [] if isinstance(x, dict)}
        if any(SOURCES.get(i, {}).get('redistribution') not in ('allowed', 'restricted') for i in ids):
            restricted.append(str(mp.parent.relative_to(root)) + '/')
    tracked = git('ls-files', 'samples')
    pending = git('log', '@{u}..HEAD', '--name-only', '--format=') if git('rev-parse', '--abbrev-ref', '@{u}') else []
    hits = sorted({f for f in tracked + pending if any(f.startswith(r) for r in restricted)})
    return hits
