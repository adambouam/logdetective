"""Raw evidence around each spike, for an AI assistant to reason about.

The timeline keeps only counts and samples, so this reads the logs a second time and keeps a bounded
number of entries: the last ones before each spike, the first ones of it, those around its end, and one
failed request. Lines that say the same apart from numbers and IDs are kept once, with a count.
"""

from __future__ import annotations

import heapq
import itertools
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

from logdetective.finding.analysis import Spike
from logdetective.finding.trace import find_ids, mentions
from logdetective.reading.reader import ERROR_LEVELS, Entry
from logdetective.redact import clean_and_mask, redact

EXTRA_LINES = 4  # of a stack trace; the top says the most
MESSAGE_CHARS, EXTRA_CHARS, KEY_CHARS = 1000, 500, 500  # kept of each line: far more than is shown
BEFORE_MINUTES, AFTER_MINUTES = 10, 20  # rows of counts per minute around the start of a spike
END_MINUTES = 5  # rows of counts before and after its end
END_SECONDS = 120  # lines this long before and after the end of a spike
DISTINCT = 300  # different lines remembered per kind, before the least useful are forgotten
SERVICE_COLUMNS = 8  # failing services counted per minute
# Any word with a digit: "req-4f2a, 2 items" is like "req-9c1e, 6 items". The look-behind lets each run of
# word characters be tried once: without it, a long run without a digit takes time that grows with its square.
_VALUE = re.compile(r"(?<![\w.:/-])[\w.:/-]*\d[\w.:/-]*")
_ORDER = itertools.count()  # breaks ties between entries of the same time


@dataclass
class Seen:
    """One kind of line: the entry to show, how often it came, and when it came first and last."""
    entry: Entry
    count: int
    first: float
    last: float
    partial: bool = False  # it may have come before, when it was forgotten: count and first are a lower bound


@dataclass
class SpikeEvidence:
    spike: Spike
    before: list[Seen] = field(default_factory=list)  # the last lines before the start, any level
    warnings: list[Seen] = field(default_factory=list)  # the last warnings and errors before the start
    during: list[Seen] = field(default_factory=list)  # the first lines from the start on
    ending: list[Seen] = field(default_factory=list)  # the last lines before the end
    after: list[Seen] = field(default_factory=list)  # the first lines after the end
    minutes: dict[int, Counter] = field(default_factory=dict)  # minute -> "all", "errors", "errors:service"
    ranges: tuple[tuple[int, int], ...] = ()  # the minutes counted: around the start, and around the end
    services: list[str] = field(default_factory=list)  # those counted per minute, in the order they failed
    trace_id: str = ""
    trace: list[Entry] = field(default_factory=list)  # the first lines of the request
    trace_total: int = 0  # all lines that mention it


class _Distinct:
    """The last (or first) different lines of a time range, each with a count. Memory stays bounded:
    beyond DISTINCT kinds of lines, those furthest from the edge that matters are forgotten."""

    def __init__(self, latest: bool):
        self.latest = latest
        self.kinds: dict[str, Seen] = {}
        self.forgot = False

    def add(self, key: str, entry: Entry) -> None:
        seen = self.kinds.get(key)
        if seen is None:
            self.kinds[key] = Seen(_trimmed(entry), 1, entry.ts, entry.ts, self.forgot)
            if len(self.kinds) > 2 * DISTINCT:  # forget in batches, so this stays cheap
                keep = sorted(self.kinds.items(), key=lambda item: self._edge(item[1]), reverse=True)[:DISTINCT]
                self.kinds, self.forgot = dict(keep), True
            return
        seen.count += 1
        if (entry.ts > seen.last) if self.latest else (entry.ts < seen.first):
            seen.entry = _trimmed(entry)
        seen.first, seen.last = min(seen.first, entry.ts), max(seen.last, entry.ts)

    def _edge(self, seen: Seen) -> float:
        return seen.last if self.latest else -seen.first

    def result(self, limit: int) -> list[Seen]:
        chosen = sorted(self.kinds.values(), key=self._edge, reverse=True)[:limit]
        return sorted(chosen, key=lambda s: (s.entry.ts, s.entry.path, s.entry.line))


def _trimmed(entry: Entry) -> Entry:
    """A copy small enough to keep many of: cleaned and masked first, as it will be shown, so that cutting it
    cannot cut a secret in half. The text for an AI is always masked. `raw` is not kept."""
    message = clean_and_mask([entry.message, *entry.extra])[0]
    # The stack lines are masked after the raw line: the message may have lost what tells that the next line
    # is a secret, such as the ":" at the end of "password:".
    extra = [line[:EXTRA_CHARS] for line in clean_and_mask([entry.raw, *entry.extra])[1:] if line]
    dropped = entry.extra_dropped + max(0, len(extra) - EXTRA_LINES)
    return replace(entry, message=message[:MESSAGE_CHARS], raw="", extra=extra[:EXTRA_LINES], extra_dropped=dropped)


class _Collector:
    def __init__(self, spike: Spike, lookback: float, limit: int, service_name: Callable[[str], str]):
        self.spike, self.lookback, self.limit, self.service_name = spike, lookback, limit, service_name
        self.trace_id = _failed_request(spike)
        self.matches = mentions(self.trace_id) if self.trace_id else None
        start, end = int(spike.onset // 60), int(spike.end // 60)
        if end - start <= AFTER_MINUTES:
            self.ranges = ((start - BEFORE_MINUTES, end + END_MINUTES),)
        else:
            self.ranges = ((start - BEFORE_MINUTES, start + AFTER_MINUTES), (end - END_MINUTES, end + END_MINUTES))
        self.services = [name for name, _, _ in spike.services[:SERVICE_COLUMNS]]
        self.minutes: dict[int, Counter] = {}
        self.before, self.warnings = _Distinct(latest=True), _Distinct(latest=True)
        self.during, self.ending, self.after = _Distinct(latest=False), _Distinct(latest=True), _Distinct(latest=False)
        self.trace: list = []  # a heap of (-time, order, entry): the root is the latest, dropped first
        self.trace_total = 0

    def add(self, entry: Entry) -> None:
        ts, spike = entry.ts, self.spike
        error = entry.level in ERROR_LEVELS
        minute = int(ts // 60)
        if any(first <= minute <= last for first, last in self.ranges):
            counts = self.minutes.setdefault(minute, Counter())
            counts["all"] += 1
            if error:
                counts["errors"] += 1
                service = self.service_name(entry.service)
                if service in self.services:  # a bounded number of columns
                    counts["errors:" + service] += 1
        if spike.onset - self.lookback <= ts <= spike.end + END_SECONDS:
            key = f"{entry.level}|{entry.service}|{_VALUE.sub('#', entry.message)}"[:KEY_CHARS]
            self._keep_line(key, entry, error)
        if self.matches and self.matches(entry):
            self._keep_trace(entry)

    def _keep_line(self, key: str, entry: Entry, error: bool) -> None:
        ts, spike = entry.ts, self.spike
        if ts < spike.onset:
            self.before.add(key, entry)
            if error or entry.level == "WARN":
                self.warnings.add(key, entry)
        elif ts <= spike.end:
            self.during.add(key, entry)
            if ts >= spike.end - END_SECONDS:
                self.ending.add(key, entry)
        else:
            self.after.add(key, entry)

    def _keep_trace(self, entry: Entry) -> None:
        self.trace_total += 1
        item = (-entry.ts, next(_ORDER), entry)
        if len(self.trace) < self.limit:
            heapq.heappush(self.trace, (item[0], item[1], _trimmed(entry)))
        elif item[0] > self.trace[0][0]:
            heapq.heapreplace(self.trace, (item[0], item[1], _trimmed(entry)))

    def result(self) -> SpikeEvidence:
        limit = self.limit
        trace = sorted((e for _, _, e in self.trace), key=lambda e: (e.ts, e.path, e.line))
        return SpikeEvidence(self.spike, self.before.result(limit), self.warnings.result(limit),
                             self.during.result(limit), self.ending.result(limit), self.after.result(limit),
                             dict(sorted(self.minutes.items())), self.ranges, self.services, self.trace_id, trace,
                             self.trace_total)


def _failed_request(spike: Spike) -> str:
    """A request ID from the samples of the spike's most frequent errors. The samples are only masked when
    the user wants that, but this ID is shown in any case: so it is looked for in masked text."""
    for pattern, _ in spike.top_errors:
        for sample in pattern.samples:
            for found in find_ids(redact(sample.text)):
                return found
    return ""


def gather(entries: Iterable[Entry], spikes: list[Spike], lookback: float, limit: int = 30,
           service_name: Callable[[str], str] = str) -> list[SpikeEvidence]:
    """Read the entries once and keep at most `limit` different lines of each kind for each spike.
    `service_name` turns a service into the name the spike uses, such as `Timeline.service_name`."""
    collectors = [_Collector(spike, lookback, limit, service_name) for spike in spikes]
    if not collectors:
        return []
    for entry in entries:
        for collector in collectors:
            collector.add(entry)
    return [c.result() for c in collectors]
