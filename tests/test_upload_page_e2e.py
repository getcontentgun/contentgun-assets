import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
import uvicorn
from fastapi import FastAPI
from playwright.async_api import Page, expect

from app import files as files_module
from app import upload_page
from app.main import create_app
from app.upload_page import TEXTS
from tests.conftest import AUTH, FILES_URL, files_of, running
from tests.memory_storage import MemoryStorage
from tests.videos import video

pytestmark = [pytest.mark.requires_chromium, pytest.mark.asyncio(loop_scope="module")]

GERMAN = TEXTS["de"]
PHONE = {"width": 390, "height": 844}


@asynccontextmanager
async def served(app: FastAPI) -> AsyncIterator[str]:
    """The address of an app that answers over HTTP for the length of a test."""
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None)
    )
    task = asyncio.create_task(server.serve())
    while not server.started and not task.done():
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def site():
    app = create_app(files=files_of(MemoryStorage()))
    async with running(app) as client, served(app) as address:
        yield app, client, address


@pytest_asyncio.fixture(loop_scope="module")
async def page(site) -> AsyncIterator[Page]:
    """The upload page of a new link in a German browser on a phone. It must raise no error."""
    app, client, address = site
    app.state.files.storage.objects.clear()
    app.state.files.storage.failing = False
    ticket = (await client.post("/v1/uploads", headers=AUTH, json={"kind": "video"})).json()
    context = await app.state.browser._browser.new_context(locale="de-DE", viewport=PHONE)
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda entry: errors.append(entry.text) if "Policy" in entry.text else None)
    await page.goto(ticket["upload_url"].replace(FILES_URL, address))
    await expect(page.locator("h1")).to_have_text(GERMAN["form"][0])
    yield page
    await context.close()
    assert errors == []


async def upload(page: Page, data: bytes) -> None:
    file = {"name": "clip.mov", "mimeType": "video/quicktime", "buffer": data}
    await page.set_input_files("#file", files=[file])
    await page.get_by_role("button", name=GERMAN["send"]).click()


async def test_a_video_is_uploaded(site, page):
    go_on = asyncio.Event()

    async def hold(route):
        if route.request.method == "PUT":
            await go_on.wait()
        await route.continue_()

    await page.route("**/u/*", hold)
    await upload(page, video(header_first=False))
    await expect(page.locator("#note")).to_have_text(GERMAN["sending"])
    await expect(page.locator("progress")).to_be_visible()
    await expect(page.locator("button")).to_be_disabled()
    go_on.set()

    await expect(page.locator("h1")).to_have_text(GERMAN["done"][0])
    await expect(page.locator("main")).to_contain_text("42,5 s, 1080 × 1920 Pixel.")
    [(key, (data, _))] = site[0].state.files.storage.objects.items()
    assert data == video()
    link = page.get_by_role("link", name=GERMAN["watch"])
    await expect(link).to_have_attribute("href", key.replace("outputs", f"{FILES_URL}/o"))


async def test_a_refused_video_shows_why_and_the_next_one_goes_through(page):
    await upload(page, video(seconds=2))
    note = page.locator("#note")
    await expect(note).to_have_text(
        "Das Video ist zu kurz: 2 s. Es müssen mindestens 3 Sekunden sein."
    )
    await expect(note).to_have_class("error")
    await expect(page.locator("progress")).to_be_hidden()
    await upload(page, video())
    await expect(page.locator("h1")).to_have_text(GERMAN["done"][0])


async def test_without_a_file_nothing_is_sent(page):
    sent = []
    page.on("request", lambda request: sent.append(request.method))
    await page.get_by_role("button", name=GERMAN["send"]).click()
    await expect(page.locator("#note")).to_have_text("")
    assert sent == []


async def test_a_video_over_the_limit_is_refused_before_it_is_sent(site, page, monkeypatch):
    monkeypatch.setattr(upload_page, "MAX_BYTES", 100)
    await page.reload()
    sent = []
    page.on("request", lambda request: sent.append(request.method))
    await upload(page, video())
    await expect(page.locator("#note")).to_have_text(GERMAN["refused"]["too_large"])
    assert sent == []


async def test_a_lost_connection_and_a_broken_service_can_be_tried_again(site, page):
    await page.route("**/u/*", lambda route: route.abort())
    await upload(page, video())
    await expect(page.locator("#note")).to_have_text(GERMAN["broken"])
    await page.unroute("**/u/*")

    storage = site[0].state.files.storage
    storage.failing = True
    await upload(page, video())
    await expect(page.locator("#note")).to_have_text(GERMAN["failed"])
    storage.failing = False
    await upload(page, video())
    await expect(page.locator("h1")).to_have_text(GERMAN["done"][0])


async def test_a_link_that_got_its_video_elsewhere_shows_it(site, page):
    path = page.url[page.url.index("/u/") :]
    assert (await site[1].put(path, content=video())).status_code == 201
    await upload(page, video(seconds=10))
    await expect(page.locator("main")).to_contain_text("42,5 s, 1080 × 1920 Pixel.")


async def test_an_open_page_says_so_when_its_link_expires(site, page, monkeypatch):
    monkeypatch.setattr(files_module, "VIDEO_URL_SECONDS", 1)
    ticket = (await site[1].post("/v1/uploads", headers=AUTH, json={"kind": "video"})).json()
    await page.goto(ticket["upload_url"].replace(FILES_URL, site[2]))
    await expect(page.locator("h1")).to_have_text(GERMAN["expired"][0])


async def test_the_page_fits_a_phone(page):
    for state in ("light", "dark"):
        await page.emulate_media(color_scheme=state)
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
