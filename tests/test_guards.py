"""只测防误操作的限制和响应换算，不连网络。"""

import zipfile

import pytest

from google_mcp import admob, ads, api, config, play
from google_mcp.errors import Refused


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_MCP_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(
        '{"admob": {"publisher_id": "pub-1"}, "ads": {"customer_id": "123-456-7890", "daily_budget_cap": 60}}'
    )
    return tmp_path


class Fake:
    """记录发出的请求和上传。"""

    def __init__(self, releases=()):
        self.calls, self.uploads, self.releases = [], [], list(releases)

    def request(self, method, url, *, json=None, params=None, headers=None):
        self.calls.append((method, url, params, json))
        if url.endswith("/edits"):
            return {"id": "e1"}
        if "/tracks/" in url:
            return {"releases": self.releases} if method == "GET" else json
        if url.endswith("/apps"):
            return {"apps": [{"appId": "app"}]}
        return {}

    def upload(self, method, url, path, content_type, params=None):
        self.uploads.append(url)
        return {"versionCode": 7}

    def commits(self):
        return [c for c in self.calls if c[1].endswith(":commit")]


@pytest.fixture
def fake(monkeypatch):
    instance = Fake(releases=[{"status": "completed", "versionCodes": ["6"]}])
    monkeypatch.setattr(api, "request", instance.request)
    monkeypatch.setattr(api, "upload", instance.upload)
    return instance


@pytest.fixture
def bundle(tmp_path):
    path = tmp_path / "app.aab"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("x", "y")
    return str(path)


def test_release_preview_uploads_and_commits_nothing(fake, bundle):
    result = play.release("a.b", "production", "completed", apply=False, aab=bundle)
    assert result["applied"] is False
    assert fake.uploads == [] and fake.commits() == []
    assert fake.calls[-1][0] == "DELETE"  # 临时 edit 删掉


def test_release_does_not_cancel_review_by_default(fake, bundle, isolated_home):
    play.release("a.b", "production", "completed", apply=True, aab=bundle)
    assert fake.commits()[0][2] == {"changesInReviewBehavior": "ERROR_IF_IN_REVIEW"}
    assert "release a.b" in (isolated_home / "changes.jsonl").read_text()


def test_staged_rollout_keeps_full_release(fake):
    play.release("a.b", "production", "inProgress", apply=True, version_codes=["7"], user_fraction=0.1)
    body = next(c[3] for c in fake.calls if c[0] == "PUT")
    assert [r["versionCodes"] for r in body["releases"]] == [["7"], ["6"]]


@pytest.mark.parametrize(
    "arguments",
    [
        {"status": "completed"},
        {"status": "inProgress", "version_codes": ["7"]},
        {"status": "completed", "version_codes": ["7"], "user_fraction": 0.5},
        {"status": "completed", "version_codes": ["7"], "release_notes": {"en-US": "x" * 501}},
    ],
)
def test_bad_release_arguments_send_nothing(fake, arguments):
    with pytest.raises(Refused):
        play.release("a.b", "production", apply=True, **arguments)
    assert fake.calls == []


def test_path_injection_rejected(fake):
    for package, track in (("a.b/../c", "production"), ("a.b", "x/y"), ("a.b", "..")):
        with pytest.raises(Refused):
            play.release(package, track, "completed", apply=True, version_codes=["1"])
    assert fake.calls == []


def test_listing_preview_only_validates(fake):
    assert play.update_listing("a.b", "en-US", apply=False, title="t")["validated"]
    assert fake.commits() == []


def test_ad_unit_preview_creates_nothing(fake, monkeypatch):
    monkeypatch.setattr(api, "paginate", lambda url, key, **k: [{"appId": "app"}] if key == "apps" else [])
    assert admob.create_ad_unit("app", "name", "banner", apply=False)["applied"] is False
    assert not any(c[0] == "POST" for c in fake.calls)


def enabled(campaign, budget, amount):
    return {
        "campaign": {"id": campaign, "campaignBudget": budget},
        "campaignBudget": {"amountMicros": str(amount * ads.MICROS)},
    }


class FakeAds:
    """记录发出的请求；search 返回固定的一个系列。"""

    def __init__(self, status="PAUSED", budget=30, others=40, spend=0):
        self.mutations = []
        self.status, self.budget, self.others, self.spend = status, budget, others, spend

    def __call__(self, method, url, *, json=None, headers=None, params=None):
        if url.endswith(":mutate"):
            self.mutations.append(dict(json))
            return {"mutateOperationResponses": [{"campaignResult": {"resourceName": "x"}}]}
        query = json["query"]
        if "campaign.status = 'ENABLED'" in query:
            return {"results": [enabled("2", "b/2", self.others)]}
        if "metrics.cost_micros" in query:
            return {"results": [{"metrics": {"costMicros": str(self.spend)}}]}
        return {
            "results": [
                {
                    "campaign": {"id": "1", "status": self.status, "campaignBudget": "b/1"},
                    "campaignBudget": {"amountMicros": str(self.budget * ads.MICROS)},
                }
            ]
        }


def test_preview_only_validates(monkeypatch, isolated_home):
    fake = FakeAds()
    monkeypatch.setattr(api, "request", fake)
    result = ads.rename_campaign("1", "new", apply=False)
    assert result["applied"] is False
    assert [m["validateOnly"] for m in fake.mutations] == [True]
    assert not (isolated_home / "changes.jsonl").exists()


def test_apply_validates_first_then_logs(monkeypatch, isolated_home):
    fake = FakeAds()
    monkeypatch.setattr(api, "request", fake)
    assert ads.rename_campaign("1", "new", apply=True)["applied"] is True
    assert [m["validateOnly"] for m in fake.mutations] == [True, False]
    assert "campaign 1 name" in (isolated_home / "changes.jsonl").read_text()


def test_enable_over_cap_is_refused(monkeypatch):
    fake = FakeAds(budget=30, others=40)
    monkeypatch.setattr(api, "request", fake)
    with pytest.raises(Refused):
        ads.set_campaign_status("1", "ENABLED", apply=True)
    assert fake.mutations == []


def test_raising_budget_over_cap_is_refused_but_lowering_is_not(monkeypatch):
    fake = FakeAds(status="ENABLED", budget=30, others=40)
    monkeypatch.setattr(api, "request", fake)
    with pytest.raises(Refused):
        ads.set_budget("1", 31, apply=True)
    assert ads.set_budget("1", 25, apply=False)["validated"]


def test_missing_cap_blocks_spending(isolated_home):
    (isolated_home / "config.json").write_text("{}")
    with pytest.raises(Refused):
        ads.budget_cap()


def test_shared_budget_counted_once():
    rows = [enabled("1", "b/s", 30), enabled("2", "b/s", 30)]
    ads.check_cap(rows, "b/s", 30 * ads.MICROS, 60 * ads.MICROS)


def test_campaign_with_spend_cannot_be_removed(monkeypatch):
    fake = FakeAds(spend=1)
    monkeypatch.setattr(api, "request", fake)
    with pytest.raises(Refused):
        ads.remove_campaign("1", apply=True)
    assert fake.mutations == []


def test_last_location_cannot_be_removed(monkeypatch):
    rows = {"results": [{"campaignCriterion": {"criterionId": "2484", "negative": False}}]}
    monkeypatch.setattr(api, "request", lambda *a, **k: rows)
    with pytest.raises(Refused):
        ads.change_location("1", "remove", "2484", apply=True)


def test_new_campaign_is_paused():
    operations = ads.build_app_campaign(
        "1", name="n", app_id="a.b", daily_budget=10, geo_target_ids=["2484"], language_ids=["1003"],
        headlines=["h", "i"], descriptions=["d"], target_cpi=None, asset_names={"images": []}, stamp=0,
    )  # fmt: skip
    campaign = next(o["campaignOperation"]["create"] for o in operations if "campaignOperation" in o)
    assert campaign["status"] == "PAUSED"


def test_ids_reject_query_injection():
    with pytest.raises(Refused):
        ads.set_ad_group_status("1 OR 1=1", "PAUSED", apply=False)


def test_text_limit_counts_wide_characters_twice():
    ads.check_texts("headlines", ["中" * 15, "b"])
    with pytest.raises(Refused):
        ads.check_texts("headlines", ["中" * 16, "b"])
    with pytest.raises(Refused):
        ads.check_texts("headlines", ["only one"])


def test_admob_micros_converted():
    rows = admob.flatten(
        [{"header": {}}, {"row": {"metricValues": {"ESTIMATED_EARNINGS": {"microsValue": "1500000"}}}}]
    )
    assert rows == [{"ESTIMATED_EARNINGS": 1.5}]


def test_credentials_written_private(isolated_home):
    path = isolated_home / "sub" / "secret.json"
    config.write_private(path, {"a": 1})
    assert path.stat().st_mode & 0o777 == 0o600
