"""Merge all entries into one timeline of counts, in a single pass and bounded memory."""

from __future__ import annotations

from bisect import insort
from collections import Counter, defaultdict

from logdetective.finding.grouping import OVERFLOW, Grouper
from logdetective.reading.reader import ERROR_LEVELS, Entry
from logdetective.redact import cut, redact

# Each width divides the next, so counts can be merged into wider buckets exactly.
WIDTHS = (1, 5, 10, 30, 60, 300, 600, 1800, 3600, 21600, 86400)
MAX_BUCKETS = 10_000  # a month still gets steps of 5 minutes
MAX_CELLS = 400_000
FIRST_SAMPLES = 3
LAST_SAMPLES = 2
SAMPLE_CHARS = 2000
MAX_SERVICES = 500
OTHER_SERVICES = "(other services)"
SERVICE_CHARS = 80
# A pattern such as "connection to <*> lost" may gain a new wording ("postgres" instead of
# "redis") that matters. Beyond this many wordings the word is simply variable, like a name.
MAX_WORDINGS = 12
WORDING_CHARS = 600


class Sample:
    __slots__ = ("ts", "path", "line", "text")

    def __init__(self, ts: float, path: str, line: int, text: str):
        self.ts, self.path, self.line, self.text = ts, path, line, text

    def __lt__(self, other: "Sample") -> bool:
        return (self.ts, self.path, self.line) < (other.ts, other.path, other.line)


class Wording:
    """One exact wording of a pattern, apart from numbers and IDs."""

    __slots__ = ("text", "count", "sample")

    def __init__(self, text: str, sample: Sample):
        self.text, self.count, self.sample = text, 0, sample

    @property
    def first(self) -> float:
        return self.sample.ts


class Pattern:
    __slots__ = ("id", "service", "level", "cluster", "count", "first", "last", "buckets",
                 "earliest", "latest", "wordings")

    def __init__(self, service: str, level: str, cluster):
        self.id = cluster.id
        self.service, self.level, self.cluster = service, level, cluster
        self.count = 0
        self.first, self.last = float("inf"), float("-inf")
        self.buckets: Counter[int] = Counter()
        self.earliest: list[Sample] = []
        self.latest: list[Sample] = []
        self.wordings: dict[str, Wording] | None = {}  # None once there are too many

    @property
    def template(self) -> str:
        return self.cluster.template

    @property
    def is_error(self) -> bool:
        return self.level in ERROR_LEVELS

    @property
    def is_overflow(self) -> bool:
        return self.cluster.tokens[0] == OVERFLOW

    @property
    def samples(self) -> list[Sample]:
        return self.earliest + self.latest


class Timeline:
    """Counts per pattern and time bucket.

    Entries may arrive in any order, so files need no sorting: every number kept
    here (counts, first and last time, earliest samples) is order-independent.
    """

    def __init__(self, hide_secrets: bool = True, grouper: Grouper | None = None):
        self.hide_secrets = hide_secrets
        self.grouper = grouper or Grouper()
        self.patterns: dict[int, Pattern] = {}
        self.totals: Counter[int] = Counter()  # entries per bucket
        self.width = WIDTHS[0]
        self.count = 0
        self._cells = 0
        self._services: dict[str, str] = {}

    def hide(self, text: str) -> str:
        return redact(text) if self.hide_secrets else text

    def service_name(self, name: str) -> str:
        """The name to show: masked, and one of a limited number."""
        known = self._services.get(name)
        if known is None:
            if len(self._services) >= MAX_SERVICES:
                return OTHER_SERVICES
            known = self._services[name] = self.hide(name)[:SERVICE_CHARS] or "(unnamed)"
        return known

    def add(self, entry: Entry) -> None:
        service = self.service_name(entry.service)
        cluster, wording, shown = self.grouper.assign(service, entry.level, entry.message)
        pattern = self.patterns.get(cluster.id)
        if pattern is None:
            pattern = self.patterns[cluster.id] = Pattern(service, entry.level, cluster)
        bucket = int(entry.ts // self.width) * self.width
        if bucket not in pattern.buckets:
            self._cells += 1
        pattern.buckets[bucket] += 1
        pattern.count += 1
        self.totals[bucket] += 1
        self.count += 1
        if entry.ts < pattern.first:
            pattern.first = entry.ts
        if entry.ts > pattern.last:
            pattern.last = entry.ts
        self._keep_sample(pattern, entry)
        if pattern.wordings is not None:
            self._keep_wording(pattern, wording, shown, entry)
        if len(self.totals) > MAX_BUCKETS or self._cells > MAX_CELLS:
            self._widen()

    def _keep_sample(self, pattern: Pattern, entry: Entry) -> None:
        early, late = pattern.earliest, pattern.latest
        if len(early) < FIRST_SAMPLES or entry.ts < early[-1].ts:
            insort(early, self._sample(entry))
            if len(early) <= FIRST_SAMPLES:
                return
            moved = early.pop()
        elif len(late) < LAST_SAMPLES or entry.ts >= late[0].ts + self.width:
            # Refresh at most once per bucket: masking a sample costs more than counting it.
            moved = self._sample(entry)
        else:
            return
        insort(late, moved)
        if len(late) > LAST_SAMPLES:
            late.pop(0)

    def _keep_wording(self, pattern: Pattern, key: str, shown: str, entry: Entry) -> None:
        known = pattern.wordings.get(key)
        if known is None:
            if len(pattern.wordings) >= MAX_WORDINGS or pattern.is_overflow:
                pattern.wordings = None
                return
            known = pattern.wordings[key] = Wording(shown, self._sample(entry, WORDING_CHARS))
        elif entry.ts < known.first:
            known.sample = self._sample(entry, WORDING_CHARS)
        known.count += 1

    def _sample(self, entry: Entry, limit: int = SAMPLE_CHARS) -> Sample:
        text = entry.full_text()
        text = cut(self.hide(text), limit)  # masked first, so no half secret slips through
        return Sample(entry.ts, entry.path, entry.line, text)

    def _widen(self) -> None:
        index = WIDTHS.index(self.width)
        if index + 1 == len(WIDTHS):
            return
        self.width = WIDTHS[index + 1]
        self.totals = rebucket(self.totals, self.width)
        self._cells = 0
        for pattern in self.patterns.values():
            pattern.buckets = rebucket(pattern.buckets, self.width)
            self._cells += len(pattern.buckets)

    def by_group(self, width: int) -> dict[tuple[str, str], Counter[int]]:
        """Counts per (service, level) in buckets of the given width."""
        groups: dict[tuple[str, str], Counter[int]] = defaultdict(Counter)
        for pattern in self.patterns.values():
            groups[pattern.service, pattern.level].update(rebucket(pattern.buckets, width))
        return groups


def rebucket(buckets: Counter[int], width: int) -> Counter[int]:
    wider: Counter[int] = Counter()
    for start, count in buckets.items():
        wider[start // width * width] += count
    return wider
