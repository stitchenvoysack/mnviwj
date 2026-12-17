# free signals: https://194-242-56-10.sslip.io/m/gh
"""Per-browser model preferences for the local application, outside research storage."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import tempfile
import time

from .llm_client import LLMConfig

COOKIE = 'fl_model_profile'
MAX_AGE = 365 * 24 * 3600


class ModelPreferences:
    """The private settings file contains plaintext. Its MAC binds the endpoint to the browser."""

    def __init__(self, db: Path):
        self.root = db.parent / 'settings' / 'models' / db.name

    def _path(self, token: str) -> Path:
        return self.root / (hashlib.sha256(token.encode()).hexdigest() + '.json')

    def load(self, token: str) -> LLMConfig | None:
        if not token:
            return None
        try:
            path = self._path(token)
            if path.stat().st_mtime + MAX_AGE <= time.time():
                path.unlink(missing_ok=True)
                return None
            envelope = json.loads(path.read_bytes())
            payload = envelope['payload']
            expected = hmac.digest(token.encode(), payload.encode(), 'sha256').hex()
            if not hmac.compare_digest(expected, envelope['mac']):
                return None
            data = json.loads(payload)
            return LLMConfig(provider='custom', base_url=data['base_url'], model=data['model'],
                             api_key=data['api_key'], timeout_s=60.0)
        except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def clear(self, token: str) -> None:
        if token:
            self._path(token).unlink(missing_ok=True)

    def save(self, cfg: LLMConfig, token: str) -> str:
        # Never adopt a caller-supplied handle that doesn't identify an existing profile.
        if self.load(token) is None:
            token = secrets.token_urlsafe(32)
        payload = json.dumps(dict(base_url=cfg.base_url, model=cfg.model, api_key=cfg.api_key))
        mac = hmac.digest(token.encode(), payload.encode(), 'sha256').hex()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(dict(payload=payload, mac=mac), f)
            os.replace(tmp, self._path(token))
        finally:
            Path(tmp).unlink(missing_ok=True)
        return token
