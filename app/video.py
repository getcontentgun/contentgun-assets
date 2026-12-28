import math
import mmap
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# What Instagram takes. Facebook, TikTok and LinkedIn have narrower limits, which are left to
# contentgun-publish, because a video may be meant for Instagram alone.
MAX_BYTES = 300_000_000
MIN_SECONDS = 3
MAX_SECONDS = 15 * 60
MAX_WIDTH = 1920
PICTURE_CODECS = frozenset({b"avc1", b"avc3", b"hvc1", b"hev1"})
SOUND_CODECS = frozenset({b"mp4a"})

MAX_BOXES = 1000
MAX_HEADER_BYTES = 16_777_216
CHUNK_BYTES = 1_048_576


class VideoError(Exception):
    """Why a video is refused. reason names the sentence in app/upload_page.py, values fill it."""

    def __init__(self, reason: str, **values: float):
        super().__init__(reason)
        self.reason = reason
        self.values = values


@dataclass(frozen=True)
class Video:
    seconds: float
    width: int
    height: int


@dataclass(frozen=True)
class Box:
    """One box of an MP4 or MOV: its type, where it starts, where its content does and where it
    ends."""

    kind: bytes
    start: int
    content: int
    end: int


def _boxes(data: mmap.mmap, start: int, end: int) -> Iterator[Box]:
    for _ in range(MAX_BOXES):
        if end - start < 8:
            return
        size, kind = struct.unpack_from(">I4s", data, start)
        content = start + 8
        if size == 1:
            [size] = struct.unpack_from(">Q", data, content)
            content += 8
        elif size == 0:
            size = end - start
        if not content - start <= size <= end - start:
            raise VideoError("unreadable")
        yield Box(kind, start, content, start + size)
        start += size
    raise VideoError("unreadable")


def _find(data: mmap.mmap, parent: Box, *path: bytes) -> Iterator[Box]:
    """The boxes inside another one, along a path of types."""
    for box in _boxes(data, parent.content, parent.end):
        if box.kind != path[0]:
            continue
        if len(path) == 1:
            yield box
        else:
            yield from _find(data, box, *path[1:])


def _one(data: mmap.mmap, parent: Box, *path: bytes) -> Box:
    box = next(_find(data, parent, *path), None)
    if box is None:
        raise VideoError("unreadable")
    return box


def _tracks(data: mmap.mmap, header: Box, wanted: bytes) -> Iterator[tuple[bytes, Box]]:
    """The codec and the header of every track of a kind, vide or soun."""
    for track in _find(data, header, b"trak"):
        kind = _one(data, track, b"mdia", b"hdlr").content + 8
        if data[kind : kind + 4] == wanted:
            codec = _one(data, track, b"mdia", b"minf", b"stbl", b"stsd").content + 12
            yield data[codec : codec + 4], _one(data, track, b"tkhd")


def _seconds(data: mmap.mmap, box: Box) -> float:
    if data[box.content] == 1:
        scale, duration = struct.unpack_from(">IQ", data, box.content + 20)
    else:
        scale, duration = struct.unpack_from(">II", data, box.content + 12)
    return duration / scale


def _size(data: mmap.mmap, box: Box) -> tuple[int, int]:
    """Width and height as they are shown: a phone held upright stores the picture lying, with a
    matrix that turns it."""
    start = box.content + (52 if data[box.content] == 1 else 40)
    a, _, _, _, d = struct.unpack_from(">5i", data, start)
    width, height = (value >> 16 for value in struct.unpack_from(">II", data, start + 36))
    return (height, width) if a == d == 0 else (width, height)


def _checked(data: mmap.mmap, header: Box) -> Video:
    if any(_find(data, header, b"mvex")):
        raise VideoError("fragmented")
    picture = next(_tracks(data, header, b"vide"), None)
    if picture is None:
        raise VideoError("no_picture")
    codec, box = picture
    if codec not in PICTURE_CODECS:
        raise VideoError("picture_codec")
    sounds = {codec for codec, _ in _tracks(data, header, b"soun")}
    if sounds and not sounds & SOUND_CODECS:
        raise VideoError("sound_codec")
    seconds = _seconds(data, _one(data, header, b"mvhd"))
    if seconds < MIN_SECONDS:
        raise VideoError("too_short", seconds=math.floor(seconds * 10) / 10)
    if seconds > MAX_SECONDS:
        raise VideoError("too_long", seconds=math.ceil(seconds))
    width, height = _size(data, box)
    if not width or not height:
        raise VideoError("unreadable")
    if width > MAX_WIDTH:
        raise VideoError("too_wide", width=width)
    return Video(round(seconds, 1), width, height)


def _moved_header(data: mmap.mmap, header: Box) -> bytearray:
    """The header for a place in front of the data. It names the positions of the data in the
    file, and those before its old place move by its length."""
    moved = bytearray(data[header.start : header.end])
    for kind, number in ((b"stco", "I"), (b"co64", "Q")):
        for box in _find(data, header, b"trak", b"mdia", b"minf", b"stbl", kind):
            [count] = struct.unpack_from(">I", data, box.content + 4)
            form, start = f">{count}{number}", box.content + 8
            if start + struct.calcsize(form) > box.end:
                raise VideoError("unreadable")
            positions = struct.unpack_from(form, data, start)
            struct.pack_into(
                form,
                moved,
                start - header.start,
                *(at + len(moved) if at < header.start else at for at in positions),
            )
    return moved


def _copy(data: mmap.mmap, box: Box, file: BinaryIO) -> None:
    for start in range(box.start, box.end, CHUNK_BYTES):
        file.write(data[start : min(start + CHUNK_BYTES, box.end)])


def _write_header_first(data: mmap.mmap, boxes: list[Box], header: Box, target: Path) -> None:
    moved = _moved_header(data, header)
    with target.open("wb") as file:
        if boxes[0].kind == b"ftyp":
            _copy(data, boxes.pop(0), file)
        file.write(moved)
        for box in boxes:
            if box is not header:
                _copy(data, box, file)


def prepare_video(source: Path, target: Path) -> tuple[Video, Path]:
    """Checks an MP4 or MOV and returns the file to store: the source, or target when the header
    lies behind the data. Instagram wants it in front, and phones and many editors write it last."""
    if not source.stat().st_size:
        raise VideoError("empty")
    with source.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        try:
            boxes = list(_boxes(data, 0, len(data)))
            kinds = [box.kind for box in boxes]
            if kinds.count(b"moov") != 1 or b"mdat" not in kinds:
                raise VideoError("unreadable")
            header = boxes[kinds.index(b"moov")]
            if header.end - header.start > MAX_HEADER_BYTES:
                raise VideoError("unreadable")
            video = _checked(data, header)
            if kinds.index(b"moov") < kinds.index(b"mdat"):
                return video, source
            _write_header_first(data, boxes, header, target)
        except (struct.error, IndexError, ZeroDivisionError):
            raise VideoError("unreadable") from None
    return video, target
