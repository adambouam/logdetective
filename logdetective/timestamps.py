"""Find timestamps in log lines and convert them to UTC epoch seconds."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone, tzinfo

# Anything outside this range is a corrupt or placeholder value, not a log time.
MIN_TS = 631152000.0  # 1990-01-01
MAX_TS = 4102444800.0  # 2100-01-01

MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}

# Only abbreviations with one common meaning.
ZONE_HOURS = {"Z": 0, "UTC": 0, "GMT": 0, "EST": -5, "EDT": -4, "CST": -6, "CDT": -5,
              "MST": -7, "MDT": -6, "PST": -8, "PDT": -7, "AKST": -9, "AKDT": -8, "HST": -10,
              "WET": 0, "WEST": 1, "CET": 1, "CEST": 2, "EET": 2, "EEST": 3, "MSK": 3,
              "SAST": 2, "HKT": 8, "SGT": 8, "AWST": 8, "JST": 9, "KST": 9, "ACST": 9.5,
              "AEST": 10, "AEDT": 11, "NZST": 12, "NZDT": 13}
# These mean different zones in different countries. They are reported, not guessed.
AMBIGUOUS_ZONES = ("IST", "BST")

_ZONE = (r"(?:\s?(?P<zone>" + "|".join([*ZONE_HOURS, *AMBIGUOUS_ZONES]) + r")(?![A-Za-z])"
         r"|(?P<off>[+-]\d\d(?::?\d\d)?)(?![\d:])"
         r"|\s(?P<off2>[+-]\d\d:?\d\d)(?![\d:]))?")
_CLOCK = r"(?P<H>\d\d):(?P<M>\d\d)(?::(?P<S>\d\d))?(?:[.,](?P<f>\d{1,9}))?"
_MON = r"(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"

ISO, SYSLOG, CLF, CTIME, DMY, GLOG, EPOCH = range(7)
_FORMATS = {
    ISO: r"(?P<y>\d{4})[-/](?P<m>\d\d)[-/](?P<d>\d\d)[T _]" + _CLOCK + _ZONE,
    SYSLOG: _MON + r"\s{1,2}(?P<d>\d{1,2})\s" + _CLOCK,
    CLF: r"(?P<d>\d\d)/" + _MON + r"/(?P<y>\d{4}):" + _CLOCK + _ZONE,
    CTIME: _DAY + r"\s" + _MON + r"\s{1,2}(?P<d>\d{1,2})\s" + _CLOCK
           + r"(?:\s(?P<zone>[A-Z]{2,5}))?\s(?P<y>\d{4})",
    DMY: r"(?:" + _DAY + r",\s)?(?P<d>\d{1,2})[ -]" + _MON + r"[ -](?P<y>\d{4})[ T]"
         + _CLOCK + _ZONE,
    GLOG: r"(?P<lvl>[IWEF])(?P<m>\d\d)(?P<d>\d\d)\s" + _CLOCK,
    EPOCH: r"(?P<epoch>\d{10}(?:\.\d{1,9})?|\d{13}|\d{16}|\d{19})(?![\w.:-])",
}
_AT_START = {k: re.compile(r"\s*[\[(\"'<]?" + v) for k, v in _FORMATS.items()}
_ANYWHERE = {k: re.compile(r"(?<![\w.])" + v) for k, v in _FORMATS.items()
             if k not in (EPOCH, GLOG)}

_LEVELISH = r"(?:TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|ERR|CRIT(?:ICAL)?|FATAL|SEVERE)"
# What may stand before a timestamp for the line to count as a new entry. A sentence
# that merely mentions a time ("retry scheduled for 2026-...") must not match.
_PREFIX_OK = re.compile(
    r"(?:<\d{1,3}>\d?\s*|[\w.-]{1,60}\s*\|\s*|\[?" + _LEVELISH + r"\]?[:\s|]+"
    r"|\[[^\]]{1,40}\]\s*|[\w.@-]{0,20}(?:time|ts|date|stamp|\bt)[\"']?[=:]\s*[\"']?"
    r"|(?:level|lvl|severity)=\S{1,12}\s+|[\[(\"'|\s]){0,4}", re.I)
_CLF_PREFIX = re.compile(r"(?:\S+ ){2,5}\[")
_SEARCH_WINDOW = 160


class TimeParser:
    """Parses timestamps for one file, remembering which format worked last."""

    def __init__(self, tz: tzinfo = timezone.utc, mtime: float | None = None):
        self.tz = tz
        self.mtime = mtime if mtime is not None else datetime.now(timezone.utc).timestamp()
        self._hint = ISO
        self._cache: dict[tuple, float] = {}
        self.assumed_year = 0
        self.assumed_zone = 0
        self.unclear_zones: set[str] = set()

    def find(self, line: str):
        """Return (epoch, start, end, glog_level, is_syslog) for the line's own time, or None."""
        match = _AT_START[self._hint].match(line)
        kind = self._hint
        if match is None:
            for kind, pattern in _AT_START.items():
                match = pattern.match(line)
                if match:
                    break
            else:
                head = line[:_SEARCH_WINDOW]
                for kind, pattern in _ANYWHERE.items():
                    match = pattern.search(head)
                    if match and self._prefix_ok(kind, head[:match.start()]):
                        break
                    match = None
        if match is None:
            return None
        epoch = self._convert(kind, match)
        if epoch is None:
            return None
        self._hint = kind
        level = match.group("lvl") if kind == GLOG else None
        return epoch, match.start(), match.end(), level, kind == SYSLOG

    def value(self, value) -> float | None:
        """Convert a JSON field (string or number) to epoch seconds."""
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, (int, float)):
            return _from_epoch(value)
        if not isinstance(value, str):
            return None
        text = value.strip()[:64]
        for kind, pattern in _AT_START.items():
            match = pattern.match(text)
            if match:
                return self._convert(kind, match)
        return None

    @staticmethod
    def _prefix_ok(kind: int, prefix: str) -> bool:
        if kind == CLF:
            return _CLF_PREFIX.fullmatch(prefix) is not None
        return _PREFIX_OK.fullmatch(prefix) is not None

    def _convert(self, kind: int, match: re.Match) -> float | None:
        g = match.groupdict()
        if kind == EPOCH:
            return _from_epoch(float(g["epoch"]))
        month = int(g["m"]) if g.get("m") else MONTHS[g["mon"].lower()]
        year = int(g["y"]) if g.get("y") else None
        offset = _offset_seconds(g)
        # Converting a date is slow, so do it once per distinct minute.
        key = (year, month, g["d"], g["H"], g["M"], offset)
        base = self._cache.get(key)
        if base is None:
            base = self._minute(year, month, int(g["d"]), int(g["H"]), int(g["M"]), offset)
            if base is None:
                return None
            if len(self._cache) > 5000:
                self._cache.clear()
            self._cache[key] = base
        if year is None:
            self.assumed_year += 1
        if offset is None:
            self.assumed_zone += 1
            if g.get("zone") and len(self.unclear_zones) < 5:
                self.unclear_zones.add(g["zone"])
        seconds = int(g["S"] or 0)
        if seconds > 60:
            return None
        fraction = float("0." + g["f"]) if g["f"] else 0.0
        epoch = base + seconds + fraction
        return epoch if MIN_TS <= epoch < MAX_TS else None

    def _minute(self, year, month, day, hour, minute, offset) -> float | None:
        tz = self.tz if offset is None else timezone(timedelta(seconds=offset))
        if year is not None:
            return _epoch(year, month, day, hour, minute, tz)
        # No year in the log: use the latest year that is not after the file's last change.
        newest = datetime.fromtimestamp(self.mtime, timezone.utc).year + 1
        for candidate in range(newest, newest - 9, -1):  # 9 years always holds a Feb 29
            epoch = _epoch(candidate, month, day, hour, minute, tz)
            if epoch is not None and epoch <= self.mtime + 86400:
                return epoch
        return None


def _epoch(year, month, day, hour, minute, tz) -> float | None:
    try:
        return datetime(year, month, day, hour, minute, tzinfo=tz).timestamp()
    except (ValueError, OverflowError):
        return None


def _offset_seconds(g: dict) -> int | None:
    if g.get("zone"):
        hours = ZONE_HOURS.get(g["zone"])
        return None if hours is None else int(hours * 3600)
    off = g.get("off") or g.get("off2")
    if not off:
        return None
    digits = off[1:].replace(":", "")
    seconds = int(digits[:2]) * 3600 + int(digits[2:4] or 0) * 60
    if seconds >= 86400:
        return None
    return -seconds if off[0] == "-" else seconds


def _from_epoch(value: float) -> float | None:
    """Accept seconds, milliseconds, microseconds or nanoseconds."""
    for divisor in (1, 1e3, 1e6, 1e9):
        try:
            seconds = value / divisor
        except OverflowError:
            return None
        if MIN_TS <= seconds < MAX_TS:
            return seconds
    return None


def parse_tz(name: str) -> tzinfo:
    """Turn 'UTC', '+02:00' or 'Europe/Paris' into a tzinfo. Raises ValueError."""
    if name.upper() in ("UTC", "Z", "GMT"):
        return timezone.utc
    match = re.fullmatch(r"([+-])(\d{1,2}):?(\d\d)?", name)
    if match:
        hours, minutes = int(match[2]), int(match[3] or 0)
        if hours > 14 or minutes > 59:
            raise ValueError(f"time zone offset out of range: {name}")
        delta = timedelta(hours=hours, minutes=minutes)
        return timezone(-delta if match[1] == "-" else delta)
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(name)
    except Exception as exc:  # missing tz database, unknown key or unsafe path
        raise ValueError(
            f"unknown time zone: {name} (try an offset such as +02:00)") from exc


def format_utc(epoch: float, fraction: bool = False) -> str:
    moment = datetime.fromtimestamp(epoch, timezone.utc)
    text = moment.strftime("%Y-%m-%d %H:%M:%S")
    return f"{text}.{moment.microsecond // 1000:03d}" if fraction else text
