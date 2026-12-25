import struct
from collections.abc import Sequence

CHUNKS = (b"picture 1", b"sound   1", b"picture 2", b"sound   2")


def box(kind: bytes, *content: bytes) -> bytes:
    data = b"".join(content)
    return struct.pack(">I4s", 8 + len(data), kind) + data


def versioned(kind: bytes, version: int, *content: bytes) -> bytes:
    return box(kind, bytes([version, 0, 0, 0]), *content)


def track(
    handler: bytes,
    codec: bytes,
    positions: Sequence[int],
    width: int = 0,
    height: int = 0,
    turned: bool = False,
    wide: bool = False,
    version: int = 0,
) -> bytes:
    times = struct.pack(">QQIIQ" if version else ">IIIII", 0, 0, 1, 0, 0)
    a, b, c, d = (0, 65_536, -65_536, 0) if turned else (65_536, 0, 0, 65_536)
    matrix = struct.pack(">9i", a, b, 0, c, d, 0, 0, 0, 1 << 30)
    size = struct.pack(">II", width << 16, height << 16)
    kind, number = (b"co64", "Q") if wide else (b"stco", "I")
    count = len(positions)
    table = box(
        b"stbl",
        versioned(b"stsd", 0, struct.pack(">I", 1), box(codec, bytes(16))),
        versioned(kind, 0, struct.pack(f">I{count}{number}", count, *positions)),
    )
    return box(
        b"trak",
        versioned(b"tkhd", version, times, bytes(16), matrix, size),
        box(b"mdia", versioned(b"hdlr", 0, bytes(4), handler, bytes(13)), box(b"minf", table)),
    )


def video(
    seconds: float = 42.5,
    width: int = 1080,
    height: int = 1920,
    picture: bytes | None = b"avc1",
    sounds: Sequence[bytes] = (b"mp4a",),
    header_first: bool = True,
    turned: bool = False,
    wide: bool = False,
    version: int = 0,
    extra: bytes = b"",
) -> bytes:
    """A small MP4 with CHUNKS as its data, and a header that names the position of each. It holds
    what the service reads and nothing a player could show."""
    start = box(b"ftyp", b"isom", bytes(4), b"isommp42")
    data = box(b"mdat", *CHUNKS)

    def header(first: int) -> bytes:
        at = [first + index * len(CHUNKS[0]) for index in range(len(CHUNKS))]
        times = struct.pack(
            ">QQIQ" if version else ">IIII", 0, 0, 1000, round(max(seconds, 0) * 1000)
        )
        tracks = [track(b"soun", codec, at[1::2], wide=wide, version=version) for codec in sounds]
        if picture is not None:
            shape = (height, width) if turned else (width, height)
            tracks.insert(0, track(b"vide", picture, at[::2], *shape, turned, wide, version))
        return box(b"moov", versioned(b"mvhd", version, times, bytes(80)), *tracks, extra)

    if header_first:
        return start + header(len(start) + len(header(0)) + 8) + data
    return start + data + header(len(start) + 8)
