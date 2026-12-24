import json
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

import publishing
from client import PublishClient
from errors import AssetsError
from publishing import LOOK, NOT_CONNECTED, NOTES, PUBLISH, REPEAT, Publishing
from remote_config import ServiceSettings
from tests.mcp_remote import LEGACY, Clock, call, remote_config, running, sign_in, tool

TOOLS = [
    "list_channels",
    "publish_now",
    "schedule_post",
    "list_posts",
    "update_post",
    "cancel_post",
]
KEY = "publish-key-of-the-test-suite-0123456789"
SETTINGS = ServiceSettings("http://publish.test", KEY, 5.0)
# A Sunday, 17:45:12 in Berlin.
NOW = datetime(2027, 1, 10, 16, 45, 12, tzinfo=UTC)
CARD = "https://files.test/o/default/" + "A" * 32 + "/demo-card_4x5_1a2b3c4d.png"
TALL = CARD.replace("4x5", "9x16")
SIX = "2027-01-10T18:00"


class FakePublish:
    """contentgun-publish with its posts in memory. It records every request, and gives the
    answers of queue() before its own."""

    def __init__(self, now=NOW):
        self.clock = Clock()
        self.clock.now = now.timestamp()
        self.requests = []
        self.posts = {}
        self.channels = {"instagram": "acme", "facebook": "Acme GmbH"}
        self.outcomes = {"instagram": "published", "facebook": "published"}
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
        if request.method == "GET":
            self._publish(post)
        elif request.method == "PATCH":
            changes = json.loads(request.content)
            targets = [target_of(channel) for channel in changes.pop("channels", [])]
            post |= changes | ({"targets": targets} if targets else {})
        else:
            for target in post["targets"]:
                target["status"] = "cancelled"
        return answered(post)

    def _create(self, body):
        self.clock.advance(self.takes_s)
        for post in self.posts.values():
            live = {t["channel"] for t in post["targets"] if t["status"] != "failed"}
            same = (post["text"], post["media"]) == (body["text"], body["media"])
            if same and live & set(body["channels"]):
                return refused(
                    409,
                    f"This post exists already as {post['id']}, created less than 10 minutes ago.",
                )
        status = "scheduled" if "publish_at" in body else "publishing"
        now = datetime.fromtimestamp(int(self.clock.now), UTC).isoformat()
        post = post_of(
            len(self.posts) + 1,
            text=body["text"],
            media=body["media"],
            publish_at=body.get("publish_at", now),
            targets=[target_of(channel, status) for channel in body["channels"]],
        )
        self.posts[post["id"]] = post
        return answered(post, 201)

    def _publish(self, post):
        for target in post["targets"]:
            if target["status"] == "publishing":
                target["status"] = self.outcomes[target["channel"]]
                if target["status"] == "published":
                    target["published_at"] = "2027-01-10T16:45:20Z"
                    target["permalink"] = f"https://{target['channel']}.test/p/1"
                elif target["status"] == "failed":
                    target["error"] = "Meta says no."


def post_id(number):
    return f"po_{number:024d}"


def target_of(channel, status="scheduled"):
    return {
        "channel": channel,
        "status": status,
        "published_at": None,
        "published_id": None,
        "permalink": None,
        "error": None,
    }


def post_of(number, **changes):
    return {
        "id": post_id(number),
        "text": "Hallo",
        "publish_at": "2027-01-10T17:00:00Z",
        "media": [CARD],
        "targets": [target_of("instagram"), target_of("facebook")],
        "created_at": "2027-01-10T16:45:12Z",
        "updated_at": "2027-01-10T16:45:12Z",
    } | changes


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


@pytest.fixture
def service():
    return FakePublish()


@pytest.fixture
def tools(service):
    return tools_of(service)


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(publishing, "PAUSE_S", 0.0)


async def listed_and_instructions(config):
    async with running(config, transport=httpx.MockTransport(FakePublish())) as remote:
        token = (await sign_in(remote)).access
        listed = (await call(remote.client, token, "tools/list")).json()["result"]["tools"]
        opened = await call(
            remote.client,
            token,
            "initialize",
            {
                "protocolVersion": LEGACY,
                "capabilities": {},
                "clientInfo": {"name": "Anthropic/ClaudeAI", "version": "1.0.0"},
            },
            protocol=LEGACY,
        )
    return listed, opened.json()["result"]["instructions"]


async def test_without_the_publishing_service_there_are_none_of_its_tools():
    listed, instructions = await listed_and_instructions(remote_config())
    assert not {entry["name"] for entry in listed} & set(TOOLS)
    assert not [name for name in TOOLS if name in instructions]


async def test_the_tools_come_after_all_others_and_the_instructions_name_them():
    transcribe = ServiceSettings("http://transcribe.test", "t" * 40, 5.0)
    config = remote_config(publish=SETTINGS, transcribe=transcribe)
    listed, instructions = await listed_and_instructions(config)
    assert [entry["name"] for entry in listed][-7:] == ["transcribe_audio", *TOOLS]
    assert not [name for name in TOOLS if name not in instructions]
    for entry in listed[-6:]:
        assert "tenant" not in entry["inputSchema"]["properties"]
    destructive = {
        entry["name"]: entry["annotations"].get("destructiveHint") for entry in listed[-6:]
    }
    assert destructive == {
        "list_channels": None,
        "publish_now": True,
        "schedule_post": False,
        "list_posts": None,
        "update_post": True,
        "cancel_post": True,
    }
    read_only = [entry["name"] for entry in listed[-6:] if entry["annotations"]["readOnlyHint"]]
    assert read_only == ["list_channels", "list_posts"]


async def test_the_descriptions_carry_the_rules_the_service_does_not_check():
    listed, _ = await listed_and_instructions(remote_config(publish=SETTINGS))
    entries = {entry["name"]: entry for entry in listed}
    for name in ("publish_now", "schedule_post"):
        for rule in (
            "render_card or render_carousel returned for this team",
            "within 24 hours",
            "not the PDF",
            "no 9:16",
            "2200 characters, 30 hashtags and 20 mentions",
            "within 10 minutes",
            "agreed",
        ):
            assert rule in entries[name]["description"], (name, rule)
    schema = entries["schedule_post"]["inputSchema"]
    assert schema["required"] == ["images", "publish_at"]
    assert "Europe/Berlin" in schema["properties"]["publish_at"]["description"]


async def test_a_call_reaches_the_service_with_its_key_and_the_tenant_of_the_token():
    service = FakePublish(now=datetime.now(UTC))
    async with connected(service) as use:
        result = await use("list_channels")
    assert result["structuredContent"]["channels"] == [
        {"channel": "instagram", "name": "acme"},
        {"channel": "facebook", "name": "Acme GmbH"},
    ]
    [request] = service.requests
    assert str(request.url) == "http://publish.test/v1/channels"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["x-contentgun-tenant"] == "default"


@pytest.mark.parametrize("arguments", [{}, {"publish_at": None}, {"publish_at": ""}])
async def test_schedule_post_without_a_time_never_reaches_the_service(arguments):
    service = FakePublish(now=datetime.now(UTC))
    async with connected(service) as use:
        result = await use("schedule_post", images=[CARD], instagram_text="Hallo", **arguments)
    assert result["isError"] is True
    assert service.requests == []


async def test_a_tenant_without_publishing_gets_the_reason_and_a_hint(service, tools):
    service.queue("GET", refused(403, "Publishing is not enabled for this tenant."))
    assert await error_of(tools.list_channels("acme")) == (
        "Publishing is not enabled for this tenant. The operator of ContentGun switches "
        "publishing on per team; tell the user."
    )


async def test_without_an_account_the_answer_says_who_connects_one(service, tools):
    service.channels = {}
    answer = await tools.list_channels("acme")
    assert (answer["channels"], answer["notes"]) == ([], [NOT_CONNECTED])
    assert (answer["now"], answer["time_zone"]) == ("Sunday 2027-01-10 17:45:12", "Europe/Berlin")


@pytest.mark.parametrize(
    ("publish_at", "sent", "shown"),
    [
        (SIX, "2027-01-10T17:00:00+00:00", "Sunday 2027-01-10 18:00"),
        ("2027-07-10 18:00", "2027-07-10T16:00:00+00:00", "Saturday 2027-07-10 18:00"),
        ("2027-01-10T18:00:00+01:00", "2027-01-10T17:00:00+00:00", "Sunday 2027-01-10 18:00"),
        ("2027-07-10T18:00+01:00", "2027-07-10T17:00:00+00:00", "Saturday 2027-07-10 19:00"),
        ("2027-01-10T17:00Z", "2027-01-10T17:00:00+00:00", "Sunday 2027-01-10 18:00"),
        ("2027-01-10T17:47:12", "2027-01-10T16:47:12+00:00", "Sunday 2027-01-10 17:47"),
    ],
)
async def test_a_time_without_an_offset_is_the_one_in_berlin(
    service, tools, publish_at, sent, shown
):
    answer = await tools.schedule_post("acme", [CARD], publish_at, "Hallo")
    [body] = service.bodies()
    assert body["publish_at"] == sent
    assert answer["posts"][0]["publish_at"] == shown


@pytest.mark.parametrize(
    "publish_at",
    [
        "",
        "18:00",
        "tomorrow",
        "2027-01-11",
        "2027-01-11+01:00",
        "2027-01-11T18",
        "2027-02-30T18:00",
        "2027-01-10T18:00 Europe/Berlin",
    ],
)
async def test_what_is_no_date_with_a_time_is_refused(service, tools, publish_at):
    message = await error_of(tools.schedule_post("acme", [CARD], publish_at, "Hallo"))
    assert "a date and a time as YYYY-MM-DDTHH:MM" in message
    assert "It is Sunday 2027-01-10 17:45 there." in message
    message = await error_of(tools.update_post("acme", post_id(1), publish_at))
    assert "a date and a time as YYYY-MM-DDTHH:MM" in message
    assert service.requests == []


@pytest.mark.parametrize(
    "publish_at", ["2027-01-10T17:47:11", "2027-01-10T17:45", "2026-01-10T18:00"]
)
async def test_less_than_two_minutes_ahead_is_refused(service, tools, publish_at):
    for refusal in (
        tools.schedule_post("acme", [CARD], publish_at, "Hallo"),
        tools.update_post("acme", post_id(1), publish_at),
    ):
        message = await error_of(refusal)
        assert "at least two minutes ahead" in message
        assert "so the earliest is Sunday 2027-01-10 17:48." in message
    assert service.requests == []


async def test_the_earliest_time_an_error_names_still_works_half_a_minute_later(service, tools):
    for second in range(60):
        service.clock.now = NOW.replace(second=second).timestamp()
        message = await error_of(tools.schedule_post("acme", [CARD], "2027-01-10T17:45", "Hallo"))
        earliest = message.rsplit("Sunday ", 1)[1].rstrip(".")
        service.clock.advance(30)
        await tools.schedule_post("acme", [CARD], earliest, f"Hallo {second}")


async def test_the_same_text_makes_one_post_and_different_texts_make_two(service, tools):
    await tools.schedule_post("acme", [CARD], SIX, "Hallo", " Hallo\n")
    await tools.schedule_post("acme", [CARD], SIX, "Kurz", "Lang")
    await tools.schedule_post("acme", [CARD], SIX, None, "Nur hier")
    await tools.schedule_post("acme", [CARD], SIX, "Nur dort", " ")
    assert [(body["text"], body["channels"]) for body in service.bodies()] == [
        ("Hallo", ["instagram", "facebook"]),
        ("Kurz", ["instagram"]),
        ("Lang", ["facebook"]),
        ("Nur hier", ["facebook"]),
        ("Nur dort", ["instagram"]),
    ]
    assert {body["publish_at"] for body in service.bodies()} == {"2027-01-10T17:00:00+00:00"}


async def test_the_answer_names_every_post_of_the_plan(tools):
    answer = await tools.schedule_post("acme", [CARD, CARD], SIX, "Kurz", "Lang\n\n" + "x" * 200)
    assert answer == {
        "now": "Sunday 2027-01-10 17:45:12",
        "time_zone": "Europe/Berlin",
        "posts": [
            {
                "post_id": post_id(1),
                "publish_at": "Sunday 2027-01-10 18:00",
                "channels": [{"channel": "instagram", "status": "scheduled"}],
                "text_start": "Kurz",
                "image_count": 2,
            },
            {
                "post_id": post_id(2),
                "publish_at": "Sunday 2027-01-10 18:00",
                "channels": [{"channel": "facebook", "status": "scheduled"}],
                "text_start": "Lang " + "x" * 95 + "…",
                "image_count": 2,
            },
        ],
    }


async def test_a_post_needs_a_text(service, tools):
    expected = "Pass instagram_text, facebook_text or both."
    assert await error_of(tools.publish_now("acme", [CARD])) == expected
    assert await error_of(tools.schedule_post("acme", [CARD], SIX, " ", "")) == expected
    assert service.requests == []


@pytest.mark.parametrize(
    ("text", "images", "message"),
    [
        ("x" * 2201, [CARD], "at most 2200 characters, and this text has 2201."),
        ("#a " * 31, [CARD], "at most 30 hashtags, and this text has 31."),
        ("@a " * 21, [CARD], "at most 20 mentions, and this text has 21."),
        ("Hallo", [CARD, TALL], "no 9:16, the format of image 2."),
    ],
)
async def test_what_instagram_refuses_when_it_is_due_is_refused_at_once(
    service, tools, text, images, message
):
    for refusal in (
        tools.publish_now("acme", images, text, "Auf Facebook"),
        tools.schedule_post("acme", images, SIX, text),
    ):
        refused_with = await error_of(refusal)
        assert message in refused_with
        assert refused_with.endswith("No post was created.")
    assert service.requests == []
    await tools.schedule_post("acme", images, SIX, None, text)
    assert len(service.bodies()) == 1


async def test_what_only_looks_like_a_hashtag_or_a_mention_does_not_count(service, tools):
    text = "#a " * 30 + "@b " * 20 + "https://acme.example/#team team@acme.example C# &#39;"
    await tools.schedule_post("acme", [CARD], SIX, text)
    assert len(service.bodies()) == 1


async def test_two_posts_need_both_channels_before_the_first_is_created(service, tools):
    del service.channels["facebook"]
    message = await error_of(tools.publish_now("acme", [CARD], "Kurz", "Lang"))
    assert message == "Facebook is not connected for this team. No post was created."
    assert service.bodies() == []


async def test_publish_now_sends_no_time_and_waits_for_the_outcome_of_every_channel(service, tools):
    answer = await tools.publish_now("acme", [CARD], "Kurz", "Lang")
    assert [body.keys() for body in service.bodies()] == [{"text", "channels", "media"}] * 2
    assert [post["channels"] for post in answer["posts"]] == [
        [
            {
                "channel": channel,
                "status": "published",
                "published_at": "Sunday 2027-01-10 17:45",
                "link": f"https://{channel}.test/p/1",
            }
        ]
        for channel in ("instagram", "facebook")
    ]
    assert "notes" not in answer


async def test_a_post_without_an_outcome_in_time_is_no_error(monkeypatch):
    monkeypatch.setattr(publishing, "WAIT_S", 0.05)
    service = FakePublish(now=datetime.now(UTC))
    service.outcomes["instagram"] = "publishing"
    async with connected(service) as use:
        result = await use(
            "publish_now", images=[CARD], instagram_text="Hallo", facebook_text="Hallo"
        )
    assert result["isError"] is False
    answer = result["structuredContent"]
    [post] = answer["posts"]
    assert post["post_id"] == post_id(1)
    assert [entry["status"] for entry in post["channels"]] == ["publishing", "published"]
    assert answer["notes"] == [NOTES["publishing"]]


async def test_a_failure_while_waiting_does_not_hide_the_post(service, tools):
    failures = [httpx.ConnectError("refused"), refused(500, "Internal error."), httpx.Response(200)]
    service.queue("GET", *failures)
    answer = await tools.publish_now("acme", [CARD], "Hallo")
    assert answer["posts"][0]["channels"][0]["status"] == "published"
    assert len(service.bodies()) == 1


@pytest.mark.parametrize("status", ["failed", "unknown"])
async def test_an_outcome_that_needs_the_user_says_what_to_do(service, tools, status):
    service.outcomes["facebook"] = status
    answer = await tools.publish_now("acme", [CARD], "Hallo", "Hallo")
    assert answer["notes"] == [NOTES[status]]
    [post] = answer["posts"]
    assert post["channels"][1].get("error") == ("Meta says no." if status == "failed" else None)
    assert (await tools.list_posts("acme"))["notes"] == [NOTES[status]]


async def test_a_repeated_call_finds_the_post_it_created_before(service, tools):
    for _ in range(2):
        planned = await tools.schedule_post("acme", [CARD], SIX, "Geplant", "Geplant")
        published = await tools.publish_now("acme", [CARD], "Sofort")
        service.clock.advance(60)
    assert planned["posts"][0]["post_id"] == post_id(1)
    assert published["posts"][0]["post_id"] == post_id(2)
    assert published["posts"][0]["channels"][0]["status"] == "published"
    assert len(service.posts) == 2


async def test_a_post_planned_for_another_time_is_not_taken_for_the_new_one(service, tools):
    await tools.schedule_post("acme", [CARD], SIX, "Hallo", "Hallo")
    now = await error_of(tools.publish_now("acme", [CARD], "Hallo", "Hallo"))
    later = await error_of(
        tools.schedule_post("acme", [CARD], "2027-01-10T19:00", "Hallo", "Hallo")
    )
    for message in (now, later):
        assert message.startswith(
            f"The same text and images are already in the post {post_id(1)}, due Sunday "
            "2027-01-10 18:00 Europe/Berlin (instagram scheduled, facebook scheduled), so nothing "
            "new was created."
        )
        assert "10 minutes" not in message
    assert now.endswith("move it with update_post to three minutes from now.")
    assert later.endswith("To move it, call update_post with the new publish_at.")
    assert len(service.posts) == 1


async def test_a_channel_the_existing_post_lacks_is_named(service, tools):
    await tools.schedule_post("acme", [CARD], SIX, "Hallo")
    message = await error_of(tools.schedule_post("acme", [CARD], SIX, "Hallo", "Hallo"))
    assert message.endswith("Facebook is missing there: pass facebook_text alone to create it.")
    await tools.schedule_post("acme", [CARD], SIX, None, "Hallo")
    assert len(service.posts) == 2


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
        httpx.RemoteProtocolError("cut"),
        refused(500, "Internal error."),
        httpx.Response(502, text="<html>Bad gateway</html>"),
        httpx.Response(201, json={"ok": True}),
    ],
)
async def test_without_a_clear_answer_the_same_call_may_be_repeated(service, tools, answer):
    service.queue("POST", answer)
    message = await error_of(tools.schedule_post("acme", [CARD], SIX, "Hallo"))
    assert message.endswith(REPEAT)
    assert "publish.test" not in message


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (refused(400, "media: Image 1 has expired."), "media: Image 1 has expired."),
        (
            refused(503, "The storage of the media is not available, retry later."),
            "The storage of the media is not available, retry later. This is temporary, retrying "
            "in a few minutes is safe.",
        ),
        (httpx.Response(401), PUBLISH.rejected),
    ],
)
async def test_a_refusal_does_not_ask_for_the_same_call_again(service, tools, answer, message):
    service.queue("POST", answer)
    assert await error_of(tools.publish_now("acme", [CARD], "Hallo")) == message


async def test_when_the_second_post_fails_the_answer_names_the_first(service, tools):
    service.queue("POST", answered(post_of(9, targets=[target_of("instagram", "publishing")]), 201))
    service.queue("POST", refused(503, "The storage is away."))
    message = await error_of(tools.publish_now("acme", [CARD], "Kurz", "Lang"))
    assert message == (
        f"The Instagram post exists as {post_id(9)}, due Sunday 2027-01-10 18:00 Europe/Berlin "
        "(instagram publishing). The Facebook post failed: The storage is away. This is temporary, "
        "retrying in a few minutes is safe. Exactly the same call within 10 minutes creates only "
        "what is missing. Later, look with list_posts first, then pass facebook_text alone."
    )


async def test_the_same_call_again_creates_only_the_missing_post(service, tools):
    create = service._create
    service._create = lambda body: create(body) if body["text"] == "Kurz" else httpx.Response(500)
    await error_of(tools.schedule_post("acme", [CARD], SIX, "Kurz", "Lang"))
    service._create = create
    answer = await tools.schedule_post("acme", [CARD], SIX, "Kurz", "Lang")
    assert [post["post_id"] for post in answer["posts"]] == [post_id(1), post_id(2)]
    assert [post["text"] for post in service.posts.values()] == ["Kurz", "Lang"]


async def test_a_call_ends_before_claude_gives_up_on_it(service, tools):
    await tools.schedule_post("acme", [CARD], SIX, "Hallo")
    service.takes_s = 150
    service.outcomes["facebook"] = "publishing"
    answer = await tools.publish_now("acme", [CARD], "Kurz", "Lang")
    timeouts = [request.extensions["timeout"]["read"] for request in service.sent("POST")]
    assert timeouts == [120.0, 120.0, 50.0]
    assert answer["notes"] == [NOTES["publishing"]]


async def test_list_posts_starts_today_in_berlin(service, tools):
    service.clock.now = datetime(2027, 7, 9, 22, 30, tzinfo=UTC).timestamp()
    await tools.list_posts("acme")
    await tools.list_posts("acme", date(2027, 1, 1), date(2027, 1, 10), "failed")
    assert [dict(request.url.params) for request in service.requests] == [
        {"from": "2027-07-09T22:00:00Z"},
        {"from": "2026-12-31T23:00:00Z", "to": "2027-01-10T23:00:00Z", "status": "failed"},
    ]


async def test_list_posts_without_from_day_refuses_a_last_day_in_the_past(service, tools):
    message = await error_of(tools.list_posts("acme", to_day=date(2027, 1, 9)))
    assert "to_day lies before from_day, which is today" in message
    assert service.requests == []


async def test_a_long_list_is_cut_and_says_so(service, tools):
    service.posts = {post_id(n): post_of(n, text="Zeile\n\n" + "x" * 500) for n in range(53)}
    answer = await tools.list_posts("acme")
    assert len(answer["posts"]) == 50
    assert answer["posts"][0]["text_start"] == "Zeile " + "x" * 94 + "…"
    [note] = answer["notes"]
    assert note.startswith("3 later posts are not shown.")
    assert "files.test" not in json.dumps(answer)


async def test_one_post_comes_with_its_whole_text_and_its_images(service, tools):
    text = "Zeile\n\n" + "x" * 500
    service.posts[post_id(1)] = post_of(1, text=text)
    answer = await tools.list_posts("acme", post_id=f" {post_id(1)} ")
    [post] = answer["posts"]
    assert (post["text"], post["images"]) == (text, [CARD])
    assert "notes" not in answer


async def test_update_post_sends_only_what_changes(service, tools):
    service.posts[post_id(1)] = post_of(1)
    moved = await tools.update_post("acme", post_id(1), "2027-01-10T19:00")
    assert [request.method for request in service.requests] == ["PATCH"]
    assert moved["posts"][0]["publish_at"] == "Sunday 2027-01-10 19:00"
    await tools.update_post(
        "acme", post_id(1), text="Neu", channels=["facebook"], images=[CARD, CARD]
    )
    assert service.bodies("PATCH") == [
        {"publish_at": "2027-01-10T18:00:00+00:00"},
        {"text": "Neu", "channels": ["facebook"], "media": [CARD, CARD]},
    ]
    assert {request.extensions["timeout"]["read"] for request in service.sent("PATCH")} == {120.0}
    message = await error_of(tools.update_post("acme", post_id(1)))
    assert message == "Pass what to change: publish_at, text, channels or images."


@pytest.mark.parametrize(
    ("before", "changes", "message"),
    [
        ({}, {"text": "x" * 2201}, "at most 2200 characters"),
        (
            {"text": "#a " * 31, "targets": [target_of("facebook")]},
            {"channels": ["instagram"]},
            "31",
        ),
        ({}, {"images": [TALL]}, "no 9:16"),
    ],
)
async def test_a_change_is_checked_against_the_rest_of_the_post(
    service, tools, before, changes, message
):
    service.posts[post_id(1)] = post_of(1, **before)
    refused_with = await error_of(tools.update_post("acme", post_id(1), **changes))
    assert message in refused_with
    assert refused_with.endswith("The post was not changed.")
    assert service.sent("PATCH") == []


async def test_a_refused_change_comes_through_and_a_lost_answer_asks_for_a_look(service, tools):
    due = "The post is due within a minute and can no longer be changed."
    service.queue("PATCH", refused(409, due), httpx.ReadTimeout("slow"))
    assert await error_of(tools.update_post("acme", post_id(1), SIX)) == due
    assert (await error_of(tools.update_post("acme", post_id(1), SIX))).endswith(LOOK)
    service.queue("DELETE", httpx.ReadTimeout("slow"))
    assert (await error_of(tools.cancel_post("acme", post_id(1)))).endswith(LOOK)


async def test_cancel_post_answers_with_the_cancelled_post(service, tools):
    service.posts[post_id(1)] = post_of(1)
    answer = await tools.cancel_post("acme", post_id(1))
    assert [entry["status"] for entry in answer["posts"][0]["channels"]] == ["cancelled"] * 2


async def test_a_post_that_went_out_instead_is_not_reported_as_cancelled(service, tools):
    service.queue("DELETE", answered(post_of(1, targets=[target_of("instagram", "publishing")])))
    message = await error_of(tools.cancel_post("acme", post_id(1)))
    assert message.startswith("The post was not cancelled. It is due Sunday 2027-01-10 18:00")
    assert "instagram publishing" in message


@pytest.mark.parametrize("value", ["", "po_1", "../channels", post_id(1) + "/x", "18:00"])
async def test_what_is_no_post_id_never_reaches_a_path(service, tools, value):
    for refusal in (
        tools.list_posts("acme", post_id=value),
        tools.update_post("acme", value, text="Neu"),
        tools.cancel_post("acme", value),
    ):
        assert "post_id must be the id of a post" in await error_of(refusal)
    assert service.requests == []


async def test_the_log_names_the_posts_but_no_text_and_no_url(caplog):
    caplog.set_level(logging.DEBUG)
    service = FakePublish(now=datetime.now(UTC))
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat(timespec="seconds")
    secret = "Vertraulich"
    async with connected(service) as use:
        results = [
            await use("schedule_post", images=[CARD], publish_at=soon, instagram_text=secret),
            await use("publish_now", images=[CARD], facebook_text=f"{secret} zwei"),
            await use("update_post", post_id=post_id(1), text=f"{secret} drei"),
            await use("cancel_post", post_id=post_id(1)),
            await use("list_posts"),
            await use("publish_now", images=secret),
        ]
    assert [result["isError"] for result in results] == [False] * 5 + [True]
    messages = [record.getMessage() for record in caplog.records]
    for message in messages:
        assert not message.startswith("Published tenant=")
        for part in (secret, "files.test", "/o/", "instagram.test"):
            assert part not in message, message
    for start in ("Created a post", "Changed a post", "Cancelled a post"):
        assert any(m.startswith(f"{start} tenant=default post=po_") for m in messages), start
