"""Raw evidence around each spike, for an AI assistant to reason about.

The timeline keeps only counts and samples, so this reads the logs a second time and keeps a bounded
number of entries: the last ones before each spike, the first ones of it, and one failed request.
"""

from __future__ import annotations

import heapq
import itertools
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from logdetective.finding.analysis import Spike
from logdetective.finding.trace import find_ids, mentions
from logdetective.reading.reader import ERROR_LEVELS, Entry

EXTRA_LINES = 4  # of a stack trace; the top says the most
BEFORE_MINUTES, AFTER_MINUTES = 10, 20  # rows of counts per minute around the start of a spike
_ORDER = itertools.count()  # breaks ties between entries of the same time


@dataclass
class SpikeEvidence:
    spike: Spike
    before: list[Entry] = field(default_factory=list)  # the last entries before the start, any level
    warnings: list[Entry] = field(default_factory=list)  # the last warnings and errors before the start
    during: list[Entry] = field(default_factory=list)  # the first entries from the start on
    minutes: dict[int, Counter] = field(default_factory=dict)  # minute -> "all", "errors", "errors:service"
    trace_id: str = ""
    trace: list[Entry] = field(default_factory=list)
    trace_more: int = 0


class _Collector:
    def __init__(self, spike: Spike, lookback: float, limit: int):
        self.spike, self.lookback, self.limit = spike, lookback, limit
        self.trace_id = _failed_request(spike)
        self.matches = mentions(self.trace_id) if self.trace_id else None
        self.first_minute = int(spike.onset // 60) - BEFORE_MINUTES
        self.last_minute = int(min(spike.end, spike.onset + AFTER_MINUTES * 60) // 60)
        self.minutes: dict[int, Counter] = {}
        # Heaps of (key, order, entry); the root is the entry to drop first.
        self.before: list = []
        self.warnings: list = []
        self.during: list = []
        self.trace: list = []
        self.trace_seen = 0

    def add(self, entry: Entry) -> None:
        minute = int(entry.ts // 60)
        error = entry.level in ERROR_LEVELS
        if self.first_minute <= minute <= self.last_minute:
            counts = self.minutes.setdefault(minute, Counter())
            counts["all"] += 1
            if error:
                counts["errors"] += 1
                counts["errors:" + entry.service] += 1
        onset = self.spike.onset
        if onset - self.lookback <= entry.ts < onset:
            self._keep(self.before, entry.ts, entry)
            if error or entry.level == "WARN":
                self._keep(self.warnings, entry.ts, entry)
        elif onset <= entry.ts <= self.spike.end:
            self._keep(self.during, -entry.ts, entry)
        if self.matches and self.matches(entry):
            self.trace_seen += 1
            self._keep(self.trace, -entry.ts, entry)

    def _keep(self, heap: list, key: float, entry: Entry) -> None:
        full = len(heap) >= self.limit
        if full and key <= heap[0][0]:
            return
        if len(entry.extra) > EXTRA_LINES:
            entry = replace(entry, extra=entry.extra[:EXTRA_LINES],
                            extra_dropped=entry.extra_dropped + len(entry.extra) - EXTRA_LINES)
        (heapq.heapreplace if full else heapq.heappush)(heap, (key, next(_ORDER), entry))

    def result(self) -> SpikeEvidence:
        def in_order(heap):
            return sorted((e for _, _, e in heap), key=lambda e: (e.ts, e.path, e.line))
        return SpikeEvidence(self.spike, in_order(self.before), in_order(self.warnings), in_order(self.during),
                             dict(sorted(self.minutes.items())), self.trace_id, in_order(self.trace),
                             self.trace_seen - len(self.trace))


def _failed_request(spike: Spike) -> str:
    """A request ID from the samples of the spike's most frequent errors."""
    for pattern, _ in spike.top_errors:
        for sample in pattern.samples:
            for found in find_ids(sample.text):
                return found
    return ""


def gather(entries: Iterable[Entry], spikes: list[Spike], lookback: float, limit: int = 30) -> list[SpikeEvidence]:
    """Read the entries once and keep at most `limit` entries of each kind for each spike."""
    collectors = [_Collector(spike, lookback, limit) for spike in spikes]
    if not collectors:
        return []
    for entry in entries:
        for collector in collectors:
            collector.add(entry)
    return [c.result() for c in collectors]
