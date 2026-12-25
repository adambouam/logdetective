"""Find error spikes and rank the new patterns that came just before them."""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from statistics import median

from logdetective.finding.timeline import WIDTHS, Pattern, Sample, Timeline, Wording, rebucket

TARGET_BUCKETS = 240
MIN_BUCKETS = 5  # fewer than this and there is no "normal" to compare with
MIN_EXCESS = 5  # errors above normal before a bucket can count as a spike
LONG_GAP = 6 * 3600  # a hole between files, not a quiet period
FINE_FROM, FINE_TO = 300, 600  # long logs are searched in steps down to 5 minutes
FINE_EXCESS = 20  # ... where a handful of errors is still normal
RAMP = 60  # seconds in which a trickle of errors may lead up to a spike
MAX_SPIKES = 5
MAX_SUSPECTS = 10
DEFAULT_LOOKBACK = 15 * 60

# Most points a suspect can earn for each reason. They add up to 100.
W_CLOSE, W_NEW, W_LEVEL, W_CHANGE, W_RELATED, W_SERVICE = 25, 15, 15, 20, 15, 10

_CHANGE = re.compile(
    r"deploy(?:ed|ing|ment|s)?|config(?:uration|s)?|settings?|reload(?:ed|ing)?|migrat\w+"
    r"|rollout|rollback|releas\w+|version|upgrad\w+|restart(?:ed|ing)?|failover|flags?")
_CHANGE_WEAK = re.compile(
    r"chang(?:ed|ing|e)|updat(?:ed|ing|e)|appl(?:ied|ying)|enabled|disabled|scal(?:ed|ing)"
    r"|resiz\w+|started|starting|stopped|stopping|shutdown|promoted|replaced|removed")
_RESOURCE = re.compile(r"no space left|out of memory|\boom\b|killed|evicted|expired|disk full"
                       r"|too many|quota|read-only file system|corrupt", re.I)
_WORD = re.compile(r"[A-Z]?[a-z]{3,}|[A-Z]{3,}")
_LOCATION = re.compile(r"\w*:?/{1,2}[^\s\"',]+")  # paths and URLs share words by accident
_PLACEHOLDER = re.compile(r"<[A-Z*]{1,10}>")  # <EMAIL>, <SECRET>: our words, not the log's
_COMMON = frozenset(
    "the and for with from was not has are this that info warn warning error fatal debug level "
    "file line path time timestamp service message msg null true false none".split())


@dataclass
class Suspect:
    pattern: Pattern
    score: int
    seconds_before: float  # negative: first seen just after the spike began
    reasons: list[str]
    wording: Wording | None = None  # set when only this wording of a known pattern is new

    @property
    def template(self) -> str:
        return self.wording.text if self.wording else self.pattern.template

    @property
    def first(self) -> float:
        return self.wording.first if self.wording else self.pattern.first

    @property
    def sample(self) -> Sample:
        return self.wording.sample if self.wording else self.pattern.earliest[0]


@dataclass
class Spike:
    start: int
    end: int
    width: int  # step in which it was found
    onset: float
    onset_step: int  # 0 when the onset is exact, else it lies within this many seconds
    errors: int
    peak: int
    baseline: float  # normal errors per step
    services: list[tuple[str, float, int]] = field(default_factory=list)  # name, onset, errors
    top_errors: list[tuple[Pattern, int]] = field(default_factory=list)
    suspects: list[Suspect] = field(default_factory=list)


@dataclass
class Analysis:
    width: int  # step of the charts
    start: int  # main time range, aligned to chart steps
    end: int
    outside: int  # entries far away from the main range
    totals: Counter
    errors: Counter
    spikes: list[Spike]
    notes: list[str]


class _Scale:
    """Counts in steps of one width, and what is normal at that width."""

    def __init__(self, width: int, totals: Counter, errors: Counter):
        self.width = width
        self.totals, self.errors = rebucket(totals, width), rebucket(errors, width)
        self.baseline = 0.0
        self.mostly_errors = False


def analyse(timeline: Timeline, lookback: float = DEFAULT_LOOKBACK) -> Analysis | None:
    if not timeline.count:
        return None
    first, last, outside = _main_range(timeline)
    usable = [w for w in WIDTHS if w >= timeline.width]
    width = next((w for w in usable if (last - first) / w <= TARGET_BUCKETS), WIDTHS[-1])
    start = int(first // width * width)
    end = int(last // width * width + width)

    def inside(buckets: Counter) -> Counter:
        return Counter({b: n for b, n in buckets.items() if first <= b <= last})

    totals = inside(timeline.totals)
    errors: Counter[int] = Counter()
    for pattern in timeline.patterns.values():
        if pattern.is_error:
            errors.update(pattern.buckets)
    errors = inside(errors)

    result = Analysis(width, start, end, outside, rebucket(totals, width),
                      rebucket(errors, width), [], [])
    if outside:
        result.notes.append(f"{outside} entries lie far outside the main time range and are "
                            "left out of the spike search.")
    if timeline.grouper.overflowed:
        result.notes.append(f"{timeline.grouper.overflowed} entries did not fit the pattern "
                            "limit and are counted as 'other messages'.")

    # The search step depends on the time really covered, so one old file next to today's logs
    # does not blur the outage. Long logs are also searched in finer steps.
    moments = sorted(totals)
    covered = last - first - sum(b - a for a, b in zip(moments, moments[1:]) if b - a > LONG_GAP)
    coarse = next((w for w in usable if covered / w <= TARGET_BUCKETS), WIDTHS[-1])
    fine = [w for w in usable if FINE_FROM <= w <= FINE_TO and w < coarse] if coarse > FINE_TO else []
    scales = [_Scale(w, totals, errors) for w in (*fine, coarse)]
    scales = [scale for scale in scales if len(scale.totals) >= MIN_BUCKETS]
    if not scales:
        result.notes.append("Too little time covered to tell normal from unusual.")
        return result

    ranges: list[tuple[int, int, _Scale]] = []
    for scale in scales:
        found = _find_spikes(scale, MIN_EXCESS if scale.width == coarse else FINE_EXCESS)
        ranges = _merge(ranges, [(*r, scale) for r in found], errors)
    if scales[-1].mostly_errors:
        result.notes.append("Errors are high in most of the log, so its calmest part is used "
                            "as normal.")
    ranges.sort(key=lambda r: -_sum(errors, r[0], r[1]))
    if len(ranges) > MAX_SPIKES:
        result.notes.append(f"{len(ranges)} spikes found, showing the {MAX_SPIKES} largest.")
    words = _Words(timeline)
    for found in sorted(ranges[:MAX_SPIKES], key=lambda r: r[0]):
        result.spikes.append(_describe(timeline, result, errors, words, *found, lookback))
    return result


def _sum(buckets: Counter, start: int, end: int) -> int:
    return sum(n for b, n in buckets.items() if start <= b < end)


def _merge(known, wider, errors):
    """Add spikes found in wider steps. Where both see the same spike, the finer one stays,
    unless it covers only part of a longer problem."""
    result = list(known)
    for start, end, scale in wider:
        overlapping = [r for r in result if r[0] < end and start < r[1]]
        normal = scale.baseline / scale.width
        extra = _sum(errors, start, end) - normal * (end - start)
        explained = sum(_sum(errors, a, b) - normal * (b - a) for a, b, _ in overlapping)
        if overlapping and explained >= 0.6 * extra:
            continue
        result = [r for r in result if r not in overlapping]
        result.append((min([start] + [r[0] for r in overlapping]),
                       max([end] + [r[1] for r in overlapping]), scale))
    return result


def _main_range(timeline: Timeline) -> tuple[int, int, int]:
    """Ignore a few entries that are weeks away: a wrong clock would flatten the chart."""
    buckets = sorted(timeline.totals)
    groups = [[buckets[0]]]
    for bucket in buckets[1:]:
        if bucket - groups[-1][-1] > 7 * 86400:
            groups.append([])
        groups[-1].append(bucket)
    sizes = [sum(timeline.totals[b] for b in g) for g in groups]
    limit = max(sizes) * 0.01
    kept = [g for g, size in zip(groups, sizes) if size >= limit]
    outside = sum(size for size in sizes if size < limit)
    return kept[0][0], kept[-1][-1], outside


def _find_spikes(a: _Scale, min_excess: int) -> list[tuple[int, int]]:
    # Only buckets with any logging count, so gaps between files do not look like calm.
    active = sorted(a.totals)
    counts = sorted(a.errors[b] for b in active)
    base = median(counts)
    lower = counts[len(counts) // 4]
    if base > 3 * lower + MIN_EXCESS:  # the outage covers most of the log
        base = lower
        a.mostly_errors = True
    calm = [b for b in active if a.errors[b] <= max(3 * base, base + MIN_EXCESS)]
    spread = max(1.4826 * median(abs(a.errors[b] - base) for b in calm), math.sqrt(max(base, 1)))
    a.baseline = base
    threshold = max(base + 5 * spread, 3 * base, base + min_excess)
    usual_share = median(a.errors[b] / a.totals[b] for b in calm)

    def is_spike(b):  # more traffic brings more errors; a spike also raises their share
        return a.errors[b] >= threshold and a.errors[b] / a.totals[b] >= 1.5 * usual_share

    edge = base + 2 * spread
    ranges: list[list[int]] = []
    for b in filter(is_spike, active):
        if ranges and b - ranges[-1][1] <= 2 * a.width:
            ranges[-1][1] = b + a.width
            continue
        begin = b
        while a.errors[begin - a.width] > edge:  # include the ramp before the peak
            begin -= a.width
        if ranges and begin <= ranges[-1][1]:
            ranges[-1][1] = b + a.width
        else:
            ranges.append([begin, b + a.width])
    for r in ranges:
        while a.errors[r[1]] > edge:
            r[1] += a.width
    merged: list[tuple[int, int]] = []
    for begin, stop in ranges:
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(stop, merged[-1][1]))
        else:
            merged.append((begin, stop))
    return merged


def _describe(timeline, a: Analysis, errors, words, start, end, scale: _Scale, lookback) -> Spike:
    step = timeline.width
    # A new kind of error marks the start only if it goes on to be part of the spike. Taking an
    # unrelated one would make the real cause look as if it came too late.
    new_errors = sorted((p.first, p.service) for p in timeline.patterns.values()
                        if p.is_error and start - RAMP - step <= p.first < end
                        and _sum(p.buckets, start, end) >= 3)
    # The first trickle of errors may lie just before the step that counts as the spike.
    ramp = start - min(scale.width, RAMP)
    onset, exact = _exact(errors, _onset(errors, ramp, end, scale.baseline / scale.width), step,
                          [t for t, _ in new_errors])
    peak = max(scale.errors[b] for b in range(start, end, scale.width))
    end = _settled(errors, onset, end, scale, step)
    spike = Spike(start, end, scale.width, onset, 0 if exact else step, _sum(errors, start, end),
                  peak, scale.baseline)

    per_service: dict[str, Counter] = {}
    counted = []
    for pattern in timeline.patterns.values():
        if not pattern.is_error:
            continue
        hits = Counter({b: n for b, n in pattern.buckets.items() if ramp <= b < end})
        if hits:
            counted.append((pattern, _sum(hits, start, end)))
            per_service.setdefault(pattern.service, Counter()).update(hits)
    counted.sort(key=lambda item: (-item[1], item[0].first))
    spike.top_errors = [item for item in counted if item[1]][:15]
    for service, hits in per_service.items():
        total = sum(hits.values())
        if total >= max(3, 0.02 * spike.errors):
            began, _ = _exact(hits, _onset(hits, ramp, end, 0), step,
                              [t for t, name in new_errors if name == service])
            spike.services.append((service, began, total))
    spike.services.sort(key=lambda s: s[1])

    note = "A spike starts close to the beginning of the logs: its cause may lie before them."
    if start - a.start < lookback / 3 and note not in a.notes:
        a.notes.append(note)
    spike.suspects = _rank(timeline, spike, words, lookback, max(min(scale.width, FINE_TO), step))
    return spike


def _onset(buckets: Counter, start: int, end: int, usual: float) -> int:
    """Where the errors really take off: the start of the stretch that stands out most (Kadane's
    maximum-sum method). A stray error earlier on does not count, however thin the spike is."""
    hits = sorted(b for b in buckets if start <= b < end)
    if not hits:
        return start
    average = sum(buckets[b] for b in hits) / (end - start)
    allowed = usual + 0.05 * max(0.0, average - usual)  # errors per second that do not stand out
    best, onset, total, begin, before = 0.0, hits[0], 0.0, hits[0], hits[0]
    for b in hits:
        total -= allowed * (b - before)
        if total < 0:
            total, begin = 0.0, b
        total += buckets[b]
        if total > best:
            best, onset = total, begin
        before = b
    return onset


def _settled(errors: Counter, onset: float, end: int, scale: _Scale, step: int) -> int:
    """Where the errors are back to normal. `end` is the edge of a search step, which may be hours
    long, so the last steps are looked at again in the finest counts there are."""
    usual = scale.baseline / scale.width
    average = _sum(errors, int(onset // step * step), end) / max(step, end - onset)
    allowed = usual + 0.05 * max(0.0, average - usual)  # as in _onset
    begin = int(max(onset, end - 2 * scale.width) // step * step)
    best, settled, total = 0.0, begin + step, 0.0
    for b in range(begin, end, step):
        total += errors[b] - allowed * step
        if total > best:
            best, settled = total, b + step
    return min(settled, end)


def _exact(buckets: Counter, bucket: int, step: int, new_errors: list[float]) -> tuple[float, bool]:
    """Prefer the exact time of the first new kind of error, if it came at about that time. One or
    two older kinds of error just before it are the usual noise, not the start."""
    for t in new_errors:
        if bucket - RAMP <= t < bucket + step or (
                bucket + step <= t < bucket + RAMP and _sum(buckets, bucket, int(t // step * step)) <= 2):
            return t, True
    return float(bucket), step <= 1


def _rank(timeline, spike: Spike, words, lookback, grace) -> list[Suspect]:
    """Score every pattern first seen between `lookback` before the spike and its first bucket,
    and every new wording of an older pattern."""
    firsts: dict[str, list[float]] = {}
    for pattern in timeline.patterns.values():
        firsts.setdefault(pattern.service, []).append(pattern.first)
    for times in firsts.values():
        times.sort()
    seen_first: dict[str, float] = {}
    for pattern in timeline.patterns.values():
        key = _said(pattern.template)
        seen_first[key] = min(pattern.first, seen_first.get(key, pattern.first))
    window = spike.onset - lookback
    latest = spike.onset + spike.onset_step + grace

    suspects = []
    for p in timeline.patterns.values():
        if p.is_overflow:
            continue
        # An error that another part of the system has long been logging is not news.
        if p.is_error and seen_first[_said(p.template)] < min(window, p.first):
            continue
        options = []
        if window <= p.first <= latest:
            options.append(_score(p, None, spike, words, firsts[p.service], window, lookback))
        for w in (p.wordings or {}).values():
            if w.first > p.first and window <= w.first <= latest:
                options.append(_score(p, w, spike, words, firsts[p.service], window, lookback))
        if options:  # one line per pattern: its most suspicious form
            suspects.append(max(options, key=lambda s: (s.score, -s.first)))
    suspects.sort(key=lambda s: (-s.score, s.first, s.pattern.id))
    return suspects[:MAX_SUSPECTS]


_EXCEPTION = re.compile(r"\b[\w$]+(?:\.[\w$]+)+(?:Exception|Error)\b")
_COMPONENT = re.compile(r"^[\w$]+: ")


def _said(template: str) -> str:
    """What is said, no matter which class says it."""
    return _COMPONENT.sub("", template, count=1)


def _score(p: Pattern, wording: Wording | None, spike: Spike, words, firsts, window,
           lookback) -> Suspect:
    s = Suspect(p, 0, 0.0, [], wording)
    s.seconds_before = gap = spike.onset - s.first
    reasons = s.reasons

    if gap > 0:
        score = W_CLOSE * math.exp(-gap / (lookback / 1.5))
        reasons.append(f"first seen {duration(gap)} before the errors rose")
    elif -gap < spike.onset_step:  # the order inside one time step is unknown
        score = W_CLOSE * 0.8
        reasons.append(f"first seen within {duration(spike.onset_step)} of the errors rising")
    elif gap == 0 and not p.is_error:
        score = W_CLOSE * 0.8
        reasons.append("first seen at the same moment as the first new error")
    else:
        score = W_CLOSE * 0.4  # more likely a symptom than a cause
        reasons.append(f"first seen {duration(-gap)} after the errors rose" if gap
                       else "the first new error of the spike")

    expected = _usual_new_patterns(firsts, window, lookback)
    if wording:
        # The more wordings the pattern had already, the less one more of them means.
        earlier = sum(1 for w in p.wordings.values() if w.first < min(window, wording.first))
        reasons.append("a known message with new words")
        expected = None if expected is None else expected + max(0, earlier - 1)
    if expected is None:
        score += W_NEW * 0.3
        reasons.append("little earlier history to compare with")
    else:
        score += W_NEW / (1 + expected)
        if expected < 0.5:
            reasons.append(f"{p.service} rarely logs anything new")

    if p.is_error:
        score += W_LEVEL
        reasons.append(f"{p.level} level")
    elif p.level == "WARN":
        score += W_LEVEL * 0.6
        reasons.append("WARN level")

    strength, found = _change_words(s.template)
    if strength:
        score += W_CHANGE * strength
        reasons.append(f"looks like a change or limit ({', '.join(found)})")

    own = words.of(s.template, s.sample) if wording else words.known(p)
    share, shared = words.related(own, [e for e, _ in spike.top_errors if e is not p])
    if share > 0.2:
        score += W_RELATED * share
        reasons.append(f"shares words with the errors ({', '.join(shared)})")

    rank = next((i for i, (name, _, _) in enumerate(spike.services) if name == p.service), None)
    if rank is not None:
        score += W_SERVICE if rank == 0 else W_SERVICE * 0.5
        reasons.append(f"{p.service} was the first service to fail" if rank == 0
                       else f"{p.service} is one of the failing services")
    s.score = round(score)
    return s


def _usual_new_patterns(firsts: list[float], window: float, lookback: float) -> float | None:
    """How many new patterns this service normally shows in a period as long as the lookback."""
    history = window - firsts[0]
    warm_up = min(lookback, history / 4)  # everything is new when a log begins
    if history < 60:
        return None
    seen = bisect_right(firsts, window) - bisect_right(firsts, firsts[0] + warm_up)
    return seen / (history - warm_up) * lookback


def _change_words(template: str) -> tuple[float, list[str]]:
    template = _EXCEPTION.sub(" ", template)  # "deployment" in the name of a class is no deployment
    words = [w.lower() for w in _WORD.findall(template)]
    strong = [w for w in words if _CHANGE.fullmatch(w)]
    if strong:
        return 1.0, list(dict.fromkeys(strong))[:3]
    resource = _RESOURCE.findall(template)
    if resource:
        return 0.7, [w.lower() for w in dict.fromkeys(resource)][:3]
    weak = [w for w in words if _CHANGE_WEAK.fullmatch(w)]
    return (0.5, list(dict.fromkeys(weak))[:3]) if weak else (0.0, [])


class _Words:
    """Which words do two patterns share, weighted by how rare each word is (IDF)."""

    def __init__(self, timeline: Timeline):
        self._words: dict[int, set[str]] = {}
        self._seen_in: Counter[str] = Counter()
        for p in timeline.patterns.values():
            found = self._words[p.id] = self.of(p.template, p.earliest[0] if p.earliest else None)
            self._seen_in.update(found)

    @staticmethod
    def of(template: str, sample: Sample | None) -> set[str]:
        # The sample adds fields the message lacks, such as JSON keys and stack traces.
        text = _PLACEHOLDER.sub(" ", template + " " + (sample.text if sample else ""))
        return {w.lower() for w in _WORD.findall(_LOCATION.sub(" ", text))} - _COMMON

    def known(self, pattern: Pattern) -> set[str]:
        return self._words[pattern.id]

    def related(self, own: set[str], others: list[Pattern]) -> tuple[float, list[str]]:
        theirs: set[str] = set().union(*(self._words[o.id] for o in others)) if others else set()
        size = math.log(len(self._words) + 1)
        weight = {w: math.log((len(self._words) + 1) / self._seen_in[w]) / size
                  for w in own & theirs}
        best = sorted(weight, key=lambda w: (-weight[w], w))
        return min(1.0, sum(weight.values()) / 2), best[:4]


def duration(seconds: float) -> str:
    seconds = int(round(abs(seconds)))
    if seconds < 1:
        return "under 1s"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    if seconds < 86400:
        return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"
    return f"{seconds // 86400}d {seconds % 86400 // 3600}h"
