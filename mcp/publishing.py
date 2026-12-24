import asyncio
import logging
import re
import time
from collections.abc import Callable, Collection, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from client import POST_ID, AssetsApiError, Post, PublishClient, Wording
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
MAX_HASHTAGS = 30
MAX_MENTIONS = 20
MAX_LISTED = 50
EXCERPT = 100

# The service publishes at once when the time is now or up to a minute ago.
LEAD = timedelta(minutes=2)
# claude.ai gives up on a tool after 240 seconds.
CALL_S = 200.0
WRITE_S = 120.0
WAIT_S = 60.0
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
NOTES = {
    "publishing": "publishing: Meta has not confirmed the post yet. Look again in a minute with "
    "list_posts and its post_id, and do not publish it again.",
    "failed": "failed: the post is not out on that channel, error says why, and it stays that "
    "way. Once the cause is fixed, create it again for that channel only.",
    "unknown": "unknown: the post may be out, the answer of Meta was lost. The user has to look "
    "at the account before you create it again.",
}


@dataclass(frozen=True)
class Draft:
    """One post to create. Different texts for the two channels make two of them."""

    channels: tuple[str, ...]
    text: str


def drafts_of(instagram_text: str | None, facebook_text: str | None) -> list[Draft]:
    texts = {
        channel: text.strip()
        for channel, text in (("instagram", instagram_text), ("facebook", facebook_text))
        if text and text.strip()
    }
    if not texts:
        raise AssetsError("Pass instagram_text, facebook_text or both.")
    if len(set(texts.values())) == 1:
        return [Draft(tuple(texts), next(iter(texts.values())))]
    return [Draft((channel,), text) for channel, text in texts.items()]


def problem_of(channels: Collection[str], text: str, images: Sequence[str]) -> str | None:
    """Why Meta would refuse the post, as far as it shows beforehand. The service checks only the
    length, and Meta refuses the rest when the post is due."""
    for channel, most in MAX_TEXT.items():
        if channel in channels and len(text) > most:
            return (
                f"{CHANNELS[channel]} takes at most {most} characters, and this text has "
                f"{len(text)}."
            )
    if "instagram" not in channels:
        return None
    for kind, pattern, most in (
        ("hashtags", HASHTAG, MAX_HASHTAGS),
        ("mentions", MENTION, MAX_MENTIONS),
    ):
        found = len(pattern.findall(text))
        if found > most:
            return f"Instagram takes at most {most} {kind}, and this text has {found}."
    tall = [str(number) for number, url in enumerate(images, 1) if TALL.search(url)]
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


def _shown(post: Post, *, whole: bool = False) -> dict[str, Any]:
    channels = []
    for target in post.targets:
        details = {
            "published_at": target.published_at and _berlin(target.published_at),
            "link": target.permalink,
            "error": target.error,
        }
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
        return shown | {"text": post.text, "images": list(post.media)}
    line = " ".join(post.text.split())
    start = line if len(line) <= EXCERPT else f"{line[:EXCERPT].rstrip()}…"
    return shown | {"text_start": start, "image_count": len(post.media)}


def _in_progress(post: Post) -> bool:
    return any(target.status in ("scheduled", "publishing") for target in post.targets)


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
        images: Sequence[str],
        instagram_text: str | None = None,
        facebook_text: str | None = None,
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        deadline = self._clock() + CALL_S
        drafts = drafts_of(instagram_text, facebook_text)
        posts = await self._create(client, tenant, drafts, images, None, deadline)
        return self._answer(await self._settled(client, posts, deadline))

    async def schedule_post(
        self,
        tenant: str,
        images: Sequence[str],
        publish_at: str,
        instagram_text: str | None = None,
        facebook_text: str | None = None,
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        deadline = self._clock() + CALL_S
        drafts = drafts_of(instagram_text, facebook_text)
        moment = self._moment(publish_at)
        return self._answer(await self._create(client, tenant, drafts, images, moment, deadline))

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
    ) -> dict[str, Any]:
        client = self._client.for_tenant(tenant)
        post_id = _id(post_id)
        content = {"text": text, "channels": channels, "media": images}
        changes: dict[str, Any] = {
            name: value for name, value in content.items() if value is not None
        }
        if publish_at is not None:
            changes["publish_at"] = self._moment(publish_at).isoformat()
        if not changes:
            raise AssetsError("Pass what to change: publish_at, text, channels or images.")
        if changes.keys() & content.keys():
            before = await client.post(post_id)
            problem = problem_of(
                channels or [target.channel for target in before.targets],
                before.text if text is None else text.strip(),
                images or before.media,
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

    async def _create(
        self,
        client: PublishClient,
        tenant: str,
        drafts: Sequence[Draft],
        images: Sequence[str],
        moment: datetime | None,
        deadline: float,
    ) -> list[Post]:
        """Creates the posts one after the other, due at moment or at once without one. What can
        be checked is checked before the first, so that none is left alone."""
        for draft in drafts:
            if problem := problem_of(draft.channels, draft.text, images):
                raise AssetsError(f"{problem} No post was created.")
        if len(drafts) > 1:
            connected = await client.channels()
            missing = [name for name in CHANNELS if name not in connected]
            if missing:
                raise AssetsError(
                    f"{_names(missing)} is not connected for this team. No post was created."
                )
        posts: list[Post] = []
        for draft in drafts:
            try:
                post = await self._create_one(client, tenant, draft, images, moment, deadline)
            except AssetsApiError as exc:
                raise AssetsError(self._reason(exc, draft, posts)) from None
            posts.append(post)
        return posts

    async def _create_one(
        self,
        client: PublishClient,
        tenant: str,
        draft: Draft,
        images: Sequence[str],
        moment: datetime | None,
        deadline: float,
    ) -> Post:
        body = {"text": draft.text, "channels": list(draft.channels), "media": list(images)}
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
            "Created a post tenant=%s post=%s channels=%s images=%d publish_at=%s",
            tenant,
            post.id,
            ",".join(draft.channels),
            len(images),
            "now" if moment is None else moment.isoformat(),
        )
        return post

    def _check_existing(self, post: Post, draft: Draft, moment: datetime | None) -> None:
        """Refuses the post a 409 names unless it is the one to create: the service compares text,
        images and channel, but not the time, and one shared channel is enough for it."""
        now = self._now()
        live = [t.channel for t in post.targets if t.status not in ("failed", "cancelled")]
        missing = [channel for channel in draft.channels if channel not in live]
        same_time = post.publish_at <= now if moment is None else post.publish_at == moment
        if same_time and not missing:
            return
        sentences = [
            f"The same text and images are already in the post {post.id}, {_state(post)}, so "
            "nothing new was created."
        ]
        if missing:
            sentences.append(
                f"{_names(missing)} is missing there: pass {missing[0]}_text alone to create it."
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
        try:
            async with asyncio.timeout(min(WAIT_S, deadline - self._clock())):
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
        statuses = {target.status for post in posts for target in post.targets}
        if any(post.publish_at <= now and _in_progress(post) for post in posts):
            statuses.add("publishing")
        notes = [note for status, note in NOTES.items() if status in statuses]
        answer = self._times() | {"posts": [_shown(post, whole=whole) for post in posts]}
        return answer | {"notes": notes} if notes else answer
