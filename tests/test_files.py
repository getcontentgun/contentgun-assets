import asyncio
import base64
import re
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image

from app import files as files_module
from app.config import settings
from app.errors import ApiError
from app.files import EXPIRES, KIND, MAX_KEEP_DAYS, POSTS_DAYS, Files
from app.storage import StorageError
from tests.conftest import FILES_SECRET, FILES_URL, SQUARE_SVG, image_base64
from tests.memory_storage import MemoryStorage

NOW = 1_800_000_000
DAY = 86_400
PNG = base64.b64decode(image_base64())
SVG = SQUARE_SVG.encode("utf-8")
CARD = "demo-card_4x5_abcdef12.png"


@pytest.fixture
def clock(monkeypatch):
    moment = {"now": NOW}
    monkeypatch.setattr(files_module, "now", lambda: moment["now"])
    return moment


@pytest.fixture
def storage() -> MemoryStorage:
    return MemoryStorage()


@pytest.fixture
def files(storage, clock) -> Files:
    return Files(storage, FILES_URL, 24, FILES_SECRET)


async def test_an_output_lands_below_its_tenant_with_its_expiry(files, storage):
    saved = await files.save_output("acme", CARD, PNG, "image/png")
    match = re.fullmatch(rf"{FILES_URL}/o/acme/([A-Za-z0-9_-]{{32}})/{CARD}", saved.url)
    assert match is not None
    data, stored = storage.objects[f"outputs/acme/{match.group(1)}/{CARD}"]
    assert data == PNG
    assert stored.content_type == "image/png"
    assert stored.metadata == {EXPIRES: str(NOW + DAY)}
    assert (saved.expires_at, saved.size) == (NOW + DAY, len(PNG))


async def test_every_output_gets_a_url_of_its_own(files):
    first = await files.save_output("acme", CARD, PNG, "image/png")
    second = await files.save_output("acme", CARD, PNG, "image/png")
    assert first.url != second.url


async def test_an_output_is_found_until_it_expires(files, clock):
    saved = await files.save_output("acme", CARD, PNG, "image/png")
    tenant, token, name = saved.url.removeprefix(f"{FILES_URL}/o/").split("/")
    assert (await files.find_output(tenant, token, name)).size == len(PNG)
    clock["now"] = NOW + DAY - 1
    assert files.seconds_left(await files.find_output(tenant, token, name)) == 1
    clock["now"] = NOW + DAY
    assert await files.find_output(tenant, token, name) is None


async def test_an_output_is_found_under_its_own_tenant_only(files):
    saved = await files.save_output("acme", CARD, PNG, "image/png")
    _, token, name = saved.url.removeprefix(f"{FILES_URL}/o/").split("/")
    assert await files.find_output("studio", token, name) is None


@pytest.mark.parametrize(
    ("tenant", "token", "name"),
    [
        ("Acme", "a" * 32, CARD),
        ("acme", "a" * 31, CARD),
        ("acme", "a" * 32, "card.html"),
        ("acme", "a" * 32, "../card.png"),
        ("acme", "a" * 32, "Card.png"),
    ],
)
async def test_a_malformed_output_path_never_reaches_the_storage(
    files, storage, tenant, token, name
):
    storage.failing = True
    assert await files.find_output(tenant, token, name) is None


async def test_an_object_without_an_expiry_is_never_served(files, storage):
    storage.put(f"outputs/acme/{'a' * 32}/{CARD}", PNG, "image/png", {})
    assert await files.find_output("acme", "a" * 32, CARD) is None


@pytest.fixture
async def output(files) -> str:
    return (await files.save_output("acme", CARD, PNG, "image/png")).url


def key_of(url: str) -> str:
    """The key in the bucket behind the URL of an output or of a kept file."""
    prefix, path = url.removeprefix(f"{FILES_URL}/").split("/", 1)
    return {"o": "outputs", "p": "posts"}[prefix] + f"/{path}"


async def test_a_kept_output_is_a_copy_with_its_own_expiry(files, storage, output):
    kept = await files.keep_output("acme", output, NOW + 10 * DAY)
    assert kept.url == output.replace("/o/", "/p/")
    assert kept.expires_at == NOW + 10 * DAY
    data, stored = storage.objects[key_of(kept.url)]
    assert (data, stored.content_type) == (PNG, "image/png")
    assert stored.metadata == {EXPIRES: str(NOW + 10 * DAY)}
    assert storage.objects[key_of(output)][1].metadata == {EXPIRES: str(NOW + DAY)}


async def test_a_kept_output_is_prolonged_after_the_output_is_gone(files, storage, clock, output):
    kept = await files.keep_output("acme", output, NOW + 10 * DAY)
    del storage.objects[key_of(output)]
    before = storage.objects[key_of(kept.url)][1]
    clock["now"] = NOW + 9 * DAY
    again = await files.keep_output("acme", output, NOW + 30 * DAY)
    assert (again.url, again.expires_at) == (kept.url, NOW + 30 * DAY)
    data, stored = storage.objects[key_of(kept.url)]
    assert data == PNG
    assert stored == replace(before, metadata={EXPIRES: str(NOW + 30 * DAY)})

    path = kept.url.removeprefix(f"{FILES_URL}/p/").split("/")
    clock["now"] = NOW + 30 * DAY - 1
    assert await files.find_kept(*path) is not None
    clock["now"] = NOW + 30 * DAY
    assert await files.find_kept(*path) is None


async def test_while_the_output_lasts_the_bucket_copies_it_again(
    files, storage, output, monkeypatch
):
    kept = await files.keep_output("acme", output, NOW + 10 * DAY)
    monkeypatch.setattr(storage, "rewrite", None)
    again = await files.keep_output("acme", output, NOW + 10 * DAY + 2)
    assert (again.url, again.expires_at) == (kept.url, NOW + 10 * DAY + 2)
    data, stored = storage.objects[key_of(kept.url)]
    assert (data, stored.metadata) == (PNG, {EXPIRES: str(NOW + 10 * DAY + 2)})


async def test_an_earlier_time_never_shortens_a_kept_output(files, storage, output):
    kept = await files.keep_output("acme", output, NOW + 30 * DAY)
    before = storage.objects[key_of(kept.url)][1]
    assert await files.keep_output("acme", output, NOW + 10 * DAY) == kept
    assert storage.objects[key_of(kept.url)][1] is before


async def test_of_several_calls_at_once_the_latest_time_holds(files, storage, output):
    kept = await asyncio.gather(
        *(files.keep_output("acme", output, NOW + days * DAY) for days in (30, 10, 20))
    )
    assert {entry.expires_at for entry in kept} == {NOW + 30 * DAY}
    stored = storage.objects[key_of(kept[0].url)][1]
    assert stored.metadata == {EXPIRES: str(NOW + 30 * DAY)}


async def test_a_png_is_kept_as_a_jpeg_as_well(files, storage, output):
    kept = await files.keep_output("acme", output, NOW + 10 * DAY, jpeg=True)
    assert kept.jpeg_url == output.replace("/o/", "/p/").replace(".png", ".jpg")
    data, stored = storage.objects[key_of(kept.jpeg_url)]
    assert Image.open(BytesIO(data)).format == "JPEG"
    assert (stored.content_type, stored.metadata) == ("image/jpeg", {EXPIRES: str(NOW + 10 * DAY)})
    assert storage.objects[key_of(kept.url)][1].metadata == stored.metadata


async def test_a_png_that_is_kept_already_gets_a_jpeg_for_as_long(files, storage, output):
    before = await files.keep_output("acme", output, NOW + 30 * DAY)
    assert before.jpeg_url is None
    del storage.objects[key_of(output)]
    kept = await files.keep_output("acme", output, NOW + 10 * DAY, jpeg=True)
    assert (kept.url, kept.expires_at) == (before.url, NOW + 30 * DAY)
    for url in (kept.url, kept.jpeg_url):
        assert storage.objects[key_of(url)][1].metadata == {EXPIRES: str(NOW + 30 * DAY)}


async def test_both_copies_are_prolonged_after_the_output_is_gone(files, storage, clock, output):
    kept = await files.keep_output("acme", output, NOW + 10 * DAY, jpeg=True)
    del storage.objects[key_of(output)]
    clock["now"] = NOW + 9 * DAY
    again = await files.keep_output("acme", output, NOW + 30 * DAY, jpeg=True)
    assert again == replace(kept, expires_at=NOW + 30 * DAY)
    for url in (again.url, again.jpeg_url):
        path = url.removeprefix(f"{FILES_URL}/p/").split("/")
        clock["now"] = NOW + 30 * DAY - 1
        assert await files.find_kept(*path) is not None
        clock["now"] = NOW + 30 * DAY
        assert await files.find_kept(*path) is None


async def test_a_jpeg_is_only_made_again_when_it_is_asked_for_longer(files, storage, output):
    kept = await files.keep_output("acme", output, NOW + 10 * DAY, jpeg=True)
    before = storage.objects[key_of(kept.jpeg_url)][1]
    assert await files.keep_output("acme", output, NOW + 5 * DAY, jpeg=True) == kept
    await files.keep_output("acme", output, NOW + 20 * DAY)
    assert storage.objects[key_of(kept.jpeg_url)][1] is before


async def test_of_several_calls_at_once_the_latest_time_holds_for_both(files, storage, output):
    kept = await asyncio.gather(
        *(files.keep_output("acme", output, NOW + days * DAY, jpeg=True) for days in (10, 30, 20))
    )
    for url in (kept[0].url, kept[0].jpeg_url):
        assert storage.objects[key_of(url)][1].metadata == {EXPIRES: str(NOW + 30 * DAY)}


async def test_a_jpeg_that_could_not_be_stored_comes_with_the_next_call(
    files, storage, output, monkeypatch
):
    put = storage.put

    def without_jpegs(key, *rest):
        if key.endswith(".jpg"):
            raise StorageError("The bucket is full")
        put(key, *rest)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "put", without_jpegs)
        with pytest.raises(ApiError) as excinfo:
            await files.keep_output("acme", output, NOW + 10 * DAY, jpeg=True)
    assert excinfo.value.status_code == 503
    del storage.objects[key_of(output)]
    kept = await files.keep_output("acme", output, NOW + 10 * DAY, jpeg=True)
    assert storage.objects[key_of(kept.jpeg_url)][1].metadata == {EXPIRES: str(NOW + 10 * DAY)}


@pytest.mark.parametrize("name", ["document_4x5_abcdef12.pdf", "video_abcdef12.mp4"])
async def test_only_a_png_can_be_kept_as_a_jpeg(files, storage, name):
    saved = await files.save_output("acme", name, b"...", Files.output_type(name))
    with pytest.raises(ApiError) as excinfo:
        await files.keep_output("acme", saved.url, NOW + 10 * DAY, jpeg=True)
    assert (excinfo.value.status_code, excinfo.value.message) == (
        400,
        "Only a PNG can be kept as a JPEG as well.",
    )
    assert list(storage.objects) == [key_of(saved.url)]


async def test_an_expired_copy_is_made_again_while_the_output_lasts(files, clock, output):
    await files.keep_output("acme", output, NOW + 3600)
    clock["now"] = NOW + 7200
    assert (await files.keep_output("acme", output, NOW + 5 * DAY)).expires_at == NOW + 5 * DAY


async def test_an_expired_output_cannot_be_kept(files, clock, output):
    await files.keep_output("acme", output, NOW + 2 * DAY)
    clock["now"] = NOW + 2 * DAY
    with pytest.raises(ApiError) as excinfo:
        await files.keep_output("acme", output, NOW + 9 * DAY)
    assert (excinfo.value.status_code, excinfo.value.message) == (
        404,
        "The output does not exist or has expired. An output is available for 24 hours after it "
        "was rendered.",
    )


@pytest.mark.parametrize(
    "url",
    [
        f"{FILES_URL}/o/studio/{'a' * 32}/{CARD}",
        f"https://elsewhere.test/o/acme/{'a' * 32}/{CARD}",
        f"{FILES_URL}/p/acme/{'a' * 32}/{CARD}",
        f"{FILES_URL}/u/acme.up_{'a' * 24}.1.{'a' * 43}",
        f"{FILES_URL}/o/acme/{'a' * 32}/{CARD}?download=1",
        f"{FILES_URL}/o/acme/{'a' * 32}/x/{CARD}",
        f"{FILES_URL}/o/acme/../studio/{'a' * 32}/{CARD}",
        f"{FILES_URL}/o/acme/{'a' * 32}/page.html",
        f"{FILES_URL}/o/acme/{'a' * 32}/{CARD.replace('.png', '.jpg')}",
        f"{FILES_URL}/o/acme/",
        "",
    ],
    ids=[
        "other tenant",
        "other host",
        "kept file",
        "upload",
        "query",
        "deeper",
        "parent",
        "other type",
        "jpeg",
        "no file",
        "empty",
    ],
)
async def test_a_url_that_is_no_output_of_the_tenant_never_reaches_the_storage(files, storage, url):
    storage.failing = True
    with pytest.raises(ApiError) as excinfo:
        await files.keep_output("acme", url, NOW + DAY)
    assert (excinfo.value.status_code, excinfo.value.message) == (
        400,
        "The URL is no output of tenant 'acme'.",
    )


async def test_a_kept_output_never_outlives_the_lifecycle_rule(files, output):
    assert MAX_KEEP_DAYS < POSTS_DAYS
    for until, message in (
        (NOW, "until must be in the future."),
        (NOW + MAX_KEEP_DAYS * DAY + 1, "until must be at most 199 days ahead."),
    ):
        with pytest.raises(ApiError) as excinfo:
            await files.keep_output("acme", output, until)
        assert (excinfo.value.status_code, excinfo.value.message) == (400, message)
    latest = NOW + MAX_KEEP_DAYS * DAY
    assert (await files.keep_output("acme", output, latest)).expires_at == latest


def test_the_type_of_an_output_follows_its_name():
    assert Files.output_type(CARD) == "image/png"
    assert Files.output_type("document_4x5_abcdef12.pdf") == "application/pdf"


def token_of(url: str) -> str:
    return url.removeprefix(f"{FILES_URL}/u/")


def test_an_upload_url_names_its_tenant_and_upload(files):
    ticket = files.new_upload("acme")
    assert re.fullmatch(r"up_[A-Za-z0-9_-]{24}", ticket.upload_id)
    assert ticket.url.startswith(f"{FILES_URL}/u/acme.{ticket.upload_id}.")
    assert ticket.expires_at == NOW + 15 * 60
    checked = files.check_upload_token(token_of(ticket.url))
    assert (checked.tenant, checked.upload_id) == ("acme", ticket.upload_id)
    assert (checked.is_video, checked.seconds_left) == (False, 15 * 60)


def test_the_url_of_a_video_is_known_before_it_is_uploaded(files):
    ticket = files.new_video_upload("acme")
    assert re.fullmatch(
        rf"{FILES_URL}/o/acme/[A-Za-z0-9_-]{{32}}/video_[0-9a-f]{{8}}\.mp4", ticket.url
    )
    assert ticket.expires_at == NOW + 60 * 60
    checked = files.check_upload_token(token_of(ticket.upload_url))
    assert (checked.tenant, checked.is_video, checked.seconds_left) == ("acme", True, 60 * 60)
    assert checked.upload_id == f"vd_{ticket.url.split('/')[-2]}"
    assert files.new_video_upload("acme").url != ticket.url


def test_every_upload_url_is_new(files):
    assert files.new_upload("acme").upload_id != files.new_upload("acme").upload_id


def tampered(token: str) -> list[str]:
    tenant, upload_id, expires, signature = token.split(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    return [
        f"studio.{upload_id}.{expires}.{signature}",
        f"{tenant}.up_{'a' * 24}.{expires}.{signature}",
        f"{tenant}.{upload_id}.{int(expires) + 3600}.{signature}",
        f"{tenant}.{upload_id}.{expires}.{flipped}",
        f"{tenant}.{upload_id}.{expires}",
        f"{tenant}.{upload_id}.{expires}.{signature}.x",
        "",
    ]


def test_a_tampered_upload_url_is_refused(files):
    for token in tampered(token_of(files.new_upload("acme").url)):
        with pytest.raises(ApiError) as excinfo:
            files.check_upload_token(token)
        assert (excinfo.value.status_code, excinfo.value.message) == (
            403,
            "The upload URL is not valid.",
        ), token


def test_an_upload_url_of_another_secret_is_refused(files, storage):
    token = token_of(Files(storage, FILES_URL, 24, "another secret").new_upload("acme").url)
    with pytest.raises(ApiError) as excinfo:
        files.check_upload_token(token)
    assert excinfo.value.status_code == 403


def test_an_upload_url_expires_after_fifteen_minutes(files, clock):
    token = token_of(files.new_upload("acme").url)
    clock["now"] = NOW + 15 * 60 - 1
    files.check_upload_token(token)
    clock["now"] = NOW + 15 * 60
    with pytest.raises(ApiError) as excinfo:
        files.check_upload_token(token)
    assert excinfo.value.status_code == 403
    assert excinfo.value.message.startswith("The upload URL has expired.")
    assert files.check_upload_token(token, expired_too=True).seconds_left == 0


@pytest.mark.parametrize(
    ("data", "kind", "content_type"),
    [(PNG, "image", "image/png"), (SVG, "icon", "image/svg+xml")],
    ids=["image", "icon"],
)
async def test_an_upload_is_kept_with_its_kind(files, storage, data, kind, content_type):
    upload_id = files.new_upload("acme").upload_id
    saved = await files.save_upload("acme", upload_id, data)
    assert (saved.kind, saved.content_type, saved.size) == (kind, content_type, len(data))
    stored_data, stored = storage.objects[f"uploads/acme/{upload_id}"]
    assert stored_data == data
    assert stored.content_type == content_type
    assert stored.metadata == {EXPIRES: str(NOW + DAY), KIND: kind}


async def test_an_upload_url_takes_one_upload(files):
    upload_id = files.new_upload("acme").upload_id
    await files.save_upload("acme", upload_id, PNG)
    with pytest.raises(ApiError) as excinfo:
        await files.save_upload("acme", upload_id, PNG)
    assert excinfo.value.status_code == 409


@pytest.mark.parametrize(
    ("data", "status", "message"),
    [
        (b"", 400, "The upload is empty."),
        (b"GIF89a", 400, "The upload must be a PNG, JPEG or WebP image or an SVG icon."),
        (b"<html></html>", 400, "The uploaded SVG must be an SVG document."),
        (
            SVG.replace(b"<rect", b"<animate/><rect"),
            400,
            "The uploaded SVG must not be animated.",
        ),
    ],
    ids=["empty", "gif", "html", "animated"],
)
async def test_an_upload_gets_the_checks_of_a_request(files, data, status, message):
    with pytest.raises(ApiError) as excinfo:
        await files.save_upload("acme", files.new_upload("acme").upload_id, data)
    assert (excinfo.value.status_code, excinfo.value.message) == (status, message)


async def test_an_uploaded_svg_keeps_the_icon_limit(files, monkeypatch):
    monkeypatch.setattr(settings, "max_image_bytes", 65_536)
    padded = SVG.replace(b"<rect", b"<!--" + b"x" * 70_000 + b"--><rect")
    with pytest.raises(ApiError) as excinfo:
        await files.save_upload("acme", files.new_upload("acme").upload_id, padded)
    assert (excinfo.value.status_code, excinfo.value.message) == (
        413,
        "An SVG icon must be at most 64 KB.",
    )


async def uploaded(files: Files, data: bytes, tenant: str = "acme") -> str:
    upload_id = files.new_upload(tenant).upload_id
    await files.save_upload(tenant, upload_id, data)
    return upload_id


async def test_a_tenant_reads_its_upload(files):
    upload_id = await uploaded(files, PNG)
    assert await files.uploads_of("acme").read(upload_id, "image") == PNG


async def test_an_upload_of_another_tenant_is_unknown(files):
    upload_id = await uploaded(files, PNG)
    with pytest.raises(ApiError) as excinfo:
        await files.uploads_of("studio").read(upload_id, "image")
    assert excinfo.value.message == (
        f"Unknown upload {upload_id!r}. An upload is kept for 24 hours after it arrives."
    )


async def test_an_expired_upload_is_unknown(files, clock):
    upload_id = await uploaded(files, PNG)
    clock["now"] = NOW + DAY
    with pytest.raises(ApiError) as excinfo:
        await files.uploads_of("acme").find(upload_id, "image")
    assert excinfo.value.message.startswith(f"Unknown upload {upload_id!r}.")


@pytest.mark.parametrize(
    ("data", "wanted", "message"),
    [
        (SVG, "image", "is an icon, so send it as icon_upload."),
        (PNG, "icon", "is an image, so send it as image_upload."),
    ],
)
async def test_an_upload_is_used_as_what_it_is(files, data, wanted, message):
    upload_id = await uploaded(files, data)
    with pytest.raises(ApiError) as excinfo:
        await files.uploads_of("acme").find(upload_id, wanted)
    assert excinfo.value.message == f"Upload {upload_id!r} {message}"


async def test_a_malformed_upload_id_is_named_as_such(files, storage):
    storage.failing = True
    with pytest.raises(ApiError) as excinfo:
        await files.uploads_of("acme").find("photo.png", "image")
    assert (
        excinfo.value.message == "Field 'image_upload' must be an upload id from POST /v1/uploads."
    )


async def test_an_unreachable_storage_is_a_503(files, storage):
    upload_id = files.new_upload("acme").upload_id
    storage.failing = True
    for call in (
        files.save_output("acme", CARD, PNG, "image/png"),
        files.find_output("acme", "a" * 32, CARD),
        files.save_upload("acme", upload_id, PNG),
        files.uploads_of("acme").find(upload_id, "image"),
        files.keep_output("acme", f"{FILES_URL}/o/acme/{'a' * 32}/{CARD}", NOW + DAY),
    ):
        with pytest.raises(ApiError) as excinfo:
            await call
        assert (excinfo.value.status_code, excinfo.value.message) == (
            503,
            "The file storage is not available, retry later.",
        )
