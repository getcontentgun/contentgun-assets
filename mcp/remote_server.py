import argparse
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar
from urllib.parse import urlsplit

import httpx
import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from uvicorn.config import LOGGING_CONFIG

from accounts import Accounts
from cards import (
    CAROUSEL_CLOSING,
    CAROUSEL_CONTENT,
    CAROUSEL_COVER,
    CAROUSEL_WRITING,
    CODE,
    CODE_FIELD,
    DEFAULT_PAGINATION,
    HIGHLIGHT_LINES_FIELD,
    ICON_NAME_FIELD,
    ICONS,
    LANGUAGE_FIELD,
    LIMITS,
    LINE_NUMBERS_FIELD,
    LIST_TEMPLATES,
    MAX_CAROUSEL_SLIDES,
    CarouselClosing,
    CarouselCover,
)
from client import AssetsClient, TranscribeClient
from errors import AssetsError, ConfigError
from login import Logins
from login_pages import add_login_routes
from logs import configure_logging
from mailer import Mailer, mailer_for
from oauth import REQUIRED_SCOPE, SCOPES, Provider
from remote_config import RemoteConfig, load_remote_config
from remote_tools import REMOTE, TRANSCRIBE, ContentSlide, RemoteTools, Result, Transcriptions
from version import __version__

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_PORT = 8020
CLAUDE_ORIGINS = ("https://claude.ai", "https://claude.com")
GRACEFUL_SHUTDOWN_S = 3
KEEP_ALIVE_S = 130
QUIET_LOGGERS = ("httpx", "mcp")

INSTRUCTIONS = """\
ContentGun renders social media cards and Instagram carousels with the templates of the \
signed-in team. When the user asks for help, what ContentGun can do or for examples, call \
guide. list_templates shows the templates and their fields. render_card renders one \
card, render_carousel a whole carousel; both return URLs, a preview image for you to check the \
result, and a curl command that downloads the files: look at the preview, run the command in \
your code execution environment and share the downloaded files with the user, so that they see \
the result in the chat, and give the user the URLs. To put an image file from the conversation \
on a card, call create_upload, run the curl command it returns in your code execution \
environment, then pass the upload_id. whoami shows which address and team are signed in."""

GUIDE = f"""\
Show what ContentGun can do for the signed-in team: a few sentences on how it works, every \
template with its description and sample texts, and the example carousel of each bundle with \
the request that makes it. Call it when the user asks what ContentGun can do, how it works or \
for help, or wants examples.

Answer with a short overview in the user's language: how_it_works in a few sentences, then for \
each template one example request that the user can copy, written from its samples, which \
mentions the photo the user adds when the template accepts_image, and for each example carousel \
its prompt. The templates {CAROUSEL_COVER}, {CAROUSEL_CONTENT} and {CAROUSEL_CLOSING} make up \
the carousel and get no request of their own. Offer to render an example: a card with \
render_card and the samples of its template, the example carousel with render_carousel, its \
slides and its bundle. Do not explain how to set up ContentGun: the user is already connected."""

CREATE_UPLOAD = """\
Get a URL that takes one image or icon file for a card. Run the returned command in your code \
execution environment, with the path of the file in place of FILE; files the user attached to \
the conversation are usually below /mnt/user-data/uploads/. Then pass upload_id to render_card \
or to a slide of render_carousel: as image_upload for a PNG, JPEG or WebP, as icon_upload for an \
SVG. The URL takes one file, up to max_bytes, within 15 minutes. If the command cannot reach the \
host, the code execution environment may not reach this domain: tell the user that it has to be \
added under "Additional allowed domains" in the settings of Claude, and show the exact output of \
the command."""

GRAPHIC_SOURCES = f"""\
A template that accepts an image takes image_url, a public https address of a PNG, JPEG or WebP, \
or image_upload, the upload_id of a file sent with create_upload. A template that accepts an \
icon takes icon_name, icon_svg, icon_url or icon_upload. list_templates reports both as \
accepts_image and accepts_icon. Pass at most one of these six.

{ICONS} Only for a template that lists no icons, draw a pictogram yourself as icon_svg, the \
markup of an SVG with a viewBox and without text, or pass icon_url or icon_upload."""

SHOW_IN_CHAT = """\
The preview is for you to check the result; it does not appear in your answer. The answer ends \
with a curl command that downloads the files: run it in your code execution environment and \
share the downloaded files with the user, so that they see the result in the chat. Without a \
code execution environment, give the user the URLs. If the command cannot reach the host of the \
URLs, give the user the URLs, and tell them once in the conversation that the result appears in \
the chat when that host is added under "Additional allowed domains" in the settings of Claude."""

RENDER_CARD = f"""\
Render one card as a PNG. Returns its URL, a preview and a command that downloads the card.

{SHOW_IN_CHAT}

{LIMITS} What reads well: a headline of about six words and a subline of about eight; the full \
limits fit, but look like a wall of text.

The handle is never filled in: pass the account's handle, for example @contentgun. \
template is a template id from list_templates, written bundle/template; without one the service \
uses the team's default template. Every template's description says what it is for and how to \
fill its fields. Fields other than headline, subline and handle go into extra_fields.

{GRAPHIC_SOURCES}

{CODE}

For a carousel, use render_carousel."""

RENDER_CAROUSEL = f"""\
Render an Instagram carousel: the cover first, one content slide per entry in slides, the \
closing slide last. The slides use the templates {CAROUSEL_COVER}, {CAROUSEL_CONTENT} and \
{CAROUSEL_CLOSING} of one bundle. Every slide gets the same format and handle; the content and \
closing slides show the pagination, the cover shows a swipe arrow. Returns the URL of every \
slide, in order, one preview image with all slides, and a command that downloads every slide. \
With pdf, the same slides also come as one PDF, one page each, which LinkedIn takes as a \
document post, and the command downloads it as well.

{SHOW_IN_CHAT}

{CAROUSEL_WRITING}

A content slide can carry a graphic under its text: a pictogram, drawn in the accent color or, \
with icon_color 'text', in the text color; or a picture shown as it is, from image_url or \
image_upload. {ICONS} Only for a content slide whose template lists no icons, draw the pictogram \
yourself as icon_svg or pass icon_url or icon_upload, and give either every content slide one or \
none of them.

{LIMITS} A carousel has at most {MAX_CAROUSEL_SLIDES} slides; Instagram's publishing API takes \
at most 10."""

TRANSCRIBE_INSTRUCTIONS = """ \
transcribe_audio turns a recording of speech into plain text: call it, then run the two commands \
it returns in your code execution environment."""

TRANSCRIBE_AUDIO = """\
Transcribe a recording of speech, such as a meeting, an interview or a voice memo, into plain \
text. The tool takes no file: it returns a URL for one recording and two commands for your code \
execution environment, without which it cannot be used.

First run upload_command with the path of the recording in place of FILE; files the user \
attached to the conversation are usually below /mnt/user-data/uploads/. The recording may have up \
to max_bytes bytes and max_seconds seconds, and the URL takes it until expires_at. The command \
prints the answer and its HTTP status: "status": "processing" means the transcription has \
started, "ok": false comes with the reason in "error".

Then run fetch_command. It asks every 15 seconds for up to three minutes, saves the answer as \
result_file and prints the HTTP status and the status of the transcription. With "processing", \
run the same command again: a long meeting takes several minutes. With "done", result_file holds \
the transcript as "text". With "failed", it holds the reason as "error": tell the user.

A transcript can have tens of thousands of words: read "text" from result_file with code and work \
on it there instead of printing it whole, and save it as a text file when the user wants the \
transcript itself.

If a command prints HTTP 000 or cannot reach the host, the code execution environment may not \
reach this domain: tell the user that it has to be added under "Additional allowed domains" in \
the settings of Claude, and show the exact output of the command."""

READS = ToolAnnotations(read_only_hint=True, open_world_hint=True)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
WHOAMI = ToolAnnotations(read_only_hint=True, open_world_hint=False)
HANDLE = "The account's handle, for example @contentgun. Never filled in for you."
FORMAT = "'4:5' (1080x1350), '1:1' (1080x1080) or '9:16' (1080x1920), as the template offers."


def _moment(seconds: Any) -> str | None:
    if not isinstance(seconds, int | float):
        return None
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _hosts(public_url: str) -> list[str]:
    """The Host headers the public address arrives with, with and without the default port."""
    parts = urlsplit(public_url)
    default = 443 if parts.scheme == "https" else 80
    host = parts.netloc.rsplit(":", 1)[0] if parts.port is not None else parts.netloc
    hosts = [parts.netloc]
    if parts.port is None:
        hosts.append(f"{parts.netloc}:{default}")
    elif parts.port == default:
        hosts.append(host)
    return hosts


def _tenant() -> str:
    token = get_access_token()
    tenant = None if token is None else (token.claims or {}).get("tenant")
    if not isinstance(tenant, str):
        raise ToolError("Nobody is signed in.")
    return tenant


async def _run(call: Awaitable[T]) -> T:
    try:
        return await call
    except AssetsError as exc:
        raise ToolError(str(exc)) from None


def _content(result: Result) -> list[str | Image]:
    if result.preview is None:
        return [result.summary]
    return [result.summary, Image(data=result.preview, format="jpeg")]


def _add_tools(server: MCPServer, tools: RemoteTools) -> None:
    @server.tool(
        description="Show which address and team are signed in to ContentGun, and until when.",
        annotations=WHOAMI,
        structured_output=True,
    )
    async def whoami() -> dict[str, Any]:
        token = get_access_token()
        if token is None:
            raise ToolError("Nobody is signed in.")
        claims = token.claims or {}
        return {
            "email": token.subject,
            "tenant": claims.get("tenant"),
            "signed_in_at": _moment(claims.get("signed_in_at")),
            "access_expires_at": _moment(token.expires_at),
        }

    @server.tool(description=LIST_TEMPLATES, annotations=READS, structured_output=True)
    async def list_templates() -> dict[str, Any]:
        return await _run(tools.list_templates(_tenant()))

    @server.tool(description=GUIDE, annotations=READS, structured_output=True)
    async def guide() -> dict[str, Any]:
        return await _run(tools.guide(_tenant()))

    @server.tool(description=CREATE_UPLOAD, annotations=WRITES, structured_output=True)
    async def create_upload() -> dict[str, Any]:
        return await _run(tools.create_upload(_tenant()))

    @server.tool(description=RENDER_CARD, annotations=WRITES, structured_output=False)
    async def render_card(
        headline: Annotated[
            str | None,
            Field(
                description="The headline, up to 140 characters, for a template that declares "
                "headline; list_templates says which templates require it."
            ),
        ] = None,
        subline: Annotated[
            str | None,
            Field(description="The second line, for a template that declares subline."),
        ] = None,
        handle: Annotated[str | None, Field(description=HANDLE)] = None,
        template: Annotated[
            str | None,
            Field(
                description="A template id from list_templates, written bundle/template. "
                "Defaults to the team's default template."
            ),
        ] = None,
        format: Annotated[str | None, Field(description=FORMAT)] = None,
        image_url: Annotated[
            str | None,
            Field(description="A public https address of a PNG, JPEG or WebP."),
        ] = None,
        image_upload: Annotated[
            str | None,
            Field(description="The upload_id of a PNG, JPEG or WebP sent with create_upload."),
        ] = None,
        icon_svg: Annotated[
            str | None,
            Field(
                description="The markup of an SVG pictogram you draw yourself, with a viewBox "
                "and without text."
            ),
        ] = None,
        icon_url: Annotated[
            str | None, Field(description="A public https address of an SVG pictogram.")
        ] = None,
        icon_upload: Annotated[
            str | None, Field(description="The upload_id of an SVG sent with create_upload.")
        ] = None,
        icon_name: Annotated[str | None, Field(description=ICON_NAME_FIELD)] = None,
        code: Annotated[str | None, Field(description=CODE_FIELD)] = None,
        language: Annotated[str | None, Field(description=LANGUAGE_FIELD)] = None,
        line_numbers: Annotated[bool | None, Field(description=LINE_NUMBERS_FIELD)] = None,
        highlight_lines: Annotated[
            list[int] | None, Field(description=HIGHLIGHT_LINES_FIELD)
        ] = None,
        extra_fields: Annotated[
            dict[str, str] | None,
            Field(description="Further fields the template declares, such as body or cta."),
        ] = None,
    ) -> list[str | Image]:
        result = await _run(
            tools.render_card(
                _tenant(),
                headline=headline,
                subline=subline,
                handle=handle,
                template=template,
                format=format,
                extra_fields=extra_fields,
                image_url=image_url,
                image_upload=image_upload,
                icon_svg=icon_svg,
                icon_url=icon_url,
                icon_upload=icon_upload,
                icon_name=icon_name,
                code=code,
                language=language,
                line_numbers=line_numbers,
                highlight_lines=highlight_lines,
            )
        )
        return _content(result)

    @server.tool(description=RENDER_CAROUSEL, annotations=WRITES, structured_output=False)
    async def render_carousel(
        cover: Annotated[CarouselCover, Field(description="The first slide.")],
        slides: Annotated[
            list[ContentSlide],
            Field(
                min_length=1,
                max_length=MAX_CAROUSEL_SLIDES - 2,
                description="The content slides between cover and closing slide, in order.",
            ),
        ],
        closing: Annotated[CarouselClosing, Field(description="The last slide.")],
        handle: Annotated[str | None, Field(description=HANDLE)] = None,
        format: Annotated[
            str | None,
            Field(description="'4:5' (1080x1350, the default) or '1:1' (1080x1080)."),
        ] = None,
        pagination: Annotated[
            str,
            Field(
                description="The page indicator on content and closing slides, with {page} and "
                "{pages} as placeholders: '{page}/{pages}' gives 2/7, '{page} von {pages}' "
                "gives 2 von 7. An empty string leaves it out."
            ),
        ] = DEFAULT_PAGINATION,
        icon_color: Annotated[
            Literal["accent", "text"] | None,
            Field(
                description="The color of every pictogram: 'accent', the bundle's accent color "
                "and the default, or 'text', the text color."
            ),
        ] = None,
        pdf: Annotated[
            bool,
            Field(
                description="Also render all slides as one PDF, one page per slide, for a "
                "LinkedIn document post."
            ),
        ] = False,
        bundle: Annotated[
            str | None,
            Field(
                description="The bundle whose carousel templates render the slides, as listed "
                "by list_templates. Needed only when several of the team's bundles offer "
                "carousels."
            ),
        ] = None,
    ) -> list[str | Image]:
        result = await _run(
            tools.render_carousel(
                _tenant(),
                cover=cover,
                slides=slides,
                closing=closing,
                handle=handle,
                format=format,
                pagination=pagination,
                icon_color=icon_color,
                pdf=pdf,
                bundle=bundle,
            )
        )
        return _content(result)


def _add_transcribe_tool(server: MCPServer, transcriptions: Transcriptions) -> None:
    @server.tool(description=TRANSCRIBE_AUDIO, annotations=WRITES, structured_output=True)
    async def transcribe_audio(
        language: Annotated[
            str | None,
            Field(
                description="The language of the recording as a BCP-47 code such as de-DE, or "
                "several separated by commas when the speakers switch, such as de-DE,en-US. "
                "Leave it out to have the language detected."
            ),
        ] = None,
    ) -> dict[str, Any]:
        return await _run(transcriptions.transcribe_audio(_tenant(), language))


def build_app(
    config: RemoteConfig,
    *,
    mailer: Mailer | None = None,
    clock: Callable[[], float] = time.time,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Starlette:
    """The ASGI app. Raises ConfigError when the tenants file is invalid."""
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    if config.tenants_file is not None:
        accounts = Accounts.from_file(config.tenants_file)
    else:
        accounts = Accounts.from_addresses(config.emails)
    logins = Logins(accounts, clock)
    provider = Provider(config, accounts, logins, clock)
    server = MCPServer(
        "contentgun",
        title="ContentGun",
        instructions=INSTRUCTIONS + (TRANSCRIBE_INSTRUCTIONS if config.transcribe else ""),
        version=__version__,
        log_level="WARNING",
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=config.public_url,
            resource_server_url=config.resource_url,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=list(SCOPES), default_scopes=list(SCOPES)
            ),
            revocation_options=RevocationOptions(enabled=False),
            required_scopes=[REQUIRED_SCOPE],
            validate_token_resource=True,
        ),
    )
    _add_tools(server, RemoteTools(AssetsClient(config, transport, wording=REMOTE)))
    if config.transcribe is not None:
        client = TranscribeClient(config.transcribe, transport, wording=TRANSCRIBE)
        _add_transcribe_tool(server, Transcriptions(client))
    add_login_routes(server, logins, provider.finish, config, mailer or mailer_for(config))

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True, "service": "contentgun-mcp", "version": __version__})

    return server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=_hosts(config.public_url),
            allowed_origins=[config.origin, *CLAUDE_ORIGINS],
        ),
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="The remote MCP server of ContentGun.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    arguments = parser.parse_args(argv)
    try:
        config = load_remote_config()
        configure_logging(config.log_format)
        app = build_app(config)
    except ConfigError as exc:
        sys.exit(f"contentgun MCP server: {exc}")
    if config.smtp is None:
        logger.warning(
            "MCP_MAIL=console: sign-in codes go to this log instead of a mailbox. "
            "Use it for development only."
        )
    logger.info("Serving %s, rendering through %s", config.public_url, config.base_url)
    if config.transcribe is not None:
        logger.info("Transcribing through %s", config.transcribe.base_url)
    uvicorn.run(
        app,
        host=arguments.host,
        port=arguments.port,
        log_level="info",
        # Without a config of its own uvicorn adds no handler, so its lines reach the JSON one.
        log_config=None if config.log_format == "json" else LOGGING_CONFIG,
        # The access log would show query strings, and the sign-in carries its id in one.
        access_log=False,
        # Claude holds one request open for minutes; a deploy must not wait for it.
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        # Longer than the two minutes Caddy keeps an idle upstream connection, so Caddy never
        # sends a request into a connection uvicorn has just closed.
        timeout_keep_alive=KEEP_ALIVE_S,
        server_header=False,
    )


if __name__ == "__main__":
    main()
