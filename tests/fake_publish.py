"""contentgun-publish 0.4.0 for the tests of its tools: what it takes, and its posts in memory."""

import json
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest

from client import PublishClient
from errors import AssetsError
from publishing import PUBLISH, Publishing
from remote_config import ServiceSettings
from tests.mcp_remote import Clock, remote_config, running, sign_in, tool

KEY = "publish-key-of-the-test-suite-0123456789"
SETTINGS = ServiceSettings("http://publish.test", KEY, 5.0)
# A Sunday, 17:45:12 in Berlin.
NOW = datetime(2027, 1, 10, 16, 45, 12, tzinfo=UTC)
SIX = "2027-01-10T18:00"
CARD = "https://files.test/o/default/" + "A" * 32 + "/demo-card_4x5_1a2b3c4d.png"
TALL = CARD.replace("4x5", "9x16")
VIDEO = "https://files.test/o/default/" + "B" * 32 + "/video_1a2b3c4d.mp4"
PDF = "https://files.test/o/default/" + "D" * 32 + "/demo-carousel_4x5_1a2b3c4d.pdf"
ACCOUNTS = {
    "instagram": "acme",
    "facebook": "Acme GmbH",
    "tiktok": "acme.clips",
    "youtube": "Acme Videos",
    "linkedin": "Erika Muster",
}
META = ("instagram", "facebook")
EMPTY = {
    "alt_texts": [],
    "first_comment": "",
    "collaborators": [],
    "place_id": "",
    "ai_generated": False,
}
EXTRAS = {
    "alt_texts": ["Drei Lampen"],
    "first_comment": "Alle Ideen im Blog",
    "collaborators": ["partner"],
    "place_id": "1234567890",
    "ai_generated": True,
}
DEFAULTS = {
    "tiktok": {
        "privacy": "public",
        "comments": True,
        "duet": True,
        "stitch": True,
        "own_brand": False,
        "paid_partnership": False,
        "cover_at": None,
    },
    "youtube": {"title": "", "privacy": "public", "made_for_kids": False},
}
TAKERS = {
    "collaborators": {"instagram"},
    "place_id": {*META},
    "ai_generated": {*META, "tiktok", "youtube"},
    "alt_texts": {*META, "linkedin"},
}
PARTS = ("comment", "ai_label", "cover")
NOTHING = dict.fromkeys(("views", "reach", "likes", "comments", "shares", "saves"))
NUMBERS = {
    "instagram": {
        "views": 1520,
        "reach": 1103,
        "likes": 48,
        "comments": 5,
        "shares": 9,
        "saves": 12,
    },
    "facebook": {
        "views": 310,
        "reach": 280,
        "likes": 14,
        "comments": 0,
        "shares": 1,
        "saves": None,
    },
    "tiktok": NOTHING | {"views": 900, "likes": 70, "comments": 3, "shares": 2},
    "youtube": NOTHING | {"views": 41, "likes": 6, "comments": 1},
    "linkedin": NOTHING | {"error": "LinkedIn tells no numbers of the posts on a profile."},
}


class FakePublish:
    """It records every request, and gives the answers of queue() before its own, and those of
    insights for the numbers of a post. additions is what becomes of everything that follows a
    post, against_video what single channels have against a video, and without_link holds the
    channels that do not tell the link of a post at once."""

    def __init__(self, now=NOW, channels=META):
        self.clock = Clock()
        self.clock.now = now.timestamp()
        self.requests = []
        self.posts = {}
        self.channels = {channel: ACCOUNTS[channel] for channel in channels}
        self.outcomes = dict.fromkeys(ACCOUNTS, "published")
        self.additions = "published"
        self.against_video = {}
        self.without_link = set()
        self.insights = {}
        self.takes_s = 0
        self._queued = defaultdict(list)

    def queue(self, method, *answers):
        self._queued[method].extend(answers)

    def sent(self, method):
        return [request for request in self.requests if request.method == method]

    def bodies(self, method="POST"):
        return [json.loads(request.content) for request in self.sent(method)]

    def __call__(self, request):
        self.requests.append(request)
        if self._queued[request.method]:
            answer = self._queued[request.method].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        _, _, resource, *rest = request.url.path.split("/")
        if resource == "channels":
            entries = [{"channel": c, "id": "1", "name": n} for c, n in self.channels.items()]
            return httpx.Response(200, json={"ok": True, "channels": entries})
        if request.method == "POST":
            return self._create(json.loads(request.content))
        if not rest:
            return httpx.Response(200, json={"ok": True, "posts": list(self.posts.values())})
        post = self.posts[rest[0]]
        if rest[1:] == ["insights"]:
            self.clock.advance(self.takes_s)
            self._find_link(post)
            return self.insights.get(post["id"]) or measured(post)
        if request.method == "GET":
            self._publish(post)
        elif request.method == "PATCH":
            return self._change(post, json.loads(request.content))
        else:
            for target in post["targets"]:
                target["status"] = "cancelled"
        return answered(post)

    def _refusal(self, body):
        for channel in body["channels"]:
            if channel not in self.channels:
                return f"channels: {channel} is not connected for this tenant."
            if channel in self.against_video and shown_by(body["media"]) == "video":
                return self.against_video[channel]
        return refusal_of(body)

    def _change(self, post, changes):
        described = dict(zip(post["media"], post["alt_texts"], strict=True))
        after = {name: post[name] for name in ("text", "media", "cover", *EMPTY)} | changes
        after.setdefault("channels", [target["channel"] for target in post["targets"]])
        if "alt_texts" not in changes:
            after["alt_texts"] = [described.get(kept(url), "") for url in after["media"]]
        for name in DEFAULTS:
            if post[name] and name in after["channels"]:
                after.setdefault(name, post[name])
        if refusal := self._refusal(after):
            return refused(400, refusal)
        channels = after.pop("channels")
        if "channels" in changes:
            after["targets"] = [target_of(channel) for channel in channels]
        post |= stored(after, channels)
        return answered(post)

    def _create(self, body):
        self.clock.advance(self.takes_s)
        if refusal := self._refusal(body):
            return refused(400, refusal)
        for post in self.posts.values():
            live = {t["channel"] for t in post["targets"] if t["status"] != "failed"}
            same = (post["text"], post["media"]) == (body["text"], [*map(kept, body["media"])])
            if same and live & set(body["channels"]):
                return refused(
                    409,
                    f"This post exists already as {post['id']}, created less than 10 minutes ago.",
                )
        status = "scheduled" if "publish_at" in body else "publishing"
        now = datetime.fromtimestamp(int(self.clock.now), UTC).isoformat()
        targets = [target_of(channel, status) for channel in body["channels"]]
        content = {name: value for name, value in body.items() if name != "channels"}
        post = post_of(
            len(self.posts) + 1, **{"publish_at": now, "targets": targets, "cover": ""} | content
        )
        self.posts[post["id"]] = post
        return answered(post, 201)

    def _publish(self, post):
        for target in post["targets"]:
            for name in PARTS:
                if target[name] is not None:
                    target[name] = addition_of(self.additions)
            if target["status"] == "publishing":
                target["status"] = self.outcomes[target["channel"]]
                if target["status"] == "published":
                    target["published_at"] = "2027-01-10T16:45:20Z"
                    if target["channel"] not in self.without_link:
                        target["permalink"] = f"https://{target['channel']}.test/p/1"
                    target |= dict.fromkeys(parts_of(post, target), addition_of("publishing"))
                elif target["status"] == "failed":
                    target["error"] = "Meta says no."

    def _find_link(self, post):
        """TikTok tells the link of a public post some minutes after it is out."""
        for target in post["targets"]:
            if target["channel"] == "tiktok" and post["tiktok"]["privacy"] == "public":
                target["permalink"] = "https://tiktok.test/p/1"


def post_id(number):
    return f"po_{number:024d}"


def shown_by(media):
    if any(url.endswith(".mp4") for url in media):
        return "video"
    return "PDF" if any(url.endswith(".pdf") for url in media) else "images"


def kept(url):
    """The address of the copy the service keeps, which its answers name."""
    return url.replace("/o/", "/p/")


def utf16(text):
    return len(text.encode("utf-16-le")) // 2


def without_comments(youtube):
    """The channels that take no comment, with these settings for YouTube."""
    closed = youtube["privacy"] == "private" or youtube["made_for_kids"]
    return {"tiktok", "youtube"} if closed else {"tiktok"}


def refusal_of(body):
    """Why the service refuses a post with these fields."""
    for name, value in body.items():
        if name not in {"text", "channels", "media", "cover", "publish_at", *EMPTY, *DEFAULTS}:
            return f"{name}: Extra inputs are not permitted."
        if value is None:
            return f"{name}: Input should not be null."
        if name in DEFAULTS and not value.keys() <= DEFAULTS[name].keys():
            return f"{name}: Extra inputs are not permitted."
        if name in DEFAULTS and name not in body["channels"]:
            return f"{name}: These are settings for a channel the post does not go to."
    channels, media, shows = set(body["channels"]), body["media"], shown_by(body["media"])
    text, comment = body["text"], body.get("first_comment", "")
    alt_texts = body.get("alt_texts", [])
    tiktok, youtube = (defaults | body.get(name, {}) for name, defaults in DEFAULTS.items())
    title = youtube["title"] or text.partition("\n")[0].strip()
    for name, takers in TAKERS.items():
        value = any(alt_texts) if name == "alt_texts" else body.get(name)
        if value and not channels & takers:
            return f"{name}: The post goes to no channel that takes this."
    for channel, what, length, most in (
        ("instagram", "text", len(text), 2200),
        ("instagram", "first_comment", len(comment), 2200),
        ("tiktok", "text", utf16(text), 2200 if shows == "video" else 4000),
        ("youtube", "text", len(text.encode()), 5000),
        ("youtube", "youtube.title", utf16(title), 100),
        ("linkedin", "text", utf16(text), 3000),
        ("linkedin", "first_comment", utf16(comment), 1250),
    ):
        if channel in channels and length > most:
            return f"{what}: {channel} takes at most {most}, and this has {length}."
    if "youtube" in channels and any(sign in text + title for sign in "<>\r"):
        return "text: YouTube takes no text with < or >."
    if comment and channels <= without_comments(youtube):
        return "first_comment: The post goes to no channel that takes one."
    if shows != "images" and len(media) > 1:
        return f"media: A post with a {shows} shows nothing else."
    if any(alt_texts) and shows != "images":
        return f"alt_texts: Only images have them, and this post shows a {shows}."
    if alt_texts and len(alt_texts) != len(media):
        return "alt_texts: Give one per image."
    if body.get("cover") and shows != "video":
        return f"cover: Only a video has one, and this post shows {shows}."
    if shows == "PDF" and channels != {"linkedin"}:
        return "media: Only LinkedIn takes a PDF, so such a post can go nowhere else."
    if shows == "images" and "youtube" in channels:
        return "media: YouTube takes a video only, and this post shows images."
    if shows == "images" and "linkedin" in channels and len(media) > 1:
        return "media: LinkedIn takes one image."
    if shows == "video" and tiktok["privacy"] != "public":
        return 'tiktok.privacy: A video can only be "public" there.'
    if tiktok["paid_partnership"] and tiktok["privacy"] == "private":
        return "tiktok.paid_partnership: TikTok does not take one in a private post."
    if shows != "video" and tiktok["cover_at"] is not None:
        return "tiktok.cover_at: Only a video has a cover."
    return None


def parts_of(post, target):
    """What the service adds to a post once it is out. Everything else goes along with the post."""
    channel = target["channel"]
    has = {
        "comment": post["first_comment"]
        and channel not in without_comments(post["youtube"] or DEFAULTS["youtube"]),
        "ai_label": channel == "facebook"
        and post["ai_generated"]
        and shown_by(post["media"]) == "images",
        "cover": channel in ("facebook", "youtube") and post["cover"],
    }
    return [name for name in PARTS if has[name]]


def addition_of(status):
    return {"status": status, "error": "Meta says no." if status == "failed" else None}


def target_of(channel, status="scheduled", **changes):
    return {
        "channel": channel,
        "status": status,
        "published_at": None,
        "published_id": None,
        "permalink": None,
        "error": None,
        **dict.fromkeys(PARTS),
    } | changes


def stored(content, channels):
    """The fields of a post as the service stores them and answers with them."""
    settings = {
        name: defaults | (content.get(name) or {}) if name in channels else None
        for name, defaults in DEFAULTS.items()
    }
    return (
        content
        | settings
        | {
            "media": [kept(url) for url in content["media"]],
            "cover": kept(content["cover"]),
            "alt_texts": content["alt_texts"] or [""] * len(content["media"]),
        }
    )


def post_of(number, **changes):
    post = {
        "id": post_id(number),
        "text": "Hallo",
        "publish_at": "2027-01-10T17:00:00Z",
        "media": [CARD],
        "cover": "",
        **EMPTY,
        "targets": [target_of(channel) for channel in META],
        "created_at": "2027-01-10T16:45:12Z",
        "updated_at": "2027-01-10T16:45:12Z",
    } | changes
    return stored(post, [target["channel"] for target in post["targets"]])


def out(number, *channels, **changes):
    """A post that is out."""
    targets = [
        target_of(channel, "published", permalink=f"https://{channel}.test/p/{number}")
        for channel in channels or META
    ]
    return post_of(number, **{"targets": targets} | changes)


def measured(post, **changes):
    """The numbers of a post, on every channel it is out on. changes goes by channel."""
    targets = [
        {"channel": target["channel"], "error": None, **NUMBERS[target["channel"]]}
        | changes.get(target["channel"], {})
        for target in post["targets"]
        if target["status"] == "published"
    ]
    return httpx.Response(
        200, json={"ok": True, "insights": {"id": post["id"], "targets": targets}}
    )


def answered(post, status=200):
    return httpx.Response(status, json={"ok": True, "post": post})


def refused(status, error):
    return httpx.Response(status, json={"ok": False, "error": error})


def tools_of(service):
    client = PublishClient(SETTINGS, httpx.MockTransport(service), wording=PUBLISH)
    return Publishing(client, service.clock)


async def error_of(call):
    with pytest.raises(AssetsError) as caught:
        await call
    return str(caught.value)


@asynccontextmanager
async def connected(service):
    """A function that calls a tool the way claude.ai does."""
    config = remote_config(publish=SETTINGS)
    async with running(config, transport=httpx.MockTransport(service)) as remote:
        token = (await sign_in(remote)).access

        async def use(name, **arguments):
            return await tool(remote.client, token, name, arguments)

        yield use
