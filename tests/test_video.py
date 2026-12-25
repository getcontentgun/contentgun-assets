import re
import struct
from pathlib import Path

import pytest

from app import video as video_module
from app.upload_page import TEXTS, refusal
from app.video import Video, VideoError, prepare_video
from tests.videos import CHUNKS, box, track, video


def prepared(folder: Path, data: bytes) -> tuple[Video, bytes]:
    """What the service finds out about a video, and the bytes it stores."""
    source = folder / "source"
    source.write_bytes(data)
    found, path = prepare_video(source, folder / "prepared")
    return found, path.read_bytes()


def test_a_video_with_its_header_in_front_is_stored_as_it_came(tmp_path):
    assert prepared(tmp_path, video()) == (Video(42.5, 1080, 1920), video())
    assert not (tmp_path / "prepared").exists()


@pytest.mark.parametrize("wide", [False, True], ids=["32-bit positions", "64-bit positions"])
def test_a_header_behind_the_data_moves_in_front_of_it(tmp_path, wide):
    found, stored = prepared(tmp_path, video(header_first=False, wide=wide))
    assert found == Video(42.5, 1080, 1920)
    assert stored == video(wide=wide)
    first = struct.pack(">Q" if wide else ">I", stored.index(CHUNKS[0]))
    assert first in stored


def test_data_behind_the_old_place_of_the_header_keeps_its_position(tmp_path):
    def file(position: int) -> bytes:
        return video(header_first=False, extra=track(b"meta", b"mebx", [position]))

    position = len(file(0)) + 8
    _, stored = prepared(tmp_path, file(position) + box(b"mdat", b"later"))
    assert stored[position:] == b"later"
    assert struct.pack(">II", 1, position) in stored
    assert stored.index(b"moov") < stored.index(b"mdat")


def test_a_video_held_upright_is_measured_as_it_is_shown(tmp_path):
    data = video(turned=True)
    assert struct.pack(">II", 1920 << 16, 1080 << 16) in data
    assert prepared(tmp_path, data)[0] == Video(42.5, 1080, 1920)


def test_64_bit_times_are_read(tmp_path):
    assert prepared(tmp_path, video(version=1, turned=True))[0] == Video(42.5, 1080, 1920)


@pytest.mark.parametrize(
    "changes",
    [
        {"seconds": 3},
        {"seconds": 900},
        {"width": 1920, "height": 1080},
        {"picture": b"avc3"},
        {"picture": b"hvc1"},
        {"picture": b"hev1"},
        {"sounds": ()},
        {"sounds": (b"apac", b"mp4a")},
        {"extra": track(b"meta", b"mebx", [])},
        {"extra": box(b"udta", b"anything")},
        {"extra": bytes(4)},
    ],
    ids=str,
)
def test_what_instagram_takes_is_taken(tmp_path, changes):
    data = video(**changes)
    assert prepared(tmp_path, data)[1] == data


def test_a_box_may_have_a_64_bit_size_or_reach_to_the_end(tmp_path):
    data = video()
    short = struct.pack(">I4s", 8 + 4 * len(CHUNKS[0]), b"mdat")
    long = struct.pack(">I4sQ", 1, b"mdat", 16 + 4 * len(CHUNKS[0]))
    for head in (long, struct.pack(">I4s", 0, b"mdat")):
        changed = data.replace(short, head)
        assert changed != data
        assert prepared(tmp_path, changed)[1] == changed


HEADERLESS = video(header_first=False).partition(box(b"mdat", *CHUNKS))[0]


@pytest.mark.parametrize(
    ("data", "reason", "values"),
    [
        (b"", "empty", {}),
        (b"<!doctype html><title>Not found</title>", "unreadable", {}),
        (b"\x89PNG\r\n\x1a\n" + bytes(200), "unreadable", {}),
        (bytes(5000), "unreadable", {}),
        (b"GIF89a", "unreadable", {}),
        (video()[:-5], "unreadable", {}),
        (video(header_first=False)[:-5], "unreadable", {}),
        (HEADERLESS + box(b"mdat", *CHUNKS), "unreadable", {}),
        (video().replace(b"mdat", b"free"), "unreadable", {}),
        (video() + video(), "unreadable", {}),
        (struct.pack(">I4s", 1, b"moov"), "unreadable", {}),
        (video().replace(b"mvhd", b"free"), "unreadable", {}),
        (video().replace(struct.pack(">II", 1000, 42_500), bytes(8)), "unreadable", {}),
        (video().replace(b"stsd", b"free"), "unreadable", {}),
        (video(width=0), "unreadable", {}),
        (box(b"free") * 1001 + video(), "unreadable", {}),
        (video(extra=box(b"mvex")), "fragmented", {}),
        (video(picture=None), "no_picture", {}),
        (video(picture=b"vp09"), "picture_codec", {}),
        (video(picture=b"apch"), "picture_codec", {}),
        (video(sounds=(b"Opus",)), "sound_codec", {}),
        (video(seconds=2.96), "too_short", {"seconds": 2.9}),
        (video(seconds=0), "too_short", {"seconds": 0}),
        (video(seconds=900.04), "too_long", {"seconds": 901}),
        (video(width=2160, height=3840), "too_wide", {"width": 2160}),
        (video(width=2160, height=3840, turned=True), "too_wide", {"width": 2160}),
    ],
    ids=[
        "nothing",
        "html",
        "png",
        "zeros",
        "six bytes",
        "cut data",
        "cut header",
        "no header",
        "no data",
        "two headers",
        "cut size",
        "no length",
        "no time scale",
        "no codec",
        "no width",
        "too many boxes",
        "fragmented",
        "sound only",
        "vp9",
        "prores",
        "opus",
        "too short",
        "no time",
        "too long",
        "too wide",
        "too wide upright",
    ],
)
def test_everything_else_is_refused_with_its_reason(tmp_path, data, reason, values):
    with pytest.raises(VideoError) as excinfo:
        prepared(tmp_path, data)
    assert (excinfo.value.reason, excinfo.value.values) == (reason, values)


def test_positions_beyond_their_box_are_refused(tmp_path):
    data = video(header_first=False)
    count = data.index(b"stco") + 8
    for number in (3, 4_000_000_000):
        broken = data[:count] + struct.pack(">I", number) + data[count + 4 :]
        with pytest.raises(VideoError) as excinfo:
            prepared(tmp_path, broken)
        assert excinfo.value.reason == "unreadable"


def test_a_header_of_unusual_size_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(video_module, "MAX_HEADER_BYTES", 500)
    with pytest.raises(VideoError) as excinfo:
        prepared(tmp_path, video())
    assert excinfo.value.reason == "unreadable"


def test_every_reason_has_a_sentence_in_both_languages():
    source = Path(video_module.__file__).read_text(encoding="utf-8")
    reasons = set(re.findall(r'VideoError\("(\w+)"', source))
    assert len(reasons) == 9
    for texts in TEXTS.values():
        assert set(texts["refused"]) == reasons | {"too_large"}


@pytest.mark.parametrize(
    ("error", "german", "english"),
    [
        (
            VideoError("too_short", seconds=2.9),
            "Das Video ist zu kurz: 2,9 s. Es müssen mindestens 3 Sekunden sein.",
            "The video is too short: 2.9 s. It takes at least 3 seconds.",
        ),
        (
            VideoError("too_long", seconds=901),
            "Das Video ist zu lang: 15:01 min. Erlaubt sind höchstens 15 Minuten.",
            "The video is too long: 15:01 min. At most 15 minutes are allowed.",
        ),
        (
            VideoError("too_wide", width=3840),
            "Das Video ist 3840 Pixel breit. Erlaubt sind höchstens 1920. Exportieren Sie es in "
            "1080p.",
            "The video is 3840 pixels wide. At most 1920 are allowed. Export it in 1080p.",
        ),
    ],
    ids=["too short", "too long", "too wide"],
)
def test_a_refusal_names_the_number(error, german, english):
    assert (refusal("de", error), refusal("en", error)) == (german, english)


def test_the_limits_in_the_texts_are_those_of_the_check():
    assert video_module.MAX_BYTES == 300_000_000
    assert (video_module.MIN_SECONDS, video_module.MAX_SECONDS) == (3, 900)
    assert video_module.MAX_WIDTH == 1920
    for texts in TEXTS.values():
        for number in ("300 MB", "1920", " 3 ", "15 "):
            assert number in texts["limits"]
