"""AdMob：查询应用、广告位和收益报表；新建广告位（Google 可能只对白名单开放）。"""

from __future__ import annotations

import datetime
from typing import Any

from . import api, changes, config

V1 = "https://admob.googleapis.com/v1"
V1BETA = "https://admob.googleapis.com/v1beta"
REPORTS = {"network": "networkReport:generate", "mediation": "mediationReport:generate"}
FORMATS = {
    "BANNER": ["RICH_MEDIA", "VIDEO"],
    "INTERSTITIAL": ["RICH_MEDIA", "VIDEO"],
    "REWARDED": ["RICH_MEDIA", "VIDEO"],
    "REWARDED_INTERSTITIAL": ["RICH_MEDIA", "VIDEO"],
    "NATIVE": ["RICH_MEDIA", "VIDEO"],
    "APP_OPEN": ["RICH_MEDIA", "VIDEO"],
}


class Refused(Exception):
    pass


def account() -> str:
    configured = config.section("admob").get("publisher_id")
    if configured:
        return f"accounts/{configured}"
    accounts = api.request("GET", f"{V1}/accounts").get("account", [])
    if len(accounts) == 1:
        return accounts[0]["name"]
    raise Refused(f"有 {len(accounts)} 个 AdMob 账号，请在 config.json 里写 admob.publisher_id")


def inventory() -> dict[str, Any]:
    name = account()
    return {
        "account": api.request("GET", f"{V1}/{name}"),
        "apps": api.paginate(f"{V1}/{name}/apps", "apps", params={"pageSize": 100}),
        "ad_units": api.paginate(f"{V1}/{name}/adUnits", "adUnits", params={"pageSize": 100}),
    }


def _date(value: str) -> dict[str, int]:
    try:
        day = datetime.date.fromisoformat(value)
    except ValueError:
        raise Refused(f"日期格式是 YYYY-MM-DD：{value!r}") from None
    return {"year": day.year, "month": day.month, "day": day.day}


def flatten(response: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """报表响应是 [header, row..., footer]；金额类指标从 micros 换成正常单位。"""
    rows = []
    for chunk in response:
        row = chunk.get("row")
        if not row:
            continue
        flat: dict[str, Any] = {}
        for key, value in row.get("dimensionValues", {}).items():
            flat[key] = value.get("displayLabel") or value.get("value")
            if value.get("displayLabel"):
                flat[f"{key}_ID"] = value.get("value")
        for key, value in row.get("metricValues", {}).items():
            if "microsValue" in value:
                flat[key] = int(value["microsValue"]) / 1_000_000
            elif "integerValue" in value:
                flat[key] = int(value["integerValue"])
            else:
                flat[key] = value.get("doubleValue", 0)
        rows.append(flat)
    return rows


def report(
    kind: str,
    start_date: str,
    end_date: str,
    metrics: list[str],
    dimensions: list[str] | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    if kind not in REPORTS:
        raise Refused("kind 只能是 network 或 mediation")
    spec = {
        "dateRange": {"startDate": _date(start_date), "endDate": _date(end_date)},
        "dimensions": dimensions or [],
        "metrics": metrics,
        "maxReportRows": max(1, min(limit, 100_000)),
    }
    name = account()
    response = api.request("POST", f"{V1}/{name}/{REPORTS[kind]}", json={"reportSpec": spec})
    header = next((c["header"] for c in response if "header" in c), {})
    return {
        "currency": header.get("localizationSettings", {}).get("currencyCode"),
        "rows": flatten(response),
    }


def create_ad_unit(app_id: str, display_name: str, ad_format: str, apply: bool) -> dict[str, Any]:
    ad_format = ad_format.upper()
    if ad_format not in FORMATS:
        raise Refused(f"ad_format 只能是 {list(FORMATS)}")
    if not 1 <= len(display_name) <= 80:
        raise Refused("名称 1–80 个字符")
    name = account()
    apps = api.paginate(f"{V1}/{name}/apps", "apps", params={"pageSize": 100})
    if app_id not in {a.get("appId") for a in apps}:
        raise Refused(f"账号里没有应用 {app_id}")
    units = api.paginate(f"{V1}/{name}/adUnits", "adUnits", params={"pageSize": 100})
    if any(u.get("appId") == app_id and u.get("displayName") == display_name for u in units):
        raise Refused("这个应用下已经有同名广告位")
    body: dict[str, Any] = {
        "appId": app_id,
        "displayName": display_name,
        "adFormat": ad_format,
        "adTypes": FORMATS[ad_format],
    }
    if ad_format == "REWARDED":
        body["rewardSettings"] = {"unitAmount": "1", "unitType": "Reward"}
    what = f"create ad unit {body}"
    if not apply:
        return {
            "applied": False,
            "change": what,
            "next_step": "官方接口删不掉也改不了广告位。账号主人确认后用 apply=true 执行。",
        }
    try:
        created = api.request("POST", f"{V1BETA}/{name}/adUnits", json=body)
    except api.ApiError as error:
        if error.status == 403:
            raise api.ApiError(
                f"{error}\n新建广告位的接口可能只对 Google 白名单账号开放，改在 AdMob 网页上建。", 403
            ) from None
        raise
    changes.record("admob", what, after=created)
    return {"applied": True, "created": created}
