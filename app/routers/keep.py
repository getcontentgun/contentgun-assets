import logging

from fastapi import APIRouter, Request

from app.auth import KeepingTenant
from app.files import Files, storage_missing, timestamp
from app.schemas import KeepRequest, KeptFileResponse, VideoInfo

logger = logging.getLogger(__name__)

router = APIRouter(tags=["files"])


@router.post("/v1/files/keep", response_model=KeptFileResponse, response_model_exclude_none=True)
async def keep_file(
    request: Request, tenant: KeepingTenant, payload: KeepRequest
) -> KeptFileResponse:
    files: Files | None = request.app.state.files
    if files is None:
        raise storage_missing("kept files")
    kept = await files.keep_output(tenant.name, payload.url, payload.until, payload.jpeg)
    logger.info("File kept tenant=%s until=%s", tenant.name, timestamp(kept.expires_at))
    video = None if kept.video is None else VideoInfo(**vars(kept.video))
    return KeptFileResponse(
        url=kept.url, jpeg_url=kept.jpeg_url, expires_at=kept.expires_at, video=video
    )
