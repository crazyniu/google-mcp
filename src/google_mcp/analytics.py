"""Google Analytics 4：Data API 出报表，Admin API 管自定义维度、指标和关键事件。"""

from __future__ import annotations

import re
from typing import Any

from . import api, changes

DATA = "https://analyticsdata.googleapis.com/v1beta"
ADMIN = "https://analyticsadmin.googleapis.com/v1beta"
SCOPES = ("EVENT", "USER", "ITEM")


class Refused(Exception):
    pass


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


def table(report: dict[str, Any]) -> list[dict[str, str]]:
    """把 runReport 的响应拍平成 [{维度/指标名: 值}]。"""
    dimensions = [h["name"] for h in report.get("dimensionHeaders", [])]
    metrics = [h["name"] for h in report.get("metricHeaders", [])]
    rows = []
    for row in report.get("rows", []):
        values = [v.get("value", "") for v in row.get("dimensionValues", [])]
        values += [v.get("value", "") for v in row.get("metricValues", [])]
        rows.append(dict(zip(dimensions + metrics, values, strict=True)))
    return rows


def run_report(
    property_id: str,
    metrics: list[str],
    dimensions: list[str] | None = None,
    start_date: str = "7daysAgo",
    end_date: str = "yesterday",
    dimension_filter: dict[str, Any] | None = None,
    order_by: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "metrics": [{"name": m} for m in metrics],
        "dimensions": [{"name": d} for d in dimensions or []],
        "dateRanges": [{"startDate": start_date, "endDate": end_date}],
        "limit": str(max(1, min(limit, 10_000))),
    }
    if dimension_filter:
        body["dimensionFilter"] = dimension_filter
    if order_by:
        if order_by in metrics:
            body["orderBys"] = [{"metric": {"metricName": order_by}, "desc": True}]
        else:
            body["orderBys"] = [{"dimension": {"dimensionName": order_by}}]
    report = api.request("POST", f"{DATA}/{_property(property_id)}:runReport", json=body)
    metadata = report.get("metadata", {})
    return {
        "rows": table(report),
        "row_count": report.get("rowCount", 0),
        "time_zone": metadata.get("timeZone"),
        "currency": metadata.get("currencyCode"),
        "sampled": bool(metadata.get("samplingMetadatas")),
        "thresholded": bool(metadata.get("subjectToThresholding")),
    }


def realtime_report(
    property_id: str, metrics: list[str], dimensions: list[str] | None = None, limit: int = 100
) -> dict[str, Any]:
    body = {
        "metrics": [{"name": m} for m in metrics],
        "dimensions": [{"name": d} for d in dimensions or []],
        "limit": str(max(1, min(limit, 10_000))),
    }
    report = api.request("POST", f"{DATA}/{_property(property_id)}:runRealtimeReport", json=body)
    return {"window": "最近 30 分钟", "rows": table(report), "row_count": report.get("rowCount", 0)}


def metadata(property_id: str, search: str = "", custom_only: bool = False) -> dict[str, Any]:
    body = api.request("GET", f"{DATA}/{_property(property_id)}/metadata")
    needle = search.lower()

    def pick(items: list[dict[str, Any]]) -> list[dict[str, str]]:
        return [
            {"apiName": i["apiName"], "uiName": i.get("uiName", "")}
            for i in items
            if (not custom_only or i.get("customDefinition"))
            and (needle in i["apiName"].lower() or needle in i.get("uiName", "").lower())
        ]

    return {"dimensions": pick(body.get("dimensions", [])), "metrics": pick(body.get("metrics", []))}


def settings(property_id: str) -> dict[str, Any]:
    parent = f"{ADMIN}/{_property(property_id)}"
    return {
        key: api.paginate(f"{parent}/{key}", key, params={"pageSize": 200})
        for key in ("dataStreams", "customDimensions", "customMetrics", "keyEvents")
    }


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
