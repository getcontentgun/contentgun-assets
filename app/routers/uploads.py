import asyncio
import logging
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.requests import ClientDisconnect

from app.auth import CurrentTenant
from app.config import settings
from app.errors import STATUS_MESSAGES, ApiError
from app.files import (
    INVALID_UPLOAD_URL,
    OUTPUT_TYPES,
    USED_UPLOAD_URL,
    VIDEO_SUFFIX,
    Files,
    UploadToken,
    storage_missing,
    timestamp,
)
from app.images import readable_size
from app.schemas import (
    UploadRequest,
    UploadResponse,
    UploadTicketResponse,
    VideoInfo,
    VideoUploadResponse,
)
from app.upload_page import done_page, form_page, language_of, page, refusal
from app.video import MAX_BYTES, VideoError, prepare_video

logger = logging.getLogger(__name__)

router = APIRouter(tags=["uploads"])

BATCH_BYTES = 1_048_576
# The disk is not the service's alone, and a database on a full one loses what it writes.
MIN_FREE_BYTES = 2_000_000_000


def _files(request: Request) -> Files:
    files: Files | None = request.app.state.files
    if files is None:
        raise storage_missing("uploads")
    return files


def _language(request: Request) -> str:
    return language_of(request.headers.get("accept-language", ""))


@router.post("/v1/uploads", response_model=UploadTicketResponse, response_model_exclude_none=True)
async def create_upload(
    request: Request, tenant: CurrentTenant, payload: UploadRequest | None = None
) -> UploadTicketResponse:
    files = _files(request)
    if payload is not None and payload.kind == "video":
        video = files.new_video_upload(tenant.name)
        logger.info("Upload URL issued tenant=%s kind=video", tenant.name)
        return UploadTicketResponse(
            upload_url=video.upload_url,
            url=video.url,
            expires_at=timestamp(video.expires_at),
            max_bytes=MAX_BYTES,
        )
    ticket = files.new_upload(tenant.name)
    logger.info("Upload URL issued tenant=%s upload_id=%s", tenant.name, ticket.upload_id)
    return UploadTicketResponse(
        upload_id=ticket.upload_id,
        upload_url=ticket.url,
        expires_at=timestamp(ticket.expires_at),
        max_bytes=settings.max_image_bytes,
    )


def _checked_token(
    request: Request, files: Files, token: str, expired_too: bool = False
) -> UploadToken:
    checked = files.check_upload_token(token, expired_too)
    if request.app.state.tenants.find(checked.tenant) is None:
        raise ApiError(403, INVALID_UPLOAD_URL)
    return checked


async def _body(request: Request, limit: int, too_large: str) -> AsyncIterator[bytes]:
    """The body as it arrives, refused as soon as it is over the limit."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise ApiError(413, too_large)
    size = 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise ApiError(413, too_large)
            yield chunk
    except ClientDisconnect:
        raise ApiError(400, "The upload broke off.") from None


def _write(file: BinaryIO, data: bytes) -> None:
    if shutil.disk_usage(file.name).free < MIN_FREE_BYTES:
        logger.warning("Video refused: less than %d bytes free on the disk", MIN_FREE_BYTES)
        raise ApiError(503, STATUS_MESSAGES[503])
    file.write(data)


async def _save_body(request: Request, path: Path, too_large: str) -> None:
    batch = bytearray()
    with path.open("wb") as file:
        async for chunk in _body(request, MAX_BYTES, too_large):
            batch += chunk
            if len(batch) >= BATCH_BYTES:
                await asyncio.to_thread(_write, file, batch)
                batch = bytearray()
        await asyncio.to_thread(_write, file, batch)


@router.put("/u/{token}", status_code=201, response_model=UploadResponse | VideoUploadResponse)
async def receive_upload(request: Request, token: str) -> UploadResponse | VideoUploadResponse:
    files = _files(request)
    checked = _checked_token(request, files, token)
    if checked.is_video:
        return await _receive_video(request, files, checked)
    limit = settings.max_image_bytes
    too_large = f"An upload must be at most {readable_size(limit)}."
    data = b"".join([chunk async for chunk in _body(request, limit, too_large)])
    saved = await files.save_upload(checked.tenant, checked.upload_id, data)
    logger.info(
        "Upload received tenant=%s upload_id=%s kind=%s bytes=%d",
        checked.tenant,
        saved.upload_id,
        saved.kind,
        saved.size,
    )
    return UploadResponse(
        upload_id=saved.upload_id,
        kind=saved.kind,
        content_type=saved.content_type,
        bytes=saved.size,
        expires_at=timestamp(saved.expires_at),
    )


async def _receive_video(
    request: Request, files: Files, checked: UploadToken
) -> VideoUploadResponse:
    language = _language(request)
    if await files.find_video(checked.tenant, checked.upload_id) is not None:
        raise ApiError(409, USED_UPLOAD_URL)
    with TemporaryDirectory(prefix="video-") as folder:
        source = Path(folder, "source")
        await _save_body(request, source, refusal(language, VideoError("too_large")))
        try:
            video, path = await asyncio.to_thread(prepare_video, source, Path(folder, "prepared"))
        except VideoError as exc:
            logger.info("Video refused tenant=%s reason=%s", checked.tenant, exc.reason)
            raise ApiError(400, refusal(language, exc)) from None
        saved = await files.save_video(checked.tenant, checked.upload_id, path, video)
    # Without the upload id: the URL of the video follows from it.
    logger.info(
        "Upload received tenant=%s kind=video seconds=%s size=%dx%d bytes=%d",
        checked.tenant,
        video.seconds,
        video.width,
        video.height,
        saved.size,
    )
    return VideoUploadResponse(
        url=saved.url,
        content_type=OUTPUT_TYPES[VIDEO_SUFFIX],
        bytes=saved.size,
        video=VideoInfo(**vars(video)),
        expires_at=timestamp(saved.expires_at),
    )


@router.get("/u/{token}", response_class=HTMLResponse)
async def upload_page(request: Request, token: str) -> HTMLResponse:
    """The page where a person without a key uploads the video of an upload URL."""
    files, language = _files(request), _language(request)
    try:
        checked = _checked_token(request, files, token, expired_too=True)
    except ApiError as exc:
        return page(language, "invalid", exc.status_code)
    if not checked.is_video:
        raise ApiError(405, STATUS_MESSAGES[405], {"Allow": "PUT"})
    try:
        stored = await files.find_video(checked.tenant, checked.upload_id)
    except ApiError as exc:
        return page(language, "unavailable", exc.status_code)
    if stored is not None:
        return done_page(language, stored.url, stored.video, files.ttl_hours)
    if not checked.seconds_left:
        return page(language, "expired", 403)
    return form_page(language, checked.seconds_left)
