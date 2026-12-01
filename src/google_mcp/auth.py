"""用户 OAuth 授权。

浏览器可以在另一台机器上：`auth start` 打印授权链接，同意后浏览器跳到打不开的
127.0.0.1 地址，把地址栏里的完整网址交给 `auth finish`。全程用 PKCE。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import urllib.parse
from typing import Any

import httpx2

from . import config

_PREFIX = "https://www.googleapis.com/auth/"
# 只申请本服务这几个产品用得到的权限。
SCOPES = [
    _PREFIX + name
    for name in (
        "adwords",
        "analytics.readonly",
        "analytics.edit",
        "admob.readonly",
        "admob.report",
        "admob.monetization",
        "androidpublisher",
        "playdeveloperreporting",
    )
]
REDIRECT_URI = "http://127.0.0.1:39832/"
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"


class AuthError(Exception):
    pass


def _client() -> dict[str, Any]:
    path = config.client_path()
    if not path.exists():
        raise AuthError(f"缺少 OAuth 客户端文件 {path}（Google Cloud 里下载的“桌面应用”客户端 JSON）")
    data = json.loads(path.read_text(encoding="utf-8"))
    if "installed" not in data:
        raise AuthError("OAuth 客户端必须是“桌面应用”类型")
    return data["installed"]


def start(login_hint: str | None = None) -> str:
    client = _client()
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(16)
    config.write_private(config.home() / "pending.json", {"verifier": verifier, "state": state})
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "client_id": client["client_id"],
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_URI}?{urllib.parse.urlencode(params)}"


def _post(url: str, data: dict[str, str]) -> httpx2.Response:
    from .api import send  # api 依赖本模块，这里延迟导入

    try:
        return send("POST", url, data=data, timeout=30)
    except httpx2.HTTPError as error:
        raise AuthError(f"连不上 Google：{type(error).__name__} {error}") from None


def finish(redirect_url: str) -> list[str]:
    """用跳转网址换令牌并保存，返回实际授到的权限。"""
    client = _client()
    pending_path = config.home() / "pending.json"
    if not pending_path.exists():
        raise AuthError("没有进行中的授权，先运行 `google-mcp auth start`")
    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(redirect_url.strip()).query))
    if query.get("state") != pending["state"] or "code" not in query:
        raise AuthError(f"跳转网址不对：{query.get('error', '缺少 code 或 state 不匹配')}")
    response = _post(
        TOKEN_URI,
        {
            "code": query["code"],
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": pending["verifier"],
        },
    )
    body = response.json()
    if response.status_code != 200 or "refresh_token" not in body:
        raise AuthError(f"换令牌失败：{body.get('error')} {body.get('error_description', '')}".strip())
    granted = body.get("scope", "").split()
    config.write_private(
        config.credentials_path(),
        {
            "type": "authorized_user",
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "refresh_token": body["refresh_token"],
            "scopes": granted,
        },
    )
    pending_path.unlink()
    _cache.clear()
    return granted


_cache: dict[str, Any] = {}


def access_token() -> str:
    path = config.credentials_path()
    if not path.exists():
        raise AuthError(f"还没有授权（缺少 {path}），先运行 `google-mcp auth start`")
    stamp = (str(path), path.stat().st_mtime_ns)
    if _cache.get("stamp") == stamp and _cache.get("expires", 0) > time.time() + 60:
        return _cache["token"]
    creds = json.loads(path.read_text(encoding="utf-8"))
    response = _post(
        TOKEN_URI,
        {
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "refresh_token": creds["refresh_token"],
            "grant_type": "refresh_token",
        },
    )
    body = response.json()
    if response.status_code != 200:
        raise AuthError(f"刷新授权失败（{body.get('error')}），重新运行 `google-mcp auth start`")
    _cache.update(stamp=stamp, token=body["access_token"], expires=time.time() + body["expires_in"])
    return body["access_token"]


def granted_scopes() -> list[str]:
    token = access_token()
    response = _post("https://oauth2.googleapis.com/tokeninfo", {"access_token": token})
    return response.json().get("scope", "").split()
