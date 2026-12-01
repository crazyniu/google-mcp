"""带授权的 Google REST 调用和统一的错误说明。"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2

from . import auth


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None, sent: bool = True):
        super().__init__(message)
        self.status = status
        self.sent = sent  # False：请求肯定没有发到服务器


# 连接建立失败时请求还没发出，重试不会让修改执行两次。
CONNECT_ERRORS = (httpx2.ConnectError, httpx2.ConnectTimeout)
RETRY_DELAYS = (0.5, 1.5, 4.0)


def send(method: str, url: str, **kwargs: Any) -> httpx2.Response:
    for delay in RETRY_DELAYS:
        try:
            return httpx2.request(method, url, **kwargs)
        except CONNECT_ERRORS:
            time.sleep(delay)
    return httpx2.request(method, url, **kwargs)


def describe_error(status: int, body: Any) -> str:
    """把 Google 的错误体压成一行行可读的原因。"""
    if isinstance(body, list) and body:
        body = body[0]
    error = body.get("error", {}) if isinstance(body, dict) else {}
    if not isinstance(error, dict):
        return f"HTTP {status}: {error}"
    lines = [f"HTTP {status} {error.get('status', '')}: {error.get('message', str(body)[:500])}"]
    for detail in error.get("details", []):
        if detail.get("reason") == "ACCESS_TOKEN_SCOPE_INSUFFICIENT":
            lines.append("授权范围不够：运行 `google-mcp auth start` 重新授权。")
        for item in detail.get("errors", []):  # Google Ads 的逐条错误
            elements = item.get("location", {}).get("fieldPathElements", [])
            path = ".".join(p.get("fieldName", "") for p in elements)
            code = ",".join(f"{k}={v}" for k, v in item.get("errorCode", {}).items())
            lines.append(" | ".join(x for x in (item.get("message"), code, path) if x))
        for violation in detail.get("fieldViolations", []):
            lines.append(violation.get("description", ""))
    return "\n".join(line for line in lines if line)


def call(method: str, url: str, **kwargs: Any) -> httpx2.Response:
    """带令牌发一次请求；4xx/5xx 和网络错误都变成 ApiError。"""
    headers = kwargs.pop("headers", None) or {}
    kwargs.setdefault("timeout", 90)
    try:
        token = auth.access_token()
        response = send(method, url, headers={"Authorization": f"Bearer {token}", **headers}, **kwargs)
    except auth.AuthError as error:
        raise ApiError(str(error), sent=False) from None
    except CONNECT_ERRORS as error:
        raise ApiError(f"连不上 Google，请求没有发出：{error}", sent=False) from None
    except httpx2.HTTPError as error:
        raise ApiError(f"网络请求失败：{type(error).__name__} {error}") from None
    if response.status_code >= 400:
        raise ApiError(describe_error(response.status_code, _body(response)), response.status_code)
    return response


def _body(response: httpx2.Response) -> Any:
    try:
        return response.json() if response.content else {}
    except ValueError:
        return {"error": {"message": response.text[:500]}}


def request(
    method: str,
    url: str,
    *,
    json: Any = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    return _body(call(method, url, json=json, params=params, headers=headers))


def upload(method: str, url: str, path: Path, content_type: str, params: dict[str, Any] | None = None) -> Any:
    """分块读文件上传，不把大文件整个读进内存。"""

    def chunks() -> Iterator[bytes]:
        with path.open("rb") as handle:
            while block := handle.read(1024 * 1024):
                yield block

    headers = {"Content-Type": content_type, "Content-Length": str(path.stat().st_size)}
    return _body(call(method, url, content=chunks(), params=params, headers=headers, timeout=1800))


def paginate(url: str, key: str, *, params: dict[str, Any] | None = None, limit: int = 2000) -> list[Any]:
    items: list[Any] = []
    query = dict(params or {})
    while True:
        body = request("GET", url, params=query)
        items.extend(body.get(key, []))
        token = body.get("nextPageToken")
        if not token or len(items) >= limit:
            return items[:limit]
        query["pageToken"] = token
