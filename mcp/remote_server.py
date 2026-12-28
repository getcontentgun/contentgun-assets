import argparse
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime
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
from client import AssetsClient, PublishClient, TranscribeClient
from errors import AssetsError, ConfigError
from login import Logins
from login_pages import add_login_routes
from logs import configure_logging
from mailer import Mailer, mailer_for
from oauth import REQUIRED_SCOPE, SCOPES, Provider
from publishing import (
    INSIGHT_DAYS,
    MAX_ALT_TEXT,
    MAX_COLLABORATORS,
    MAX_COMMENT,
    MAX_HASHTAGS,
    MAX_IMAGES,
    MAX_LISTED,
    MAX_MENTIONS,
    MAX_TEXT,
    MAX_TIKTOK_VIDEO_TEXT,
    MAX_YOUTUBE_TITLE,
    PUBLISH,
    Extras,
    Publishing,
    TikTok,
    YouTube,
)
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

{LIMITS} A carousel has at most {MAX_CAROUSEL_SLIDES} slides."""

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

PUBLISH_INSTRUCTIONS = """ \
publish_now and schedule_post bring rendered images, a video or the PDF of a carousel to the \
team's accounts on Instagram, Facebook, TikTok, YouTube and LinkedIn, at once or at a planned \
time; for a video, create_video_upload gives the user a link to upload it. list_channels shows \
which accounts are connected and the current time, list_posts, update_post and cancel_post manage \
the posts, and get_insights shows how they did. Publish and plan nothing before the user has seen \
the texts, the images, the video or the PDF, the accounts, the time and everything else that will \
be public, such as a cover or a first comment, and has agreed. Every time is in Europe/Berlin."""

LIST_CHANNELS = """\
Show the accounts that ContentGun publishes to for the signed-in team, on Instagram, Facebook, \
TikTok, YouTube and LinkedIn, and the current time in Europe/Berlin. A channel that is not in the \
answer is not connected: offer no post there. Call it before the first post of a conversation, so \
that you can name the accounts to the user, and whenever you need the current time, for example \
for "in 15 minutes"."""

CREATE_VIDEO_UPLOAD = """\
Get a link where the user uploads one video for a post; the chat itself takes no videos. Show the \
user upload_page as a link, to be opened on the computer or the phone that has the video. The page \
takes one MP4 or MOV within an hour: 3 seconds to 15 minutes, at most 300 MB and 1920 pixels wide. \
A video that does not fit is refused there at once, with the reason. Upright in 9:16 is best. Two \
channels take less: for Facebook the video also has to be from 9:16 to 16:9, at least 540 pixels \
on the shorter side and at most 90 seconds long, and for TikTok at most 10 minutes long. Say so \
together with the link when the post goes there. Wait until the user says that the video is \
uploaded, then pass video_url as video to publish_now or schedule_post, within 24 hours after the \
upload.

Only when the video is a file in your code execution environment, run command there instead, with \
the path of the file in place of FILE. If it cannot reach the host, give the user the link."""

POST_CONTENT = f"""\
A post shows images, one video or one PDF, never a mix of them.

images takes the URLs of PNGs that render_card or render_carousel returned for this team, within \
24 hours after rendering: not the PDF and no other address. One image makes a single post, 2 to \
{MAX_IMAGES} make a carousel in their order. Images go to Instagram, Facebook and TikTok, and a \
single one also to LinkedIn.

video takes the video_url from create_video_upload, once the user has uploaded the video, within \
24 hours. It goes to every channel. cover is the picture that stands for the video before it \
plays: the URL of a PNG from render_card, best in 9:16. Offer one when a template of the team has \
that format; without a cover, the platform takes a frame of the video. Facebook takes less than \
the others: only videos from 9:16 to 16:9, at least 540 pixels on the shorter side and at most 90 \
seconds long. When a channel refuses the video, tell the user why and offer to post it on the \
others.

pdf takes the PDF that render_carousel returned with pdf, within 24 hours. It goes to LinkedIn \
alone, which shows it as a carousel. A carousel for Instagram and LinkedIn therefore takes two \
calls with the same time: images with instagram_text, and pdf with linkedin_text. Before the \
first of them, check that both channels are connected and show the user both posts.

A post keeps what it shows and its cover once it is created, however far ahead it is planned.

The texts go by channel, and the post goes only to the channels that get one: instagram_text, \
facebook_text, tiktok_text, youtube_text and linkedin_text. The same text makes one post for its \
channels. Different texts make several posts with the same images or video at the same time, each \
with a post_id of its own.

Instagram takes images from 4:5 to 1.91:1, so no 9:16, and crops a carousel to the format of its \
first image. It allows {MAX_TEXT["instagram"]} characters, {MAX_HASHTAGS} hashtags and \
{MAX_MENTIONS} mentions.

TikTok allows {MAX_TEXT["tiktok"]} characters with images and {MAX_TIKTOK_VIDEO_TEXT} with a \
video. A video is always public there; who sees images is up to privacy in tiktok. Never set \
own_brand or paid_partnership on your own: they mark the post as advertising, which only the user \
can tell.

YouTube takes a video only. youtube_text is its description, without < and >, and youtube holds \
its title and who sees it. Without a title, the first line of the text becomes the title, so it \
may have at most {MAX_YOUTUBE_TITLE} characters then.

LinkedIn posts on the profile of the person who connected it, not on a company page, and for \
everyone to see. It allows {MAX_TEXT["linkedin"]} characters. The first line of the text is the \
title of a PDF.

Always pass alt_texts with images, and never with a video or a PDF. You know what is on the \
images, so write them yourself, in the language of the post, without asking the user. The other \
fields are only for what the user wants, and a channel that does not have one gets the post \
without it: first_comment stands under the post everywhere but on TikTok; for a different comment \
on each channel, make one call per channel. collaborators exist on Instagram only, place_id on \
Instagram and Facebook, and ai_generated everywhere but on LinkedIn. Never guess a place_id, the \
user has to give it to you. Set ai_generated only when the user wants the label."""

SEEN = """\
the images, the video or the PDF, the names of the accounts and, where the post has them, the \
cover, the first comment, the collaborators, the place, the title on YouTube and who sees the \
post on TikTok and YouTube"""

NO_SECOND_POST = """\
If the call ends without a clear answer, repeat exactly the same call within 10 minutes: it \
creates no second post. Later, look with list_posts first."""

PUBLISH_NOW = f"""\
Publish rendered images, an uploaded video or the PDF of a carousel right now on the team's \
accounts on Instagram, Facebook, TikTok, YouTube and LinkedIn. The post is public at once, and no \
tool can take it back. Call it only after the user has seen the final texts, {SEEN}, and has then \
agreed to publish now; a request to write or to render a post, or an uploaded video, is not that \
agreement. For a later time, use schedule_post. A post that is planned already goes out sooner \
with update_post: published here, it would appear twice.

{POST_CONTENT}

The tool waits up to a minute for the outcome, and up to two and a half with a video, on TikTok \
and on LinkedIn. It returns the status of every channel, with the link once the post is out. Give \
the user the links. Where a channel, its first comment (comment), its AI label (ai_label) or its \
cover (cover) is still in progress, failed or unknown, or a link is missing, notes in the answer \
says what to do; never publish again on your own.

{NO_SECOND_POST}"""

SCHEDULE_POST = f"""\
Plan one post with rendered images, an uploaded video or the PDF of a carousel for the team's \
accounts on Instagram, Facebook, TikTok, YouTube and LinkedIn. It goes out by itself at \
publish_at, a video and any post on TikTok some minutes later, once the platform has processed \
it: tell the user so. Call it only after the user has seen the time, the texts, {SEEN}, and has \
agreed. For several posts, such as a whole day, first show the user the complete plan once, with \
all of that for every post; after the user's OK, make one call per post without asking again.

{POST_CONTENT}

Returns the post_id and the time of every post. Tell the user that time; it is in Europe/Berlin.

{NO_SECOND_POST}"""

LIST_POSTS = f"""\
List the team's posts in the order of their time, planned and published, from today on unless \
from_day says otherwise, at most {MAX_LISTED}. Every post comes with its post_id, its time in \
Europe/Berlin, the status and the link of every channel, the start of its text and of its first \
comment, the number of its images and of their alt texts or has_video or has_pdf, its cover, \
collaborators, place_id and ai_generated, and of tiktok and youtube what is not the default; what \
a post does not have is left out. With post_id, the answer is that one post with its whole text, \
first comment and alt texts, the URLs of its images, its video or its PDF, and all of tiktok and \
youtube: read a post that way before you change it. The answer also has the current time.

scheduled waits for its time, publishing is on its way, published is out, and cancelled was called \
off. Once a channel is published, comment, ai_label and cover tell the same about its first \
comment, its AI label and its cover. What to do about failed and unknown is in notes."""

UPDATE_POST = """\
Change a planned post: pass its post_id and only what changes. It works while every channel is \
scheduled and the post is due in more than a minute. Call it only after the user has seen the \
change and agreed to it. A call with different texts made several posts: to move it, move all of \
them.

An empty value takes cover, alt_texts, first_comment, collaborators or place_id away, and false \
the AI label. Of tiktok and youtube, only what you pass changes. When images change, pass \
alt_texts for all of them: a new image has none otherwise. pdf replaces the PDF of a post that \
has one. A video cannot be changed, and neither images nor a PDF turn into something else: cancel \
the post and plan it anew.

channels takes all channels the post goes to from then on. The post loses what none of them has, \
such as collaborators without Instagram or tiktok without TikTok.

To publish a planned post right away, set publish_at to three minutes after the current time from \
list_channels.

To change the text or the first comment on only one of several channels, set channels to the \
others, then plan this one anew with schedule_post, with everything the post had."""

CANCEL_POST = """\
Call off a planned post, so that it does not go out. Call it only when the user wants that. It \
works while every channel is scheduled. A call with different texts made several posts: cancel all \
of them. A post that is out can only be deleted on the platform itself."""

GET_INSIGHTS = f"""\
Show how the team's posts did: views, reach, likes, comments, shares and saves on every channel, \
for one post_id or for the posts from from_day to to_day, by default those of the last \
{INSIGHT_DAYS} days, at most the latest {MAX_LISTED}. Only posts made with ContentGun are in it, \
and neither the followers nor the numbers of the whole account.

totals adds up the posts of each channel, all but reach: that counts people, and the same people \
see several posts. Compare numbers of the same channel only, every platform counts differently: on \
Facebook, likes are all reactions. The numbers come from the platforms. Those of Instagram, \
Facebook and TikTok are up to 48 hours late, YouTube gives views, likes and comments only, and \
LinkedIn none. A missing number is unknown, and error says why a post or a channel has none. Tell \
the user what stands out instead of reading out every number.

For a public post on TikTok that is out without a link, call it with its post_id: it brings the \
link along once TikTok tells it."""

READS = ToolAnnotations(read_only_hint=True, open_world_hint=True)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
CHANGES = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)
WHOAMI = ToolAnnotations(read_only_hint=True, open_world_hint=False)
HANDLE = "The account's handle, for example @contentgun. Never filled in for you."
FORMAT = "'4:5' (1080x1350), '1:1' (1080x1080) or '9:16' (1080x1920), as the template offers."

Images = Annotated[
    list[str] | None,
    Field(
        min_length=1,
        max_length=MAX_IMAGES,
        description="The URLs of the PNGs from render_card or render_carousel, in their order. "
        "Leave it out for a video or a PDF.",
    ),
]
Video = Annotated[
    str | None,
    Field(
        description="Instead of images: the video_url from create_video_upload, once the user has "
        "uploaded the video."
    ),
]
Pdf = Annotated[
    str | None,
    Field(
        description="Instead of images, for LinkedIn alone: the URL of the PDF from "
        "render_carousel."
    ),
]
Cover = Annotated[
    str | None,
    Field(
        description="Only for a video: the URL of a PNG from render_card, best in 9:16, that "
        "stands for the video before it plays."
    ),
]
InstagramText = Annotated[
    str | None,
    Field(description="The caption on Instagram. Leave it out for a post that does not go there."),
]
FacebookText = Annotated[
    str | None,
    Field(description="The text on Facebook. Leave it out for a post that does not go there."),
]
TikTokText = Annotated[
    str | None,
    Field(description="The caption on TikTok. Leave it out for a post that does not go there."),
]
YouTubeText = Annotated[
    str | None,
    Field(
        description="The description of the video on YouTube. Leave it out for a post that does "
        "not go there."
    ),
]
LinkedInText = Annotated[
    str | None,
    Field(description="The text on LinkedIn. Leave it out for a post that does not go there."),
]
AltTexts = Annotated[
    list[Annotated[str, Field(max_length=MAX_ALT_TEXT)]] | None,
    Field(
        max_length=MAX_IMAGES,
        description="Only for images. What each image shows, for people who cannot see it: one "
        f"text per image in the order of images, each at most {MAX_ALT_TEXT} characters, with the "
        "words on a card. An empty text for an image without one.",
    ),
]
FirstComment = Annotated[
    str | None,
    Field(
        max_length=MAX_COMMENT["facebook"],
        description="A public comment that the account itself writes under the post right after it "
        f"is out, at most {MAX_COMMENT['facebook']} characters, with Instagram "
        f"{MAX_COMMENT['instagram']} and with LinkedIn {MAX_COMMENT['linkedin']}. TikTok takes "
        "none.",
    ),
]
Collaborators = Annotated[
    list[str] | None,
    Field(
        max_length=MAX_COLLABORATORS,
        description="User names on Instagram, at most "
        f"{MAX_COLLABORATORS}. Instagram invites them to show the post as theirs, too.",
    ),
]
PlaceId = Annotated[
    str | None,
    Field(
        description="The place of the post: the number of a Facebook page that has an address, as "
        "text."
    ),
]
AiGenerated = Annotated[bool | None, Field(description="true labels the post as made with AI.")]
TikTokSettings = Annotated[
    TikTok | None,
    Field(
        description="Only for a post on TikTok. What you leave out has its default, and in a "
        "change it stays as it is."
    ),
]
YouTubeSettings = Annotated[
    YouTube | None,
    Field(
        description="Only for a post on YouTube. What you leave out has its default, and in a "
        "change it stays as it is."
    ),
]
PostId = Annotated[str, Field(description="The post_id, as schedule_post or list_posts gives it.")]
PUBLISH_AT = (
    "When the post goes out, as YYYY-MM-DDTHH:MM in the local time of Europe/Berlin. Leave the "
    "offset out, the server knows summer and winter time; a time with an offset is taken as it is. "
    "At least two minutes ahead. For a time relative to now, take now from list_channels."
)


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


def _add_publish_tools(server: MCPServer, publishing: Publishing, tools: RemoteTools) -> None:
    @server.tool(description=LIST_CHANNELS, annotations=READS, structured_output=True)
    async def list_channels() -> dict[str, Any]:
        return await _run(publishing.list_channels(_tenant()))

    @server.tool(description=CREATE_VIDEO_UPLOAD, annotations=WRITES, structured_output=True)
    async def create_video_upload() -> dict[str, Any]:
        return await _run(tools.create_video_upload(_tenant()))

    @server.tool(description=PUBLISH_NOW, annotations=CHANGES, structured_output=True)
    async def publish_now(
        images: Images = None,
        video: Video = None,
        pdf: Pdf = None,
        cover: Cover = None,
        instagram_text: InstagramText = None,
        facebook_text: FacebookText = None,
        tiktok_text: TikTokText = None,
        youtube_text: YouTubeText = None,
        linkedin_text: LinkedInText = None,
        alt_texts: AltTexts = None,
        first_comment: FirstComment = None,
        collaborators: Collaborators = None,
        place_id: PlaceId = None,
        ai_generated: AiGenerated = None,
        tiktok: TikTokSettings = None,
        youtube: YouTubeSettings = None,
    ) -> dict[str, Any]:
        extras = Extras(
            alt_texts,
            first_comment,
            collaborators,
            place_id,
            ai_generated,
            cover,
            tiktok,
            youtube,
        )
        return await _run(
            publishing.publish_now(
                _tenant(),
                images,
                instagram_text,
                facebook_text,
                extras,
                video,
                pdf=pdf,
                tiktok_text=tiktok_text,
                youtube_text=youtube_text,
                linkedin_text=linkedin_text,
            )
        )

    @server.tool(description=SCHEDULE_POST, annotations=WRITES, structured_output=True)
    async def schedule_post(
        publish_at: Annotated[str, Field(description=PUBLISH_AT)],
        images: Images = None,
        video: Video = None,
        pdf: Pdf = None,
        cover: Cover = None,
        instagram_text: InstagramText = None,
        facebook_text: FacebookText = None,
        tiktok_text: TikTokText = None,
        youtube_text: YouTubeText = None,
        linkedin_text: LinkedInText = None,
        alt_texts: AltTexts = None,
        first_comment: FirstComment = None,
        collaborators: Collaborators = None,
        place_id: PlaceId = None,
        ai_generated: AiGenerated = None,
        tiktok: TikTokSettings = None,
        youtube: YouTubeSettings = None,
    ) -> dict[str, Any]:
        extras = Extras(
            alt_texts,
            first_comment,
            collaborators,
            place_id,
            ai_generated,
            cover,
            tiktok,
            youtube,
        )
        return await _run(
            publishing.schedule_post(
                _tenant(),
                images,
                publish_at,
                instagram_text,
                facebook_text,
                extras,
                video,
                pdf=pdf,
                tiktok_text=tiktok_text,
                youtube_text=youtube_text,
                linkedin_text=linkedin_text,
            )
        )

    @server.tool(description=LIST_POSTS, annotations=READS, structured_output=True)
    async def list_posts(
        from_day: Annotated[
            date | None,
            Field(description="The first day in Europe/Berlin, as YYYY-MM-DD. Defaults to today."),
        ] = None,
        to_day: Annotated[
            date | None,
            Field(description="The last day, which is included. Without it there is no end."),
        ] = None,
        status: Annotated[
            Literal["scheduled", "publishing", "published", "failed", "unknown", "cancelled"]
            | None,
            Field(description="Only posts with this status on at least one channel."),
        ] = None,
        post_id: Annotated[
            str | None,
            Field(description="Return this one post in full. The other parameters do not count."),
        ] = None,
    ) -> dict[str, Any]:
        return await _run(publishing.list_posts(_tenant(), from_day, to_day, status, post_id))

    @server.tool(description=UPDATE_POST, annotations=CHANGES, structured_output=True)
    async def update_post(
        post_id: PostId,
        publish_at: Annotated[str | None, Field(description=PUBLISH_AT)] = None,
        text: Annotated[
            str | None, Field(description="The whole new text, on every channel of this post.")
        ] = None,
        channels: Annotated[
            list[Literal["instagram", "facebook", "tiktok", "youtube", "linkedin"]] | None,
            Field(min_length=1, description="The channels the post goes out on from now on."),
        ] = None,
        images: Annotated[
            list[str] | None,
            Field(
                min_length=1,
                max_length=MAX_IMAGES,
                description="All images of the post in their new order: URLs that list_posts "
                "returns for this post_id, new ones from render_card or render_carousel, or both.",
            ),
        ] = None,
        pdf: Annotated[
            str | None,
            Field(
                description="The new PDF of a post that shows one: its URL from render_carousel."
            ),
        ] = None,
        cover: Cover = None,
        alt_texts: AltTexts = None,
        first_comment: FirstComment = None,
        collaborators: Collaborators = None,
        place_id: PlaceId = None,
        ai_generated: AiGenerated = None,
        tiktok: TikTokSettings = None,
        youtube: YouTubeSettings = None,
    ) -> dict[str, Any]:
        extras = Extras(
            alt_texts,
            first_comment,
            collaborators,
            place_id,
            ai_generated,
            cover,
            tiktok,
            youtube,
        )
        return await _run(
            publishing.update_post(
                _tenant(), post_id, publish_at, text, channels, images, extras, pdf
            )
        )

    @server.tool(description=CANCEL_POST, annotations=CHANGES, structured_output=True)
    async def cancel_post(post_id: PostId) -> dict[str, Any]:
        return await _run(publishing.cancel_post(_tenant(), post_id))

    @server.tool(description=GET_INSIGHTS, annotations=READS, structured_output=True)
    async def get_insights(
        from_day: Annotated[
            date | None,
            Field(
                description="The first day in Europe/Berlin, as YYYY-MM-DD. Defaults to "
                f"{INSIGHT_DAYS} days up to to_day."
            ),
        ] = None,
        to_day: Annotated[
            date | None,
            Field(description="The last day, which is included. Defaults to today."),
        ] = None,
        post_id: Annotated[
            str | None,
            Field(description="The numbers of this one post. The days do not count then."),
        ] = None,
    ) -> dict[str, Any]:
        return await _run(publishing.get_insights(_tenant(), from_day, to_day, post_id))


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
    instructions = INSTRUCTIONS
    if config.transcribe is not None:
        instructions += TRANSCRIBE_INSTRUCTIONS
    if config.publish is not None:
        instructions += PUBLISH_INSTRUCTIONS
    server = MCPServer(
        "contentgun",
        title="ContentGun",
        instructions=instructions,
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
    tools = RemoteTools(AssetsClient(config, transport, wording=REMOTE))
    _add_tools(server, tools)
    if config.transcribe is not None:
        client = TranscribeClient(config.transcribe, transport, wording=TRANSCRIBE)
        _add_transcribe_tool(server, Transcriptions(client))
    if config.publish is not None:
        client = PublishClient(config.publish, transport, wording=PUBLISH)
        _add_publish_tools(server, Publishing(client, clock), tools)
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
    if config.publish is not None:
        logger.info("Publishing through %s", config.publish.base_url)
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
