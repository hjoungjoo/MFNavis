"""Resolve live UBX time while the receiver is still acquiring UTC parameters."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

NTP_EPOCH = datetime(1900, 1, 1, tzinfo=timezone.utc)
TAI_MINUS_GPS = 19
UNKNOWN_ACCURACY = 0xFFFFFFFF


@dataclass(frozen=True)
class LeapTable:
    published: int
    expires: int
    entries: tuple[tuple[int, int], ...]

    @classmethod
    def read(cls, path: Path = Path("/usr/share/zoneinfo/leap-seconds.list")):
        """Read tzdata's local IERS bulletin. No system time or network needed."""
        published = expires = 0
        entries: list[tuple[int, int]] = []
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                fields = line.split()
                if not fields:
                    continue
                if fields[0] == "#$":
                    published = int(fields[1])
                elif fields[0] == "#@":
                    expires = int(fields[1])
                elif not line.lstrip().startswith("#"):
                    epoch, offset = int(fields[0]), int(fields[1])
                    if entries and (
                        epoch <= entries[-1][0] or abs(offset - entries[-1][1]) != 1
                    ):
                        return None
                    entries.append((epoch, offset))
        except (OSError, ValueError, IndexError):
            return None
        if not entries or not 0 < published < expires:
            return None
        return cls(published, expires, tuple(entries))

    def confirms(self, utc: datetime, leap_seconds: int) -> bool:
        stamp = (utc - NTP_EPOCH).total_seconds()
        if not self.published <= stamp < self.expires:
            return False
        for epoch, offset in reversed(self.entries):
            # Leave the leap boundary itself to the receiver.
            if abs(stamp - epoch) <= 2:
                return False
            if stamp > epoch:
                return offset - TAI_MINUS_GPS == leap_seconds
        return False


class OfflineUTC:
    """Cross-check same-epoch PVT and GPS week/TOW against local leap data.

    A receiver can know GPS time precisely yet report unknown UTC accuracy.
    Never relax either raw message's validity bits or use PVT alone here.
    """

    def __init__(self, table: LeapTable | None):
        self.table = table
        self.pending: tuple[dict, float] | None = None
        self.previous: tuple[datetime, float] | None = None
        self.count = 0

    def resolve(self, msg: dict, now: float) -> dict | None:
        """Return the time observation, coalescing the two halves of an epoch."""
        if not self.table or "iTOW" not in msg:
            return msg
        pvt = msg["class"] == "NAV-PVT"
        eligible = (
            msg.get("valid") and msg.get("tAcc_ns") == UNKNOWN_ACCURACY
            if pvt
            else msg.get("time_flags") == 3 and 0 < msg["tAcc_ns"] <= 100_000_000
        )
        if not eligible:
            self.pending = self.previous = None
            self.count = 0
            return msg

        pending = self.pending
        if (
            pending is None
            or pending[0]["class"] == msg["class"]
            or pending[0]["iTOW"] != msg["iTOW"]
            or not 0 <= now - pending[1] <= 0.5
        ):
            self.pending = msg, now
            # While locked, don't let the first (unresolved) half of each
            # epoch alternate the monitor between stable and low quality.
            if self.count >= 5 and self.previous and now - self.previous[1] <= 1.5:
                return None
            return msg

        self.pending = None
        position, gps = (msg, pending[0]) if pvt else (pending[0], msg)
        utc = gps["time"]
        if (
            not 0 <= gps["iTOW"] < 604_800_000
            or abs(utc - position["time"]) > timedelta(milliseconds=10)
            or not self.table.confirms(utc, gps["leapSeconds"])
        ):
            self.previous = None
            self.count = 0
            return gps

        if self.previous:
            elapsed = (utc - self.previous[0]).total_seconds()
            if not 0 < elapsed <= 1.5 or abs(elapsed - (now - self.previous[1])) > 0.25:
                self.count = 0
        self.previous = utc, now
        self.count += 1
        if self.count < 5:
            return gps
        return dict(gps, valid=True, utc_source="leap_file")
