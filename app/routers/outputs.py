import re
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from app.errors import ApiError
from app.files import OUTPUT_TYPES, Files
from app.storage import StoredObject

router = APIRouter(tags=["files"])

NOT_FOUND = "Not found."
RANGE = re.compile(r"bytes=([0-9]{0,15})-([0-9]{0,15})")
FILE_ROUTE: dict[str, Any] = {
    "methods": ["GET", "HEAD"],
    "response_class": Response,
    "responses": {200: {"content": {media_type: {} for media_type in OUTPUT_TYPES.values()}}},
}


def _files(request: Request) -> Files:
    files: Files | None = request.app.state.files
    if files is None:
        raise ApiError(404, NOT_FOUND)
    return files


@router.api_route("/o/{tenant}/{token}/{file_name}", **FILE_ROUTE)
async def output_file(request: Request, tenant: str, token: str, file_name: str) -> Response:
    files = _files(request)
    return await _serve(request, files, await files.find_output(tenant, token, file_name))


@router.api_route("/p/{tenant}/{token}/{file_name}", **FILE_ROUTE)
async def kept_file(request: Request, tenant: str, token: str, file_name: str) -> Response:
    files = _files(request)
    return await _serve(request, files, await files.find_kept(tenant, token, file_name))


def _span(asked: str, size: int) -> tuple[int, int] | None:
    """The first and the last byte a Range header asks for, or None for the whole file. Several
    ranges and malformed ones count as none, as RFC 9110 allows."""
    match = RANGE.fullmatch(asked)
    first, last = match.groups() if match else ("", "")
    if not first and not last or first and last and int(last) < int(first):
        return None
    if first:
        start, end = int(first), min(int(last or size), size - 1)
    else:
        start, end = max(0, size - int(last)), size - 1
    if start >= size:
        raise ApiError(
            416, "The range lies outside the file.", {"Content-Range": f"bytes */{size}"}
        )
    return start, end


async def _serve(request: Request, files: Files, stored: StoredObject | None) -> Response:
    if stored is None:
        raise ApiError(404, NOT_FOUND)

    file_name = stored.key.rpartition("/")[2]
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(stored.size),
        "Content-Disposition": f'inline; filename="{file_name}"',
        "Cache-Control": f"public, max-age={files.seconds_left(stored)}, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    # The type follows the file name, never what the bucket says: only PNGs, JPEGs, PDFs and
    # videos go out.
    media_type = files.output_type(file_name)
    if request.method == "HEAD":
        return Response(media_type=media_type, headers=headers)
    span = _span(request.headers.get("range", ""), stored.size)
    if span is not None:
        headers["Content-Length"] = str(span[1] - span[0] + 1)
        headers["Content-Range"] = f"bytes {span[0]}-{span[1]}/{stored.size}"
    chunks = await files.open_output(stored, span)
    if chunks is None:
        raise ApiError(404, NOT_FOUND)
    return StreamingResponse(
        chunks, 200 if span is None else 206, media_type=media_type, headers=headers
    )
