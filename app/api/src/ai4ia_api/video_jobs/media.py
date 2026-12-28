"""Strict non-fragmented, self-contained AVC MP4 subset, not a codec decoder."""
from __future__ import annotations

from .contract import MAX_CONTENT_BYTES

MAX_SAMPLES = 4096


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Invalid video structure.")


def _uint(data: memoryview, start: int, size: int = 4) -> int:
    _require(start + size <= len(data))
    return int.from_bytes(data[start:start + size], "big")


def _boxes(data: memoryview, required: set[bytes], optional: tuple[bytes, ...] = ()) -> dict[bytes, memoryview]:
    result: dict[bytes, memoryview] = {}
    pos = 0
    while pos < len(data):
        size = _uint(data, pos)
        kind = bytes(data[pos + 4:pos + 8])
        _require(8 <= size <= len(data) - pos and kind not in result and (kind in required or kind in optional))
        result[kind] = data[pos + 8:pos + size]
        pos += size
    _require(required <= result.keys())
    return result


def _table(data: memoryview, columns: int) -> list[tuple[int, ...]]:
    count = _uint(data, 4)
    _require(0 < count <= MAX_SAMPLES and len(data) == 8 + count * columns * 4)
    return [
        tuple(_uint(data, start + col * 4) for col in range(columns))
        for start in range(8, len(data), columns * 4)
    ]


def _samples(media: memoryview, first: int, tables: dict[bytes, memoryview]) -> None:
    sizes = tables[b"stsz"]
    fixed, count = _uint(sizes, 4), _uint(sizes, 8)
    _require(0 < count <= MAX_SAMPLES and len(sizes) == (12 if fixed else 12 + count * 4))
    times = _table(tables[b"stts"], 2)
    _require(sum(n for n, _ in times) == count and all(n and delta for n, delta in times))
    chunks = _table(tables[b"stco"], 1)
    runs = _table(tables[b"stsc"], 3)
    _require(runs[0][0] == 1 and runs[-1][0] <= len(chunks))
    _require(all(a[0] < b[0] for a, b in zip(runs, runs[1:])))
    pos = sample = run = 0
    for index, (offset,) in enumerate(chunks, 1):
        _require(offset == first + pos)
        if run + 1 < len(runs) and runs[run + 1][0] == index:
            run += 1
        _, length, description = runs[run]
        _require(description == 1 and 0 < length <= count - sample)
        for _ in range(length):
            end = pos + (fixed or _uint(sizes, 12 + sample * 4))
            _require(pos < end <= len(media))
            # Four-byte AVC lengths, bounded NAL count and at least one coded slice.
            picture = False
            for _ in range(128):
                size = _uint(media, pos)
                pos += 4
                _require(1 < size <= end - pos and media[pos] < 128)
                picture |= media[pos] & 31 in {1, 5}
                pos += size
                if pos == end:
                    break
            _require(pos == end and picture)
            sample += 1
    _require(sample == count and pos == len(media))


def validate_mp4(raw: bytes) -> None:
    _require(0 < len(raw) <= MAX_CONTENT_BYTES and raw[4:8] == b"ftyp")
    data = memoryview(raw)
    root = _boxes(data, {b"ftyp", b"moov", b"mdat"}, (b"free",))
    brand = root[b"ftyp"]
    _require(len(brand) >= 8 and len(brand) % 4 == 0 and bytes(brand[:4]) in {b"isom", b"mp41", b"mp42", b"avc1"})
    movie = _boxes(root[b"moov"], {b"mvhd", b"trak"}, (b"udta",))
    track = _boxes(movie[b"trak"], {b"tkhd", b"mdia"}, (b"edts",))
    media = _boxes(track[b"mdia"], {b"mdhd", b"hdlr", b"minf"})
    for header, size in ((movie[b"mvhd"], 100), (track[b"tkhd"], 84), (media[b"mdhd"], 24)):
        _require(len(header) == size and header[0] == 0)
    _require(media[b"hdlr"][8:12] == b"vide" and _uint(media[b"mdhd"], 12) > 0 and _uint(media[b"mdhd"], 16) > 0)
    info = _boxes(media[b"minf"], {b"vmhd", b"dinf", b"stbl"})
    refs = _boxes(info[b"dinf"], {b"dref"})[b"dref"]
    _require(refs == b"\0\0\0\0\0\0\0\1\0\0\0\x0curl \0\0\0\1")
    tables = _boxes(info[b"stbl"], {b"stsd", b"stts", b"stsc", b"stsz", b"stco"}, (b"ctts", b"stss", b"sdtp"))
    desc = tables[b"stsd"]
    _require(_uint(desc, 4) == 1)
    video = _boxes(desc[8:], {b"avc1"})[b"avc1"]
    _require(_uint(video, 6, 2) == 1 and all(0 < _uint(video, i, 2) <= 4096 for i in (24, 26)))
    config = _boxes(video[78:], {b"avcC"}, (b"pasp", b"btrt", b"colr"))[b"avcC"]
    _require(len(config) >= 7 and config[0] == 1 and config[4] & 3 == 3)
    _require(config[5] & 31 == 1)
    sps = _uint(config, 6, 2)
    _require(sps > 1 and 8 + sps < len(config) and config[8] & 31 == 7 and config[8 + sps] == 1)
    pps = _uint(config, 9 + sps, 2)
    _require(pps > 1 and 11 + sps + pps <= len(config) and config[11 + sps] & 31 == 8)
    first = 8
    for kind, box in root.items():
        if kind == b"mdat":
            break
        first += len(box) + 8
    _samples(root[b"mdat"], first, tables)
