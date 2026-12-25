import asyncio
import logging
import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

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
CHANNELS = {"instagram": "Instagram", "facebook": "Facebook"}
MAX_IMAGES = 20
MAX_TEXT = {"instagram": 2200, "facebook": 20_000}
MAX_COMMENT = {"instagram": 2200, "facebook": 8000}
MAX_ALT_TEXT = 1000
MAX_COLLABORATORS = 3
MAX_HASHTAGS = 30
MAX_MENTIONS = 20
MAX_LISTED = 50
EXCERPT = 100
VIDEO_SUFFIX = ".mp4"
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
VIDEO_WAIT_S = 150.0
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
    "The numbers are those of Meta and up to 48 hours late. A missing one is unknown: Meta does "
    "not give it, or not yet."
)
NO_TIME = "There was no time left to ask for this post. Ask for fewer days."
NOTES = {
    "publishing": "publishing: Meta has not confirmed the post yet. Look again in a minute with "
    "list_posts and its post_id, and do not publish it again.",
    "failed": "failed: the post is not out on that channel, error says why, and it stays that "
    "way. Once the cause is fixed, create it again for that channel only.",
    "unknown": "unknown: the post may be out, the answer of Meta was lost. The user has to look "
    "at the account before you create it again.",
}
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


@dataclass(frozen=True)
class Extras:
    """What a post can have besides its text and its images or its video. None is not given; in a
    change, an empty value takes the field away."""

    alt_texts: Sequence[str] | None = None
    first_comment: str | None = None
    collaborators: Sequence[str] | None = None
    place_id: str | None = None
    ai_generated: bool | None = None
    cover: str | None = None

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
        }
        return {name: value for name, value in fields.items() if value is not None}


NO_EXTRAS = Extras()


@dataclass(frozen=True)
class Draft:
    """One post to create. Different texts for the two channels make two of them. fields holds the
    extras it has, and none that is empty."""

    channels: tuple[str, ...]
    text: str
    fields: Mapping[str, Any]


def media_of(images: Sequence[str] | None, video: str | None) -> tuple[str, ...]:
    """What a post shows: its images, or its one video."""
    if images and video:
        raise AssetsError("A post has either images or a video. Pass one of them.")
    if images:
        return tuple(images)
    if video and has_video([video]):
        return (video,)
    raise AssetsError("Pass images, or as video the video_url that create_video_upload returned.")


def has_video(media: Sequence[str]) -> bool:
    return any(url.endswith(VIDEO_SUFFIX) for url in media)


def drafts_of(instagram_text: str | None, facebook_text: str | None, extras: Extras) -> list[Draft]:
    texts = {
        channel: text.strip()
        for channel, text in (("instagram", instagram_text), ("facebook", facebook_text))
        if text and text.strip()
    }
    if not texts:
        raise AssetsError("Pass instagram_text, facebook_text or both.")
    fields = {name: value for name, value in extras.given().items() if value}
    if len(set(texts.values())) == 1:
        return [Draft(tuple(texts), next(iter(texts.values())), fields)]
    # The service refuses collaborators for Facebook alone, and the Instagram post is there by then.
    shared = {name: value for name, value in fields.items() if name != "collaborators"}
    return [
        Draft(("instagram",), texts["instagram"], fields),
        Draft(("facebook",), texts["facebook"], shared),
    ]


def problem_of(
    channels: Collection[str], text: str, media: Sequence[str], fields: Mapping[str, Any]
) -> str | None:
    """Why the service or Meta would refuse the post, as far as it shows beforehand. The service
    leaves the format of the images, the hashtags and the mentions to Meta, which refuses the post
    when it is due."""
    for channel, most in MAX_TEXT.items():
        if channel in channels and len(text) > most:
            return (
                f"{CHANNELS[channel]} takes at most {most} characters, and this text has "
                f"{len(text)}."
            )
    comment = fields.get("first_comment", "")
    for channel, most in MAX_COMMENT.items():
        if channel in channels and len(comment) > most:
            return (
                f"A comment on {CHANNELS[channel]} takes at most {most} characters, and "
                f"first_comment has {len(comment)}."
            )
    alt_texts = fields.get("alt_texts")
    if has_video(media):
        if alt_texts:
            return "A video has no alt texts. Leave alt_texts out."
    elif fields.get("cover"):
        return "Only a video has a cover, and this post shows images. Leave cover out."
    elif alt_texts and len(alt_texts) != len(media):
        return (
            f"alt_texts needs one text per image, so {len(media)}, and has {len(alt_texts)}. "
            "Pass an empty one for an image without."
        )
    if "instagram" not in channels:
        if fields.get("collaborators"):
            return "Only Instagram has collaborators, and this post does not go there."
        return None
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


def _names(channels: Collection[str]) -> str:
    return " and ".join(CHANNELS.get(channel, channel) for channel in channels)


def _state(post: Post) -> str:
    channels = ", ".join(f"{target.channel} {target.status}" for target in post.targets)
    return f"due {_berlin(post.publish_at)} {TIME_ZONE} ({channels})"


def _additions(target: Target) -> dict[str, Addition]:
    parts = {"comment": target.comment, "ai_label": target.ai_label, "cover": target.cover}
    return {name: part for name, part in parts.items() if part is not None}


def _start(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= EXCERPT else f"{line[:EXCERPT].rstrip()}…"


def _media_count(post: Post) -> dict[str, Any]:
    return {"has_video": True} if has_video(post.media) else {"image_count": len(post.media)}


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
        content = {
            "text": post.text,
            **({"video": post.media[0]} if has_video(post.media) else {"images": list(post.media)}),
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


def _differing(post: Post, draft: Draft) -> list[str]:
    """The extras in which an existing post is not the one to create."""
    wanted = {
        "alt_texts": ("",) * len(post.media),
        "first_comment": "",
        "collaborators": (),
        "place_id": "",
        "ai_generated": False,
        "cover": "",
    } | draft.fields
    if "instagram" not in draft.channels:
        del wanted["collaborators"]
    found = {name: getattr(post, name) for name in wanted}
    for values in (wanted, found):
        values["cover"] = _file(values["cover"])
    return [name for name, value in wanted.items() if value != found[name]]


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
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        deadline = self._clock() + CALL_S
        media = media_of(images, video)
        drafts = drafts_of(instagram_text, facebook_text, extras)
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
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        deadline = self._clock() + CALL_S
        media = media_of(images, video)
        drafts = drafts_of(instagram_text, facebook_text, extras)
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
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        post_id = _id(post_id)
        content = {"text": text, "channels": channels, "media": images}
        changes: dict[str, Any] = {
            name: value for name, value in content.items() if value is not None
        } | extras.given()
        if publish_at is not None:
            changes["publish_at"] = self._moment(publish_at).isoformat()
        if not changes:
            raise AssetsError(
                "Pass what to change: publish_at, text, channels, images, alt_texts, "
                "first_comment, collaborators, place_id, ai_generated or cover."
            )
        if changes.keys() != {"publish_at"}:
            before = await client.post(post_id)
            if images and has_video(before.media):
                raise AssetsError(
                    "This post has a video, which cannot be changed. Cancel the post and plan it "
                    "anew. The post was not changed."
                )
            goes_to = channels or [target.channel for target in before.targets]
            if before.collaborators and "instagram" not in goes_to:
                changes.setdefault("collaborators", ())
            fields = {"first_comment": before.first_comment, "collaborators": before.collaborators}
            problem = problem_of(
                goes_to,
                before.text if text is None else text.strip(),
                images or before.media,
                fields | changes,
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
            missing = [name for name in CHANNELS if name not in connected]
            if missing:
                raise AssetsError(
                    f"{_names(missing)} is not connected for this team. No post was created."
                )
        # Of a video that passed the upload, Facebook alone may refuse the length or the format.
        ordered = drafts[::-1] if has_video(media) else drafts
        posts: list[Post] = []
        for draft in ordered:
            try:
                post = await self._create_one(client, tenant, draft, media, moment, deadline)
            except AssetsApiError as exc:
                raise AssetsError(self._reason(exc, draft, posts)) from None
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
            "videos" if has_video(media) else "images",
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
        same_time = post.publish_at <= now if moment is None else post.publish_at == moment
        differing = _differing(post, draft)
        if same_time and not missing and not differing:
            return
        sentences = [
            f"The same text and {'video' if has_video(post.media) else 'images'} are already in "
            f"the post {post.id}, {_state(post)}, so "
            "nothing new was created."
        ]
        if missing:
            sentences.append(
                f"{_names(missing)} is missing there: pass {missing[0]}_text alone to create it."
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

    def _reason(self, exc: AssetsApiError, draft: Draft, created: Sequence[Post]) -> str:
        if not created:
            return f"{exc} {REPEAT}" if _unclear(exc) else str(exc)
        [first] = created
        sentences = [
            f"The {_names([target.channel for target in first.targets])} post exists as "
            f"{first.id}, {_state(first)}. The {_names(draft.channels)} post failed: {exc}"
        ]
        if exc.status != 409:
            sentences.append(
                "Exactly the same call within 10 minutes creates only what is missing. Later, "
                f"look with list_posts first, then pass {draft.channels[0]}_text alone."
            )
        return " ".join(sentences)

    async def _settled(
        self, client: PublishClient, posts: Sequence[Post], deadline: float
    ) -> list[Post]:
        """The posts once every channel has an outcome, or as they are when the time is up."""
        current = {post.id: post for post in posts}
        # Meta takes minutes to process a video before it is out.
        wait = VIDEO_WAIT_S if any(has_video(post.media) for post in posts) else WAIT_S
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
        answer = self._times() | {"posts": [_shown(post, whole=whole) for post in posts]}
        return answer | {"notes": notes} if notes else answer
