import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeVar
from weakref import WeakValueDictionary

from app.errors import ApiError
from app.images import classify_upload
from app.jpeg import as_jpeg
from app.storage import Storage, StorageError, StoredObject, s3_storage, storage_settings
from app.templating import NAME
from app.video import Video

T = TypeVar("T")

Kind = Literal["image", "icon"]

OUTPUTS = "outputs"
UPLOADS = "uploads"
POSTS = "posts"
POSTS_DAYS = 200
MAX_KEEP_DAYS = POSTS_DAYS - 1
EXPIRES = "expires-at"
KIND = "kind"
UPLOAD_URL_SECONDS = 15 * 60
VIDEO_URL_SECONDS = 60 * 60
OUTPUT_TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")
PNG_SUFFIX = ".png"
JPEG_SUFFIX = ".jpg"
VIDEO_SUFFIX = ".mp4"
OUTPUT_TYPES = {
    PNG_SUFFIX: "image/png",
    JPEG_SUFFIX: "image/jpeg",
    ".pdf": "application/pdf",
    VIDEO_SUFFIX: "video/mp4",
}
OUTPUT_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}\.(?:png|pdf|mp4)")
# A JPEG is never an output, only a second copy of a PNG that is kept for a post.
KEPT_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}\.(?:png|jpg|pdf|mp4)")
UPLOAD_ID = re.compile(r"up_[A-Za-z0-9_-]{24}")
VIDEO_ID = re.compile(r"vd_[A-Za-z0-9_-]{32}")
SIGNATURE = re.compile(r"[A-Za-z0-9_-]{43}")
SECONDS = re.compile(r"[0-9]{1,12}")
TOKEN_CONTEXT = b"contentgun-assets upload urls v1"
UNAVAILABLE = "The file storage is not available, retry later."
INVALID_UPLOAD_URL = "The upload URL is not valid."
EXPIRED_UPLOAD_URL = "The upload URL has expired. Ask for a new one with POST /v1/uploads."
USED_UPLOAD_URL = "The upload URL has been used already. Ask for a new one with POST /v1/uploads."


def now() -> float:
    return time.time()


def timestamp(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def storage_missing(feature: str) -> ApiError:
    return ApiError(501, f"Storage is not configured on this server, so {feature} cannot be used.")


async def _run(function: Callable[..., T], *args) -> T:
    try:
        return await asyncio.to_thread(function, *args)
    except StorageError:
        raise ApiError(503, UNAVAILABLE) from None


def _expired(stored: StoredObject) -> bool:
    raw = stored.metadata.get(EXPIRES, "")
    # An object without a readable expiry was not written by the service and is never served.
    return not SECONDS.fullmatch(raw) or int(raw) <= now()


def _video_of(stored: StoredObject) -> Video | None:
    """The length and the size of a stored video, or None for any other file."""
    values = stored.metadata
    if "seconds" not in values:
        return None
    return Video(float(values["seconds"]), int(values["width"]), int(values["height"]))


def _video_file(upload_id: str) -> tuple[str, str]:
    """The random part and the file name of the output an uploaded video becomes. Both follow
    from the id, so its URL is known before the video is there."""
    token = upload_id.removeprefix("vd_")
    return token, f"video_{hashlib.sha256(token.encode('ascii')).hexdigest()[:8]}{VIDEO_SUFFIX}"


@dataclass(frozen=True)
class SavedOutput:
    url: str
    expires_at: int
    size: int


@dataclass(frozen=True)
class KeptOutput:
    url: str
    expires_at: int
    video: Video | None
    jpeg_url: str | None = None


@dataclass(frozen=True)
class UploadTicket:
    upload_id: str
    url: str
    expires_at: int


@dataclass(frozen=True)
class VideoTicket:
    upload_url: str
    url: str
    expires_at: int


@dataclass(frozen=True)
class UploadToken:
    """What an upload URL names."""

    tenant: str
    upload_id: str
    expires_at: int

    @property
    def is_video(self) -> bool:
        return VIDEO_ID.fullmatch(self.upload_id) is not None

    @property
    def seconds_left(self) -> int:
        return max(0, self.expires_at - int(now()))


@dataclass(frozen=True)
class StoredVideo:
    url: str
    video: Video


@dataclass(frozen=True)
class SavedUpload:
    upload_id: str
    kind: Kind
    content_type: str
    size: int
    expires_at: int


class Files:
    """Outputs, the copies kept for a post, and uploads in the bucket: where they lie, how long
    they live, and the signed URLs that let a caller without a key upload one file."""

    def __init__(self, storage: Storage, public_url: str, ttl_hours: int, secret: str):
        self.storage = storage
        self.ttl_hours = ttl_hours
        self._public_url = public_url.rstrip("/")
        self._key = hmac.new(secret.encode("utf-8"), TOKEN_CONTEXT, hashlib.sha256).digest()
        self._keeping: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @property
    def _ttl_seconds(self) -> int:
        return self.ttl_hours * 3600

    async def save_output(
        self, tenant: str, file_name: str, data: bytes, content_type: str
    ) -> SavedOutput:
        token = secrets.token_urlsafe(24)
        expires = int(now()) + self._ttl_seconds
        key = f"{OUTPUTS}/{tenant}/{token}/{file_name}"
        await _run(self.storage.put, key, data, content_type, {EXPIRES: str(expires)})
        url = f"{self._public_url}/o/{tenant}/{token}/{file_name}"
        return SavedOutput(url=url, expires_at=expires, size=len(data))

    async def find_output(self, tenant: str, token: str, file_name: str) -> StoredObject | None:
        return await self._find(OUTPUTS, OUTPUT_NAME, tenant, token, file_name)

    async def find_kept(self, tenant: str, token: str, file_name: str) -> StoredObject | None:
        return await self._find(POSTS, KEPT_NAME, tenant, token, file_name)

    async def _find(
        self, prefix: str, names: re.Pattern[str], tenant: str, token: str, file_name: str
    ) -> StoredObject | None:
        if not (
            NAME.fullmatch(tenant) and OUTPUT_TOKEN.fullmatch(token) and names.fullmatch(file_name)
        ):
            return None
        stored = await _run(self.storage.head, f"{prefix}/{tenant}/{token}/{file_name}")
        if stored is None or _expired(stored):
            return None
        return stored

    async def open_output(
        self, stored: StoredObject, span: tuple[int, int] | None = None
    ) -> Iterator[bytes] | None:
        opened = await _run(self.storage.open, stored.key, span)
        return None if opened is None else opened[1]

    async def keep_output(
        self, tenant: str, url: str, until: int, jpeg: bool = False
    ) -> KeptOutput:
        """Keeps the output behind a URL until a time, as a copy whose key follows from that URL.
        Asking again therefore finds the copy even when the output is gone, and prolongs it. An
        earlier time never shortens it, since two posts may use one output. With jpeg, a PNG is
        kept as a JPEG as well, for as long as its copy."""
        path = url.removeprefix(f"{self._public_url}/o/{tenant}/")
        token, _, file_name = path.partition("/")
        if path == url or not (OUTPUT_TOKEN.fullmatch(token) and OUTPUT_NAME.fullmatch(file_name)):
            raise ApiError(400, f"The URL is no output of tenant {tenant!r}.")
        # contentgun-publish takes an error that begins with "jpeg:" for a version without JPEGs.
        if jpeg and not file_name.endswith(PNG_SUFFIX):
            raise ApiError(400, "Only a PNG can be kept as a JPEG as well.")
        if until <= now():
            raise ApiError(400, "until must be in the future.")
        if until > now() + MAX_KEEP_DAYS * 86_400:
            raise ApiError(400, f"until must be at most {MAX_KEEP_DAYS} days ahead.")

        kept_url = f"{self._public_url}/p/{tenant}/{path}"
        # Two calls at once would both find no copy yet, and the later write would win, even with
        # the earlier time. The variable keeps the lock alive, which the dictionary holds weakly.
        lock = self._keeping.setdefault(kept_url, asyncio.Lock())
        jpeg_url = kept_url.removesuffix(PNG_SUFFIX) + JPEG_SUFFIX if jpeg else None
        async with lock:
            stored = await self.find_kept(tenant, token, file_name)
            if stored is not None and int(stored.metadata[EXPIRES]) >= until:
                until = int(stored.metadata[EXPIRES])
            else:
                # The bucket copies an output by itself, a copy is prolonged through this service.
                stored = await self.find_output(tenant, token, file_name) or stored
                if stored is None or not await self._write_kept(
                    stored, tenant, token, file_name, until
                ):
                    raise self._nothing_to_keep(file_name)
            if jpeg:
                await self._keep_jpeg(tenant, token, file_name, until)
        return KeptOutput(kept_url, until, _video_of(stored), jpeg_url)

    async def _write_kept(
        self, source: StoredObject, tenant: str, token: str, file_name: str, until: int
    ) -> bool:
        """Writes the copy from the output, or anew from itself once the output is gone."""
        target = f"{POSTS}/{tenant}/{token}/{file_name}"
        content_type = self.output_type(file_name)
        metadata = {**source.metadata, EXPIRES: str(until)}
        if source.key == target:
            return await _run(self.storage.rewrite, target, content_type, metadata)
        return await _run(self.storage.copy, source.key, target, content_type, metadata)

    async def _keep_jpeg(self, tenant: str, token: str, file_name: str, until: int) -> None:
        """Makes the JPEG of a kept PNG, or makes it anew when it would expire before the PNG."""
        jpeg_name = file_name.removesuffix(PNG_SUFFIX) + JPEG_SUFFIX
        stored = await self.find_kept(tenant, token, jpeg_name)
        if stored is not None and int(stored.metadata[EXPIRES]) >= until:
            return
        folder = f"{POSTS}/{tenant}/{token}"
        png = await _run(self.storage.get, f"{folder}/{file_name}")
        if png is None:
            raise self._nothing_to_keep(file_name)
        data = await asyncio.to_thread(as_jpeg, png)
        metadata = {EXPIRES: str(until)}
        await _run(
            self.storage.put, f"{folder}/{jpeg_name}", data, OUTPUT_TYPES[JPEG_SUFFIX], metadata
        )

    def _nothing_to_keep(self, file_name: str) -> ApiError:
        if file_name.endswith(VIDEO_SUFFIX):
            return ApiError(
                404,
                "The video has not been uploaded yet or has expired. A video is available for "
                f"{self.ttl_hours} hours after its upload.",
            )
        return ApiError(
            404,
            "The output does not exist or has expired. An output is available for "
            f"{self.ttl_hours} hours after it was rendered.",
        )

    @staticmethod
    def output_type(file_name: str) -> str:
        return OUTPUT_TYPES[file_name[file_name.rfind(".") :]]

    @staticmethod
    def seconds_left(stored: StoredObject) -> int:
        return max(0, int(stored.metadata[EXPIRES]) - int(now()))

    def _signature(self, message: str) -> str:
        digest = hmac.new(self._key, message.encode("ascii"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def _upload_url(self, tenant: str, upload_id: str, expires: int) -> str:
        message = f"{tenant}.{upload_id}.{expires}"
        return f"{self._public_url}/u/{message}.{self._signature(message)}"

    def new_upload(self, tenant: str) -> UploadTicket:
        upload_id = f"up_{secrets.token_urlsafe(18)}"
        expires = int(now()) + UPLOAD_URL_SECONDS
        url = self._upload_url(tenant, upload_id, expires)
        return UploadTicket(upload_id=upload_id, url=url, expires_at=expires)

    def new_video_upload(self, tenant: str) -> VideoTicket:
        """A URL that takes one video, and the URL of the output the video becomes."""
        upload_id = f"vd_{secrets.token_urlsafe(24)}"
        expires = int(now()) + VIDEO_URL_SECONDS
        return VideoTicket(
            upload_url=self._upload_url(tenant, upload_id, expires),
            url=self._video_url(tenant, upload_id),
            expires_at=expires,
        )

    def _video_url(self, tenant: str, upload_id: str) -> str:
        return f"{self._public_url}/o/{tenant}/{'/'.join(_video_file(upload_id))}"

    def check_upload_token(self, token: str, expired_too: bool = False) -> UploadToken:
        """What a token names, once its signature and its expiry are checked."""
        parts = token.split(".")
        if len(parts) != 4:
            raise ApiError(403, INVALID_UPLOAD_URL)
        tenant, upload_id, expires, signature = parts
        if not (
            NAME.fullmatch(tenant)
            and (UPLOAD_ID.fullmatch(upload_id) or VIDEO_ID.fullmatch(upload_id))
            and SECONDS.fullmatch(expires)
            and SIGNATURE.fullmatch(signature)
        ):
            raise ApiError(403, INVALID_UPLOAD_URL)
        expected = self._signature(f"{tenant}.{upload_id}.{expires}")
        if not hmac.compare_digest(expected, signature):
            raise ApiError(403, INVALID_UPLOAD_URL)
        checked = UploadToken(tenant, upload_id, int(expires))
        if not checked.seconds_left and not expired_too:
            raise ApiError(403, EXPIRED_UPLOAD_URL)
        return checked

    async def save_upload(self, tenant: str, upload_id: str, data: bytes) -> SavedUpload:
        kind, content_type = classify_upload(data)
        key = f"{UPLOADS}/{tenant}/{upload_id}"
        if await _run(self.storage.head, key) is not None:
            raise ApiError(409, USED_UPLOAD_URL)
        expires = int(now()) + self._ttl_seconds
        await _run(self.storage.put, key, data, content_type, {EXPIRES: str(expires), KIND: kind})
        return SavedUpload(
            upload_id=upload_id,
            kind=kind,
            content_type=content_type,
            size=len(data),
            expires_at=expires,
        )

    async def find_video(self, tenant: str, upload_id: str) -> StoredVideo | None:
        """The video that came in under an upload id."""
        stored = await self.find_output(tenant, *_video_file(upload_id))
        video = None if stored is None else _video_of(stored)
        return None if video is None else StoredVideo(self._video_url(tenant, upload_id), video)

    async def save_video(
        self, tenant: str, upload_id: str, path: Path, video: Video
    ) -> SavedOutput:
        """Stores a checked video as an output, so that a post can use it like a rendered card."""
        if await self.find_video(tenant, upload_id) is not None:
            raise ApiError(409, USED_UPLOAD_URL)
        expires = int(now()) + self._ttl_seconds
        metadata = {
            EXPIRES: str(expires),
            "seconds": str(video.seconds),
            "width": str(video.width),
            "height": str(video.height),
        }
        key = f"{OUTPUTS}/{tenant}/{'/'.join(_video_file(upload_id))}"
        with path.open("rb") as file:
            await _run(self.storage.put, key, file, OUTPUT_TYPES[VIDEO_SUFFIX], metadata)
        url = self._video_url(tenant, upload_id)
        return SavedOutput(url=url, expires_at=expires, size=path.stat().st_size)

    def uploads_of(self, tenant: str) -> "TenantUploads":
        return TenantUploads(self, tenant)


class TenantUploads:
    """The uploads one tenant may use in a request: its own, unexpired, of the right kind."""

    def __init__(self, files: Files, tenant: str):
        self._files = files
        self._tenant = tenant

    async def find(self, upload_id: str, kind: Kind) -> StoredObject:
        field = f"{kind}_upload"
        if not UPLOAD_ID.fullmatch(upload_id):
            raise ApiError(400, f"Field {field!r} must be an upload id from POST /v1/uploads.")
        key = f"{UPLOADS}/{self._tenant}/{upload_id}"
        stored = await _run(self._files.storage.head, key)
        if stored is None or _expired(stored):
            raise ApiError(
                400,
                f"Unknown upload {upload_id!r}. An upload is kept for "
                f"{self._files.ttl_hours} hours after it arrives.",
            )
        stored_kind = stored.metadata.get(KIND)
        if stored_kind != kind:
            other = "icon" if kind == "image" else "image"
            raise ApiError(
                400, f"Upload {upload_id!r} is an {other}, so send it as {other}_upload."
            )
        return stored

    async def read(self, upload_id: str, kind: Kind) -> bytes:
        stored = await self.find(upload_id, kind)
        data = await _run(self._files.storage.get, stored.key)
        if data is None:
            raise ApiError(400, f"Unknown upload {upload_id!r}.")
        return data


def configured_files() -> Files | None:
    """The files of the bucket the settings name, or None when no storage is configured."""
    config = storage_settings()
    if config is None:
        return None
    return Files(s3_storage(config), config.public_files_url, config.ttl_hours, config.secret_key)
