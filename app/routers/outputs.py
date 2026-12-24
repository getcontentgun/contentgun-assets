from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from app.errors import ApiError
from app.files import Files
from app.storage import StoredObject

router = APIRouter(tags=["files"])

NOT_FOUND = "Not found."
FILE_ROUTE: dict[str, Any] = {
    "methods": ["GET", "HEAD"],
    "response_class": Response,
    "responses": {200: {"content": {"image/png": {}, "application/pdf": {}}}},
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


async def _serve(request: Request, files: Files, stored: StoredObject | None) -> Response:
    if stored is None:
        raise ApiError(404, NOT_FOUND)

    file_name = stored.key.rpartition("/")[2]
    headers = {
        "Content-Length": str(stored.size),
        "Content-Disposition": f'inline; filename="{file_name}"',
        "Cache-Control": f"public, max-age={files.seconds_left(stored)}, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    # The type follows the file name, never what the bucket says: only PNGs and PDFs go out.
    media_type = files.output_type(file_name)
    if request.method == "HEAD":
        return Response(media_type=media_type, headers=headers)
    chunks = await files.open_output(stored)
    if chunks is None:
        raise ApiError(404, NOT_FOUND)
    return StreamingResponse(chunks, media_type=media_type, headers=headers)
