"""Self-contained AVC MP4, optionally with one AAC-LC soundtrack. Not a decoder."""
from __future__ import annotations

import re

from .contract import MAX_CONTENT_BYTES

MAX_SAMPLES = 4096
MAX_C2PA_BOX_BYTES = 16 * 1024
# C2PA user type, version/flags zero, inline manifest and no auxiliary offset.
_C2PA_HEADER = bytes.fromhex("d8fec3d61b0e483c92975828877ec481") + bytes(4) + b"manifest\0" + bytes(8)
_JUMBF_SUFFIX = bytes.fromhex("00110010800000aa00389b71")


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Invalid video structure.")


def _uint(data: memoryview, start: int, size: int = 4) -> int:
    _require(start + size <= len(data))
    return int.from_bytes(data[start:start + size], "big")


def _box(data: memoryview) -> tuple[bytes, memoryview, memoryview]:
    size = _uint(data, 0)
    _require(8 <= size <= len(data))
    return bytes(data[4:8]), data[8:size], data[size:]


def _boxes(
    data: memoryview, required: set[bytes], optional: tuple[bytes, ...] = (),
    *, tracks: list[memoryview] | None = None,
) -> dict[bytes, memoryview]:
    result: dict[bytes, memoryview] = {}
    while data:
        kind, payload, data = _box(data)
        if tracks is not None and kind == b"trak":
            _require(len(tracks) < 2)
            tracks.append(payload)
        else:
            _require(kind not in result and (kind in required or kind in optional))
            result[kind] = payload
    _require(required <= result.keys())
    return result


def _jumb(data: memoryview, kind: bytes) -> tuple[bytes, memoryview, memoryview]:
    """Read one labelled JUMBF superbox, leaving siblings outside its declared bounds."""
    tag, body, rest = _box(data)
    _require(tag == b"jumb")
    tag, desc, children = _box(body)
    _require(tag == b"jumd" and desc[:16] == kind + _JUMBF_SUFFIX)
    if kind == b"cbor":
        # Each assertion has one private salt box with a 16-byte salt.
        _require(desc[16:17] == b"\x13" and desc[-24:-16] == b"\0\0\0\x18c2sh")
        desc = desc[:-24]
    else:
        _require(desc[16:17] == b"\x03")
    _require(len(desc) > 18 and desc[-1] == 0)
    return bytes(desc[17:-1]), children, rest


def _c2pa(data: memoryview) -> None:
    """Only the observed single-manifest envelope. Do not interpret or trust its claims."""
    _require(len(data) + 8 <= MAX_C2PA_BOX_BYTES and data[:len(_C2PA_HEADER)] == _C2PA_HEADER)
    label, store, rest = _jumb(data[len(_C2PA_HEADER):], b"c2pa")
    _require(label == b"c2pa" and not rest)
    label, manifest, rest = _jumb(store, b"c2ma")
    _require(not rest and re.fullmatch(rb"urn:c2pa:[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", label) is not None)
    label, assertions, manifest = _jumb(manifest, b"c2as")
    _require(label == b"c2pa.assertions")
    expected = {b"c2pa.actions.v2", b"c2pa.hash.bmff.v3", b"ai.fal.info"}
    while expected:
        label, body, assertions = _jumb(assertions, b"cbor")
        _require(label in expected and bool(_boxes(body, {b"cbor"})[b"cbor"]))
        expected.remove(label)
    _require(not assertions)
    for kind, name in ((b"c2cl", b"c2pa.claim.v2"), (b"c2cs", b"c2pa.signature")):
        label, body, manifest = _jumb(manifest, kind)
        _require(label == name and bool(_boxes(body, {b"cbor"})[b"cbor"]))
    _require(not manifest)


def _table(data: memoryview, columns: int) -> list[tuple[int, ...]]:
    count = _uint(data, 4)
    _require(0 < count <= MAX_SAMPLES and len(data) == 8 + count * columns * 4)
    return [
        tuple(_uint(data, start + col * 4) for col in range(columns))
        for start in range(8, len(data), columns * 4)
    ]


def _samples(
    media: memoryview, first: int, tables: dict[bytes, memoryview], *, audio: bool,
) -> list[tuple[int, int]]:
    sizes = tables[b"stsz"]
    fixed, count = _uint(sizes, 4), _uint(sizes, 8)
    _require(0 < count <= MAX_SAMPLES and len(sizes) == (12 if fixed else 12 + count * 4))
    times = _table(tables[b"stts"], 2)
    _require(sum(n for n, _ in times) == count and all(n and delta for n, delta in times))
    chunks = _table(tables[b"stco"], 1)
    runs = _table(tables[b"stsc"], 3)
    _require(runs[0][0] == 1 and runs[-1][0] <= len(chunks))
    _require(all(a[0] < b[0] for a, b in zip(runs, runs[1:])))
    spans: list[tuple[int, int]] = []
    pos = sample = run = 0
    for index, (offset,) in enumerate(chunks, 1):
        _require(pos <= offset - first < len(media))
        start = pos = offset - first
        if run + 1 < len(runs) and runs[run + 1][0] == index:
            run += 1
        _, length, description = runs[run]
        _require(description == 1 and 0 < length <= count - sample)
        for _ in range(length):
            end = pos + (fixed or _uint(sizes, 12 + sample * 4))
            _require(pos < end <= len(media))
            sample += 1
            if audio:
                # Bound each raw access unit and reject an immediate AAC end marker.
                _require(1 < end - pos <= 8192 and media[pos] >> 5 != 7)
                pos = end
                continue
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
        spans.append((start, pos))
    _require(sample == count)
    return spans


def _avc(entries: memoryview) -> None:
    video = _boxes(entries, {b"avc1"})[b"avc1"]
    _require(_uint(video, 6, 2) == 1 and all(0 < _uint(video, i, 2) <= 4096 for i in (24, 26)))
    config = _boxes(video[78:], {b"avcC"}, (b"pasp", b"btrt", b"colr"))[b"avcC"]
    _require(len(config) >= 7 and config[0] == 1 and config[4] & 3 == 3)
    _require(config[5] & 31 == 1)
    sps = _uint(config, 6, 2)
    _require(sps > 1 and 8 + sps < len(config) and config[8] & 31 == 7 and config[8 + sps] == 1)
    pps = _uint(config, 9 + sps, 2)
    _require(pps > 1 and 11 + sps + pps <= len(config) and config[11 + sps] & 31 == 8)


def _descriptor(data: memoryview, tag: int) -> tuple[memoryview, memoryview]:
    """One MPEG-4 descriptor with a one- to four-byte base-128 length."""
    _require(_uint(data, 0, 1) == tag)
    length = 0
    for pos in range(1, 5):
        byte = _uint(data, pos, 1)
        length = (length << 7) | (byte & 127)
        if byte < 128:
            end = pos + 1 + length
            _require(0 < length and end <= len(data))
            return data[pos + 1:end], data[end:]
    raise ValueError("Invalid media descriptor.")


def _aac(entries: memoryview, timescale: int, tables: dict[bytes, memoryview]) -> None:
    audio = _boxes(entries, {b"mp4a"})[b"mp4a"]
    _require(_uint(audio, 6, 2) == 1 and _uint(audio, 8, 2) == 0 and _uint(audio, 16, 2) in (1, 2))
    _require(_uint(audio, 18, 2) == 16 and _uint(audio, 24) == timescale << 16)
    esds = _boxes(audio[28:], {b"esds"}, (b"btrt",))[b"esds"]
    _require(_uint(esds, 0) == 0)
    stream, extra = _descriptor(esds[4:], 3)
    # No dependent stream, URL or OCR flags. Only MPEG-4 audio and a predefined SL config.
    _require(not extra and len(stream) >= 3 and stream[2] == 0)
    decoder, tail = _descriptor(stream[3:], 4)
    sl, extra = _descriptor(tail, 6)
    _require(not extra and sl == b"\x02" and decoder[:2] == b"\x40\x15")
    config, extra = _descriptor(decoder[13:], 5)
    _require(not extra and config[2:] in (b"", b"\x56\xe5\0"))
    bits = _uint(config, 0, 2)
    rates = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
    frequency = (bits >> 7) & 15
    _require(bits >> 11 == 2 and frequency < len(rates) and rates[frequency] == timescale)
    _require(((bits >> 3) & 15) in (1, 2) and bits & 7 == 0)
    if b"sgpd" in tables or b"sbgp" in tables:
        # A single local preroll group covering every audio sample.
        _require(tables.get(b"sgpd") == b"\1\0\0\0roll\0\0\0\2\0\0\0\1\xff\xff")
        count = _uint(tables[b"stsz"], 8)
        _require(tables.get(b"sbgp") == b"\0\0\0\0roll\0\0\0\1" + count.to_bytes(4, "big") + b"\0\0\0\1")


def validate_mp4(raw: bytes, *, allow_audio: bool = False) -> None:
    _require(0 < len(raw) <= MAX_CONTENT_BYTES and raw[4:8] == b"ftyp")
    data = memoryview(raw)
    root = _boxes(data, {b"ftyp", b"moov", b"mdat"}, (b"free", b"uuid"))
    if b"uuid" in root:
        _require(tuple(root)[1] == b"uuid")
        _c2pa(root[b"uuid"])
    brand = root[b"ftyp"]
    _require(len(brand) >= 8 and len(brand) % 4 == 0 and bytes(brand[:4]) in {b"isom", b"mp41", b"mp42", b"avc1"})
    tracks: list[memoryview] = []
    movie = _boxes(root[b"moov"], {b"mvhd"}, (b"udta",), tracks=tracks)
    _require(len(movie[b"mvhd"]) == 100 and movie[b"mvhd"][0] == 0)
    first = 8
    for kind, box in root.items():
        if kind == b"mdat":
            break
        first += len(box) + 8
    kinds: set[bytes] = set()
    ids: set[int] = set()
    spans: list[tuple[int, int]] = []
    for raw_track in tracks:
        track = _boxes(raw_track, {b"tkhd", b"mdia"}, (b"edts",))
        media = _boxes(track[b"mdia"], {b"mdhd", b"hdlr", b"minf"})
        for header, size in ((track[b"tkhd"], 84), (media[b"mdhd"], 24)):
            _require(len(header) == size and header[0] == 0)
        track_id = _uint(track[b"tkhd"], 12)
        handler = bytes(media[b"hdlr"][8:12])
        audio = handler == b"soun"
        _require(handler == b"vide" or (audio and allow_audio))
        _require(track_id > 0 and track_id not in ids and handler not in kinds)
        ids.add(track_id)
        kinds.add(handler)
        timescale = _uint(media[b"mdhd"], 12)
        _require(timescale > 0 and _uint(media[b"mdhd"], 16) > 0)
        info = _boxes(media[b"minf"], {b"smhd" if audio else b"vmhd", b"dinf", b"stbl"})
        refs = _boxes(info[b"dinf"], {b"dref"})[b"dref"]
        _require(refs == b"\0\0\0\0\0\0\0\1\0\0\0\x0curl \0\0\0\1")
        optional = (b"sgpd", b"sbgp") if audio else (b"ctts", b"stss", b"sdtp")
        tables = _boxes(info[b"stbl"], {b"stsd", b"stts", b"stsc", b"stsz", b"stco"}, optional)
        desc = tables[b"stsd"]
        _require(_uint(desc, 4) == 1)
        if audio:
            _require(len(info[b"smhd"]) == 8 and _uint(info[b"smhd"], 0) == 0)
            _aac(desc[8:], timescale, tables)
        else:
            _avc(desc[8:])
        spans.extend(_samples(root[b"mdat"], first, tables, audio=audio))
    # Track chunks interleave; together they must still cover mdat exactly once.
    pos = 0
    for start, end in sorted(spans):
        _require(start == pos)
        pos = end
    _require(b"vide" in kinds and pos == len(root[b"mdat"]))
