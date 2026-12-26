"""Live M10 UTC recovery with an unset OS clock and no network."""

import asyncio
import datetime as dt
import struct
from queue import Queue
from unittest.mock import Mock

import pytest

from PiFinder.gps_time_sync import GpsTimeSyncMonitor
from PiFinder.gps_ubx import process_messages
from PiFinder.gps_ubx_parser import UBXParser
from PiFinder.gps_utc import LeapTable, OfflineUTC, UNKNOWN_ACCURACY

pytestmark = pytest.mark.unit
UTC = dt.datetime(2026, 12, 25, 12, 30, 45, tzinfo=dt.timezone.utc)
BULLETIN = "#$ 3992312697\n#@ 4023129600\n3644697600 36\n3692217600 37\n"


@pytest.fixture
def table(tmp_path):
    path = tmp_path / "leap-seconds.list"
    path.write_text(BULLETIN)
    return LeapTable.read(path)


def pair(index, flags=3, leap=18, accuracy=4):
    parser = UBXParser(None)
    tow = 477063000 + index * 100
    gps = struct.pack("<IihbBI", tow, 0, 2450, leap, flags, accuracy)
    pvt = bytearray(92)
    struct.pack_into(
        "<IH6BIi",
        pvt,
        0,
        tow,
        2026,
        12,
        25,
        12,
        30,
        45,
        0xF3,
        UNKNOWN_ACCURACY,
        index * 100_000_000,
    )
    pvt[20:24] = bytes([3, 1, 234, 6])
    return parser._parse_nav_pvt(pvt), parser._parse_nav_timegps(gps)


@pytest.mark.parametrize("reverse", [False, True])
def test_live_utc_before_receiver_has_leap_seconds(table, monkeypatch, reverse):
    monkeypatch.setattr(LeapTable, "read", lambda: table)
    now = [0.0]

    async def stream():
        for i in range(9):
            messages = pair(i)
            for j, msg in enumerate(reversed(messages) if reverse else messages):
                now[0] = i / 10 + j * 0.04
                yield msg

    def run(replay):
        q = Queue()
        asyncio.run(
            process_messages(
                stream, q, Queue(), {}, clock=lambda: now[0], pace_replay=replay
            )
        )
        assert sum(tag == "fix" for tag, _ in q.queue) == 9
        return [v for k, v in q.queue if k in ("time", "time_sample")]

    times = run(False)
    valid = [v for v in times if v["valid"]]
    assert times[-5:] == valid
    assert valid[0]["time"] == UTC + dt.timedelta(seconds=0.4)
    assert all(v["utc_source"] == "leap_file" for v in valid)
    assert not any(v["valid"] for v in run(True))


@pytest.mark.parametrize(
    "case",
    [
        "expired",
        "missing",
        "wrong_leap",
        "week",
        "bad_tow",
        "date",
        "accuracy",
        "mismatched_epoch",
        "duplicate",
        "delay",
        "jump",
    ],
)
def test_no_utc_from_unconfirmed_or_inconsistent_messages(table, case):
    if case == "expired":
        table = LeapTable(table.published, table.published + 1, table.entries)
    resolver = OfflineUTC(None if case == "missing" else table)
    for i in range(7):
        pvt, gps = pair(
            0 if case == "duplicate" else i,
            flags=1 if case == "week" else 3,
            leap=17 if case == "wrong_leap" else 18,
            accuracy=UNKNOWN_ACCURACY if case == "accuracy" else 4,
        )
        if case == "wrong_leap":
            pvt["time"] = gps["time"]
        if case == "date":
            pvt["time"] += dt.timedelta(days=1)
        if case == "bad_tow":
            pvt["iTOW"] = gps["iTOW"] = 604_800_000
        if case == "mismatched_epoch":
            gps["iTOW"] += 1
        now = i if case == "jump" else i / 10
        resolver.resolve(pvt, now)
        result = resolver.resolve(gps, now + (0.8 if case == "delay" else 0.04))
        assert not result or not result["valid"]


def test_local_table_missing_corrupt_or_outside_coverage(tmp_path, table):
    path = tmp_path / "bad-table.list"
    assert LeapTable.read(path) is None
    for text in ("#@\n", "broken", BULLETIN + "100 38\n", "#$ 42\n#@ 123\n"):
        path.write_text(text)
        assert LeapTable.read(path) is None
    assert not table.confirms(UTC - dt.timedelta(days=365), 18)
    assert not table.confirms(UTC + dt.timedelta(days=365), 18)
    assert table.confirms(UTC, 18)


def test_receiver_utc_takes_over_and_recovery_restarts(table):
    resolver = OfflineUTC(table)
    for i in range(6):
        pvt, gps = pair(i)
        resolver.resolve(pvt, i / 10)
        result = resolver.resolve(gps, i / 10 + 0.04)
    assert result["utc_source"] == "leap_file"
    _, native = pair(6, flags=7)
    assert resolver.resolve(native, 0.6) is native
    pvt, gps = pair(7)
    resolver.resolve(pvt, 0.7)
    assert not resolver.resolve(gps, 0.74)["valid"]


def test_offline_application_time_does_not_authorize_system_or_rtc(tmp_path):
    now = [10.0]
    state = Mock()
    state.utc_datetime.return_value = None
    writer = Mock()
    monitor = GpsTimeSyncMonitor(
        time_sync_enabled=True,
        enabled=True,
        chrony_enabled=True,
        rtc_sync_enabled=True,
        status_file=tmp_path / "status.json",
        helper_status_file=tmp_path / "helper.json",
        clock_trust_file=tmp_path / "trust.json",
        request_writer=writer,
        time_fn=lambda: now[0],
        monotonic_fn=lambda: now[0],
        chrony_client=Mock(query=Mock(return_value={"ok": True, "state": "unsynced"})),
    )
    monitor.poll()
    monitor.seed_civil_time(state)
    state.set_datetime.assert_not_called()
    for i in range(7):
        now[0] += 1
        utc = UTC + dt.timedelta(seconds=i)
        event = dict(
            time=utc,
            valid=True,
            tAcc=4,
            source="GPS",
            message_class="NAV-TIMEGPS",
            utc_source="leap_file",
            received_monotonic=now[0],
        )
        monitor.observe_time(event, utc if i else None)
        assert monitor.clock_datetime(event) == utc
    assert monitor.selected_source["source"] == "GPS"
    assert not monitor.status_payload()["clock_trusted"]
    writer.write_request.assert_not_called()
    now[0] += 31
    monitor._evaluate_state()
    assert monitor.selected_source is None
    monitor._apply_chrony_result(
        {"ok": True, "state": "stable", "reference_id": "test"}
    )
    monitor._evaluate_state()
    assert monitor.selected_source["source"] == "Chrony"
    monitor.seed_civil_time(state)
    state.set_datetime.assert_called_once()
    state.utc_datetime.return_value = UTC
    monitor.seed_civil_time(state)
    state.set_datetime.assert_called_once()
    event["received_monotonic"] = now[0]
    assert monitor.clock_datetime(event) is None


def test_serial_configuration_keeps_gpsd_awake_for_chrony():
    from PiFinder.sys_utils import _gpsd_options_line

    assert _gpsd_options_line(115200) == 'GPSD_OPTIONS="-n -s 115200"'
    assert _gpsd_options_line(9600) == 'GPSD_OPTIONS="-n"'
