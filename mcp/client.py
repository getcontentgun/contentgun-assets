import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, Self
from urllib.parse import urlsplit

import httpx

from errors import AssetsError

logger = logging.getLogger(__name__)
# httpx logs every request URL on INFO, and the path of a stored file is its only protection.
logging.getLogger("httpx").setLevel(logging.WARNING)

HINTS = {
    400: "Retrying the same request fails again.",
    413: "Use smaller images or icons; a PDF counts those of all its slides together.",
    503: "This is temporary, retrying is safe.",
    504: "Retrying is safe.",
}
TRANSCRIBE_HINTS = {
    403: "The operator of ContentGun switches transcription on per team; tell the user.",
    503: "This is temporary, retrying in a few minutes is safe.",
}
PUBLISH_HINTS = {
    403: "The operator of ContentGun switches publishing on per team; tell the user.",
    503: "This is temporary, retrying in a few minutes is safe.",
}
TENANT_HEADER = "X-Contentgun-Tenant"
STORED_PATH = "/o/"
# Both go into commands the model runs, so nothing beyond these characters may come through.
TRANSCRIPTION_ID = re.compile(r"tr_[A-Za-z0-9_-]{24}")
SIGNED_URL = re.compile(
    r"https?://[A-Za-z0-9.-]+(?::[0-9]+)?/t/[A-Za-z0-9._-]+(?:\?language=[A-Za-z0-9,-]+)?"
)
POST_ID = re.compile(r"po_[A-Za-z0-9_-]{24}")


class AssetsApiError(AssetsError):
    """A request that failed. status is the HTTP status of the answer, None without one."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Connection(Protocol):
    base_url: str
    api_key: str
    timeout_s: float


@dataclass(frozen=True)
class Wording:
    """The sentences for failures that are not the service's own messages. {service} is the
    base URL, {seconds} the timeout and {status} the HTTP status."""

    timeout: str
    unreachable: str
    rejected: str
    unexpected: str


LOCAL = Wording(
    timeout="{service} did not answer within {seconds:g} seconds.",
    unreachable="Could not reach {service}. Locally the service runs with bin/development.",
    rejected="The service at {service} rejected ASSETS_API_KEY.",
    unexpected="Unexpected response from {service}: HTTP {status}.",
)


@dataclass(frozen=True)
class Rendered:
    data: bytes
    request_id: str


@dataclass(frozen=True)
class Stored:
    url: str
    content_type: str
    width: int
    height: int
    size: int
    expires_at: str
    request_id: str
    pages: int | None = None


@dataclass(frozen=True)
class Upload:
    upload_id: str
    upload_url: str
    expires_at: str
    max_bytes: int


@dataclass(frozen=True)
class VideoUpload:
    """upload_url takes the video and is a page for a person as well; url is the address the
    video has once it is there."""

    upload_url: str
    url: str
    expires_at: str
    max_bytes: int


@dataclass(frozen=True)
class TranscriptionUpload:
    id: str
    upload_url: str
    expires_at: str
    max_bytes: int
    max_seconds: int


@dataclass(frozen=True)
class Addition:
    """What became of the first comment, the AI label or the cover, which follow a post that is
    out."""

    status: str
    error: str | None


@dataclass(frozen=True)
class Target:
    channel: str
    status: str
    published_at: datetime | None
    permalink: str | None
    error: str | None
    comment: Addition | None
    ai_label: Addition | None
    cover: Addition | None


@dataclass(frozen=True)
class Post:
    """tiktok and youtube are the settings of a post for these channels, None where it does not
    go."""

    id: str
    text: str
    publish_at: datetime
    media: tuple[str, ...]
    alt_texts: tuple[str, ...]
    first_comment: str
    collaborators: tuple[str, ...]
    place_id: str
    ai_generated: bool
    cover: str
    tiktok: dict[str, Any] | None
    youtube: dict[str, Any] | None
    targets: tuple[Target, ...]


@dataclass(frozen=True)
class Insight:
    """The numbers of a post on one channel, without those the platform does not give."""

    channel: str
    numbers: dict[str, int | float]
    error: str | None


def _json_object(response: httpx.Response) -> dict[str, Any] | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _typed(body: Mapping[str, Any], fields: Mapping[str, type]) -> bool:
    return all(
        isinstance(body.get(name), kind) and not isinstance(body.get(name), bool)
        for name, kind in fields.items()
    )


class ServiceClient:
    """What every client of a ContentGun service shares: the key, the tenant header, the wording
    of failures and the hints by status."""

    hints: Mapping[int, str] = {}

    def __init__(
        self,
        config: Connection,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        wording: Wording = LOCAL,
        headers: Mapping[str, str] | None = None,
    ):
        self._config = config
        self._transport = transport
        self._wording = wording
        self._headers = dict(headers or {})

    def for_tenant(self, tenant: str) -> Self:
        """The same client, acting for one tenant with the internal key."""
        return type(self)(
            self._config,
            self._transport,
            wording=self._wording,
            headers=self._headers | {TENANT_HEADER: tenant},
        )

    async def _send(
        self,
        method: str,
        path: str,
        *,
        authorized: bool = True,
        timeout_s: float | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        base_url = self._config.base_url
        seconds = timeout_s or self._config.timeout_s
        headers = dict(self._headers) if authorized else {}
        if authorized:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        try:
            async with httpx.AsyncClient(
                base_url=base_url,
                headers=headers,
                timeout=seconds,
                transport=self._transport,
            ) as client:
                return await client.request(method, path, **kwargs)
        except httpx.TimeoutException:
            raise AssetsApiError(
                self._wording.timeout.format(service=base_url, seconds=seconds)
            ) from None
        except httpx.TransportError:
            raise AssetsApiError(self._wording.unreachable.format(service=base_url)) from None

    def _failure(self, response: httpx.Response, *, unexpected: bool = False) -> AssetsApiError:
        base_url = self._config.base_url
        status = response.status_code
        if status == 401:
            return AssetsApiError(self._wording.rejected.format(service=base_url), status)
        body = _json_object(response)
        message = body.get("error") if body and body.get("ok") is False else None
        if unexpected or status == 200 or not isinstance(message, str):
            return AssetsApiError(
                self._wording.unexpected.format(service=base_url, status=status), status
            )
        hint = self.hints.get(status)
        return AssetsApiError(f"{message} {hint}" if hint else message, status)


class AssetsClient(ServiceClient):
    hints = HINTS

    async def list_templates(self) -> list[dict[str, Any]]:
        response = await self._send("GET", "/v1/templates")
        body = _json_object(response) if response.status_code == 200 else None
        templates = body.get("templates") if body else None
        if not isinstance(templates, list):
            raise self._failure(response)
        logger.info("Listed %d templates from %s", len(templates), self._config.base_url)
        return templates

    async def guide(self) -> dict[str, list[Any]]:
        response = await self._send("GET", "/v1/guide")
        body = _json_object(response) if response.status_code == 200 else None
        lists = {name: body.get(name) for name in ("bundles", "templates")} if body else {}
        if not lists or not all(isinstance(value, list) for value in lists.values()):
            raise self._failure(response)
        return lists

    async def render(self, body: dict[str, Any]) -> Rendered:
        response = await self._send("POST", "/v1/render", json=body)
        return self._file(response, "image/png")

    async def document(self, slides: list[dict[str, Any]]) -> Rendered:
        response = await self._send("POST", "/v1/document", json={"slides": slides})
        return self._file(response, "application/pdf")

    async def render_stored(self, body: dict[str, Any]) -> Stored:
        response = await self._send("POST", "/v1/render", json=body | {"output": "url"})
        return self._stored(response)

    async def document_stored(self, slides: list[dict[str, Any]]) -> Stored:
        response = await self._send(
            "POST", "/v1/document", json={"slides": slides, "output": "url"}
        )
        stored = self._stored(response)
        if stored.pages is None:
            raise self._failure(response, unexpected=True)
        return stored

    async def create_upload(self) -> Upload:
        response = await self._send("POST", "/v1/uploads")
        body = _json_object(response) if response.status_code == 200 else None
        fields = {"upload_id": str, "upload_url": str, "expires_at": str, "max_bytes": int}
        if body is None or not _typed(body, fields):
            raise self._failure(response)
        return Upload(**{name: body[name] for name in fields})

    async def create_video_upload(self) -> VideoUpload:
        response = await self._send("POST", "/v1/uploads", json={"kind": "video"})
        body = _json_object(response) if response.status_code == 200 else None
        fields = {"upload_url": str, "url": str, "expires_at": str, "max_bytes": int}
        if body is None or not _typed(body, fields):
            raise self._failure(response)
        return VideoUpload(**{name: body[name] for name in fields})

    async def stored_file(self, url: str) -> bytes:
        """A stored result, fetched from the service itself rather than through the public
        address the URL names. It needs no key, so none is sent."""
        path = urlsplit(url).path
        if not path.startswith(STORED_PATH):
            raise AssetsApiError("The service answered with a URL that is no stored result.")
        response = await self._send("GET", path, authorized=False)
        if response.status_code != 200:
            raise self._failure(response)
        return response.content

    def _file(self, response: httpx.Response, media_type: str) -> Rendered:
        content_type = response.headers.get("content-type", "").split(";")[0].strip()
        if response.status_code != 200 or content_type != media_type:
            raise self._failure(response)
        return Rendered(data=response.content, request_id=response.headers.get("x-request-id", ""))

    def _stored(self, response: httpx.Response) -> Stored:
        body = _json_object(response) if response.status_code == 200 else None
        fields = {
            "url": str,
            "content_type": str,
            "width": int,
            "height": int,
            "bytes": int,
            "expires_at": str,
        }
        pages = None if body is None else body.get("pages")
        if body is None or not _typed(body, fields) or not isinstance(pages, int | None):
            raise self._failure(response)
        return Stored(
            url=body["url"],
            content_type=body["content_type"],
            width=body["width"],
            height=body["height"],
            size=body["bytes"],
            expires_at=body["expires_at"],
            request_id=response.headers.get("x-request-id", ""),
            pages=pages,
        )


class TranscribeClient(ServiceClient):
    """The client of contentgun-transcribe, which hands out the signed URL of one recording."""

    hints = TRANSCRIBE_HINTS

    async def create_upload(self, language: str | None = None) -> TranscriptionUpload:
        params = {"language": language} if language else None
        response = await self._send("POST", "/v1/transcriptions/uploads", params=params)
        body = _json_object(response) if response.status_code == 200 else None
        fields = {
            "id": str,
            "upload_url": str,
            "expires_at": str,
            "max_bytes": int,
            "max_seconds": int,
        }
        if body is None or not _typed(body, fields):
            raise self._failure(response)
        if not (
            TRANSCRIPTION_ID.fullmatch(body["id"]) and SIGNED_URL.fullmatch(body["upload_url"])
        ):
            raise self._failure(response, unexpected=True)
        return TranscriptionUpload(**{name: body[name] for name in fields})


def _addition(body: Any) -> Addition | None:
    return None if body is None else Addition(status=str(body["status"]), error=body["error"])


def _settings(body: Any) -> dict[str, Any] | None:
    return None if body is None else dict(body)


def _post(body: Any) -> Post:
    """A post as contentgun-publish describes it. Raises KeyError, TypeError or ValueError for
    anything else, a malformed id included: ids go into paths and log lines."""
    if not POST_ID.fullmatch(body["id"]):
        raise ValueError("id")
    return Post(
        id=body["id"],
        text=str(body["text"]),
        publish_at=datetime.fromisoformat(body["publish_at"]),
        media=tuple(str(url) for url in body["media"]),
        alt_texts=tuple(str(text) for text in body["alt_texts"]),
        first_comment=str(body["first_comment"]),
        collaborators=tuple(str(name) for name in body["collaborators"]),
        place_id=str(body["place_id"]),
        ai_generated=bool(body["ai_generated"]),
        cover=str(body.get("cover") or ""),
        tiktok=_settings(body.get("tiktok")),
        youtube=_settings(body.get("youtube")),
        targets=tuple(
            Target(
                channel=str(target["channel"]),
                status=str(target["status"]),
                published_at=(
                    datetime.fromisoformat(target["published_at"])
                    if target["published_at"]
                    else None
                ),
                permalink=target["permalink"],
                error=target["error"],
                comment=_addition(target["comment"]),
                ai_label=_addition(target["ai_label"]),
                cover=_addition(target.get("cover")),
            )
            for target in body["targets"]
        ),
    )


def _insight(target: Any) -> Insight:
    return Insight(
        channel=str(target["channel"]),
        numbers={
            name: value
            for name, value in target.items()
            if isinstance(value, int | float) and not isinstance(value, bool)
        },
        error=target.get("error"),
    )


class PublishClient(ServiceClient):
    """The client of contentgun-publish, which publishes and plans the posts of a tenant."""

    hints = PUBLISH_HINTS

    async def channels(self) -> dict[str, str]:
        """The name of the connected account by its channel."""
        response = await self._send("GET", "/v1/channels")
        body = _json_object(response) if response.status_code == 200 else None
        try:
            return {str(entry["channel"]): str(entry["name"]) for entry in body["channels"]}
        except (KeyError, TypeError):
            raise self._failure(response) from None

    async def posts(self, params: Mapping[str, str]) -> list[Post]:
        response = await self._send("GET", "/v1/posts", params=params)
        body = _json_object(response) if response.status_code == 200 else None
        try:
            return [_post(entry) for entry in body["posts"]]
        except (KeyError, TypeError, ValueError):
            raise self._failure(response) from None

    async def post(self, post_id: str) -> Post:
        return self._one(await self._send("GET", f"/v1/posts/{post_id}"))

    async def create(self, body: dict[str, Any], timeout_s: float) -> Post:
        response = await self._send("POST", "/v1/posts", json=body, timeout_s=timeout_s)
        return self._one(response, 201)

    async def change(self, post_id: str, body: dict[str, Any], timeout_s: float) -> Post:
        path = f"/v1/posts/{post_id}"
        return self._one(await self._send("PATCH", path, json=body, timeout_s=timeout_s))

    async def cancel(self, post_id: str) -> Post:
        return self._one(await self._send("DELETE", f"/v1/posts/{post_id}"))

    async def insights(self, post_id: str, timeout_s: float) -> list[Insight]:
        """The numbers of a post, by the channels it is published on."""
        path = f"/v1/posts/{post_id}/insights"
        response = await self._send("GET", path, timeout_s=timeout_s)
        body = _json_object(response) if response.status_code == 200 else None
        try:
            return [_insight(target) for target in body["insights"]["targets"]]
        except (AttributeError, KeyError, TypeError):
            raise self._failure(response) from None

    def _one(self, response: httpx.Response, status: int = 200) -> Post:
        body = _json_object(response) if response.status_code == status else None
        try:
            return _post(body["post"])
        except (KeyError, TypeError, ValueError):
            raise self._failure(response) from None
