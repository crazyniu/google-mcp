"""只测防误操作的限制和响应换算，不连网络。"""

import zipfile

import pytest

from google_mcp import admob, api, config, play
from google_mcp.errors import Refused


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_MCP_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text('{"admob": {"publisher_id": "pub-1"}}')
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


def test_new_language_preview_creates_in_edit_only(fake, monkeypatch):
    real = fake.request

    def request(method, url, **kw):
        if method == "GET" and url.endswith("/listings/en-GB"):
            raise api.ApiError("HTTP 404 NOT_FOUND", 404)
        return real(method, url, **kw)

    monkeypatch.setattr(api, "request", request)
    r = play.update_listing(
        "a.b", "en-GB", apply=False, title="t", short_description="s", full_description="f"
    )
    assert r["validated"] and r["current"] is None and r["change"].startswith("create listing")
    puts = [c for c in fake.calls if c[0] == "PUT" and c[1].endswith("/listings/en-GB")]
    assert puts and puts[0][3] == {
        "language": "en-GB",
        "title": "t",
        "shortDescription": "s",
        "fullDescription": "f",
    }
    assert fake.commits() == []
    with pytest.raises(Refused):
        play.update_listing("a.b", "en-GB", apply=False, title="t")
    assert fake.commits() == []


def test_ad_unit_preview_creates_nothing(fake, monkeypatch):
    monkeypatch.setattr(api, "paginate", lambda url, key, **k: [{"appId": "app"}] if key == "apps" else [])
    assert admob.create_ad_unit("app", "name", "banner", apply=False)["applied"] is False
    assert not any(c[0] == "POST" for c in fake.calls)


def test_admob_micros_converted():
    rows = admob.flatten(
        [{"header": {}}, {"row": {"metricValues": {"ESTIMATED_EARNINGS": {"microsValue": "1500000"}}}}]
    )
    assert rows == [{"ESTIMATED_EARNINGS": 1.5}]


def test_credentials_written_private(isolated_home):
    path = isolated_home / "sub" / "secret.json"
    config.write_private(path, {"a": 1})
    assert path.stat().st_mode & 0o777 == 0o600
