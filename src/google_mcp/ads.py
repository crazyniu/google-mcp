"""Google Ads（REST）。

所有修改先走 validateOnly，只有 apply=True 才执行，执行后回读并记日志。
限制：启用中的每日预算合计不超过配置的上限；新系列默认暂停；花过钱的系列不删。
"""

from __future__ import annotations

import base64
import hashlib
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

from . import api, changes, config

DEFAULT_VERSION = "v26"
MICROS = 1_000_000
TEXT_LIMITS = {"headlines": 30, "descriptions": 90}
TEXT_MINIMUMS = {"headlines": 2, "descriptions": 1}  # 应用广告只给 1 条标题时接口返回 TOO_FEW
ASSET_LIMIT = 20
IMAGE_MAX_BYTES = 5 * 1024 * 1024
EDITABLE_STATUS = ("ENABLED", "PAUSED")


class Refused(Exception):
    """违反本服务的限制，请求没有发出。"""


# ---------- 基础 ----------


def _digits(value: str | int, what: str) -> str:
    text = str(value).replace("-", "").strip()
    if not text.isascii() or not text.isdigit():
        raise Refused(f"{what} 必须是纯数字，收到 {value!r}")
    return text


def customer_id(explicit: str | None = None) -> str:
    if explicit:
        return _digits(explicit, "customer_id")
    configured = config.section("ads").get("customer_id")
    if configured:
        return _digits(configured, "customer_id")
    accounts = list_accounts()
    if len(accounts) == 1:
        return accounts[0]
    raise Refused(f"有 {len(accounts)} 个可访问账号 {accounts}，请指定 customer_id 或写进 config.json")


def _base() -> str:
    return f"https://googleads.googleapis.com/{config.section('ads').get('api_version') or DEFAULT_VERSION}"


def _headers() -> dict[str, str]:
    settings = config.section("ads")
    headers = {}
    if settings.get("login_customer_id"):
        headers["login-customer-id"] = _digits(settings["login_customer_id"], "login_customer_id")
    if settings.get("developer_token"):
        headers["developer-token"] = settings["developer_token"]
    return headers


def list_accounts() -> list[str]:
    body = api.request("GET", f"{_base()}/customers:listAccessibleCustomers", headers=_headers())
    return [name.split("/")[-1] for name in body.get("resourceNames", [])]


def search(query: str, cid: str | None = None, limit: int = 1000) -> dict[str, Any]:
    cid = customer_id(cid)
    rows: list[Any] = []
    payload: dict[str, Any] = {"query": query}
    while True:
        body = api.request(
            "POST", f"{_base()}/customers/{cid}/googleAds:search", json=payload, headers=_headers()
        )
        rows.extend(body.get("results", []))
        token = body.get("nextPageToken")
        if not token or len(rows) >= limit:
            return {"rows": rows[:limit], "truncated": bool(token) or len(rows) > limit}
        payload["pageToken"] = token


def _rows(query: str, cid: str) -> list[dict[str, Any]]:
    return search(query, cid, limit=10_000)["rows"]


def _rn(cid: str, kind: str, *ids: str | int) -> str:
    return f"customers/{cid}/{kind}/" + "~".join(str(i) for i in ids)


def _mutate(
    cid: str, operations: list[dict[str, Any]], *, what: str, apply: bool, readback: str | None
) -> dict[str, Any]:
    url = f"{_base()}/customers/{cid}/googleAds:mutate"
    body = {"mutateOperations": operations, "validateOnly": True}
    before = _rows(readback, cid) if readback else None
    api.request("POST", url, json=body, headers=_headers())
    if not apply:
        return {
            "applied": False,
            "validated": True,
            "change": what,
            "current": before,
            "next_step": "校验通过但没有执行。账号主人确认后用 apply=true 再调用一次。",
        }
    body["validateOnly"] = False
    try:
        result = api.request("POST", url, json=body, headers=_headers())
    except api.ApiError as error:
        if error.sent and (error.status is None or error.status >= 500):
            changes.record("ads", what, customer_id=cid, outcome="unknown", before=before)
            raise api.ApiError(f"{error}\n结果未知：可能已经执行。先查询确认，不要直接重试。") from None
        raise
    names = [
        value.get("resourceName")
        for item in result.get("mutateOperationResponses", [])
        for value in item.values()
    ]
    after: Any = None
    note = None
    if readback:
        try:
            after = _rows(readback, cid)
        except api.ApiError as error:
            note = f"已执行，但回读失败：{error}"
    changes.record("ads", what, customer_id=cid, outcome="applied", before=before, after=after, names=names)
    return {
        "applied": True,
        "change": what,
        "before": before,
        "after": after,
        "resources": names,
        "note": note,
    }


# ---------- 查询 ----------


def campaigns(start_date: str, end_date: str, cid: str | None = None, include_removed: bool = False) -> Any:
    cid = customer_id(cid)
    for value in (start_date, end_date):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise Refused("日期格式是 YYYY-MM-DD")
    where = "" if include_removed else " WHERE campaign.status != 'REMOVED'"
    base = _rows(
        "SELECT campaign.id, campaign.name, campaign.status, campaign.primary_status,"
        " campaign.advertising_channel_type, campaign_budget.amount_micros, customer.currency_code"
        f" FROM campaign{where}",
        cid,
    )
    stats = _rows(
        "SELECT campaign.id, metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions"
        f" FROM campaign WHERE segments.date BETWEEN '{start_date}' AND '{end_date}'",
        cid,
    )
    return {"customer_id": cid, "range": [start_date, end_date], "campaigns": summarize(base, stats)}


def summarize(base: list[dict[str, Any]], stats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {row["campaign"]["id"]: row.get("metrics", {}) for row in stats}
    result = []
    for row in base:
        campaign = row["campaign"]
        metrics = by_id.get(campaign["id"], {})
        cost = int(metrics.get("costMicros", 0)) / MICROS
        conversions = float(metrics.get("conversions", 0))
        result.append(
            {
                "id": campaign["id"],
                "name": campaign.get("name"),
                "status": campaign.get("status"),
                "primary_status": campaign.get("primaryStatus"),
                "channel": campaign.get("advertisingChannelType"),
                "daily_budget": int(row.get("campaignBudget", {}).get("amountMicros", 0)) / MICROS,
                "currency": row.get("customer", {}).get("currencyCode"),
                "cost": round(cost, 2),
                "impressions": int(metrics.get("impressions", 0)),
                "clicks": int(metrics.get("clicks", 0)),
                "conversions": conversions,
                "cost_per_conversion": round(cost / conversions, 2) if conversions else None,
            }
        )
    return result


# ---------- 限制 ----------


def budget_cap() -> int:
    cap = config.section("ads").get("daily_budget_cap")
    if not cap or cap <= 0:
        raise Refused("config.json 里没有 ads.daily_budget_cap，不能启用系列、加预算或新建系列")
    return round(cap * MICROS)


def check_cap(enabled: list[dict[str, Any]], campaign_budget: str, amount: int, cap: int) -> None:
    """enabled：启用中系列的行；campaign_budget/amount：改动后要计入的预算。共享预算只算一次。"""
    budgets = {
        row["campaign"]["campaignBudget"]: int(row["campaignBudget"]["amountMicros"]) for row in enabled
    }
    budgets[campaign_budget] = amount
    total = sum(budgets.values())
    if total > cap:
        raise Refused(
            f"拒绝：启用中的每日预算会到 {total / MICROS:g}，上限 {cap / MICROS:g}。"
            "要提高上限，由账号主人改 config.json。"
        )


def text_length(text: str) -> int:
    """Google Ads 里全角字符按 2 个算。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def check_texts(kind: str, values: list[str]) -> None:
    if kind not in TEXT_LIMITS:
        raise Refused("kind 只能是 headlines 或 descriptions")
    limit = TEXT_LIMITS[kind]
    if not TEXT_MINIMUMS[kind] <= len(values) <= 5:
        raise Refused(f"{kind} 要 {TEXT_MINIMUMS[kind]}–5 条")
    for value in values:
        if not value.strip() or text_length(value) > limit:
            raise Refused(f"{kind} 每条 1–{limit} 个字符（全角算 2）：{value!r} 长 {text_length(value)}")


def _campaign(cid: str, campaign_id: str) -> dict[str, Any]:
    rows = _rows(
        "SELECT campaign.id, campaign.name, campaign.status, campaign.campaign_budget,"
        " campaign_budget.amount_micros, campaign_budget.explicitly_shared"
        f" FROM campaign WHERE campaign.id = {campaign_id}",
        cid,
    )
    if not rows:
        raise Refused(f"找不到广告系列 {campaign_id}")
    return rows[0]


def _enabled(cid: str) -> list[dict[str, Any]]:
    return _rows(
        "SELECT campaign.id, campaign.campaign_budget, campaign_budget.amount_micros"
        " FROM campaign WHERE campaign.status = 'ENABLED'",
        cid,
    )


def _status(value: str) -> str:
    value = value.upper()
    if value not in EDITABLE_STATUS:
        raise Refused("status 只能是 ENABLED 或 PAUSED")
    return value


# ---------- 修改 ----------


def set_campaign_status(campaign_id: str, status: str, apply: bool, cid: str | None = None) -> Any:
    cid, campaign_id, status = customer_id(cid), _digits(campaign_id, "campaign_id"), _status(status)
    current = _campaign(cid, campaign_id)
    if status == "ENABLED":
        check_cap(
            _enabled(cid),
            current["campaign"]["campaignBudget"],
            int(current["campaignBudget"]["amountMicros"]),
            budget_cap(),
        )
    operation = {
        "campaignOperation": {
            "update": {"resourceName": _rn(cid, "campaigns", campaign_id), "status": status},
            "updateMask": "status",
        }
    }
    return _mutate(
        cid,
        [operation],
        what=f"campaign {campaign_id} status -> {status}",
        apply=apply,
        readback=f"SELECT campaign.id, campaign.name, campaign.status FROM campaign WHERE campaign.id = {campaign_id}",
    )


def set_ad_group_status(ad_group_id: str, status: str, apply: bool, cid: str | None = None) -> Any:
    cid, ad_group_id, status = customer_id(cid), _digits(ad_group_id, "ad_group_id"), _status(status)
    operation = {
        "adGroupOperation": {
            "update": {"resourceName": _rn(cid, "adGroups", ad_group_id), "status": status},
            "updateMask": "status",
        }
    }
    return _mutate(
        cid,
        [operation],
        what=f"ad group {ad_group_id} status -> {status}",
        apply=apply,
        readback=(
            "SELECT campaign.name, ad_group.id, ad_group.name, ad_group.status"
            f" FROM ad_group WHERE ad_group.id = {ad_group_id}"
        ),
    )


def rename_campaign(campaign_id: str, name: str, apply: bool, cid: str | None = None) -> Any:
    cid, campaign_id = customer_id(cid), _digits(campaign_id, "campaign_id")
    if not name.strip():
        raise Refused("名称不能为空")
    operation = {
        "campaignOperation": {
            "update": {"resourceName": _rn(cid, "campaigns", campaign_id), "name": name},
            "updateMask": "name",
        }
    }
    return _mutate(
        cid,
        [operation],
        what=f"campaign {campaign_id} name -> {name}",
        apply=apply,
        readback=f"SELECT campaign.id, campaign.name FROM campaign WHERE campaign.id = {campaign_id}",
    )


def set_budget(campaign_id: str, daily_budget: float, apply: bool, cid: str | None = None) -> Any:
    cid, campaign_id = customer_id(cid), _digits(campaign_id, "campaign_id")
    amount = round(daily_budget * MICROS)
    if amount <= 0:
        raise Refused("预算必须大于 0")
    current = _campaign(cid, campaign_id)
    if current["campaignBudget"].get("explicitlyShared"):
        raise Refused("这是共享预算，改它会影响别的系列，请在网页上处理")
    budget = current["campaign"]["campaignBudget"]
    raising = amount > int(current["campaignBudget"]["amountMicros"])
    # 调低预算总是允许；调高时，启用中的系列要过上限。
    if raising and current["campaign"]["status"] == "ENABLED":
        check_cap(_enabled(cid), budget, amount, budget_cap())
    operation = {
        "campaignBudgetOperation": {
            "update": {"resourceName": budget, "amountMicros": str(amount)},
            "updateMask": "amountMicros",
        }
    }
    return _mutate(
        cid,
        [operation],
        what=f"campaign {campaign_id} daily budget -> {daily_budget:g}",
        apply=apply,
        readback=(
            "SELECT campaign.id, campaign.name, campaign_budget.amount_micros"
            f" FROM campaign WHERE campaign.id = {campaign_id}"
        ),
    )


def set_target_cpi(campaign_id: str, target_cpi: float | None, apply: bool, cid: str | None = None) -> Any:
    cid, campaign_id = customer_id(cid), _digits(campaign_id, "campaign_id")
    update: dict[str, Any] = {"resourceName": _rn(cid, "campaigns", campaign_id)}
    if target_cpi is None:
        update["appCampaignSetting"] = {
            "biddingStrategyGoalType": "OPTIMIZE_INSTALLS_WITHOUT_TARGET_INSTALL_COST"
        }
        update["maximizeConversions"] = {"targetCpaMicros": "0"}
        mask = "appCampaignSetting.biddingStrategyGoalType,maximizeConversions.targetCpaMicros"
    else:
        if target_cpi <= 0:
            raise Refused("target_cpi 必须大于 0；不设出价目标就不传")
        update["appCampaignSetting"] = {"biddingStrategyGoalType": "OPTIMIZE_INSTALLS_TARGET_INSTALL_COST"}
        update["targetCpa"] = {"targetCpaMicros": str(round(target_cpi * MICROS))}
        mask = "appCampaignSetting.biddingStrategyGoalType,targetCpa.targetCpaMicros"
    return _mutate(
        cid,
        [{"campaignOperation": {"update": update, "updateMask": mask}}],
        what=f"campaign {campaign_id} target CPI -> {target_cpi if target_cpi is not None else 'none'}",
        apply=apply,
        readback=(
            "SELECT campaign.id, campaign.bidding_strategy_type, campaign.target_cpa.target_cpa_micros"
            f" FROM campaign WHERE campaign.id = {campaign_id}"
        ),
    )


def _ad_query(ad_id: str) -> str:
    return (
        "SELECT ad_group_ad.ad.id, ad_group_ad.ad.app_ad.headlines, ad_group_ad.ad.app_ad.descriptions,"
        " ad_group_ad.ad.app_ad.youtube_videos, ad_group_ad.ad.app_ad.images"
        f" FROM ad_group_ad WHERE ad_group_ad.ad.id = {ad_id}"
    )


def _set_ad_field(
    cid: str, ad_id: str, field: str, items: list[dict[str, str]], apply: bool, pre: list[dict[str, Any]]
) -> Any:
    camel = {"youtube_videos": "youtubeVideos"}.get(field, field)
    operation = {
        "adOperation": {
            "update": {"resourceName": _rn(cid, "ads", ad_id), "appAd": {camel: items}},
            "updateMask": f"appAd.{camel}",
        }
    }
    return _mutate(
        cid,
        [*pre, operation],
        what=f"ad {ad_id} {field} -> {len(items)} items: {[i.get('text') or i.get('asset') for i in items]}",
        apply=apply,
        readback=_ad_query(ad_id),
    )


def set_ad_texts(ad_id: str, kind: str, values: list[str], apply: bool, cid: str | None = None) -> Any:
    check_texts(kind, values)
    cid, ad_id = customer_id(cid), _digits(ad_id, "ad_id")
    return _set_ad_field(cid, ad_id, kind, [{"text": v} for v in values], apply, [])


def _video_asset(cid: str, video_id: str, temp_id: int) -> tuple[str, list[dict[str, Any]]]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise Refused(f"YouTube 视频 ID 是 11 个字符：{video_id!r}")
    found = _rows(
        "SELECT asset.resource_name FROM asset WHERE asset.type = 'YOUTUBE_VIDEO'"
        f" AND asset.youtube_video_asset.youtube_video_id = '{video_id}'",
        cid,
    )
    if found:
        return found[0]["asset"]["resourceName"], []
    name = _rn(cid, "assets", temp_id)
    create = {
        "resourceName": name,
        "type": "YOUTUBE_VIDEO",
        "youtubeVideoAsset": {"youtubeVideoId": video_id},
    }
    return name, [{"assetOperation": {"create": create}}]


def _image_asset(cid: str, source: str, temp_id: int) -> tuple[str, list[dict[str, Any]]]:
    """source 是已有素材 ID，或本机图片文件路径。"""
    if source.isdigit():
        return _rn(cid, "assets", source), []
    path = Path(source).expanduser()
    if not path.is_file() or path.stat().st_size > IMAGE_MAX_BYTES:
        raise Refused(f"图片文件不存在或超过 5 MB：{source}")
    data = path.read_bytes()
    if not data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")):
        raise Refused(f"只接受 PNG、JPEG、GIF：{source}")
    name = _rn(cid, "assets", temp_id)
    create = {
        "resourceName": name,
        "name": f"{path.name} {hashlib.sha1(data).hexdigest()[:8]}",
        "type": "IMAGE",
        "imageAsset": {"data": base64.b64encode(data).decode()},
    }
    return name, [{"assetOperation": {"create": create}}]


def change_ad_asset(
    ad_id: str, kind: str, action: str, source: str, apply: bool, cid: str | None = None
) -> Any:
    if kind not in ("video", "image") or action not in ("add", "remove"):
        raise Refused("kind 是 video/image，action 是 add/remove")
    cid, ad_id = customer_id(cid), _digits(ad_id, "ad_id")
    field, camel = ("youtube_videos", "youtubeVideos") if kind == "video" else ("images", "images")
    rows = _rows(_ad_query(ad_id), cid)
    if not rows:
        raise Refused(f"找不到广告 {ad_id}")
    current = [item["asset"] for item in rows[0]["adGroupAd"]["ad"].get("appAd", {}).get(camel, [])]
    make = _video_asset if kind == "video" else _image_asset
    asset, pre = make(cid, source, -1)
    if action == "add":
        if asset in current or len(current) >= ASSET_LIMIT:
            raise Refused(f"广告里已经有这个素材，或已到 {ASSET_LIMIT} 个上限")
        updated = [*current, asset]
    else:
        if asset not in current:
            raise Refused("这个广告里没有该素材")
        updated = [a for a in current if a != asset]
        pre = []
    return _set_ad_field(cid, ad_id, field, [{"asset": a} for a in updated], apply, pre)


def _location_query(campaign_id: str) -> str:
    return (
        "SELECT campaign.id, campaign_criterion.criterion_id, campaign_criterion.negative"
        f" FROM campaign_criterion WHERE campaign.id = {campaign_id}"
        " AND campaign_criterion.type = 'LOCATION'"
    )


def change_location(campaign_id: str, action: str, geo_id: str, apply: bool, cid: str | None = None) -> Any:
    cid, campaign_id = customer_id(cid), _digits(campaign_id, "campaign_id")
    geo_id = _digits(geo_id, "geo_target_id")
    if action == "add":
        operation = {
            "create": {
                "campaign": _rn(cid, "campaigns", campaign_id),
                "location": {"geoTargetConstant": f"geoTargetConstants/{geo_id}"},
            }
        }
    elif action == "remove":
        targeted = {
            str(row["campaignCriterion"]["criterionId"])
            for row in _rows(_location_query(campaign_id), cid)
            if not row["campaignCriterion"].get("negative")
        }
        if targeted == {geo_id}:
            raise Refused("拒绝：这是最后一个投放地区，删掉后会变成不限地区投放")
        operation = {"remove": _rn(cid, "campaignCriteria", campaign_id, geo_id)}
    else:
        raise Refused("action 只能是 add 或 remove")
    return _mutate(
        cid,
        [{"campaignCriterionOperation": operation}],
        what=f"campaign {campaign_id} location {action} {geo_id}",
        apply=apply,
        readback=_location_query(campaign_id),
    )


def build_app_campaign(
    cid: str,
    *,
    name: str,
    app_id: str,
    daily_budget: float,
    geo_target_ids: list[str],
    language_ids: list[str],
    headlines: list[str],
    descriptions: list[str],
    target_cpi: float | None,
    asset_names: dict[str, list[str]],
    stamp: int,
) -> list[dict[str, Any]]:
    campaign: dict[str, Any] = {
        "resourceName": _rn(cid, "campaigns", -2),
        "name": name,
        "campaignBudget": _rn(cid, "campaignBudgets", -1),
        "status": "PAUSED",
        "advertisingChannelType": "MULTI_CHANNEL",
        "advertisingChannelSubType": "APP_CAMPAIGN",
        "appCampaignSetting": {"appId": app_id, "appStore": "GOOGLE_APP_STORE"},
        "geoTargetTypeSetting": {"positiveGeoTargetType": "PRESENCE"},
        "containsEuPoliticalAdvertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
    }
    if target_cpi:
        campaign["appCampaignSetting"]["biddingStrategyGoalType"] = "OPTIMIZE_INSTALLS_TARGET_INSTALL_COST"
        campaign["targetCpa"] = {"targetCpaMicros": str(round(target_cpi * MICROS))}
    else:
        campaign["appCampaignSetting"]["biddingStrategyGoalType"] = (
            "OPTIMIZE_INSTALLS_WITHOUT_TARGET_INSTALL_COST"
        )
        campaign["maximizeConversions"] = {}
    budget = {
        "resourceName": _rn(cid, "campaignBudgets", -1),
        "name": f"{name} {stamp}",
        "amountMicros": str(round(daily_budget * MICROS)),
        "explicitlyShared": False,
        "deliveryMethod": "STANDARD",
    }
    operations: list[dict[str, Any]] = [
        {"campaignBudgetOperation": {"create": budget}},
        {"campaignOperation": {"create": campaign}},
    ]
    criteria = [{"location": {"geoTargetConstant": f"geoTargetConstants/{g}"}} for g in geo_target_ids]
    criteria += [{"language": {"languageConstant": f"languageConstants/{x}"}} for x in language_ids]
    for criterion in criteria:
        create = {"campaign": _rn(cid, "campaigns", -2), **criterion}
        operations.append({"campaignCriterionOperation": {"create": create}})
    ad_group = {
        "resourceName": _rn(cid, "adGroups", -3),
        "campaign": _rn(cid, "campaigns", -2),
        "name": f"{name} 1",
        "status": "ENABLED",
    }
    operations.append({"adGroupOperation": {"create": ad_group}})
    app_ad: dict[str, Any] = {
        "headlines": [{"text": v} for v in headlines],
        "descriptions": [{"text": v} for v in descriptions],
    }
    for camel, names in asset_names.items():
        if names:
            app_ad[camel] = [{"asset": n} for n in names]
    ad = {"adGroup": _rn(cid, "adGroups", -3), "status": "ENABLED", "ad": {"appAd": app_ad}}
    operations.append({"adGroupAdOperation": {"create": ad}})
    return operations


def create_app_campaign(
    name: str,
    app_id: str,
    daily_budget: float,
    geo_target_ids: list[str],
    language_ids: list[str],
    headlines: list[str],
    descriptions: list[str],
    apply: bool,
    target_cpi: float | None = None,
    youtube_video_ids: list[str] | None = None,
    images: list[str] | None = None,
    cid: str | None = None,
) -> Any:
    check_texts("headlines", headlines)
    check_texts("descriptions", descriptions)
    if daily_budget <= 0 or daily_budget * MICROS > budget_cap():
        raise Refused("每日预算必须大于 0 且不超过上限")
    if not geo_target_ids or not language_ids:
        raise Refused("至少要一个地区和一种语言")
    geos = [_digits(g, "geo_target_id") for g in geo_target_ids]
    languages = [_digits(x, "language_id") for x in language_ids]
    videos, pictures = youtube_video_ids or [], images or []
    if len(videos) > ASSET_LIMIT or len(pictures) > ASSET_LIMIT:
        raise Refused(f"视频和图片各最多 {ASSET_LIMIT} 个")
    cid = customer_id(cid)
    pre: list[dict[str, Any]] = []
    asset_names: dict[str, list[str]] = {"youtubeVideos": [], "images": []}
    temp_id = -10
    for camel, make, sources in (("youtubeVideos", _video_asset, videos), ("images", _image_asset, pictures)):
        for source in sources:
            asset, operations = make(cid, source, temp_id)
            temp_id -= 1
            pre.extend(operations)
            asset_names[camel].append(asset)
    operations = build_app_campaign(
        cid,
        name=name,
        app_id=app_id,
        daily_budget=daily_budget,
        geo_target_ids=geos,
        language_ids=languages,
        headlines=headlines,
        descriptions=descriptions,
        target_cpi=target_cpi,
        asset_names=asset_names,
        stamp=int(time.time()),
    )
    # 素材要排在引用它们的广告之前。
    return _mutate(
        cid,
        [*pre, *operations],
        what=f"create app campaign '{name}' (paused), {daily_budget:g}/day, geo {geos}",
        apply=apply,
        readback=None,
    )


def remove_campaign(campaign_id: str, apply: bool, cid: str | None = None) -> Any:
    cid, campaign_id = customer_id(cid), _digits(campaign_id, "campaign_id")
    _campaign(cid, campaign_id)
    spend = _rows(f"SELECT metrics.cost_micros FROM campaign WHERE campaign.id = {campaign_id}", cid)
    if any(int(row.get("metrics", {}).get("costMicros", 0)) > 0 for row in spend):
        raise Refused("拒绝：这个系列花过钱，本服务不删除")
    return _mutate(
        cid,
        [{"campaignOperation": {"remove": _rn(cid, "campaigns", campaign_id)}}],
        what=f"remove campaign {campaign_id}",
        apply=apply,
        readback=f"SELECT campaign.id, campaign.name, campaign.status FROM campaign WHERE campaign.id = {campaign_id}",
    )
