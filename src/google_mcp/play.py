"""Google Play：查发布轨道、评论和 Vitals，传包发版，改商店文案和图片。

所有改动在一个 edit 里完成，最后 commit。默认遇到“正在审核中”就报错，不打断审核。
"""

from __future__ import annotations

import contextlib
import datetime
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import api, changes
from .errors import Refused

BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"
UPLOAD = "https://androidpublisher.googleapis.com/upload/androidpublisher/v3/applications"
REPORTING = "https://playdeveloperreporting.googleapis.com/v1beta1/apps"
VITALS = ("crashRate", "anrRate", "slowStartRate", "slowRenderingRate")
TRACK_STATUS = ("draft", "inProgress", "halted", "completed")
LISTING_LIMITS = {"title": 30, "shortDescription": 80, "fullDescription": 4000}
IMAGE_TYPES = (
    "phoneScreenshots",
    "sevenInchScreenshots",
    "tenInchScreenshots",
    "tvScreenshots",
    "wearScreenshots",
    "icon",
    "featureGraphic",
    "tvBanner",
)
NOTES_LIMIT = 500
REPLY_LIMIT = 350


def _package(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", name):
        raise Refused(f"包名格式不对：{name!r}")
    return name


def _segment(value: str, what: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_:.-]+", value) or value in (".", ".."):
        raise Refused(f"{what} 格式不对：{value!r}")
    return value


@contextlib.contextmanager
def _edit(package: str) -> Iterator[str]:
    """开一个 edit；没提交就删掉。"""
    edit_id = api.request("POST", f"{BASE}/{package}/edits", json={})["id"]
    try:
        yield edit_id
    finally:
        # commit 成功后 edit 已不存在，删除失败不影响结果。
        with contextlib.suppress(api.ApiError):
            api.request("DELETE", f"{BASE}/{package}/edits/{edit_id}")


def _commit(package: str, edit_id: str, what: str, cancel_in_review: bool, send_for_review: bool) -> None:
    root = f"{BASE}/{package}/edits/{edit_id}"
    api.request("POST", f"{root}:validate")
    params = {
        "changesInReviewBehavior": "CANCEL_IN_REVIEW_AND_SUBMIT" if cancel_in_review else "ERROR_IF_IN_REVIEW"
    }
    if not send_for_review:
        params["changesNotSentForReview"] = "true"
    try:
        api.request("POST", f"{root}:commit", params=params)
    except api.ApiError as error:
        if error.sent and (error.status is None or error.status >= 500):
            changes.record("play", what, package=package, outcome="unknown")
            raise api.ApiError(f"{error}\n结果未知：先到 Play 后台或用 play_overview 确认。") from None
        raise


def overview(package_name: str) -> dict[str, Any]:
    package = _package(package_name)
    with _edit(package) as edit_id:
        root = f"{BASE}/{package}/edits/{edit_id}"
        tracks = api.request("GET", f"{root}/tracks").get("tracks", [])
        listings = api.request("GET", f"{root}/listings").get("listings", [])
    return {"tracks": tracks, "listings": listings}


def reviews(package_name: str, limit: int = 50) -> list[Any]:
    package = _package(package_name)
    params = {"maxResults": max(1, min(limit, 100))}
    return api.request("GET", f"{BASE}/{package}/reviews", params=params).get("reviews", [])


def _date(value: str) -> dict[str, Any]:
    try:
        day = datetime.date.fromisoformat(value)
    except ValueError:
        raise Refused(f"日期格式是 YYYY-MM-DD：{value!r}") from None
    # 按天汇总只支持这个时区。
    return {"year": day.year, "month": day.month, "day": day.day, "timeZone": {"id": "America/Los_Angeles"}}


def vitals(
    package_name: str,
    metric_set: str,
    start_date: str,
    end_date: str,
    metrics: list[str],
    dimensions: list[str] | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    package = _package(package_name)
    if metric_set not in VITALS:
        raise Refused(f"metric_set 只能是 {VITALS}")
    body = {
        "timelineSpec": {
            "aggregationPeriod": "DAILY",
            "startTime": _date(start_date),
            "endTime": _date(end_date),
        },
        "metrics": metrics,
        "dimensions": dimensions or [],
        "pageSize": max(1, min(limit, 5000)),
    }
    url = f"{REPORTING}/{package}/{metric_set}MetricSet:query"
    return api.request("POST", url, json=body)


def reply_review(package_name: str, review_id: str, text: str, apply: bool) -> dict[str, Any]:
    package, review_id = _package(package_name), _segment(review_id, "review_id")
    if not text.strip() or len(text) > REPLY_LIMIT:
        raise Refused(f"回复 1–{REPLY_LIMIT} 个字符")
    what = f"reply review {review_id}: {text}"
    current = api.request("GET", f"{BASE}/{package}/reviews/{review_id}")
    if not apply:
        return {"applied": False, "change": what, "review": current}
    result = api.request("POST", f"{BASE}/{package}/reviews/{review_id}:reply", json={"replyText": text})
    changes.record("play", what, package=package)
    return {"applied": True, "result": result}


def merge_releases(existing: list[dict[str, Any]], release: dict[str, Any]) -> list[dict[str, Any]]:
    """tracks.update 会整个替换轨道。新版本不是全量时，要保留正在全量发布的版本。"""
    if release["status"] == "completed":
        return [release]
    return [release, *[r for r in existing if r.get("status") == "completed"]]


def release(
    package_name: str,
    track: str,
    status: str,
    apply: bool,
    aab: str | None = None,
    version_codes: list[str] | None = None,
    release_notes: dict[str, str] | None = None,
    release_name: str | None = None,
    user_fraction: float | None = None,
    cancel_in_review: bool = False,
    send_for_review: bool = True,
) -> dict[str, Any]:
    package, track = _package(package_name), _segment(track, "track")
    if status not in TRACK_STATUS:
        raise Refused(f"status 只能是 {TRACK_STATUS}")
    if bool(aab) == bool(version_codes):
        raise Refused("aab 和 version_codes 给一个：传新包，或发布已经上传过的版本号")
    if (status in ("inProgress", "halted")) != (user_fraction is not None):
        raise Refused("inProgress/halted 要给 user_fraction，其它状态不能给")
    if user_fraction is not None and not 0 < user_fraction < 1:
        raise Refused("user_fraction 在 0 和 1 之间")
    for language, text in (release_notes or {}).items():
        if len(text) > NOTES_LIMIT:
            raise Refused(f"版本说明超过 {NOTES_LIMIT} 字符：{language}")
    path = Path(aab).expanduser() if aab else None
    if path and (path.suffix != ".aab" or not path.is_file() or not zipfile.is_zipfile(path)):
        raise Refused(f"不是有效的 AAB 文件：{aab}")
    what = (
        f"release {package} track={track} status={status} "
        f"{'aab=' + path.name if path else 'versions=' + ','.join(version_codes or [])}"
        f"{' (cancel in-review changes)' if cancel_in_review else ''}"
    )
    with _edit(package) as edit_id:
        root = f"{BASE}/{package}/edits/{edit_id}"
        existing = api.request("GET", f"{root}/tracks/{track}").get("releases", [])
        if not apply:
            return {
                "applied": False,
                "change": what,
                "current_releases": existing,
                "release_notes": release_notes,
                "next_step": "预览没有上传文件。账号主人确认后用 apply=true 执行。",
            }
        codes = version_codes
        if path:
            bundle = api.upload(
                "POST",
                f"{UPLOAD}/{package}/edits/{edit_id}/bundles",
                path,
                "application/octet-stream",
                params={"uploadType": "media"},
            )
            codes = [str(bundle["versionCode"])]
        new: dict[str, Any] = {"status": status, "versionCodes": codes}
        if release_name:
            new["name"] = release_name
        if release_notes:
            new["releaseNotes"] = [{"language": k, "text": v} for k, v in release_notes.items()]
        if user_fraction is not None:
            new["userFraction"] = user_fraction
        body = {"track": track, "releases": merge_releases(existing, new)}
        after = api.request("PUT", f"{root}/tracks/{track}", json=body)
        _commit(package, edit_id, what, cancel_in_review, send_for_review)
    changes.record("play", what, package=package, before=existing, after=after)
    return {"applied": True, "change": what, "track": after}


def update_listing(
    package_name: str,
    language: str,
    apply: bool,
    title: str | None = None,
    short_description: str | None = None,
    full_description: str | None = None,
    cancel_in_review: bool = False,
) -> dict[str, Any]:
    package, language = _package(package_name), _segment(language, "language")
    values = {"title": title, "shortDescription": short_description, "fullDescription": full_description}
    patch = {k: v for k, v in values.items() if v is not None}
    if not patch:
        raise Refused("没有要改的内容")
    for key, value in patch.items():
        if len(value) > LISTING_LIMITS[key]:
            raise Refused(f"{key} 超过 {LISTING_LIMITS[key]} 字符")
    what = f"update listing {package} {language}: {', '.join(patch)}"
    with _edit(package) as edit_id:
        root = f"{BASE}/{package}/edits/{edit_id}"
        try:
            before = api.request("GET", f"{root}/listings/{language}")
        except api.ApiError as e:
            if e.status != 404:
                raise
            before = None
        if before is None:
            # 还没有这种语言：Play 的 listings.update（PUT）没有就建。新建的三样都要给，不留半份
            missing = [k for k, v in values.items() if v is None]
            if missing:
                raise Refused(f"{language} 还没有商店文案，新建要三样都给，缺 {', '.join(missing)}")
            what = f"create listing {package} {language}"
            api.request("PUT", f"{root}/listings/{language}", json={"language": language, **patch})
        else:
            api.request("PATCH", f"{root}/listings/{language}", json=patch)
        if not apply:
            api.request("POST", f"{root}:validate")
            return {"applied": False, "validated": True, "change": what, "current": before, "new": patch}
        _commit(package, edit_id, what, cancel_in_review, True)
    changes.record("play", what, package=package, before=before, after=patch)
    return {"applied": True, "change": what}


def upload_images(
    package_name: str,
    language: str,
    image_type: str,
    files: list[str],
    apply: bool,
    replace: bool = False,
    cancel_in_review: bool = False,
) -> dict[str, Any]:
    package, language = _package(package_name), _segment(language, "language")
    if image_type not in IMAGE_TYPES:
        raise Refused(f"image_type 只能是 {IMAGE_TYPES}")
    paths = [Path(f).expanduser() for f in files]
    for path in paths:
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg") or not path.is_file():
            raise Refused(f"图片不存在或不是 PNG/JPEG：{path}")
    if not paths:
        raise Refused("没有要上传的图片")
    what = f"{'replace' if replace else 'add'} {image_type} {package} {language}: {[p.name for p in paths]}"
    with _edit(package) as edit_id:
        root = f"{BASE}/{package}/edits/{edit_id}"
        before = api.request("GET", f"{root}/listings/{language}/{image_type}").get("images", [])
        if not apply:
            return {"applied": False, "change": what, "current_count": len(before)}
        if replace:
            api.request("DELETE", f"{root}/listings/{language}/{image_type}")
        for path in paths:
            api.upload(
                "POST",
                f"{UPLOAD}/{package}/edits/{edit_id}/listings/{language}/{image_type}",
                path,
                "image/png" if path.suffix.lower() == ".png" else "image/jpeg",
                params={"uploadType": "media"},
            )
        _commit(package, edit_id, what, cancel_in_review, True)
    changes.record("play", what, package=package, before=before)
    return {"applied": True, "change": what}
