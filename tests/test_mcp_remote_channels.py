import logging
from datetime import UTC, datetime, timedelta
from itertools import combinations, product

import httpx
import pytest

import publishing
from errors import AssetsError
from publishing import (
    CHANNELS,
    INSIGHTS,
    NO_LINK,
    Extras,
    TikTok,
    YouTube,
    drafts_of,
    problem_of,
)
from tests.fake_publish import (
    ACCOUNTS,
    CARD,
    DEFAULTS,
    EXTRAS,
    PDF,
    SETTINGS,
    SIX,
    TALL,
    VIDEO,
    FakePublish,
    answered,
    connected,
    error_of,
    kept,
    measured,
    out,
    post_id,
    post_of,
    refusal_of,
    refused,
    target_of,
    tools_of,
)
from tests.mcp_remote import call, remote_config, running, sign_in

TEXTS = {f"{channel}_text": f"Text für {name}" for channel, name in CHANNELS.items()}
DUE = "due Sunday 2027-01-10 18:00 Europe/Berlin"


@pytest.fixture
def service():
    return FakePublish(channels=ACCOUNTS)


@pytest.fixture
def tools(service):
    return tools_of(service)


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(publishing, "PAUSE_S", 0.0)


def same_text(*channels, text="Hallo"):
    return {f"{channel}_text": text for channel in channels}


def subsets(values):
    return [some for size in range(1, len(values) + 1) for some in combinations(values, size)]


async def schemas():
    async with running(
        remote_config(publish=SETTINGS), transport=httpx.MockTransport(FakePublish())
    ) as remote:
        token = (await sign_in(remote)).access
        listed = (await call(remote.client, token, "tools/list")).json()["result"]["tools"]
    return {entry["name"]: entry["inputSchema"] for entry in listed}


async def test_the_tools_know_every_channel_and_the_settings_of_the_service():
    found = await schemas()
    channels = found["update_post"]["properties"]["channels"]["anyOf"][0]["items"]["enum"]
    assert channels == list(CHANNELS) == list(ACCOUNTS)
    for name in ("publish_now", "schedule_post"):
        assert TEXTS.keys() <= found[name]["properties"].keys()
        assert "pdf" in found[name]["properties"]
    settings = [
        {name: found[tool]["properties"][name] for name in DEFAULTS}
        for tool in ("publish_now", "schedule_post", "update_post")
    ]
    assert settings[0] == settings[1] == settings[2]
    assert {"tiktok": TikTok().model_dump(), "youtube": YouTube().model_dump()} == DEFAULTS


def test_the_tools_refuse_what_the_service_refuses_and_nothing_else():
    fields = {
        **{name: value for name, value in EXTRAS.items() if name != "alt_texts"},
        "alt_texts": None,
        "cover": TALL,
        "tiktok": TikTok(comments=False),
        "youtube": YouTube(privacy="private"),
    }
    some_fields = [dict(some) for some in subsets(fields.items())]
    shown = ([CARD], [CARD, CARD], [VIDEO], [PDF])
    checked = 0
    for channels, given, media in product(subsets(CHANNELS), [{}, *some_fields], shown):
        if "alt_texts" in given:
            given = given | {"alt_texts": ["Drei Lampen"] * len(media)}
        extras = Extras(**given)
        body = {"text": "Hallo", "channels": channels, "media": media}
        try:
            [draft] = drafts_of(dict.fromkeys(channels, "Hallo"), extras)
        except AssetsError as exc:
            assert refusal_of(body | extras.given()), (body, given, str(exc))
            continue
        problem = problem_of(draft.channels, draft.text, media, draft.fields)
        refusal = refusal_of(body | draft.fields)
        assert (problem is None) == (refusal is None), (body, draft.fields, problem, refusal)
        checked += 1
    assert checked > 5000


async def test_every_text_goes_to_its_own_channel(service, tools):
    await tools.schedule_post("acme", None, SIX, video=VIDEO, **TEXTS)
    assert [(body["text"], body["channels"]) for body in service.bodies()] == [
        ("Text für Facebook", ["facebook"]),
        ("Text für TikTok", ["tiktok"]),
        ("Text für LinkedIn", ["linkedin"]),
        ("Text für Instagram", ["instagram"]),
        ("Text für YouTube", ["youtube"]),
    ]


async def test_channels_with_the_same_text_share_a_post(service, tools):
    texts = same_text("youtube", "linkedin", text=" Mehr dazu\n") | same_text("facebook", "tiktok")
    answer = await tools.publish_now("acme", None, "Hallo", video=VIDEO, **texts)
    assert [(body["text"], body["channels"]) for body in service.bodies()] == [
        ("Hallo", ["instagram", "facebook", "tiktok"]),
        ("Mehr dazu", ["youtube", "linkedin"]),
    ]
    statuses = [[entry["status"] for entry in post["channels"]] for post in answer["posts"]]
    assert statuses == [["published"] * 3, ["published"] * 2]


async def test_every_post_gets_only_what_its_channels_take(service, tools):
    extras = Extras(
        first_comment="Alle Ideen im Blog",
        collaborators=["partner"],
        place_id="1234567890",
        ai_generated=True,
        cover=TALL,
        tiktok=TikTok(comments=False),
        youtube=YouTube(title="Drei Lampen"),
    )
    await tools.schedule_post("acme", None, SIX, extras=extras, video=VIDEO, **TEXTS)
    bodies = {body["channels"][0]: body for body in service.bodies()}
    everywhere = {"text", "channels", "media", "publish_at", "cover"}
    assert {channel: body.keys() - everywhere for channel, body in bodies.items()} == {
        "instagram": {"first_comment", "collaborators", "place_id", "ai_generated"},
        "facebook": {"first_comment", "place_id", "ai_generated"},
        "tiktok": {"ai_generated", "tiktok"},
        "youtube": {"first_comment", "ai_generated", "youtube"},
        "linkedin": {"first_comment"},
    }
    assert bodies["tiktok"]["tiktok"] == DEFAULTS["tiktok"] | {"comments": False}
    assert bodies["youtube"]["youtube"] == DEFAULTS["youtube"] | {"title": "Drei Lampen"}


@pytest.mark.parametrize(
    ("channels", "extras", "message"),
    [
        (["tiktok"], {"first_comment": "Neu"}, "TikTok takes no first_comment"),
        (["tiktok", "linkedin"], {"place_id": "1"}, "Only Instagram and Facebook have place_id"),
        (["linkedin"], {"ai_generated": True}, "Facebook, TikTok and YouTube have ai_generated"),
        (["linkedin"], {"collaborators": ["partner"]}, "Only Instagram has collaborators"),
        (["linkedin"], {"tiktok": TikTok(duet=False)}, "tiktok holds settings for TikTok, and"),
        (["instagram"], {"youtube": YouTube(title="Neu")}, "youtube holds settings for YouTube"),
    ],
)
async def test_a_field_that_no_channel_takes_is_refused_before_the_first_post(
    service, tools, channels, extras, message
):
    texts = {name: TEXTS[name] for name in same_text(*channels)}
    for refusal in (
        tools.publish_now("acme", [CARD], extras=Extras(**extras), **texts),
        tools.schedule_post("acme", [CARD], SIX, extras=Extras(**extras), **texts),
    ):
        refused_with = await error_of(refusal)
        assert message in refused_with
        assert refused_with.endswith("No post was created.")
    assert service.requests == []


@pytest.mark.parametrize("closed", [{"privacy": "private"}, {"made_for_kids": True}])
async def test_a_comment_goes_past_a_video_that_youtube_closes_for_comments(service, tools, closed):
    extras = Extras(first_comment="Neu", youtube=YouTube(**closed))
    texts = same_text("youtube") | same_text("tiktok", text="Kurz")
    message = await error_of(tools.publish_now("acme", None, extras=extras, video=VIDEO, **texts))
    assert "YouTube none on a video that is private or made for kids" in message
    assert service.requests == []
    await tools.publish_now("acme", None, "Neu", extras=extras, video=VIDEO, **texts)
    comments = {body["channels"][0]: body.get("first_comment") for body in service.bodies()}
    assert comments == {"tiktok": None, "instagram": "Neu", "youtube": None}


async def test_alt_texts_are_left_out_where_only_tiktok_would_get_them(service, tools):
    extras = Extras(alt_texts=["Drei Lampen"])
    await tools.publish_now("acme", [CARD], extras=extras, tiktok_text="Hallo")
    await tools.publish_now("acme", [CARD], "Kurz", extras=extras, tiktok_text="Lang")
    assert [body.get("alt_texts") for body in service.bodies()] == [None, ["Drei Lampen"], None]


@pytest.mark.parametrize(
    ("images", "pdf", "channels", "message"),
    [
        ([CARD], None, ["youtube"], "YouTube takes a video only, and this post shows images."),
        ([CARD, CARD], None, ["linkedin"], "of its own: pass pdf and linkedin_text alone."),
        ([CARD, PDF], None, ["linkedin"], "A post with a PDF shows nothing else."),
        ([CARD, VIDEO], None, ["tiktok"], "A post with a video shows nothing else."),
        (None, PDF, ["instagram"], "Only LinkedIn takes a PDF"),
        (None, PDF, ["linkedin", "instagram"], "so pass linkedin_text alone with it."),
    ],
)
async def test_what_a_channel_does_not_show_is_refused_before_the_first_post(
    service, tools, images, pdf, channels, message
):
    for texts in (same_text(*channels), {name: TEXTS[name] for name in same_text(*channels)}):
        refused_with = await error_of(tools.publish_now("acme", images, pdf=pdf, **texts))
        assert message in refused_with
        assert refused_with.endswith("No post was created.")
    assert service.requests == []


@pytest.mark.parametrize(
    ("channel", "video", "text", "message"),
    [
        ("tiktok", VIDEO, "x" * 2200, "at most 2200 characters, and this text has 2201."),
        ("tiktok", None, "x" * 4000, "at most 4000 characters, and this text has 4001."),
        ("tiktok", VIDEO, "😀" * 1100, "2200 characters, and by its count this text has 2201."),
        ("linkedin", None, "x" * 3000, "at most 3000 characters, and this text has 3001."),
        ("linkedin", None, "😀" * 1500, "3000 characters, and by its count this text has 3001."),
        ("youtube", VIDEO, "Titel\n" + "ü" * 2497, "5000 bytes, and by its count this text has"),
    ],
)
async def test_every_channel_counts_a_text_in_its_own_way(
    service, tools, channel, video, text, message
):
    images = None if video else [CARD]
    await tools.publish_now("acme", images, video=video, **same_text(channel, text=text))
    assert len(service.posts) == 1
    longer = same_text(channel, text=text + "x")
    refused_with = await error_of(tools.publish_now("acme", images, video=video, **longer))
    assert refused_with.startswith(f"{CHANNELS[channel]} takes at most ")
    assert f"{message}" in refused_with
    assert len(service.bodies()) == 1


async def test_a_comment_may_be_shorter_on_linkedin(service, tools):
    async def publish(comment, *channels):
        extras = Extras(first_comment=comment)
        return await tools.publish_now("acme", [CARD], extras=extras, **same_text(*channels))

    message = await error_of(publish("x" * 1251, "facebook", "linkedin"))
    assert message.startswith(
        "A comment on LinkedIn takes at most 1250 characters, and first_comment has 1251."
    )
    await publish("x" * 1250, "facebook", "linkedin")
    assert len(service.bodies()) == 1


@pytest.mark.parametrize(
    ("text", "title", "message"),
    [
        (
            "x" * 101,
            "",
            "the first line of the text, which stands in for it, has 101. Pass a title",
        ),
        ("Hallo", "x" * 101, "at most 100 characters, and this one has 101."),
        ("Hallo", "😀" * 51, "at most 100 characters, and this one has 102."),
        ("Hallo", "a > b", "YouTube takes a title of one line without < and >."),
        ("Hallo", "a\nb", "YouTube takes a title of one line without < and >."),
        ("a < b", "Titel", "YouTube takes no text with < or >."),
    ],
)
async def test_what_youtube_does_not_take_as_a_title_or_a_text_is_refused_at_once(
    service, tools, text, title, message
):
    async def publish(text, title):
        extras = Extras(youtube=YouTube(title=title))
        return await tools.publish_now("acme", None, extras=extras, video=VIDEO, youtube_text=text)

    assert message in await error_of(publish(text, title))
    assert service.requests == []
    await publish("x" * 101, "Titel")
    await publish("Titel \n" + "x" * 101, "")
    assert len(service.bodies()) == 2


@pytest.mark.parametrize(
    ("video", "settings", "message"),
    [
        (VIDEO, {"privacy": "friends"}, "A video on TikTok is always public"),
        (
            None,
            {"privacy": "private", "paid_partnership": True},
            "no paid_partnership in a private",
        ),
        (None, {"cover_at": 0.0}, "Only a video has a cover. Leave cover_at out of tiktok."),
    ],
)
async def test_settings_that_tiktok_refuses_never_reach_the_service(
    service, tools, video, settings, message
):
    async def publish(video, settings):
        images, extras = None if video else [CARD], Extras(tiktok=TikTok(**settings))
        return await tools.publish_now("acme", images, None, None, extras, video, tiktok_text="Hi")

    assert message in await error_of(publish(video, settings))
    assert service.requests == []
    await publish(None, {"privacy": "private"})
    await publish(VIDEO, {"cover_at": 2.5, "paid_partnership": True})
    assert len(service.bodies()) == 2


async def test_the_settings_go_from_claude_to_the_service_and_a_misspelled_one_goes_nowhere():
    service = FakePublish(now=datetime.now(UTC), channels=ACCOUNTS)
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat(timespec="seconds")
    settings = {
        "tiktok": {"duet": False, "cover_at": 2},
        "youtube": {"title": " Drei Lampen ", "privacy": "unlisted"},
    }
    content = {"video": VIDEO, **settings}
    async with connected(service) as use:
        results = [
            await use("publish_now", **content, **same_text("tiktok", "youtube")),
            await use(
                "schedule_post",
                publish_at=soon,
                tiktok_text="Kurz",
                youtube_text="Lang",
                **content,
            ),
            await use("schedule_post", publish_at=soon, pdf=PDF, linkedin_text="Hallo"),
            await use("update_post", post_id=post_id(2), tiktok={"comments": False}),
            await use("update_post", post_id=post_id(4), pdf=PDF.replace("D" * 32, "E" * 32)),
        ]
        requests = len(service.requests)
        for name in settings:
            wrong = content | {name: {"privat": True}}
            results.append(await use("publish_now", **wrong, **same_text("tiktok", "youtube")))
    assert [result["isError"] for result in results] == [False] * 5 + [True] * 2
    assert len(service.requests) == requests
    sent = {
        "tiktok": DEFAULTS["tiktok"] | {"duet": False, "cover_at": 2.0},
        "youtube": {"title": "Drei Lampen", "privacy": "unlisted", "made_for_kids": False},
    }
    both, tiktok, youtube, pdf = service.bodies()
    assert {name: both[name] for name in DEFAULTS} == sent
    assert (tiktok["tiktok"], youtube["youtube"]) == (sent["tiktok"], sent["youtube"])
    assert (pdf["media"], pdf["channels"]) == ([PDF], ["linkedin"])
    assert service.bodies("PATCH") == [
        {"tiktok": sent["tiktok"] | {"comments": False}},
        {"media": [PDF.replace("D" * 32, "E" * 32)]},
    ]


async def test_only_the_channels_of_a_call_have_to_be_connected(service, tools):
    service.channels = {name: ACCOUNTS[name] for name in ("instagram", "linkedin")}
    await tools.publish_now("acme", [CARD], "Kurz", linkedin_text="Lang")
    assert len(service.posts) == 2
    message = await error_of(
        tools.publish_now("acme", [CARD], "Neu", "Alt", tiktok_text="Hier", linkedin_text="Dort")
    )
    assert message == ("Facebook and TikTok are not connected for this team. No post was created.")
    assert len(service.posts) == 2


async def test_when_a_later_post_fails_the_answer_names_every_channel(service, tools):
    service.queue(
        "POST",
        answered(post_of(8, targets=[target_of("facebook", "publishing")]), 201),
        answered(post_of(9, targets=[target_of("tiktok", "publishing")]), 201),
        refused(503, "The storage is away."),
    )
    message = await error_of(tools.publish_now("acme", None, video=VIDEO, **TEXTS))
    assert message == (
        f"The Facebook post exists as {post_id(8)}, {DUE} (facebook publishing). The TikTok post "
        f"exists as {post_id(9)}, {DUE} (tiktok publishing). The LinkedIn post failed: The storage "
        "is away. This is temporary, retrying in a few minutes is safe. Nothing was created for "
        "Instagram and YouTube. Exactly the same call within 10 minutes creates only what is "
        "missing. Later, look with list_posts first, then pass linkedin_text, instagram_text and "
        "youtube_text alone."
    )


async def test_a_video_that_a_channel_refuses_leaves_as_little_behind_as_possible(service, tools):
    narrow = "media: LinkedIn takes a video from 1:2.4 to 2.4:1 only. It can go to another channel."
    long = "media: TikTok takes a video of at most 600 seconds. It can go to another channel."
    service.against_video = {"tiktok": long, "linkedin": narrow}
    texts = {name: text for name, text in TEXTS.items() if name != "facebook_text"}
    assert await error_of(tools.publish_now("acme", None, video=VIDEO, **texts)) == long
    assert service.posts == {}
    del service.against_video["tiktok"]
    message = await error_of(
        tools.schedule_post(
            "acme", None, SIX, video=VIDEO, tiktok_text="Kurz", linkedin_text="Lang"
        )
    )
    assert message == (
        f"The TikTok post exists as {post_id(1)}, {DUE} (tiktok scheduled). The LinkedIn post "
        f"failed: {narrow} With that corrected, pass linkedin_text alone."
    )


async def test_a_post_that_exists_for_another_time_does_not_hide_the_ones_after_it(service, tools):
    await tools.schedule_post("acme", [CARD], "2027-01-10T19:00", tiktok_text="Für TikTok")
    message = await error_of(
        tools.schedule_post(
            "acme", [CARD], SIX, "Hallo", tiktok_text="Für TikTok", linkedin_text="Lang"
        )
    )
    assert message.startswith(f"The Instagram post exists as {post_id(2)}, {DUE} ")
    assert "The TikTok post failed: The same text and images are already in the post" in message
    assert message.endswith("Nothing was created for LinkedIn yet: pass linkedin_text alone.")
    assert "10 minutes" not in message


async def test_the_same_call_again_creates_only_the_missing_posts(service, tools):
    extras = Extras(
        first_comment="Alle Ideen im Blog",
        cover=TALL,
        tiktok=TikTok(comments=False),
        youtube=YouTube(title=" Drei Lampen "),
    )

    async def plan():
        return await tools.schedule_post("acme", None, SIX, extras=extras, video=VIDEO, **TEXTS)

    create = service._create
    service._create = lambda body: (
        httpx.Response(500) if body["channels"] == ["linkedin"] else create(body)
    )
    await error_of(plan())
    assert len(service.posts) == 2
    service._create = create
    for _ in range(2):
        answer = await plan()
        assert [post["post_id"] for post in answer["posts"]] == [post_id(n) for n in range(1, 6)]
    assert len(service.posts) == 5


@pytest.mark.parametrize(
    ("name", "other"),
    [("tiktok", TikTok(comments=False)), ("youtube", YouTube(title="Vier Lampen"))],
)
async def test_a_post_with_other_settings_is_not_taken_for_the_new_one(service, tools, name, other):
    async def plan(**settings):
        extras, texts = Extras(**settings), same_text("tiktok", "youtube")
        return await tools.schedule_post("acme", None, SIX, None, None, extras, VIDEO, **texts)

    for settings in ({}, {name: type(other)()}, {name: type(other)(privacy="public")}):
        assert (await plan(**settings))["posts"][0]["post_id"] == post_id(1)
    message = await error_of(plan(**{name: other}))
    assert message.endswith(
        f"It has other values than this call for {name}: pass them to update_post."
    )
    assert len(service.posts) == 1


async def test_a_post_that_exists_is_compared_by_what_the_shared_channels_take(service, tools):
    extras = Extras(**EXTRAS)
    await tools.schedule_post(
        "acme", [CARD], SIX, extras=extras, **same_text("instagram", "tiktok")
    )
    labelled = Extras(alt_texts=["Vier Lampen"], ai_generated=True)
    answer = await tools.schedule_post("acme", [CARD], SIX, extras=labelled, tiktok_text="Hallo")
    assert answer["posts"][0]["post_id"] == post_id(1)
    everywhere = same_text("instagram", "facebook", "tiktok", "linkedin")
    message = await error_of(tools.schedule_post("acme", [CARD], SIX, extras=extras, **everywhere))
    assert message.endswith(
        "so nothing new was created. Facebook and LinkedIn are missing there: pass facebook_text "
        "and linkedin_text alone to create them."
    )


async def test_a_carousel_for_instagram_and_linkedin_is_a_post_with_images_and_one_with_a_pdf(
    service, tools
):
    text = "Drei Ideen\n\nWomit fängst du an?"
    await tools.schedule_post("acme", [CARD, CARD], SIX, text)
    planned = await tools.schedule_post("acme", None, SIX, pdf=PDF, linkedin_text=text)
    assert service.bodies()[1] == {
        "text": text,
        "channels": ["linkedin"],
        "media": [PDF],
        "publish_at": "2027-01-10T17:00:00+00:00",
    }
    assert planned["posts"] == [
        {
            "post_id": post_id(2),
            "publish_at": "Sunday 2027-01-10 18:00",
            "channels": [{"channel": "linkedin", "status": "scheduled"}],
            "text_start": "Drei Ideen Womit fängst du an?",
            "has_pdf": True,
        }
    ]
    [whole] = (await tools.list_posts("acme", post_id=post_id(2)))["posts"]
    assert whole["pdf"] == kept(PDF)
    assert not whole.keys() & {"images", "video", "has_pdf", "alt_texts"}
    message = await error_of(tools.publish_now("acme", None, pdf=PDF, linkedin_text=text))
    assert message.startswith(f"The same text and PDF are already in the post {post_id(2)}")


@pytest.mark.parametrize(
    ("extras", "message"),
    [
        (Extras(alt_texts=["Drei Ideen"]), "A PDF has no alt texts. Leave alt_texts out."),
        (Extras(cover=TALL), "Only a video has a cover. Leave cover out."),
    ],
)
async def test_a_pdf_has_neither_alt_texts_nor_a_cover(service, tools, extras, message):
    refusal = tools.publish_now("acme", None, extras=extras, pdf=PDF, linkedin_text="Hallo")
    assert (await error_of(refusal)).startswith(message)
    assert service.requests == []


async def test_a_change_of_one_setting_keeps_the_others(service, tools):
    targets = [target_of("tiktok"), target_of("youtube")]
    tiktok = {"duet": False, "cover_at": 2.5}
    youtube = {"title": "Drei Lampen", "privacy": "unlisted"}
    service.posts[post_id(1)] = post_of(
        1, media=[VIDEO], targets=targets, tiktok=tiktok, youtube=youtube
    )
    for extras in (
        Extras(tiktok=TikTok(comments=False), youtube=YouTube(title="Vier Lampen")),
        Extras(tiktok=TikTok(cover_at=None)),
        Extras(youtube=YouTube(title="")),
    ):
        await tools.update_post("acme", post_id(1), extras=extras)
    assert service.bodies("PATCH") == [
        {
            "tiktok": DEFAULTS["tiktok"] | tiktok | {"comments": False},
            "youtube": DEFAULTS["youtube"] | youtube | {"title": "Vier Lampen"},
        },
        {"tiktok": DEFAULTS["tiktok"] | {"duet": False, "comments": False}},
        {"youtube": DEFAULTS["youtube"] | {"privacy": "unlisted"}},
    ]


@pytest.mark.parametrize(
    ("channels", "emptied"),
    [
        (
            ["tiktok"],
            {"alt_texts": [], "first_comment": "", "collaborators": [], "place_id": ""},
        ),
        (["linkedin"], {"collaborators": [], "place_id": "", "ai_generated": False}),
        (["facebook", "linkedin"], {"collaborators": []}),
        (["instagram", "tiktok"], {}),
    ],
)
async def test_a_post_loses_what_its_new_channels_do_not_take(service, tools, channels, emptied):
    targets = [target_of("instagram"), target_of("tiktok")]
    service.posts[post_id(1)] = post_of(1, targets=targets, tiktok={"duet": False}, **EXTRAS)
    service.posts[post_id(2)] = post_of(2, targets=targets)
    for number in (1, 2):
        await tools.update_post("acme", post_id(number), channels=channels)
    assert service.bodies("PATCH") == [{"channels": channels} | emptied, {"channels": channels}]
    stays = "tiktok" in channels
    assert service.posts[post_id(1)]["tiktok"] == (
        DEFAULTS["tiktok"] | {"duet": False} if stays else None
    )


@pytest.mark.parametrize(
    ("media", "extras", "refused_on"),
    [
        (CARD, EXTRAS, "youtube"),
        (VIDEO, {name: EXTRAS[name] for name in EXTRAS if name != "alt_texts"}, None),
    ],
)
async def test_a_post_can_move_to_all_channels_that_show_it(
    service, tools, media, extras, refused_on
):
    before = [channel for channel in CHANNELS if channel != refused_on]
    for channels in subsets(CHANNELS):
        service.posts[post_id(1)] = post_of(
            1, media=[media], targets=[*map(target_of, before)], **extras
        )
        change = tools.update_post("acme", post_id(1), channels=channels)
        if refused_on in channels:
            assert (await error_of(change)).endswith("The post was not changed.")
        else:
            [post] = (await change)["posts"]
            assert [entry["channel"] for entry in post["channels"]] == list(channels)


async def test_a_comment_has_to_go_before_youtube_closes_the_video_for_comments(service, tools):
    private = YouTube(privacy="private")
    service.posts[post_id(1)] = post_of(
        1, media=[VIDEO], targets=[target_of("youtube")], first_comment="Neu"
    )
    message = await error_of(tools.update_post("acme", post_id(1), extras=Extras(youtube=private)))
    assert message == (
        "TikTok takes no first_comment, and YouTube none on a video that is private or made for "
        "kids. This post goes nowhere else. The post was not changed."
    )
    both = Extras(first_comment="", youtube=private)
    await tools.update_post("acme", post_id(1), extras=both)
    service.posts[post_id(2)] = post_of(
        2,
        media=[VIDEO],
        targets=[target_of("instagram"), target_of("youtube")],
        first_comment="Neu",
        youtube={"privacy": "private"},
    )
    await tools.update_post("acme", post_id(2), channels=["youtube"])
    assert service.bodies("PATCH") == [
        {"first_comment": "", "youtube": DEFAULTS["youtube"] | {"privacy": "private"}},
        {"channels": ["youtube"], "first_comment": ""},
    ]


@pytest.mark.parametrize(
    ("before", "changes", "message"),
    [
        ({"media": [CARD, CARD]}, {"channels": ["linkedin"]}, "LinkedIn takes one image."),
        ({}, {"channels": ["instagram", "youtube"]}, "YouTube takes a video only"),
        ({}, {"extras": Extras(tiktok=TikTok(duet=False))}, "tiktok holds settings for TikTok"),
        (
            {"targets": [target_of("tiktok")], "tiktok": {"privacy": "private"}},
            {"extras": Extras(tiktok=TikTok(paid_partnership=True))},
            "no paid_partnership in a private post",
        ),
        ({"text": "x" * 3001}, {"channels": ["linkedin"]}, "LinkedIn takes at most 3000"),
        ({}, {"pdf": PDF}, "This post has images, which only images can replace. Cancel the post"),
        (
            {"media": [PDF], "targets": [target_of("linkedin")]},
            {"images": [CARD]},
            "This post has a PDF, which only a PDF can replace. Cancel the post",
        ),
        (
            {"media": [PDF], "targets": [target_of("linkedin")]},
            {"channels": ["linkedin", "instagram"]},
            "Only LinkedIn takes a PDF",
        ),
        ({"media": [VIDEO]}, {"pdf": PDF}, "This post has a video, which cannot be changed."),
        ({}, {"images": [CARD], "pdf": PDF}, "images, a video or a PDF. Pass one of them"),
    ],
)
async def test_a_change_that_a_channel_does_not_take_is_refused(
    service, tools, before, changes, message
):
    service.posts[post_id(1)] = post_of(1, **before)
    assert message in await error_of(tools.update_post("acme", post_id(1), **changes))
    assert service.sent("PATCH") == []


@pytest.mark.parametrize("channel", ["tiktok", "linkedin"])
async def test_an_image_gets_as_much_time_as_a_video_where_it_needs_it(monkeypatch, tools, channel):
    monkeypatch.setattr(publishing, "WAIT_S", 0.0)
    quick = await tools.publish_now("acme", [CARD], "Hallo")
    slow = await tools.publish_now("acme", [CARD], **same_text(channel))
    assert quick["posts"][0]["channels"][0]["status"] == "publishing"
    assert slow["posts"][0]["channels"][0]["status"] == "published"


async def test_a_post_on_tiktok_without_a_link_is_out_and_its_link_comes_with_the_numbers(
    service, tools
):
    service.without_link = {"tiktok"}
    answer = await tools.publish_now("acme", [CARD], "Hallo", tiktok_text="Hallo")
    instagram, tiktok = answer["posts"][0]["channels"]
    assert (tiktok["status"], "link" in tiktok, "link" in instagram) == ("published", False, True)
    assert answer["notes"] == (await tools.list_posts("acme"))["notes"] == [NO_LINK]
    measured_now = await tools.get_insights("acme", post_id=post_id(1))
    assert measured_now["posts"][0]["channels"][1]["link"] == "https://tiktok.test/p/1"
    assert "notes" not in await tools.list_posts("acme")


async def test_without_the_link_the_numbers_still_come(service, tools):
    post = out(1, "tiktok")
    post["targets"][0]["permalink"] = None
    service.queue("GET", answered(post), measured(post), refused(500, "Internal error."))
    answer = await tools.get_insights("acme", post_id=post_id(1))
    assert answer["posts"][0]["channels"] == [
        {"channel": "tiktok", "views": 900, "likes": 70, "comments": 3, "shares": 2}
    ]


async def test_the_sums_leave_out_a_channel_that_tells_no_numbers(service, tools):
    service.posts = {post_id(n): out(n, *ACCOUNTS, media=[VIDEO]) for n in (1, 2)}
    answer = await tools.get_insights("acme")
    assert answer["posts"][0]["channels"][-1] == {
        "channel": "linkedin",
        "link": "https://linkedin.test/p/1",
        "error": "LinkedIn tells no numbers of the posts on a profile.",
    }
    assert list(answer["totals"]) == ["instagram", "facebook", "tiktok", "youtube"]
    assert answer["totals"]["youtube"] == {"posts": 2, "views": 82, "likes": 12, "comments": 2}
    assert answer["notes"] == [INSIGHTS]


async def test_a_list_shows_the_settings_that_differ_and_one_post_shows_all(service, tools):
    targets = [target_of("tiktok"), target_of("youtube")]
    changed = {"tiktok": {"comments": False, "cover_at": 0.0}, "youtube": {"title": "Drei Lampen"}}
    service.posts[post_id(1)] = post_of(1, media=[VIDEO], targets=targets, **changed)
    service.posts[post_id(2)] = post_of(2, targets=targets[:1])
    first, second = (await tools.list_posts("acme"))["posts"]
    assert {name: first[name] for name in DEFAULTS} == changed
    assert not second.keys() & DEFAULTS.keys()
    [whole] = (await tools.list_posts("acme", post_id=post_id(2)))["posts"]
    assert whole["tiktok"] == {
        name: value for name, value in DEFAULTS["tiktok"].items() if value is not None
    }
    assert "youtube" not in whole


async def test_the_log_names_no_title_and_no_text_of_any_channel(caplog):
    caplog.set_level(logging.DEBUG)
    service = FakePublish(now=datetime.now(UTC), channels=ACCOUNTS)
    secret = "Vertraulich"
    texts = {name: f"{secret} {name}" for name in TEXTS}
    settings = {"tiktok": {"comments": False}, "youtube": {"title": f"{secret} Titel"}}
    async with connected(service) as use:
        results = [
            await use("publish_now", video=VIDEO, **texts, **settings),
            await use("publish_now", pdf=PDF, linkedin_text=secret),
            await use("publish_now", images=[CARD], **texts),
            await use("publish_now", video=VIDEO, **texts, youtube={"title": f"{secret}\n" * 2}),
        ]
    assert [result["isError"] for result in results] == [False, False, True, True]
    messages = [record.getMessage() for record in caplog.records]
    for message in messages:
        for part in (secret, "files.test", "/o/", "/p/", "tiktok.test"):
            assert part not in message, message
    created = [message for message in messages if message.startswith("Created a post")]
    assert [" videos=1 " in message for message in created] == [True] * 5 + [False]
    assert " channels=linkedin pdfs=1 " in created[-1]
