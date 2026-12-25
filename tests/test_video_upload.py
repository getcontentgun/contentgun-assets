import asyncio
import json
import logging
import re
import shutil
import tempfile
from urllib.parse import urlsplit

import pytest
from starlette.requests import Request

import login_pages
from app import files as files_module
from app.routers import uploads
from app.upload_page import TEXTS, language_of
from tests.conftest import (
    ACME,
    FILES_URL,
    KEEP_KEY,
    SQUARE_SVG,
    STUDIO,
    bearer,
    tenant_auth,
)
from tests.videos import video

HOUR = 3600
DAY = 24 * HOUR
GERMAN = {"Accept-Language": "de-DE,de;q=0.9,en;q=0.8"}
LINK = re.compile(rf"{FILES_URL}/o/{ACME}/[A-Za-z0-9_-]{{32}}/video_[0-9a-f]{{8}}\.mp4")


@pytest.fixture(autouse=True)
def temporary(tmp_path, monkeypatch):
    """The folder uploads go through, which every request has to leave empty."""
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    yield folder
    assert list(folder.iterdir()) == []


@pytest.fixture
def later(monkeypatch):
    def wait(seconds: int) -> None:
        moment = files_module.now() + seconds
        monkeypatch.setattr(files_module, "now", lambda: moment)

    return wait


async def new_ticket(client, tenant: str = ACME) -> tuple[str, str]:
    """The path of a new upload URL and the URL of the later video."""
    response = await client.post("/v1/uploads", headers=tenant_auth(tenant), json={"kind": "video"})
    assert response.status_code == 200, response.text
    return urlsplit(response.json()["upload_url"]).path, response.json()["url"]


def error_of(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


async def test_the_url_of_the_video_comes_with_the_upload_url(storage_client):
    response = await storage_client.post(
        "/v1/uploads", headers=tenant_auth(ACME), json={"kind": "video"}
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"ok", "upload_url", "url", "expires_at", "max_bytes"}
    assert body["upload_url"].startswith(f"{FILES_URL}/u/{ACME}.vd_")
    assert LINK.fullmatch(body["url"])
    assert body["max_bytes"] == 300_000_000


@pytest.mark.parametrize("payload", [None, {}, {"kind": None}], ids=["no body", "empty", "null"])
async def test_without_a_kind_an_upload_is_an_image_or_an_icon(storage_client, payload):
    extra = {} if payload is None else {"json": payload}
    response = await storage_client.post("/v1/uploads", headers=tenant_auth(ACME), **extra)
    assert response.status_code == 200
    assert set(response.json()) == {"ok", "upload_id", "upload_url", "expires_at", "max_bytes"}


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"kind": "audio"}, "kind: Input should be 'video'."),
        ({"kind": "video", "seconds": 3}, "seconds: Extra inputs are not permitted."),
    ],
    ids=["unknown kind", "unknown key"],
)
async def test_the_body_of_the_request_is_checked(storage_client, payload, message):
    response = await storage_client.post("/v1/uploads", headers=tenant_auth(ACME), json=payload)
    assert error_of(response) == (400, message)


async def test_a_video_arrives_with_a_plain_put(storage_client, later):
    path, url = await new_ticket(storage_client)
    assert (await storage_client.get(urlsplit(url).path)).status_code == 404

    response = await storage_client.put(path, content=video())
    assert response.status_code == 201, response.text
    body = response.json()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", body.pop("expires_at"))
    assert body == {
        "ok": True,
        "kind": "video",
        "url": url,
        "content_type": "video/mp4",
        "bytes": len(video()),
        "video": {"seconds": 42.5, "width": 1080, "height": 1920},
    }
    served = await storage_client.get(urlsplit(url).path)
    assert (served.status_code, served.content) == (200, video())
    assert served.headers["content-type"] == "video/mp4"

    later(DAY)
    assert (await storage_client.get(urlsplit(url).path)).status_code == 404


async def test_a_video_is_stored_with_its_header_in_front(storage_client):
    path, url = await new_ticket(storage_client)
    response = await storage_client.put(path, content=video(header_first=False))
    assert response.json()["bytes"] == len(video())
    assert (await storage_client.get(urlsplit(url).path)).content == video()


async def test_a_large_video_is_written_in_batches(storage_client, monkeypatch):
    monkeypatch.setattr(uploads, "BATCH_BYTES", 100)
    path, url = await new_ticket(storage_client)

    async def pieces():
        for start in range(0, len(video()), 70):
            yield video()[start : start + 70]

    assert (await storage_client.put(path, content=pieces())).status_code == 201
    assert (await storage_client.get(urlsplit(url).path)).content == video()


async def test_an_upload_url_takes_one_video(storage_client):
    path, url = await new_ticket(storage_client)
    assert (await storage_client.put(path, content=video())).status_code == 201
    status, message = error_of(await storage_client.put(path, content=video(seconds=10)))
    assert (status, message.startswith("The upload URL has been used already.")) == (409, True)
    assert (await storage_client.get(urlsplit(url).path)).content == video()


async def test_two_uploads_at_once_leave_one_video(storage_client, storage):
    path, _ = await new_ticket(storage_client)
    answers = await asyncio.gather(
        *(storage_client.put(path, content=video(seconds=length)) for length in (10, 20))
    )
    assert 201 in {answer.status_code for answer in answers}
    assert {answer.status_code for answer in answers} <= {201, 409}
    assert len(storage.objects) == 1


async def test_a_refused_video_says_why_and_leaves_the_url_usable(storage_client, storage):
    path, _ = await new_ticket(storage_client)
    short = video(seconds=2)
    assert error_of(await storage_client.put(path, content=short)) == (
        400,
        "The video is too short: 2 s. It takes at least 3 seconds.",
    )
    assert error_of(await storage_client.put(path, content=short, headers=GERMAN)) == (
        400,
        "Das Video ist zu kurz: 2 s. Es müssen mindestens 3 Sekunden sein.",
    )
    assert error_of(await storage_client.put(path, content=SQUARE_SVG.encode())) == (
        400,
        "The file is no MP4 or MOV, or it is damaged.",
    )
    assert error_of(await storage_client.put(path)) == (400, "The file is empty.")
    assert storage.objects == {}
    assert (await storage_client.put(path, content=video())).status_code == 201


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
async def test_a_video_over_the_limit_is_refused(storage_client, storage, monkeypatch, declared):
    monkeypatch.setattr(uploads, "MAX_BYTES", 500)
    path, _ = await new_ticket(storage_client)

    async def pieces():
        for _ in range(3):
            yield bytes(200)

    content = bytes(600) if declared else pieces()
    status, message = error_of(await storage_client.put(path, content=content))
    assert (status, message) == (413, TEXTS["en"]["refused"]["too_large"])
    assert storage.objects == {}


async def test_what_is_refused_anyway_is_not_read_first(storage_client):
    path, _ = await new_ticket(storage_client)
    read = []

    async def pieces():
        read.append(True)
        yield video()

    size = {"Content-Length": "300000001"}
    large = await storage_client.put(path, content=pieces(), headers=size)
    assert (await storage_client.put(path, content=video())).status_code == 201
    second = await storage_client.put(path, content=pieces())
    assert (large.status_code, second.status_code, read) == (413, 409, [])


async def test_no_video_fills_the_disk(storage_client, storage, monkeypatch, caplog):
    usage = shutil.disk_usage("/")._replace(free=uploads.MIN_FREE_BYTES - 1)
    monkeypatch.setattr(uploads.shutil, "disk_usage", lambda path: usage)
    path, _ = await new_ticket(storage_client)
    response = await storage_client.put(path, content=video())
    assert error_of(response) == (503, "Service unavailable.")
    assert storage.objects == {}
    assert "less than 2000000000 bytes free on the disk" in caplog.text


async def broken_off(app, path: str) -> tuple[int, dict]:
    """The answer to a request whose client goes away after the first piece of the body."""
    received = iter(
        [
            {"type": "http.request", "body": video()[:100], "more_body": True},
            {"type": "http.disconnect"},
        ]
    )
    sent = []

    async def receive():
        return next(received)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "PUT",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 1),
        "server": ("files.test", 80),
    }
    await app(scope, receive, send)
    return sent[0]["status"], json.loads(sent[1]["body"])


async def test_an_upload_that_breaks_off_is_no_server_error(
    storage_app, storage_client, storage, caplog
):
    path, _ = await new_ticket(storage_client)
    image = (await storage_client.post("/v1/uploads", headers=tenant_auth(ACME))).json()
    for broken in (path, urlsplit(image["upload_url"]).path):
        status, body = await broken_off(storage_app, broken)
        assert (status, body) == (400, {"ok": False, "error": "The upload broke off."})
    assert storage.objects == {}
    assert "Unhandled error" not in caplog.text
    assert (await storage_client.put(path, content=video())).status_code == 201


async def test_an_upload_url_of_a_video_expires_after_an_hour(storage_client, storage, later):
    path, _ = await new_ticket(storage_client)
    later(HOUR)
    status, message = error_of(await storage_client.put(path, content=video()))
    assert (status, message.startswith("The upload URL has expired.")) == (403, True)
    assert storage.objects == {}


async def test_an_upload_url_of_a_video_is_bound_to_its_tenant(storage_client, storage_app):
    path, _ = await new_ticket(storage_client)
    ghost = urlsplit(storage_app.state.files.new_video_upload("ghost").upload_url).path
    for wrong in (path.replace(f"/u/{ACME}.", f"/u/{STUDIO}."), ghost, f"{path}x"):
        response = await storage_client.put(wrong, content=video())
        assert error_of(response) == (403, "The upload URL is not valid.")


async def test_an_unreachable_storage_is_a_503(storage_client, storage):
    path, _ = await new_ticket(storage_client)
    storage.failing = True
    response = await storage_client.put(path, content=video())
    assert error_of(response) == (503, "The file storage is not available, retry later.")


async def test_a_kept_video_says_how_long_and_how_large_it_is(storage_client, later):
    path, url = await new_ticket(storage_client)
    now = int(files_module.now())

    async def keep(days: int):
        return await storage_client.post(
            "/v1/files/keep",
            headers=bearer(KEEP_KEY) | {"X-Contentgun-Tenant": ACME},
            json={"url": url, "until": now + days * DAY},
        )

    assert error_of(await keep(10)) == (
        404,
        "The video has not been uploaded yet or has expired. A video is available for 24 hours "
        "after its upload.",
    )
    await storage_client.put(path, content=video())
    kept = url.replace("/o/", "/p/")
    shape = {"seconds": 42.5, "width": 1080, "height": 1920}
    for days, until in ((10, 10), (5, 10), (11, 11)):
        assert (await keep(days)).json() == {
            "ok": True,
            "url": kept,
            "expires_at": now + until * DAY,
            "video": shape,
        }
    later(2 * DAY)
    assert (await keep(30)).json()["video"] == shape
    assert (await keep(31)).json()["video"] == shape
    served = await storage_client.get(urlsplit(kept).path)
    assert (served.status_code, served.content) == (200, video())


async def page_of(client, path: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    response = await client.get(path, headers=headers or {})
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    return response.status_code, response.text


def shows(html: str, state: str, language: str = "en") -> bool:
    return f"<h1>{TEXTS[language][state][0]}</h1>" in html


@pytest.mark.parametrize(
    ("accepted", "language"),
    [
        ("", "en"),
        ("*", "en"),
        ("fr", "en"),
        ("de-AT", "de"),
        ("fr, DE;q=0.4, en;q=0.2", "de"),
        ("de;q=0.5, en-US;q=0.8", "en"),
        ("en, de", "en"),
        ("de;q=0, en;q=0", "en"),
        ("de;q=much, en;q=0.1", "en"),
        ("de; level=1; q=0.3", "de"),
    ],
)
def test_the_page_and_the_sign_in_choose_the_same_language(accepted, language):
    request = Request({"type": "http", "headers": [(b"accept-language", accepted.encode())]})
    assert language_of(accepted) == login_pages.language_of(request) == language


async def test_the_page_takes_the_video_in_the_language_of_the_browser(storage_client):
    path, _ = await new_ticket(storage_client)
    status, html = await page_of(storage_client, path)
    assert (status, shows(html, "form")) == (200, True)
    assert '<html lang="en">' in html
    status, html = await page_of(storage_client, path, GERMAN)
    assert (status, shows(html, "form", "de")) == (200, True)
    assert '<html lang="de">' in html
    assert "file.size > 300000000" in html
    assert '<input id="file" type="file"' in html


async def test_the_page_shows_a_video_that_is_there_also_after_its_url_expired(
    storage_client, later
):
    path, url = await new_ticket(storage_client)
    await storage_client.put(path, content=video())
    for wait in (0, 2 * HOUR):
        later(wait)
        status, html = await page_of(storage_client, path, GERMAN)
        assert (status, shows(html, "done", "de")) == (200, True)
        assert "42,5 s, 1080 × 1920 Pixel." in html
        assert f'<a href="{url}">' in html
        assert "<form" not in html and "<script" not in html
    later(DAY)
    status, html = await page_of(storage_client, path)
    assert (status, shows(html, "expired")) == (403, True)


async def test_the_page_says_when_a_link_does_not_work(storage_client, storage, later):
    path, _ = await new_ticket(storage_client)
    status, html = await page_of(storage_client, f"{path}x")
    assert (status, shows(html, "invalid")) == (403, True)
    storage.failing = True
    status, html = await page_of(storage_client, path)
    assert (status, shows(html, "unavailable")) == (503, True)
    storage.failing = False
    later(HOUR)
    status, html = await page_of(storage_client, path)
    assert (status, shows(html, "expired")) == (403, True)
    assert "<form" not in html


async def test_an_image_has_no_page(storage_client):
    ticket = (await storage_client.post("/v1/uploads", headers=tenant_auth(ACME))).json()
    response = await storage_client.get(urlsplit(ticket["upload_url"]).path)
    assert error_of(response) == (405, "Method not allowed.")
    assert response.headers["allow"] == "PUT"


async def test_the_page_needs_storage(client):
    assert (await client.get("/u/anything")).status_code == 501


async def test_the_page_runs_its_own_script_and_nothing_else(storage_client):
    path, _ = await new_ticket(storage_client)
    first, second = [await storage_client.get(path) for _ in range(2)]
    policy = first.headers["content-security-policy"]
    nonce = re.search(r"script-src 'nonce-([^']+)'", policy)[1]
    assert policy.startswith("default-src 'none';")
    assert f"style-src 'nonce-{nonce}'" in policy
    assert re.findall(r"<(?:script|style)[^>]*>", first.text) == [
        f'<style nonce="{nonce}">',
        f'<script nonce="{nonce}">',
    ]
    assert nonce not in second.text
    assert first.headers["cache-control"] == "no-store"
    assert first.headers["referrer-policy"] == "no-referrer"
    assert first.headers["x-frame-options"] == "DENY"
    assert first.headers["x-robots-tag"] == "noindex"


async def test_a_video_leaves_no_url_in_the_log(storage_client, caplog):
    caplog.set_level(logging.DEBUG)
    path, url = await new_ticket(storage_client)
    await storage_client.get(path)
    await storage_client.put(path, content=video(seconds=1))
    await storage_client.put(path, content=video())
    await storage_client.put(path, content=video())
    await storage_client.get(path)
    await storage_client.get(urlsplit(url).path, headers={"Range": "bytes=0-1"})
    lines = [entry.getMessage() for entry in caplog.records]
    size = len(video())
    for line in (
        f"Upload URL issued tenant={ACME} kind=video",
        f"Video refused tenant={ACME} reason=too_short",
        f"Upload received tenant={ACME} kind=video seconds=42.5 size=1080x1920 bytes={size}",
    ):
        assert line in lines
    token, name = url.split("/")[-2:]
    for line in lines:
        for secret in (token, name, "/u/", "/o/", "vd_"):
            assert secret not in line, line


SIZE = len(video())


@pytest.mark.parametrize(
    ("asked", "first", "last"),
    [
        ("bytes=0-1", 0, 1),
        ("bytes=0-", 0, SIZE - 1),
        ("bytes=100-199", 100, 199),
        ("bytes=100-999999", 100, SIZE - 1),
        ("bytes=-10", SIZE - 10, SIZE - 1),
        ("bytes=-999999", 0, SIZE - 1),
        (f"bytes={SIZE - 1}-{SIZE - 1}", SIZE - 1, SIZE - 1),
    ],
)
async def test_a_player_may_ask_for_a_part(storage_client, asked, first, last):
    path, url = await new_ticket(storage_client)
    await storage_client.put(path, content=video())
    response = await storage_client.get(urlsplit(url).path, headers={"Range": asked})
    assert response.status_code == 206
    assert response.content == video()[first : last + 1]
    assert response.headers["content-range"] == f"bytes {first}-{last}/{SIZE}"
    assert response.headers["content-length"] == str(last - first + 1)
    assert response.headers["content-type"] == "video/mp4"


@pytest.mark.parametrize(
    "asked",
    ["bytes=", "bytes=-", "bytes=9-3", "bytes=0-1,5-6", "bytes=a-b", "lines=0-1", "bytes=1" * 20],
)
async def test_anything_but_one_range_gets_the_whole_file(storage_client, asked):
    path, url = await new_ticket(storage_client)
    await storage_client.put(path, content=video())
    response = await storage_client.get(urlsplit(url).path, headers={"Range": asked})
    assert (response.status_code, response.content) == (200, video())
    assert response.headers["accept-ranges"] == "bytes"
    assert "content-range" not in response.headers


async def test_a_range_behind_the_end_is_refused(storage_client):
    path, url = await new_ticket(storage_client)
    await storage_client.put(path, content=video())
    for asked in (f"bytes={SIZE}-", f"bytes={SIZE}-{SIZE + 5}", "bytes=-0"):
        response = await storage_client.get(urlsplit(url).path, headers={"Range": asked})
        assert error_of(response) == (416, "The range lies outside the file.")
        assert response.headers["content-range"] == f"bytes */{SIZE}"
    head = await storage_client.head(urlsplit(url).path, headers={"Range": "bytes=0-1"})
    assert (head.status_code, head.headers["content-length"]) == (200, str(SIZE))
