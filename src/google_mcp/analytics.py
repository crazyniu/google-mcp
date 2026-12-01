"""Google Analytics 4 的编辑操作：登记自定义维度、指标和关键事件。查询走 Composio。"""

from __future__ import annotations

import re
from typing import Any

from . import api, changes
from .errors import Refused

ADMIN = "https://analyticsadmin.googleapis.com/v1beta"
SCOPES = ("EVENT", "USER", "ITEM")


def _property(property_id: str) -> str:
    text = str(property_id).removeprefix("properties/")
    if not text.isascii() or not text.isdigit():
        raise Refused(f"property_id 是纯数字，收到 {property_id!r}")
    return f"properties/{text}"


def list_properties() -> list[dict[str, Any]]:
    accounts = api.paginate(f"{ADMIN}/accountSummaries", "accountSummaries", params={"pageSize": 200})
    return [
        {
            "account": account.get("displayName"),
            "property_id": item["property"].split("/")[-1],
            "name": item.get("displayName"),
        }
        for account in accounts
        for item in account.get("propertySummaries", [])
    ]


def _create(
    property_id: str, collection: str, body: dict[str, Any], unique: str, apply: bool
) -> dict[str, Any]:
    parent = f"{ADMIN}/{_property(property_id)}/{collection}"
    existing = api.paginate(parent, collection, params={"pageSize": 200})
    for item in existing:
        if item.get(unique) == body[unique] and item.get("scope") == body.get("scope"):
            raise Refused(f"已经存在：{item}")
    what = f"create {collection} {body}"
    if not apply:
        return {
            "applied": False,
            "change": what,
            "existing_count": len(existing),
            "next_step": "Analytics 没有服务端试运行；只查了重名。账号主人确认后用 apply=true 执行。",
        }
    created = api.request("POST", parent, json=body)
    changes.record("analytics", what, property_id=str(property_id), after=created)
    return {"applied": True, "created": created}


def _parameter(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", name):
        raise Refused(f"参数名以字母开头、只含字母数字下划线、最长 40：{name!r}")
    return name


def create_custom_dimension(
    property_id: str, parameter_name: str, display_name: str, scope: str, apply: bool
) -> dict[str, Any]:
    scope = scope.upper()
    if scope not in SCOPES:
        raise Refused(f"scope 只能是 {SCOPES}")
    body = {"parameterName": _parameter(parameter_name), "displayName": display_name, "scope": scope}
    return _create(property_id, "customDimensions", body, "parameterName", apply)


def create_custom_metric(
    property_id: str, parameter_name: str, display_name: str, measurement_unit: str, apply: bool
) -> dict[str, Any]:
    body = {
        "parameterName": _parameter(parameter_name),
        "displayName": display_name,
        "measurementUnit": measurement_unit.upper(),
        "scope": "EVENT",
    }
    return _create(property_id, "customMetrics", body, "parameterName", apply)


def create_key_event(property_id: str, event_name: str, apply: bool) -> dict[str, Any]:
    body = {"eventName": _parameter(event_name), "countingMethod": "ONCE_PER_EVENT"}
    return _create(property_id, "keyEvents", body, "eventName", apply)
