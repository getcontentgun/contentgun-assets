import asyncio
import logging
import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from client import (
    POST_ID,
    Addition,
    AssetsApiError,
    Insight,
    Post,
    PublishClient,
    Target,
    Wording,
)
from errors import AssetsError

logger = logging.getLogger(__name__)

PUBLISH = Wording(
    timeout="The ContentGun publishing service did not answer within {seconds:g} seconds.",
    unreachable="The ContentGun publishing service cannot be reached right now.",
    rejected="The ContentGun publishing service refused this connector; its operator has to fix "
    "that.",
    unexpected="The ContentGun publishing service answered unexpectedly, with HTTP {status}.",
)
TIME_ZONE = "Europe/Berlin"
BERLIN = ZoneInfo(TIME_ZONE)
CHANNELS = {
    "instagram": "Instagram",
    "facebook": "Facebook",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "linkedin": "LinkedIn",
}
MAX_IMAGES = 20
# By the count of the channel, see _length().
MAX_TEXT = {
    "instagram": 2200,
    "facebook": 20_000,
    "tiktok": 4000,
    "youtube": 5000,
    "linkedin": 3000,
}
MAX_TIKTOK_VIDEO_TEXT = 2200
MAX_YOUTUBE_TITLE = 100
MAX_COMMENT = {"instagram": 2200, "facebook": 8000, "linkedin": 1250}
MAX_ALT_TEXT = 1000
MAX_COLLABORATORS = 3
MAX_HASHTAGS = 30
MAX_MENTIONS = 20
MAX_LISTED = 50
EXCERPT = 100
VIDEO_SUFFIX = ".mp4"
PDF_SUFFIX = ".pdf"
IMAGES, VIDEO, PDF = "images", "video", "PDF"
# A post gets a field as soon as one of its channels takes it. The service leaves it out on the
# others, and refuses a post without any such channel.
TAKERS = {
    "alt_texts": ("instagram", "facebook", "linkedin"),
    "first_comment": ("instagram", "facebook", "youtube", "linkedin"),
    "collaborators": ("instagram",),
    "place_id": ("instagram", "facebook"),
    "ai_generated": ("instagram", "facebook", "tiktok", "youtube"),
    "cover": tuple(CHANNELS),
    "tiktok": ("tiktok",),
    "youtube": ("youtube",),
}
EMPTY = {
    "alt_texts": (),
    "first_comment": "",
    "collaborators": (),
    "place_id": "",
    "ai_generated": False,
}
# What a video may be is left to the service, which knows its length and its size. Facebook takes
# the least, so a video it refuses is refused before there is a post elsewhere.
STRICTEST_FIRST = ("facebook", "tiktok", "linkedin", "instagram", "youtube")
# They take their time for images as well, and every platform takes minutes for a video.
SLOW = ("tiktok", "linkedin")
INSIGHT_DAYS = 30
INSIGHTS_AT_ONCE = 4
# Without reach: it counts people, and one who saw two posts would count twice.
SUMMED = ("views", "likes", "comments", "shares", "saves")

# The service publishes at once when the time is now or up to a minute ago.
LEAD = timedelta(minutes=2)
# claude.ai gives up on a tool after 240 seconds.
CALL_S = 200.0
WRITE_S = 120.0
WAIT_S = 60.0
LONG_WAIT_S = 150.0
PAUSE_S = 3.0

MOMENT = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?")
HASHTAG = re.compile(r"(?<![/&])#\w+")
MENTION = re.compile(r"(?<![\w.])@\w+")
TALL = re.compile(r"_9x16_[0-9a-f]+\.png$")

REPEAT = (
    "The post may exist all the same. Repeat exactly the same call within 10 minutes: it creates "
    "no second post. Later, look with list_posts before you create it again."
)
LOOK = "It may have worked all the same: read the post with list_posts and its post_id."
NOT_CONNECTED = (
    "No account is connected for this team. The operator of ContentGun connects one; tell the user."
)
INSIGHTS = (
    "The numbers come from the platforms, those of Instagram, Facebook and TikTok up to 48 hours "
    "late. A missing one is unknown: the platform does not give it, or not yet. YouTube gives "
    "views, likes and comments only, and LinkedIn no numbers for the posts on a profile."
)
NO_TIME = "There was no time left to ask for this post. Ask for fewer days."
NOTES = {
    "publishing": "publishing: the platform has not confirmed the post yet. Look again in a minute "
    "with list_posts and its post_id, and do not publish it again.",
    "failed": "failed: the post is not out on that channel, error says why, and it stays that "
    "way. Once the cause is fixed, create it again for that channel only.",
    "unknown": "unknown: the post may be out, the answer of the platform was lost. The user has to "
    "look at the account before you create it again.",
}
NO_LINK = (
    "published on tiktok without a link: the post is out. TikTok tells the link some minutes "
    "later, and only that of a public post: call get_insights with its post_id then. Never publish "
    "it again for the link."
)
ADDITION_NOTES = {
    "publishing": "comment, ai_label or cover publishing: the post is out, and this is still being "
    "added. Look again in a minute with list_posts and its post_id.",
    "failed": "comment, ai_label or cover failed: the post is out, only this is missing there, and "
    "error says why. The user has to add it by hand on that channel. Never create the post again "
    "for it.",
    "unknown": "comment, ai_label or cover unknown: the post is out, but this may be missing "
    "there. The user has to look at the post and add it by hand if so. Never create the post "
    "again for it.",
}


class TikTok(BaseModel):
    model_config = ConfigDict(extra="forbid")

    privacy: Literal["public", "friends", "followers", "private"] = Field(
        default="public",
        description="Who sees a post with images: everyone, friends who follow each other, the "
        "followers, or only the account itself. A video is always public.",
    )
    comments: bool = Field(default=True, description="Others may comment.")
    duet: bool = Field(
        default=True, description="Others may show the video next to one of their own."
    )
    stitch: bool = Field(
        default=True, description="Others may use a part of the video in one of their own."
    )
    own_brand: bool = Field(
        default=False,
        description="Marks the post as advertising for the own brand. Only when the user says so.",
    )
    paid_partnership: bool = Field(
        default=False,
        description="Marks the post as advertising that somebody else pays for. Only when the "
        "user says so. Not in a private post.",
    )
    cover_at: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = Field(
        default=None,
        description="Only for a video: the second whose picture becomes the cover on TikTok, in "
        "place of cover.",
    )


class YouTube(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(
        default="",
        description=f"The title of the video, one line of at most {MAX_YOUTUBE_TITLE} characters "
        "without < and >. Without one, it is the first line of the text.",
    )
    privacy: Literal["public", "unlisted", "private"] = Field(
        default="public",
        description="Who sees the video: everyone, everyone who has its link, or only the channel "
        "itself.",
    )
    made_for_kids: bool = Field(
        default=False, description="true for a video that is made for children."
    )


# What a post decides for one channel alone, in a field with the name of the channel. The defaults
# are those of the service.
SETTINGS = {"tiktok": TikTok, "youtube": YouTube}


@dataclass(frozen=True)
class Extras:
    """What a post can have besides its text and what it shows. None is not given; in a change, an
    empty value takes the field away, and of tiktok and youtube only what was set changes."""

    alt_texts: Sequence[str] | None = None
    first_comment: str | None = None
    collaborators: Sequence[str] | None = None
    place_id: str | None = None
    ai_generated: bool | None = None
    cover: str | None = None
    tiktok: TikTok | None = None
    youtube: YouTube | None = None

    def given(self) -> dict[str, Any]:
        """What was given, in the form the service stores it."""
        fields = {
            "alt_texts": self.alt_texts and tuple(text.strip() for text in self.alt_texts),
            "first_comment": self.first_comment and self.first_comment.strip(),
            "collaborators": self.collaborators
            and tuple(name.strip().removeprefix("@") for name in self.collaborators),
            "place_id": self.place_id and self.place_id.strip(),
            "ai_generated": self.ai_generated,
            "cover": self.cover and self.cover.strip(),
            "tiktok": self.tiktok and self.tiktok.model_dump(exclude_unset=True) or None,
            "youtube": self.youtube and self.youtube.model_dump(exclude_unset=True) or None,
        }
        return {name: value for name, value in fields.items() if value is not None}


NO_EXTRAS = Extras()


@dataclass(frozen=True)
class Draft:
    """One post to create. Channels with the same text share one. fields holds what it has besides,
    and nothing that is empty or that none of its channels takes."""

    channels: tuple[str, ...]
    text: str
    fields: Mapping[str, Any]


def kind_of(media: Sequence[str]) -> str:
    """What a post shows, as a message names it."""
    if any(url.endswith(VIDEO_SUFFIX) for url in media):
        return VIDEO
    return PDF if any(url.endswith(PDF_SUFFIX) for url in media) else IMAGES


def media_of(images: Sequence[str] | None, video: str | None, pdf: str | None) -> tuple[str, ...]:
    """What a post shows: its images, its one video or its one PDF."""
    if sum(map(bool, (images, video, pdf))) > 1:
        raise AssetsError(
            "A post shows images, a video or a PDF. Pass one of them, and another in a call of its "
            "own."
        )
    if images:
        return tuple(images)
    for url, kind in ((video, VIDEO), (pdf, PDF)):
        if url and kind_of([url]) == kind:
            return (url,)
    raise AssetsError(
        "Pass images, as video the video_url that create_video_upload returned, or as pdf the PDF "
        "that render_carousel returned."
    )


def drafts_of(texts: Mapping[str, str | None], extras: Extras) -> list[Draft]:
    """One post for every different text, with the fields its channels take."""
    channels: dict[str, list[str]] = {}
    for channel, text in texts.items():
        if text and text.strip():
            channels.setdefault(text.strip(), []).append(channel)
    if not channels:
        raise AssetsError(
            f"Pass the text of every channel the post goes to: {_texts(CHANNELS, 'or')}."
        )
    given = {name: value for name, value in extras.given().items() if value}
    drafts = [
        Draft(tuple(names), text, _fields_of(names, given)) for text, names in channels.items()
    ]
    for name in given:
        # Always passed with images, but TikTok has no place for them.
        if name != "alt_texts" and not any(name in draft.fields for draft in drafts):
            raise AssetsError(f"{_nowhere(name)} No post was created.")
    return drafts


def _fields_of(channels: Collection[str], given: Mapping[str, Any]) -> dict[str, Any]:
    fields = {
        name: value
        for name, value in given.items()
        if _is_taken(name, channels, given.get("youtube"))
    }
    # All settings, those that were not given as well: _differing() compares them with a post.
    return fields | {
        name: kind().model_dump() | given.get(name, {})
        for name, kind in SETTINGS.items()
        if name in channels
    }


def _is_taken(name: str, channels: Collection[str], youtube: Mapping[str, Any] | None) -> bool:
    """Whether one of the channels takes a field. YouTube takes no comment on a video that is
    private or made for kids."""
    takers = set(TAKERS[name]) & set(channels)
    if name == "first_comment" and youtube:
        if youtube.get("privacy") == "private" or youtube.get("made_for_kids"):
            takers.discard("youtube")
    return bool(takers)


def _nowhere(name: str) -> str:
    """Why a post cannot have a field that none of its channels takes."""
    if name in SETTINGS:
        return f"{name} holds settings for {CHANNELS[name]}, and this post does not go there."
    if name == "first_comment":
        return (
            "TikTok takes no first_comment, and YouTube none on a video that is private or made "
            "for kids. This post goes nowhere else."
        )
    takers = TAKERS[name]
    has = "has" if len(takers) == 1 else "have"
    return f"Only {_names(takers)} {has} {name}, and this post does not go there."


def _length(channel: str, text: str) -> int:
    """How long a text is by the count of a channel. TikTok and LinkedIn count UTF-16, in which most
    emojis are two characters, and YouTube counts bytes."""
    if channel == "youtube":
        return len(text.encode())
    return len(text.encode("utf-16-le")) // 2 if channel in ("tiktok", "linkedin") else len(text)


def problem_of(
    channels: Collection[str], text: str, media: Sequence[str], fields: Mapping[str, Any]
) -> str | None:
    """Why the service or a platform would refuse the post, as far as it shows beforehand. The
    service leaves the format of the images, the hashtags and the mentions to Instagram, which
    refuses the post when it is due."""
    return (
        _media_problem(channels, media)
        or _text_problem(channels, text, kind_of(media))
        or ("youtube" in channels and _youtube_problem(text, fields.get("youtube") or {}))
        or _fields_problem(channels, media, fields)
        or ("tiktok" in channels and _tiktok_problem(kind_of(media), fields.get("tiktok") or {}))
        or ("instagram" in channels and _instagram_problem(text, media))
        or None
    )


def _media_problem(channels: Collection[str], media: Sequence[str]) -> str | None:
    kind = kind_of(media)
    if kind != IMAGES and len(media) > 1:
        return f"A post with a {kind} shows nothing else."
    if kind == PDF and set(channels) != {"linkedin"}:
        return (
            "Only LinkedIn takes a PDF, so pass linkedin_text alone with it. The other channels "
            "take images or a video, in a post of their own."
        )
    if kind == IMAGES and "youtube" in channels:
        return "YouTube takes a video only, and this post shows images."
    if kind == IMAGES and "linkedin" in channels and len(media) > 1:
        return (
            "LinkedIn takes one image. A carousel goes there as the PDF of render_carousel, in a "
            "post of its own: pass pdf and linkedin_text alone."
        )
    return None


def _exchange_problem(before: Sequence[str], media: Sequence[str] | None) -> str | None:
    """Why a planned post cannot show something else."""
    kind = kind_of(before)
    if media is None or (kind != VIDEO and kind_of(media) == kind):
        return None
    shows = "images" if kind == IMAGES else f"a {kind}"
    fixed = "cannot be changed" if kind == VIDEO else f"only {shows} can replace"
    return f"This post has {shows}, which {fixed}. Cancel the post and plan it anew."


def _text_problem(channels: Collection[str], text: str, kind: str) -> str | None:
    for channel, most in MAX_TEXT.items():
        if channel == "tiktok" and kind == VIDEO:
            most = MAX_TIKTOK_VIDEO_TEXT
        if channel in channels and (length := _length(channel, text)) > most:
            unit = "bytes" if channel == "youtube" else "characters"
            counted = "this text has" if length == len(text) else "by its count this text has"
            return f"{CHANNELS[channel]} takes at most {most} {unit}, and {counted} {length}."
    return None


def _youtube_problem(text: str, settings: Mapping[str, Any]) -> str | None:
    title = settings.get("title", "")
    if any(sign in title for sign in "<>\r\n"):
        return "YouTube takes a title of one line without < and >."
    if any(sign in text for sign in "<>"):
        return "YouTube takes no text with < or >."
    length = _length("tiktok", title or text.strip().partition("\n")[0].strip())
    if length <= MAX_YOUTUBE_TITLE:
        return None
    if title:
        return (
            f"YouTube takes a title of at most {MAX_YOUTUBE_TITLE} characters, and this one has "
            f"{length}."
        )
    return (
        f"YouTube takes a title of at most {MAX_YOUTUBE_TITLE} characters, and the first line of "
        f"the text, which stands in for it, has {length}. Pass a title in youtube."
    )


def _fields_problem(
    channels: Collection[str], media: Sequence[str], fields: Mapping[str, Any]
) -> str | None:
    kind, alt_texts = kind_of(media), fields.get("alt_texts")
    if alt_texts and kind != IMAGES:
        return f"A {kind} has no alt texts. Leave alt_texts out."
    if alt_texts and len(alt_texts) != len(media):
        return (
            f"alt_texts needs one text per image, so {len(media)}, and has {len(alt_texts)}. "
            "Pass an empty one for an image without."
        )
    if fields.get("cover") and kind != VIDEO:
        return "Only a video has a cover. Leave cover out."
    for name in TAKERS:
        if fields.get(name) and not _is_taken(name, channels, fields.get("youtube")):
            return _nowhere(name)
    comment = fields.get("first_comment") or ""
    for channel, most in MAX_COMMENT.items():
        if channel in channels and (length := _length(channel, comment)) > most:
            return (
                f"A comment on {CHANNELS[channel]} takes at most {most} characters, and "
                f"first_comment has {length}."
            )
    return None


def _tiktok_problem(kind: str, settings: Mapping[str, Any]) -> str | None:
    privacy = settings.get("privacy", "public")
    if kind == VIDEO and privacy != "public":
        return (
            "A video on TikTok is always public, TikTok lets no app choose anything else. Leave "
            "privacy out of tiktok, or leave TikTok out."
        )
    if settings.get("paid_partnership") and privacy == "private":
        return "TikTok takes no paid_partnership in a private post."
    if settings.get("cover_at") is not None and kind != VIDEO:
        return "Only a video has a cover. Leave cover_at out of tiktok."
    return None


def _instagram_problem(text: str, media: Sequence[str]) -> str | None:
    for kind, pattern, most in (
        ("hashtags", HASHTAG, MAX_HASHTAGS),
        ("mentions", MENTION, MAX_MENTIONS),
    ):
        found = len(pattern.findall(text))
        if found > most:
            return f"Instagram takes at most {most} {kind}, and this text has {found}."
    tall = [str(number) for number, url in enumerate(media, 1) if TALL.search(url)]
    if tall:
        return (
            f"Instagram takes no 9:16, the format of image {', '.join(tall)}. Render it as 4:5 or "
            "1:1."
        )
    return None


def _berlin(moment: datetime, form: str = "%A %Y-%m-%d %H:%M") -> str:
    return moment.astimezone(BERLIN).strftime(form)


def _midnight(day: date) -> str:
    start = datetime.combine(day, datetime.min.time(), BERLIN)
    return start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _id(value: str) -> str:
    value = value.strip()
    if not POST_ID.fullmatch(value):
        raise AssetsError("post_id must be the id of a post from schedule_post or list_posts.")
    return value


def _listed(names: Iterable[str], word: str = "and") -> str:
    *others, last = names
    return f"{', '.join(others)} {word} {last}" if others else last


def _names(channels: Iterable[str]) -> str:
    return _listed(CHANNELS.get(channel, channel) for channel in channels)


def _texts(channels: Iterable[str], word: str = "and") -> str:
    """The parameters that hold the texts for the channels."""
    return _listed((f"{channel}_text" for channel in channels), word)


def _goes_to(post: Post) -> list[str]:
    return [target.channel for target in post.targets]


def _state(post: Post) -> str:
    channels = ", ".join(f"{target.channel} {target.status}" for target in post.targets)
    return f"due {_berlin(post.publish_at)} {TIME_ZONE} ({channels})"


def _additions(target: Target) -> dict[str, Addition]:
    parts = {"comment": target.comment, "ai_label": target.ai_label, "cover": target.cover}
    return {name: part for name, part in parts.items() if part is not None}


def _start(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= EXCERPT else f"{line[:EXCERPT].rstrip()}…"


def _lacks_link(target: Target) -> bool:
    return (target.channel, target.status) == ("tiktok", "published") and not target.permalink


def _media_count(post: Post) -> dict[str, Any]:
    kind = kind_of(post.media)
    return {"image_count": len(post.media)} if kind == IMAGES else {f"has_{kind.lower()}": True}


def _settings(post: Post, *, whole: bool) -> dict[str, Any]:
    """What a post decides for single channels: all that is set, or what is not the default."""
    shown = {}
    for name, kind in SETTINGS.items():
        defaults = {} if whole else kind().model_dump()
        shown[name] = {
            key: value
            for key, value in (getattr(post, name) or {}).items()
            if value not in (None, "") and value != defaults.get(key)
        }
    return shown


def _shown(post: Post, *, whole: bool = False) -> dict[str, Any]:
    """A post for an answer, without the fields it does not have."""
    channels = []
    for target in post.targets:
        details = {
            "published_at": target.published_at and _berlin(target.published_at),
            "link": target.permalink,
            "error": target.error,
        }
        for name, part in _additions(target).items():
            details[name] = {"status": part.status} | ({"error": part.error} if part.error else {})
        channels.append(
            {"channel": target.channel, "status": target.status}
            | {name: value for name, value in details.items() if value}
        )
    shown = {
        "post_id": post.id,
        "publish_at": _berlin(post.publish_at),
        "channels": channels,
    }
    if whole:
        kind = kind_of(post.media)
        content = {
            "text": post.text,
            kind.lower(): list(post.media) if kind == IMAGES else post.media[0],
            "alt_texts": list(post.alt_texts) if any(post.alt_texts) else None,
            "first_comment": post.first_comment,
        }
    else:
        content = {
            "text_start": _start(post.text),
            **_media_count(post),
            "alt_text_count": len([text for text in post.alt_texts if text]),
            "first_comment_start": _start(post.first_comment),
        }
    content |= {
        "collaborators": list(post.collaborators),
        "place_id": post.place_id,
        "ai_generated": post.ai_generated,
        "cover": post.cover,
        **_settings(post, whole=whole),
    }
    return shown | {name: value for name, value in content.items() if value}


def _measured(post: Post, insights: Sequence[Insight] | AssetsApiError) -> dict[str, Any]:
    """A post with its numbers, or with the reason why there are none."""
    shown = {
        "post_id": post.id,
        "publish_at": _berlin(post.publish_at),
        "text_start": _start(post.text),
        **_media_count(post),
    }
    if isinstance(insights, AssetsApiError):
        return shown | {"error": str(insights)}
    links = {target.channel: target.permalink for target in post.targets}
    channels = []
    for insight in insights:
        details = {"link": links.get(insight.channel), "error": insight.error}
        channels.append(
            {"channel": insight.channel}
            | insight.numbers
            | {name: value for name, value in details.items() if value}
        )
    return shown | {"channels": channels}


def _totals(insights: Iterable[Insight]) -> dict[str, dict[str, int | float]]:
    """The sums of every channel, over the posts it gives numbers for."""
    totals: dict[str, dict[str, int | float]] = {}
    for insight in insights:
        if insight.numbers:
            total = totals.setdefault(insight.channel, {"posts": 0})
            total["posts"] += 1
            for name in SUMMED:
                if name in insight.numbers:
                    total[name] = total.get(name, 0) + insight.numbers[name]
    return totals


def _in_progress(post: Post) -> bool:
    """Whether a channel or something that follows its post has no outcome yet."""
    return any(
        target.status in ("scheduled", "publishing")
        or any(part.status == "publishing" for part in _additions(target).values())
        for target in post.targets
    )


def _file(url: str) -> str:
    """The end of an address, which an output and the copy the service keeps of it share."""
    return "/".join(url.split("/")[-3:])


def _comparable(name: str, value: Any) -> Any:
    """A field in a form in which that of a call and that of a post can be compared."""
    if name == "alt_texts":
        return value if any(value or ()) else None
    if name == "cover":
        return _file(value) if value else None
    if name in SETTINGS:
        return value and {key: value.get(key) for key in SETTINGS[name].model_fields}
    return value or None


def _differing(post: Post, draft: Draft, shared: Collection[str]) -> list[str]:
    """The fields in which an existing post is not the one to create, of those that the channels
    both go to take."""
    return [
        name
        for name, takers in TAKERS.items()
        if set(takers) & set(shared)
        and _comparable(name, draft.fields.get(name)) != _comparable(name, getattr(post, name))
    ]


def _completed(before: Post, given: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """What to send for a change, and the fields the post has after it. The service replaces all
    settings of a channel at once and drops them when the post leaves the channel, but refuses any
    other field that no channel takes any more, so the same request empties it."""
    has = {name: getattr(before, name) for name in TAKERS}
    if not any(before.alt_texts):
        has["alt_texts"] = ()
    changes = dict(given)
    for name in SETTINGS:
        if name in given:
            changes[name] = (has[name] or {}) | given[name]
    fields = has | changes
    if "channels" in given:
        for name in TAKERS.keys() - given.keys():
            if has[name] and not _is_taken(name, given["channels"], fields["youtube"]):
                fields[name] = None
                if name in EMPTY:
                    changes[name] = EMPTY[name]
    if "alt_texts" not in given:
        # The service keeps those of the images that stay, whatever their number is then.
        del fields["alt_texts"]
    return changes, fields


def _is_slow(post: Post) -> bool:
    return kind_of(post.media) == VIDEO or any(channel in SLOW for channel in _goes_to(post))


def _unclear(exc: AssetsApiError) -> bool:
    """Whether the request may have done its work although it failed."""
    return exc.status is None or exc.status < 300 or (exc.status >= 500 and exc.status != 503)


class Publishing:
    """The tools of the publishing service, independent of the SDK. Every time that goes in or
    out is one of Europe/Berlin."""

    def __init__(self, client: PublishClient, clock: Callable[[], float] = time.time):
        self._client = client
        self._clock = clock

    async def list_channels(self, tenant: str) -> dict[str, Any]:
        channels = await self._client.for_tenant(tenant).channels()
        answer = self._times() | {
            "channels": [{"channel": channel, "name": name} for channel, name in channels.items()]
        }
        return answer if channels else answer | {"notes": [NOT_CONNECTED]}

    async def publish_now(
        self,
        tenant: str,
        images: Sequence[str] | None,
        instagram_text: str | None = None,
        facebook_text: str | None = None,
        extras: Extras = NO_EXTRAS,
        video: str | None = None,
        *,
        pdf: str | None = None,
        tiktok_text: str | None = None,
        youtube_text: str | None = None,
        linkedin_text: str | None = None,
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        deadline = self._clock() + CALL_S
        media = media_of(images, video, pdf)
        texts = {
            "instagram": instagram_text,
            "facebook": facebook_text,
            "tiktok": tiktok_text,
            "youtube": youtube_text,
            "linkedin": linkedin_text,
        }
        drafts = drafts_of(texts, extras)
        posts = await self._create(client, tenant, drafts, media, None, deadline)
        return self._answer(await self._settled(client, posts, deadline))

    async def schedule_post(
        self,
        tenant: str,
        images: Sequence[str] | None,
        publish_at: str,
        instagram_text: str | None = None,
        facebook_text: str | None = None,
        extras: Extras = NO_EXTRAS,
        video: str | None = None,
        *,
        pdf: str | None = None,
        tiktok_text: str | None = None,
        youtube_text: str | None = None,
        linkedin_text: str | None = None,
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        deadline = self._clock() + CALL_S
        media = media_of(images, video, pdf)
        texts = {
            "instagram": instagram_text,
            "facebook": facebook_text,
            "tiktok": tiktok_text,
            "youtube": youtube_text,
            "linkedin": linkedin_text,
        }
        drafts = drafts_of(texts, extras)
        moment = self._moment(publish_at)
        return self._answer(await self._create(client, tenant, drafts, media, moment, deadline))

    async def list_posts(
        self,
        tenant: str,
        from_day: date | None = None,
        to_day: date | None = None,
        status: str | None = None,
        post_id: str | None = None,
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        if post_id is not None:
            return self._answer([await client.post(_id(post_id))], whole=True)
        start = from_day or self._now().astimezone(BERLIN).date()
        params = {"from": _midnight(start)}
        if to_day is not None:
            if to_day < start:
                raise AssetsError("to_day lies before from_day, which is today unless you pass it.")
            params["to"] = _midnight(to_day + timedelta(days=1))
        if status is not None:
            params["status"] = status
        posts = await client.posts(params)
        answer = self._answer(posts[:MAX_LISTED])
        if len(posts) > MAX_LISTED:
            more = (
                f"{len(posts) - MAX_LISTED} later posts are not shown. Narrow the list with "
                "from_day, to_day or status."
            )
            answer["notes"] = [*answer.get("notes", []), more]
        return answer

    async def update_post(
        self,
        tenant: str,
        post_id: str,
        publish_at: str | None = None,
        text: str | None = None,
        channels: Sequence[str] | None = None,
        images: Sequence[str] | None = None,
        extras: Extras = NO_EXTRAS,
        pdf: str | None = None,
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        post_id = _id(post_id)
        media = media_of(images, None, pdf) if images or pdf else None
        content = {"text": text, "channels": channels, "media": media}
        changes: dict[str, Any] = {
            name: value for name, value in content.items() if value is not None
        } | extras.given()
        if publish_at is not None:
            changes["publish_at"] = self._moment(publish_at).isoformat()
        if not changes:
            raise AssetsError(
                "Pass what to change: publish_at, text, channels, images, alt_texts, "
                "first_comment, collaborators, place_id, ai_generated, cover, pdf, tiktok or "
                "youtube."
            )
        if changes.keys() != {"publish_at"}:
            before = await client.post(post_id)
            changes, fields = _completed(before, changes)
            problem = _exchange_problem(before.media, media) or problem_of(
                channels or _goes_to(before),
                before.text if text is None else text.strip(),
                media or before.media,
                fields,
            )
            if problem:
                raise AssetsError(f"{problem} The post was not changed.")
        try:
            post = await client.change(post_id, changes, WRITE_S)
        except AssetsApiError as exc:
            raise AssetsError(f"{exc} {LOOK}" if _unclear(exc) else str(exc)) from None
        logger.info(
            "Changed a post tenant=%s post=%s fields=%s", tenant, post.id, ",".join(sorted(changes))
        )
        return self._answer([post])

    async def cancel_post(self, tenant: str, post_id: str) -> dict[str, Any]:
        try:
            post = await self._client.for_tenant(tenant).cancel(_id(post_id))
        except AssetsApiError as exc:
            raise AssetsError(f"{exc} {LOOK}" if _unclear(exc) else str(exc)) from None
        # The service answers 200 as well when the post went out in the same moment.
        if any(target.status != "cancelled" for target in post.targets):
            raise AssetsError(f"The post was not cancelled. It is {_state(post)}.")
        logger.info("Cancelled a post tenant=%s post=%s", tenant, post.id)
        return self._answer([post])

    async def get_insights(
        self,
        tenant: str,
        from_day: date | None = None,
        to_day: date | None = None,
        post_id: str | None = None,
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        deadline = self._clock() + CALL_S
        if post_id is not None:
            posts = [await client.post(_id(post_id))]
            if all(target.status != "published" for target in posts[0].targets):
                raise AssetsError(f"The post has no numbers. It is {_state(posts[0])}.")
        else:
            last = to_day or self._now().astimezone(BERLIN).date()
            first = from_day or last - timedelta(days=INSIGHT_DAYS - 1)
            if last < first:
                raise AssetsError(
                    "to_day, which is today unless you pass it, lies before from_day."
                )
            posts = await client.posts(
                {
                    "from": _midnight(first),
                    "to": _midnight(last + timedelta(days=1)),
                    "status": "published",
                }
            )
        latest = posts[-MAX_LISTED:]
        found = await self._insights(client, latest, deadline)
        failures = [entry for entry in found if isinstance(entry, AssetsApiError)]
        if failures and len(failures) == len(found):
            raise failures[0]
        if post_id is not None and any(map(_lacks_link, latest[0].targets)):
            # With the question for the numbers, the service looks for the link as well.
            with suppress(AssetsApiError):
                latest = [await client.post(latest[0].id)]
        logger.info("Read the numbers of posts tenant=%s posts=%d", tenant, len(latest))
        answer = self._times() | {"posts": list(map(_measured, latest, found))}
        if len(latest) > 1:
            answer["totals"] = _totals(
                insight for entry in found if isinstance(entry, list) for insight in entry
            )
        notes = [INSIGHTS] if posts else ["No post of ContentGun went out in this time."]
        if len(posts) > len(latest):
            notes.append(
                f"These are the latest {len(latest)} of {len(posts)} posts. Narrow the time with "
                "from_day and to_day for the others."
            )
        return answer | {"notes": notes}

    async def _insights(
        self, client: PublishClient, posts: Sequence[Post], deadline: float
    ) -> list[list[Insight] | AssetsApiError]:
        """The numbers of every post, or why there are none. One that fails leaves the others."""
        limit = asyncio.Semaphore(INSIGHTS_AT_ONCE)

        async def ask(post: Post) -> list[Insight] | AssetsApiError:
            async with limit:
                seconds = deadline - self._clock()
                if seconds < 1:
                    return AssetsApiError(NO_TIME)
                try:
                    return await client.insights(post.id, seconds)
                except AssetsApiError as exc:
                    return exc

        return await asyncio.gather(*map(ask, posts))

    async def _create(
        self,
        client: PublishClient,
        tenant: str,
        drafts: Sequence[Draft],
        media: Sequence[str],
        moment: datetime | None,
        deadline: float,
    ) -> list[Post]:
        """Creates the posts one after the other, due at moment or at once without one. What can
        be checked is checked before the first, so that none is left alone."""
        for draft in drafts:
            if problem := problem_of(draft.channels, draft.text, media, draft.fields):
                raise AssetsError(f"{problem} No post was created.")
        if len(drafts) > 1:
            connected = await client.channels()
            wanted = [channel for draft in drafts for channel in draft.channels]
            missing = [channel for channel in wanted if channel not in connected]
            if missing:
                raise AssetsError(
                    f"{_names(missing)} {'is' if len(missing) == 1 else 'are'} not connected for "
                    "this team. No post was created."
                )
        if kind_of(media) == VIDEO:
            drafts = sorted(drafts, key=lambda one: min(map(STRICTEST_FIRST.index, one.channels)))
        posts: list[Post] = []
        for number, draft in enumerate(drafts):
            try:
                post = await self._create_one(client, tenant, draft, media, moment, deadline)
            except AssetsApiError as exc:
                raise AssetsError(self._reason(exc, posts, drafts[number:])) from None
            posts.append(post)
        return posts

    async def _create_one(
        self,
        client: PublishClient,
        tenant: str,
        draft: Draft,
        media: Sequence[str],
        moment: datetime | None,
        deadline: float,
    ) -> Post:
        body = {"text": draft.text, "channels": list(draft.channels), "media": list(media)}
        body |= draft.fields
        if moment is not None:
            body["publish_at"] = moment.isoformat()
        try:
            post = await client.create(body, max(1.0, min(WRITE_S, deadline - self._clock())))
        except AssetsApiError as exc:
            named = POST_ID.search(str(exc)) if exc.status == 409 else None
            if named is None:
                raise
            post = await client.post(named[0])
            self._check_existing(post, draft, moment)
            return post
        logger.info(
            "Created a post tenant=%s post=%s channels=%s %s=%d publish_at=%s",
            tenant,
            post.id,
            ",".join(draft.channels),
            {IMAGES: "images", VIDEO: "videos", PDF: "pdfs"}[kind_of(media)],
            len(media),
            "now" if moment is None else moment.isoformat(),
        )
        return post

    def _check_existing(self, post: Post, draft: Draft, moment: datetime | None) -> None:
        """Refuses the post a 409 names unless it is the one to create: the service compares text,
        media and channel, but neither the time nor the extras, and one shared channel is enough
        for it."""
        now = self._now()
        live = [t.channel for t in post.targets if t.status not in ("failed", "cancelled")]
        missing = [channel for channel in draft.channels if channel not in live]
        shared = [channel for channel in draft.channels if channel in live]
        same_time = post.publish_at <= now if moment is None else post.publish_at == moment
        differing = _differing(post, draft, shared)
        if same_time and not missing and not differing:
            return
        sentences = [
            f"The same text and {kind_of(post.media)} are already in the post {post.id}, "
            f"{_state(post)}, so nothing new was created."
        ]
        if missing:
            are, them = ("is", "it") if len(missing) == 1 else ("are", "them")
            sentences.append(
                f"{_names(missing)} {are} missing there: pass {_texts(missing)} alone to create "
                f"{them}."
            )
        if differing:
            planned = all(target.status == "scheduled" for target in post.targets)
            sentences.append(
                f"It has other values than this call for {', '.join(differing)}: "
                + (
                    "pass them to update_post."
                    if planned and post.publish_at > now
                    else "it is out or on its way, so they cannot be changed here any more. Tell "
                    "the user, and do not create it again."
                )
            )
        if not same_time and post.publish_at > now:
            sentences.append(
                "To publish it now, move it with update_post to three minutes from now."
                if moment is None
                else "To move it, call update_post with the new publish_at."
            )
        raise AssetsApiError(" ".join(sentences), 409)

    def _reason(self, exc: AssetsApiError, created: Sequence[Post], left: Sequence[Draft]) -> str:
        """What became of every post of a call: those that exist, the one that failed, which is the
        first of those that are left, and the others, which were not tried."""
        if not created:
            return f"{exc} {REPEAT}" if _unclear(exc) else str(exc)
        sentences = [
            f"The {_names(_goes_to(post))} post exists as {post.id}, {_state(post)}."
            for post in created
        ]
        sentences.append(f"The {_names(left[0].channels)} post failed: {exc}")
        others = [channel for draft in left[1:] for channel in draft.channels]
        if exc.status == 409:
            if others:
                sentences.append(
                    f"Nothing was created for {_names(others)} yet: pass {_texts(others)} alone."
                )
            return " ".join(sentences)
        if others:
            sentences.append(f"Nothing was created for {_names(others)}.")
        texts = _texts([*left[0].channels, *others])
        # With another video, the same call would create the posts that exist a second time.
        sentences.append(
            f"With that corrected, pass {texts} alone."
            if exc.status == 400
            else "Exactly the same call within 10 minutes creates only what is missing. Later, "
            f"look with list_posts first, then pass {texts} alone."
        )
        return " ".join(sentences)

    async def _settled(
        self, client: PublishClient, posts: Sequence[Post], deadline: float
    ) -> list[Post]:
        """The posts once every channel has an outcome, or as they are when the time is up."""
        current = {post.id: post for post in posts}
        wait = LONG_WAIT_S if any(map(_is_slow, posts)) else WAIT_S
        try:
            async with asyncio.timeout(min(wait, deadline - self._clock())):
                while pending := [post.id for post in current.values() if _in_progress(post)]:
                    await asyncio.sleep(PAUSE_S)
                    for post_id in pending:
                        with suppress(AssetsApiError):
                            current[post_id] = await client.post(post_id)
        except TimeoutError:
            pass
        return list(current.values())

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), UTC)

    def _moment(self, value: str) -> datetime:
        """publish_at in UTC; without an offset it is the local time in Berlin."""
        value = value.strip()
        now = self._now()
        try:
            moment = datetime.fromisoformat(value) if MOMENT.fullmatch(value) else None
        except ValueError:
            moment = None
        if moment is None:
            raise AssetsError(
                "publish_at must be a date and a time as YYYY-MM-DDTHH:MM, the local time in "
                f"{TIME_ZONE}. It is {_berlin(now)} there."
            )
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=BERLIN)
        moment = moment.astimezone(UTC)
        if moment - now < LEAD:
            # Shown without its seconds, it still leaves half a minute for the next call.
            earliest = now + LEAD + timedelta(seconds=90)
            raise AssetsError(
                f"publish_at is {_berlin(moment)} and has to be at least two minutes ahead. It is "
                f"{_berlin(now)} in {TIME_ZONE}, so the earliest is {_berlin(earliest)}."
            )
        return moment

    def _times(self) -> dict[str, Any]:
        return {"now": _berlin(self._now(), "%A %Y-%m-%d %H:%M:%S"), "time_zone": TIME_ZONE}

    def _answer(self, posts: Sequence[Post], *, whole: bool = False) -> dict[str, Any]:
        now = self._now()
        targets = [(post, target) for post in posts for target in post.targets]
        statuses = {target.status for _, target in targets}
        if any(target.status == "scheduled" and post.publish_at <= now for post, target in targets):
            statuses.add("publishing")
        added = {part.status for _, target in targets for part in _additions(target).values()}
        notes = [note for status, note in NOTES.items() if status in statuses]
        notes += [note for status, note in ADDITION_NOTES.items() if status in added]
        if any(_lacks_link(target) for _, target in targets):
            notes.append(NO_LINK)
        answer = self._times() | {"posts": [_shown(post, whole=whole) for post in posts]}
        return answer | {"notes": notes} if notes else answer
