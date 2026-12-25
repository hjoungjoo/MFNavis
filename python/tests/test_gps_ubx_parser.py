import asyncio
import datetime
import struct
from queue import Queue

import pytest

from PiFinder.gps_ubx import process_messages
from PiFinder.gps_ubx_parser import UBXParser


def make_svinfo_channel(chn, svid, flags, quality, cno, elev, azim, prres=0):
    """Build one 12-byte UBX-NAV-SVINFO repeated block."""
    return struct.pack("<BBBBBbhi", chn, svid, flags, quality, cno, elev, azim, prres)


def make_svinfo_payload(channels):
    header = struct.pack("<IBBH", 1000, len(channels), 0, 0)
    return header + b"".join(make_svinfo_channel(*ch) for ch in channels)


@pytest.fixture
def parser():
    return UBXParser.__new__(UBXParser)


@pytest.mark.unit
@pytest.mark.parametrize("ftow_ns", [-19871, 0, 19871])
def test_timegps_signed_fraction_matches_utc(parser, ftow_ns):
    # Recorded iTOW / week from 2026-12-25 12:30:45.300 UTC.
    data = struct.pack("<IihbBI", 477063300, ftow_ns, 2450, 18, 7, 67)
    msg = parser._parse_nav_timegps(data)
    expected = datetime.datetime(
        2026, 12, 25, 12, 30, 45, 300000, tzinfo=datetime.timezone.utc
    )
    assert msg["valid"]
    assert msg["time"] == expected + datetime.timedelta(microseconds=ftow_ns / 1000)


@pytest.mark.unit
@pytest.mark.parametrize("flags", [0, 1, 3, 5, 6])
def test_timegps_requires_tow_week_and_leap_seconds(parser, flags):
    data = struct.pack("<IihbBI", 477063300, -19871, 2450, 18, flags, 67)
    msg = parser._parse_nav_timegps(data)
    assert msg["valid"] is False


def dispatch_frames(*frames):
    receiver = UBXParser(None, reader=FakeReader(*frames))
    messages, console = Queue(), Queue()
    asyncio.run(process_messages(receiver.parse_messages, messages, console, {}))
    return list(messages.queue), list(console.queue)


def pvt_frame(mode, flags, *, invalid_llh=0, hacc_mm=32226, tacc_ns=100):
    data = bytearray(92)
    struct.pack_into("<H6BI", data, 4, 2026, 12, 25, 12, 30, 45, 7, tacc_ns)
    data[20], data[21], data[23], data[78] = mode, flags, 3, invalid_llh
    struct.pack_into("<II", data, 40, hacc_mm, 639794)
    return make_frame(1, 7, data)


@pytest.mark.unit
def test_rejected_pvt_still_provides_time_and_satellites():
    messages, console = dispatch_frames(pvt_frame(2, 0))
    assert [key for key, value in messages] == ["comms", "satellites", "time"]
    assert messages[1][1][1] == 3
    assert console == []


@pytest.mark.unit
def test_only_verified_fixes_are_published_even_after_lock():
    messages, _ = dispatch_frames(
        pvt_frame(2, 1),
        pvt_frame(2, 0),
        pvt_frame(0, 1),
        pvt_frame(5, 1),
        pvt_frame(3, 1, invalid_llh=1),
        pvt_frame(3, 1, hacc_mm=0xFFFFFFFF),
        pvt_frame(3, 1),
    )
    fixes = [value for key, value in messages if key == "fix"]
    assert [fix["lock_type"] for fix in fixes] == [2, 3]
    assert all(fix["lock"] for fix in fixes)


@pytest.mark.unit
def test_legacy_sol_also_requires_receiver_approval():
    data = bytearray(52)
    data[10] = 3
    struct.pack_into("<iiiI", data, 12, 400000000, 300000000, 400000000, 500)
    rejected = make_frame(1, 6, data)
    data[11] = 1
    messages, _ = dispatch_frames(rejected, make_frame(1, 6, data), rejected)
    fixes = [value for key, value in messages if key == "fix"]
    assert len(fixes) == 1
    assert fixes[0]["error_in_m"] == 5


@pytest.mark.unit
def test_bad_time_does_not_set_clock_or_prevent_valid_position():
    timegps = bytes.fromhex("84686f1c61b2ffff9209120343000000")
    messages, _ = dispatch_frames(
        make_frame(1, 0x20, timegps),
        pvt_frame(3, 1, tacc_ns=0xFFFFFFFF),
    )
    assert [key for key, _ in messages if key.startswith("time")] == [
        "time_sample",
        "time_sample",
    ]
    assert any(key == "fix" for key, _ in messages)


@pytest.mark.unit
def test_svinfo_field_alignment(parser):
    # chn, svid, flags (bit0 = used in fix), quality, cno, elev, azim
    payload = make_svinfo_payload(
        [
            (4, 17, 0x0D, 4, 27, 45, 180),
            (2, 13, 0x1C, 4, 15, -5, 300),
        ]
    )
    result = parser._parse_nav_svinfo(payload)

    assert result["class"] == "NAV-SVINFO"
    assert result["nSat"] == 2
    assert result["uSat"] == 1

    sat13, sat17 = result["satellites"]
    assert sat17["id"] == 17
    assert sat17["signal"] == 27
    assert sat17["elevation"] == 45
    assert sat17["azimuth"] == 180
    assert sat17["used"] is True

    assert sat13["id"] == 13
    assert sat13["signal"] == 15
    assert sat13["elevation"] == -5
    assert sat13["used"] is False


@pytest.mark.unit
def test_svinfo_only_code_locked_counted_as_seen(parser):
    # Idle channels (e.g. SBAS) and cold-start acquisition candidates
    # (quality < 4 with an estimated cno) must not inflate the seen count.
    payload = make_svinfo_payload(
        [
            (0, 14, 0x0D, 4, 26, 30, 90),
            (7, 25, 0x00, 2, 9, 0, 0),
            (11, 120, 0x10, 1, 0, 0, 0),
            (5, 193, 0x10, 1, 0, 0, 0),
        ]
    )
    result = parser._parse_nav_svinfo(payload)

    assert result["nSat"] == 1
    assert result["uSat"] == 1
    assert result["satellites"][0]["id"] == 14


@pytest.mark.unit
def test_svinfo_used_count_never_exceeds_seen_count(parser):
    # svUsed set on a channel below code lock is not physically meaningful,
    # but it must not be able to push uSat above nSat if a receiver reports it.
    payload = make_svinfo_payload(
        [
            (0, 14, 0x0D, 4, 26, 30, 90),
            (7, 25, 0x01, 2, 9, 0, 0),
        ]
    )
    result = parser._parse_nav_svinfo(payload)

    assert result["nSat"] == 1
    assert result["uSat"] == 1


@pytest.mark.unit
def test_svinfo_too_short(parser):
    assert "error" in parser._parse_nav_svinfo(b"\x00" * 4)


def make_nav_sat_block(gnss_id, sv_id, cno, elev, azim, flags):
    return struct.pack("<BBBbhhI", gnss_id, sv_id, cno, elev, azim, 0, flags)


def make_nav_sat_payload(svs):
    header = struct.pack("<IBBH", 1000, 1, len(svs), 0)
    return header + b"".join(make_nav_sat_block(*sv) for sv in svs)


@pytest.mark.unit
def test_nav_sat_used_from_svused_bit(parser):
    # flags bits 0-2 = quality indicator, bit 3 = svUsed
    payload = make_nav_sat_payload(
        [
            (0, 17, 27, 45, 180, 0x0C),  # quality 4, used
            (0, 13, 15, -5, 300, 0x04),  # quality 4, tracked but not used
            (0, 25, 9, 0, 0, 0x02),  # acquisition candidate: not seen
            (6, 3, 0, 0, 0, 0x01),  # searching, no signal: not seen
        ]
    )
    result = parser._parse_nav_sat(payload)

    assert result["nSat"] == 2
    sat17, sat13 = result["satellites"]
    assert (sat17["id"], sat17["used"], sat17["quality"]) == (17, True, 4)
    assert (sat13["id"], sat13["used"], sat13["elevation"]) == (13, False, -5)


# --- Markers -----------------------------------------------------------------
# A frame that arrives but cannot be decoded yields a marker rather than being
# dropped, so "we can't read this" stays distinguishable from "nothing is
# arriving". See docs/adr/0032-ubx-parser-yields-undecodable-frames.md.


@pytest.fixture
def registered_parser():
    """A parser with its message_parsers table populated, unlike the bare
    __new__ fixture above -- _parse_ubx dispatches through that table."""
    return UBXParser(log_queue=None)


class FakeReader:
    """Hands out canned chunks, then EOF to end parse_messages' read loop."""

    def __init__(self, *chunks):
        self.chunks = list(chunks)

    async def read(self, _n):
        return self.chunks.pop(0) if self.chunks else b""


def make_frame(msg_class, msg_id, payload=b"", corrupt=False):
    body = bytes([msg_class, msg_id]) + len(payload).to_bytes(2, "little") + payload
    ck_a = ck_b = 0
    for b in body:
        ck_a = (ck_a + b) & 0xFF
        ck_b = (ck_b + ck_a) & 0xFF
    if corrupt:
        ck_b ^= 0xFF
    return b"\xb5\x62" + body + bytes([ck_a, ck_b])


def drain(parser):
    async def collect():
        return [msg async for msg in parser.parse_messages()]

    return asyncio.run(collect())


@pytest.mark.unit
def test_live_gps_delivers_buffered_time_samples_without_pacing(monkeypatch):
    frames = [
        make_frame(1, 0x20, struct.pack("<IihbBI", tow, 0, 2300, 18, 7, 10))
        for tow in (1000, 2000, 3000)
    ]
    parser = UBXParser(
        None, reader=FakeReader(frames[0][:5], frames[0][5:], *frames[1:])
    )
    gps_queue = Queue()
    for _ in range(51):
        gps_queue.put(("satellites", ()))
    delays = []

    async def record_sleep(delay):
        if delay > 0:
            delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    asyncio.run(process_messages(parser.parse_messages, gps_queue, Queue(), {}))
    samples = []
    while not gps_queue.empty():
        tag, content = gps_queue.get_nowait()
        if tag == "time":
            samples.append(content["time"])
    assert len(samples) == 3
    assert [(t - samples[0]).total_seconds() for t in samples] == [0, 1, 2]
    assert delays == []


@pytest.mark.unit
def test_unregistered_class_id_yields_a_named_marker(registered_parser):
    # 0x01/0x35 is NAV-SAT, which is registered; 0x01/0x22 is not.
    result = registered_parser._parse_ubx(make_frame(0x01, 0x22, b"\x00" * 8))

    assert result == {"class": "?0122"}


@pytest.mark.unit
def test_marker_passes_the_class_guard(registered_parser):
    """The marker must survive parse_messages' `if "class" in parsed` guard --
    that guard is what used to drop undecodable frames."""
    registered_parser.reader = FakeReader(make_frame(0x0A, 0xFF, b"\x00" * 4))

    assert [msg["class"] for msg in drain(registered_parser)] == ["?0AFF"]


@pytest.mark.unit
def test_checksum_mismatch_yields_a_marker(registered_parser):
    registered_parser.reader = FakeReader(
        make_frame(0x01, 0x04, b"\x00" * 18, corrupt=True)
    )

    assert [msg["class"] for msg in drain(registered_parser)] == ["?CKSUM"]


@pytest.mark.unit
def test_decodable_frame_still_yields_its_message(registered_parser):
    """Guard against the markers swallowing the normal path."""
    registered_parser.reader = FakeReader(make_frame(0x01, 0x61, b"\x00" * 4))

    assert [msg["class"] for msg in drain(registered_parser)] == ["NAV-EOE"]
