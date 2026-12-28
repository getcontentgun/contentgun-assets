import base64
from io import BytesIO
from urllib.parse import urlsplit

import pytest
from PIL import Image

from app import files as files_module
from app.main import create_app
from tests.conftest import (
    ACME,
    FILES_URL,
    INTERNAL_KEY,
    KEEP_KEY,
    STUDIO,
    bearer,
    client_of,
    image_base64,
    tenant_auth,
    tenants_for,
)

KEEP = "/v1/files/keep"
TENANT = "X-Contentgun-Tenant"
CARD = "demo-card_4x5_abcdef12.png"
PNG = base64.b64decode(image_base64())
DAY = 86_400


def keep_auth(tenant: str = ACME) -> dict[str, str]:
    return bearer(KEEP_KEY) | {TENANT: tenant}


def in_days(days: int) -> int:
    return int(files_module.now()) + days * DAY


@pytest.fixture
async def output(storage_app, storage) -> str:
    return (await storage_app.state.files.save_output(ACME, CARD, PNG, "image/png")).url


async def keep(
    client, url: str, until: object, headers: dict[str, str] | None = None, **fields: object
):
    headers = keep_auth() if headers is None else headers
    return await client.post(KEEP, headers=headers, json={"url": url, "until": until} | fields)


async def test_a_kept_file_is_served_like_an_output_and_outlives_it(
    storage_client, output, monkeypatch
):
    until = in_days(10)
    response = await keep(storage_client, output, until)
    url = output.replace("/o/", "/p/")
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "url": url, "expires_at": until}

    later = files_module.now() + 3 * DAY
    monkeypatch.setattr(files_module, "now", lambda: later)
    assert (await storage_client.get(urlsplit(output).path)).status_code == 404
    path = urlsplit(url).path
    served = await storage_client.get(path)
    assert (served.status_code, served.content) == (200, PNG)
    assert served.headers["content-type"] == "image/png"
    assert served.headers["content-length"] == str(len(PNG))
    assert served.headers["content-disposition"] == f'inline; filename="{CARD}"'
    assert served.headers["cache-control"] == (f"public, max-age={until - int(later)}, immutable")
    assert served.headers["x-content-type-options"] == "nosniff"
    head = await storage_client.head(path)
    assert (head.status_code, head.content) == (200, b"")

    prolonged = await keep(storage_client, output, until + 20 * DAY)
    assert prolonged.json() == {"ok": True, "url": url, "expires_at": until + 20 * DAY}


async def test_the_jpeg_of_a_kept_png_is_served_as_one(storage_client, output):
    until = in_days(10)
    response = await keep(storage_client, output, until, jpeg=True)
    url = output.replace("/o/", "/p/")
    jpeg_url = url.replace(".png", ".jpg")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": True,
        "url": url,
        "jpeg_url": jpeg_url,
        "expires_at": until,
    }

    path = urlsplit(jpeg_url).path
    served = await storage_client.get(path)
    assert (served.status_code, served.headers["content-type"]) == (200, "image/jpeg")
    assert Image.open(BytesIO(served.content)).format == "JPEG"
    name = CARD.replace(".png", ".jpg")
    assert served.headers["content-disposition"] == f'inline; filename="{name}"'
    head = await storage_client.head(path)
    assert (head.status_code, head.headers["content-type"]) == (200, "image/jpeg")
    assert head.headers["content-length"] == str(len(served.content))
    assert (await storage_client.get(path.replace("/p/", "/o/"))).status_code == 404


async def test_a_refused_jpeg_does_not_read_like_a_version_without_them(
    storage_app, storage_client
):
    # contentgun-publish takes a sentence that begins with "jpeg:" for such a version.
    name = "document_4x5_abcdef12.pdf"
    saved = await storage_app.state.files.save_output(ACME, name, b"%PDF", "application/pdf")
    response = await keep(storage_client, saved.url, in_days(10), jpeg=True)
    assert (response.status_code, response.json()["error"]) == (
        400,
        "Only a PNG can be kept as a JPEG as well.",
    )


async def test_only_a_kept_output_has_a_url_below_p(storage_client, output):
    path = urlsplit(output).path.replace("/o/", "/p/")
    response = await storage_client.get(path)
    assert (response.status_code, response.json()) == (404, {"ok": False, "error": "Not found."})
    await keep(storage_client, output, in_days(10))
    assert (await storage_client.get(path)).status_code == 200
    assert (await storage_client.get(path.replace(ACME, STUDIO))).status_code == 404


async def test_without_storage_no_kept_file_exists(client):
    assert (await client.get(f"/p/default/{'a' * 32}/{CARD}")).status_code == 404


@pytest.mark.parametrize(
    "headers",
    [{}, tenant_auth(ACME), bearer(INTERNAL_KEY) | {TENANT: ACME}, bearer("nope") | {TENANT: ACME}],
    ids=["no key", "tenant key", "internal key", "unknown key"],
)
async def test_only_the_keep_key_keeps_a_file(storage_client, output, headers):
    response = await keep(storage_client, output, in_days(10), headers)
    assert (response.status_code, response.json()["error"]) == (401, "Unauthorized.")


async def test_without_a_keep_key_no_key_keeps_a_file(client):
    for key in (KEEP_KEY, "test-key"):
        response = await keep(client, "", 1, bearer(key) | {TENANT: "default"})
        assert response.status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/templates"),
        ("GET", "/v1/guide"),
        ("POST", "/v1/render"),
        ("POST", "/v1/document"),
        ("POST", "/v1/uploads"),
        ("POST", "/v1/admin/reload"),
    ],
)
async def test_the_keep_key_opens_no_other_route(storage_client, method, path):
    response = await storage_client.request(method, path, headers=keep_auth(), json={})
    assert (response.status_code, response.json()["error"]) == (401, "Unauthorized.")


async def test_the_keep_key_names_a_known_tenant(storage_client, output):
    for headers, message in (
        (bearer(KEEP_KEY), "The keep key needs the header X-Contentgun-Tenant."),
        (keep_auth("nobody"), "The header X-Contentgun-Tenant names no known tenant."),
    ):
        response = await keep(storage_client, output, in_days(10), headers)
        assert (response.status_code, response.json()["error"]) == (400, message)


async def test_an_output_of_another_tenant_is_refused(storage_client, storage, output):
    response = await keep(storage_client, output, in_days(10), keep_auth(STUDIO))
    assert (response.status_code, response.json()["error"]) == (
        400,
        "The URL is no output of tenant 'studio'.",
    )
    assert not [key for key in storage.objects if key.startswith("posts/")]


async def test_an_unknown_output_is_a_404_with_a_sentence(storage_client):
    url = f"{FILES_URL}/o/{ACME}/{'a' * 32}/{CARD}"
    response = await keep(storage_client, url, in_days(10))
    assert response.status_code == 404
    assert response.json()["error"].startswith("The output does not exist or has expired.")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"until": "1800000000"}, "until: Input should be a valid integer."),
        ({"until": True}, "until: Input should be a valid integer."),
        ({"until": None}, "until: Input should be a valid integer."),
        ({"jpeg": 1}, "jpeg: Input should be a valid boolean."),
        ({"days": 3}, "days: Extra inputs are not permitted."),
        ({"url": "x" * 2049}, "url: String should have at most 2048 characters."),
    ],
    ids=["text", "boolean", "null", "no boolean", "unknown key", "long url"],
)
async def test_the_body_is_checked(storage_client, output, changes, message):
    body = {"url": output, "until": in_days(10)} | changes
    response = await storage_client.post(KEEP, headers=keep_auth(), json=body)
    assert (response.status_code, response.json()["error"]) == (400, message)


async def test_keeping_a_file_needs_storage():
    async with client_of(create_app(tenants_for(keep_key=KEEP_KEY))) as client:
        response = await keep(client, "", 1, keep_auth("default"))
    assert (response.status_code, response.json()["error"]) == (
        501,
        "Storage is not configured on this server, so kept files cannot be used.",
    )


async def test_an_unreachable_storage_is_a_503(storage_client, storage, output):
    kept = (await keep(storage_client, output, in_days(10))).json()["url"]
    storage.failing = True
    for response in (
        await keep(storage_client, output, in_days(20)),
        await storage_client.get(urlsplit(kept).path),
    ):
        assert (response.status_code, response.json()["error"]) == (
            503,
            "The file storage is not available, retry later.",
        )


async def test_the_keep_key_survives_a_reload(storage_client, output):
    reload = await storage_client.post("/v1/admin/reload", headers=bearer(INTERNAL_KEY))
    assert reload.status_code == 200, reload.text
    assert (await keep(storage_client, output, in_days(10))).status_code == 200
