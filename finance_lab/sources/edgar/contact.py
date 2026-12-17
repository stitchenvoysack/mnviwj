# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""SEC EDGAR 访问时的联系方式（User-Agent）。

SEC 要求自动程序在 User-Agent 中写明使用者名称与联系邮箱。用户在界面「SEC 联系方式」中填写，
保存在本地 ``data/settings/sec_contact.json``（data/ 不进 git，文件权限 600）；没有填写时回退到
环境变量或 ``.env`` 中的 ``SEC_USER_AGENT``。联系方式只用于访问 SEC，不写入缓存、日志或导出包；
接口读取时邮箱打码显示。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ...core import ROOT
from ...llm_client import _read_dotenv
from ..base import SourceError

_EMAIL = re.compile(r'^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$')
_EMAIL_IN_TEXT = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')


def contact_path() -> Path:
    raw = os.getenv('FINANCE_LAB_SEC_CONTACT_PATH', '').strip()
    return Path(raw) if raw else ROOT / 'data/settings/sec_contact.json'


def mask_email(email: str) -> str:
    local, _, domain = email.partition('@')
    if not domain:
        return '***'
    keep = local[:2] if len(local) > 2 else local[:1]
    return f'{keep}***@{domain}'


def _mask_text(text: str) -> str:
    return _EMAIL_IN_TEXT.sub(lambda m: mask_email(m.group(0)), text)


def load_contact() -> dict[str, str] | None:
    p = contact_path()
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):  # 文件被改坏：按未填写处理，回退到环境变量
        return None
    name, email = str(data.get('name') or '').strip(), str(data.get('email') or '').strip()
    if not name or not _EMAIL.match(email):
        return None
    return {'name': name, 'email': email}


def validate_contact(name: str, email: str) -> tuple[str, str]:
    name = ' '.join(str(name or '').split())
    email = str(email or '').strip()
    if not name:
        raise SourceError('invalid_contact', '请填写名称（个人姓名或项目名称）')
    if len(name) > 80 or any(ord(c) < 32 for c in name) or '@' in name:
        raise SourceError('invalid_contact', '名称不超过 80 个字符，不含邮箱和控制字符')
    if not name.isascii():
        raise SourceError('invalid_contact', '名称只能使用英文字母、数字和常用符号（HTTP 请求头不支持中文）')
    if len(email) > 120 or not _EMAIL.match(email):
        raise SourceError('invalid_contact', '请填写有效的邮箱地址')
    return name, email


def save_contact(name: str, email: str) -> dict[str, str]:
    name, email = validate_contact(name, email)
    p = contact_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump({'name': name, 'email': email}, f, ensure_ascii=False)
    os.replace(tmp, p)
    os.chmod(p, 0o600)
    return {'name': name, 'email': email}


def clear_contact() -> None:
    p = contact_path()
    if p.is_file():
        p.unlink()


def _env_user_agent() -> str | None:
    ua = os.getenv('SEC_USER_AGENT') or _read_dotenv(ROOT / '.env').get('SEC_USER_AGENT')
    ua = (ua or '').strip()
    return ua or None


def resolve_user_agent() -> str | None:
    """界面填写的联系方式优先，其次环境变量 / .env。"""
    c = load_contact()
    if c:
        return f'{c["name"]} {c["email"]}'
    return _env_user_agent()


def contact_status() -> dict[str, Any]:
    """供界面显示的状态；邮箱打码，不返回完整联系方式。"""
    c = load_contact()
    if c:
        return {'configured': True, 'source': 'panel', 'name': c['name'], 'email_masked': mask_email(c['email'])}
    env = _env_user_agent()
    if env:
        return {'configured': True, 'source': 'env', 'name': None, 'email_masked': None, 'env_preview': _mask_text(env)}
    return {'configured': False, 'source': None, 'name': None, 'email_masked': None}
