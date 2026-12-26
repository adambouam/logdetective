"""Evidence for an AI assistant: Markdown to paste into a chat.

logdetective itself uses no AI. This text gives the assistant the raw material to reason with: counts per
minute, log lines around each spike and one failed request. Our ranking comes last, as a hint. Secrets,
e-mails and IPs are always masked here, because the text is meant to be pasted somewhere else.
"""

from __future__ import annotations

from collections import Counter

from logdetective.finding.analysis import Analysis, Spike, duration
from logdetective.finding.evidence import SpikeEvidence
from logdetective.finding.timeline import Timeline
from logdetective.finding.trace import masked_lines
from logdetective.output.report import _code, _plain, clean, count_errors, file_remarks, zone_note
from logdetective.reading.reader import OUTPUT_MARKER, Entry, FileStats
from logdetective.reading.timestamps import format_utc
from logdetective.redact import redact

MAX_CHARS = 30_000  # about 8,000 tokens: fits any chat, and most terminals' clipboard
MAX_SPIKES = 3
LINE_CHARS = 300
RAW_LIMITS = (30, 15, 8, 4)  # entries per kind; fewer until the text fits

INTRODUCTION = """\
You are helping to find the cause of an outage. Below is evidence from the logs, prepared by logdetective, \
a log tool that uses simple rules and no AI: counts per minute, raw log lines around each error spike, one \
failed request followed through all services, and the messages that were new shortly before each spike.

Values such as <IP>, <EMAIL> and <SECRET> were masked. Times are UTC.

Work from the evidence. logdetective's own ranking is at the end: it is a hint from timing and wording, not \
proof. Please say:
1. what most likely caused the outage, and which lines support it,
2. what else could explain it,
3. what to check next to be sure, and which logs or data are missing."""


def for_ai(timeline: Timeline, analysis: Analysis, stats: list[FileStats],
           evidence: list[SpikeEvidence] | None, note: str = "") -> str:
    """The whole text, at most MAX_CHARS long. `evidence` is None when the logs cannot be read twice."""
    text = ""
    for limit in RAW_LIMITS:
        text = _build(timeline, analysis, stats, evidence, note, limit)
        if len(text) <= MAX_CHARS:
            return text
    return text[:MAX_CHARS - 30].rsplit("\n", 1)[0] + "\n\n(shortened to fit a chat)\n"


def _build(timeline, analysis, stats, evidence, note, limit) -> str:
    first = min(p.first for p in timeline.patterns.values())
    last = max(p.last for p in timeline.patterns.values())
    out = [OUTPUT_MARKER, "# Outage logs for an AI assistant", "", INTRODUCTION, "", "## Overview", "",
           f"- Period: {format_utc(first)} to {format_utc(last)} UTC",
           f"- Entries: {timeline.count:,}, of which {count_errors(timeline):,} errors",
           f"- Services: {', '.join(_code(s, 60) for s in _services(timeline)[:20])}",
           f"- Lines skipped as unreadable: {sum(s.skipped for s in stats):,}",
           f"- Error spikes found: {len(analysis.spikes)}"]
    out += [f"- Note: {_plain(n)}" for n in filter(None, [*analysis.notes, zone_note(stats), note])]
    shown = analysis.spikes[:MAX_SPIKES]
    for number, spike in enumerate(shown, 1):
        found = evidence[number - 1] if evidence and number <= len(evidence) else None
        out += _spike(number, spike, found, limit)
    if len(analysis.spikes) > MAX_SPIKES:
        out += ["", f"{len(analysis.spikes) - MAX_SPIKES} smaller spikes are left out."]
    if not analysis.spikes:
        out += _no_spike(timeline)
    out += ["", "## Files", ""]
    for s in stats[:20]:
        remarks = file_remarks(s)
        out.append(f"- {_code(s.path)}: {s.entries:,} entries" + (f" ({_plain(remarks)})" if remarks else ""))
    if len(stats) > 20:
        out.append(f"- ... and {len(stats) - 20} more files")
    if shown:
        out += _hints(shown)
    return "\n".join(out) + "\n"  # every value above was masked before it was formatted


def _services(timeline: Timeline) -> list[str]:
    counts: Counter = Counter()
    for p in timeline.patterns.values():
        counts[p.service] += p.count
    return [name for name, _ in counts.most_common()]


def _spike(number: int, spike: Spike, found: SpikeEvidence | None, limit: int) -> list[str]:
    out = ["", f"## Spike {number}: errors rose at {format_utc(spike.onset)} UTC", "",
           f"- Lasted: {duration(spike.end - spike.onset)}, until {format_utc(spike.end)[11:]}",
           f"- Errors in the spike: {spike.errors:,}"]
    if spike.services:
        out.append("- Services in the order they began to fail: " + ", ".join(
            f"{_code(name, 60)} at {format_utc(at)[11:]} ({n:,} errors)" for name, at, n in spike.services[:8]))
    if found:
        out += _minutes(found)
    out += ["", "### Most frequent errors in the spike", ""]
    out += [f"- {n:,} x {_code(p.service, 60)} {_code(p.template)}" for p, n in spike.top_errors[:8]]
    out += ["", "### Messages that were new shortly before the spike", ""]
    if not spike.suspects:
        out.append("None: every message before the spike had been logged earlier as well.")
    for s in sorted(spike.suspects[:10], key=lambda s: s.first):
        out += [f"- First at {format_utc(s.first)[11:]}, {s.pattern.level} {_code(s.pattern.service, 60)}, "
                f"{_times(s.pattern.count)} in all: {_code(s.template)}",
                f"  - e.g. {_code(s.sample.text, LINE_CHARS)}"]
    if found is None:
        return out
    warnings = [e for e in found.warnings if e not in found.before]
    out += _lines("The last warnings and errors before the spike", warnings[-limit:],
                  "None in the time looked at before the spike.")
    out += _lines("The last log lines of any level before the spike", found.before[-limit:],
                  "None in the time looked at before the spike.")
    out += _lines("The first log lines of the spike", found.during[:limit], "None.")
    if found.trace_id:
        title = f"One failed request, {_plain(redact(found.trace_id))}, through all files"
        more = f"... and {found.trace_more:,} more lines of this request" if found.trace_more else ""
        out += _lines(title, found.trace[:limit], "No line mentions it.", more)
    return out


def _minutes(found: SpikeEvidence) -> list[str]:
    if not found.minutes:
        return []
    services = Counter()
    for counts in found.minutes.values():
        services.update({k[7:]: v for k, v in counts.items() if k.startswith("errors:")})
    top = [name for name, _ in services.most_common(4)]
    head = ["Minute (UTC)", "Entries", "Errors", *(f"Errors of {_plain(name)}" for name in top)]
    out = ["", "### Counts per minute", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for minute, counts in found.minutes.items():
        cells = [format_utc(minute * 60)[11:16], counts["all"], counts["errors"],
                 *(counts["errors:" + name] for name in top)]
        out.append("| " + " | ".join(f"{c:,}" if isinstance(c, int) else c for c in cells) + " |")
    return out


def _lines(title: str, entries: list[Entry], empty: str, more: str = "") -> list[str]:
    out = ["", f"### {title}", ""]
    if not entries:
        return out + [empty]
    out.append("```text")
    for e in entries:
        message, extra = masked_lines(e, redact)
        out.append(_fenced(f"{format_utc(e.ts, True)[11:]} {e.level:<5} {redact(e.service)}: {message}"))
        out += ["    " + _fenced(line) for line in extra if line.strip()]
        if e.extra_dropped:
            out.append(f"    ... {e.extra_dropped} more lines")
    if more:
        out.append(more)
    return out + ["```"]


def _times(count: int) -> str:
    return "once" if count == 1 else f"{count:,} times"


def _fenced(text: str) -> str:
    """One clean line that cannot close the code block it stands in."""
    return clean(text, LINE_CHARS).replace("```", "'''")


def _no_spike(timeline: Timeline) -> list[str]:
    errors = sorted((p for p in timeline.patterns.values() if p.is_error), key=lambda p: -p.count)
    out = ["", "## No error spike", "", "Errors did not rise clearly at any time. The most frequent errors:", ""]
    if not errors:
        out.append("None: no entry has the level ERROR or FATAL.")
    for p in errors[:15]:
        out.append(f"- {p.count:,} x {_code(p.service, 60)} {_code(p.template)}, "
                   f"from {format_utc(p.first)} to {format_utc(p.last)[11:]}")
        out += [f"  - e.g. {_code(s.text, LINE_CHARS)}" for s in p.samples[:1]]
    return out


def _hints(spikes: list[Spike]) -> list[str]:
    out = ["", "## logdetective's ranking (a hint, not proof)", "",
           "Points for appearing shortly before the errors, mentioning a change or limit, coming from a service "
           "that rarely logs anything new, being a warning or error, sharing rare words with the errors, and "
           "coming from a failing service."]
    for number, spike in enumerate(spikes, 1):
        out += ["", f"Spike {number}:", ""]
        if not spike.suspects:
            out.append("- No suspects.")
        out += [f"{rank}. {s.score}/100 {_code(s.template)}: {_plain('; '.join(s.reasons))}"
                for rank, s in enumerate(spike.suspects[:5], 1)]
    return out
