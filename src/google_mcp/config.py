"""本机配置和凭据的位置。账号 ID、客户端密钥、令牌都在仓库外。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def home() -> Path:
    return Path(os.environ.get("GOOGLE_MCP_HOME") or "~/.config/google-mcp").expanduser()


def client_path() -> Path:
    return home() / "client.json"


def credentials_path() -> Path:
    override = os.environ.get("GOOGLE_MCP_CREDENTIALS")
    return Path(override).expanduser() if override else home() / "credentials.json"


def change_log_path() -> Path:
    return home() / "changes.jsonl"


def load() -> dict[str, Any]:
    path = home() / "config.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def section(name: str) -> dict[str, Any]:
    return load().get(name) or {}


def write_private(path: Path, data: dict[str, Any]) -> None:
    """写含密钥的文件：目录 700、文件 600，先写临时文件再替换。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(tmp, path)
