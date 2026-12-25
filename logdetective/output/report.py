"""Write results: terminal summary, HTML report and Markdown case file."""

from __future__ import annotations

import json
import os
import re
import tempfile
from importlib import resources
from pathlib import Path

from logdetective.finding.analysis import Analysis, Spike, duration
from logdetective.finding.timeline import Timeline, rebucket
from logdetective.reading.reader import ERROR_LEVELS, LEVELS, OUTPUT_MARKER, FileStats
from logdetective.reading.timestamps import format_utc
from logdetective.redact import redact

MAX_HTML_PATTERNS = 1000
MAX_CASE_LINES = 199
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


class OutputError(Exception):
    """The output file cannot be written safely."""


def check_output(path: Path) -> None:
    """Refuse to replace anything we did not write, above all a log file."""
    if path.is_dir():
        raise OutputError(f"{path} is a folder")
    if os.path.lexists(path):
        try:
            with open(path, "rb") as f:
                ours = OUTPUT_MARKER.encode() in f.read(200)
        except OSError as exc:
            raise OutputError(f"cannot check existing file {path}: {exc.strerror}") from exc
        if not ours:
            raise OutputError(f"{path} already exists and is not a logdetective report; "
                              "choose another name")
    if not path.absolute().parent.is_dir():
        raise OutputError(f"folder does not exist: {path.absolute().parent}")


def write_output(path: Path, text: str) -> None:
    check_output(path)
    target = Path(os.path.realpath(path))
    # Write next to the target and rename, so a failure never leaves half a report.
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".logdetective-")
    try:
        with open(handle, "w", encoding="utf-8", errors="replace", newline="\n") as f:
            f.write(text)
        umask = os.umask(0)  # mkstemp makes private files; use the user's normal permissions
        os.umask(umask)
        os.chmod(temporary, 0o666 & ~umask)
        os.replace(temporary, target)
    except BaseException:
        os.unlink(temporary)
        raise


def file_remarks(stats: FileStats) -> str:
    parts = [stats.problem] if stats.problem else []
    parts += [f"{n} {reason}" for reason, n in stats.bad.most_common()]
    if stats.unclear_zones:
        parts.append(f"unknown or ambiguous time zone {', '.join(stats.unclear_zones)}, "
                     f"read as {stats.zone}")
    elif stats.assumed_zone:
        parts.append(f"{stats.assumed_zone} times name no zone, read as {stats.zone}")
    if stats.assumed_year:
        parts.append("no year in the log, taken from the file date")
    return "; ".join(parts)


def zone_note(stats: list[FileStats]) -> str:
    """Wrong zones shift whole files against each other, so say what was assumed."""
    notes = []
    undated = [s for s in stats if s.assumed_date and s.entries]
    if undated:
        notes.append(f"{len(undated)} of {len(stats)} files have times without a date, read as the day "
                     "the file was last changed.")
    if any(s.unclear_dates and s.entries for s in stats):
        notes.append("Some dates such as 05/06/2026 can mean May or June. Check the period above.")
    files = [s for s in stats if s.assumed_zone and s.entries]
    if not files:
        return " ".join(notes)
    names = sorted({z for s in files for z in s.unclear_zones})
    notes.append(f"{len(files)} of {len(stats)} files have times without a "
            + (f"clear zone ({', '.join(names)})" if names else "zone")
            + f", read as {files[0].zone}. --tz changes that.")
    return " ".join(notes)


def count_errors(timeline: Timeline) -> int:
    return sum(p.count for p in timeline.patterns.values() if p.is_error)


def width_text(seconds: int) -> str:
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")):
        if seconds % size == 0:
            n = seconds // size
            return unit if n == 1 else f"{n} {unit}s"
    raise AssertionError(seconds)


# ---------------------------------------------------------------- HTML

def html_report(timeline: Timeline, analysis: Analysis, stats: list[FileStats],
                lookback: float) -> str:
    hide = timeline.hide
    patterns = list(timeline.patterns.values())
    suspects = {s.pattern.id for spike in analysis.spikes for s in spike.suspects}
    patterns.sort(key=lambda p: (p.id not in suspects, not p.is_error, -p.count, p.id))
    a = analysis

    def buckets(counter) -> list[list[int]]:
        return [[(b - a.start) // a.width, n] for b, n in sorted(counter.items())
                if a.start <= b < a.end]

    groups = timeline.by_group(a.width)
    errors_by_service: dict[str, tuple[int, int]] = {}
    for (service, level), counter in groups.items():
        bad, total = errors_by_service.get(service, (0, 0))
        n = sum(counter.values())
        errors_by_service[service] = (bad + (n if level in ERROR_LEVELS else 0), total + n)
    services = sorted(errors_by_service, key=lambda s: tuple(-n for n in errors_by_service[s]) + (s,))

    position = {name: i for i, name in enumerate(services)}
    notes = a.notes + list(filter(None, [zone_note(stats)]))

    data = {
        "first": min(p.first for p in patterns), "last": max(p.last for p in patterns),
        "start": a.start, "end": a.end, "width": a.width, "width_text": width_text(a.width),
        "lookback": lookback, "entries": timeline.count, "errors": count_errors(timeline),
        "skipped": sum(s.skipped for s in stats), "pattern_total": len(patterns),
        "notes": notes, "services": services, "levels": list(LEVELS),
        "groups": [[position[s], LEVELS.index(lv), buckets(c)]
                   for (s, lv), c in sorted(groups.items())],
        "patterns": [{
            "id": p.id, "service": p.service, "level": p.level, "template": p.template,
            "count": p.count, "first": p.first, "last": p.last,
            "buckets": buckets(rebucket(p.buckets, a.width)),
            "samples": [{"ts": s.ts, "path": hide(s.path), "line": s.line, "text": s.text}
                        for s in p.samples],
        } for p in patterns[:MAX_HTML_PATTERNS]],
        "spikes": [{
            "start": s.start, "end": s.end, "step": s.width,
            "step_text": width_text(s.width), "onset": s.onset, "errors": s.errors, "peak": s.peak,
            "baseline": s.baseline,
            "services": [{"name": n, "onset": t, "errors": c} for n, t, c in s.services],
            "suspects": [{"pattern": x.pattern.id, "score": x.score, "reasons": x.reasons,
                          "template": x.template, "first": x.first,
                          "sample": {"ts": x.sample.ts, "path": hide(x.sample.path),
                                     "line": x.sample.line, "text": x.sample.text}
                          if x.wording else None}
                         for x in s.suspects],
        } for s in a.spikes],
        "files": [{"path": hide(s.path), "lines": s.lines, "entries": s.entries,
                   "skipped": s.skipped, "remarks": hide(file_remarks(s))} for s in stats],
    }
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    # Inside <script> only these characters could end the element or start a comment.
    text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    template = resources.files("logdetective.output").joinpath("template.html").read_text("utf-8")
    return template.replace("/*DATA*/", text)


# ---------------------------------------------------------------- terminal

def clean(text: str, limit: int = 0) -> str:
    """Make log text safe for a terminal: no escape codes, one line."""
    text = " ".join(_CONTROL.sub("", text).split())
    return text[:limit - 3] + "..." if limit and len(text) > limit else text


def terminal_summary(timeline: Timeline, analysis: Analysis, stats: list[FileStats],
                     width: int = 100) -> str:
    skipped = sum(s.skipped for s in stats)
    first = min(p.first for p in timeline.patterns.values())
    last = max(p.last for p in timeline.patterns.values())
    out = [f"Read {timeline.count:,} entries from {sum(1 for s in stats if s.entries)} files, "
           f"{format_utc(first)} to {format_utc(last)} UTC",
           f"{count_errors(timeline):,} errors, {len(timeline.patterns):,} message patterns, "
           f"{skipped:,} lines skipped"]
    remarks = [(timeline.hide(s.path), file_remarks(s)) for s in stats if s.skipped or s.problem]
    out += [f"  {clean(path)}: {clean(text)}" for path, text in remarks[:5]]
    if len(remarks) > 5:
        out.append(f"  ... and {len(remarks) - 5} more files with remarks")
    out += [f"Note: {note}" for note in filter(None, [*analysis.notes, zone_note(stats)])]
    if not analysis.spikes:
        out += ["", "No error spike found."]
    for number, spike in enumerate(analysis.spikes, 1):
        out += ["", f"Spike {number}: {format_utc(spike.onset)} UTC, "
                f"lasting {duration(spike.end - spike.onset)}, {spike.errors:,} errors"]
        if spike.services:
            out.append("  Failing: " + ", then ".join(clean(s[0], 40) for s in spike.services[:6]))
        if not spike.suspects:
            out.append("  No new message pattern appeared shortly before it.")
        for rank, s in enumerate(spike.suspects[:3], 1):
            head = f"  {rank}. [{s.score}] {s.pattern.level} {clean(s.pattern.service, 40)}: "
            out.append(head + clean(s.template, max(40, width - len(head))))
            if "<" in s.template:  # the real values often say it all
                out.append(f"     e.g. {clean(s.sample.text.splitlines()[0], max(200, width))}")
            out.append(f"     {clean('; '.join(s.reasons[:3]))}")
    return "\n".join(out)


# ---------------------------------------------------------------- Markdown case file

def _plain(text: str) -> str:
    """Log-derived words outside a code span, unable to form links, images or HTML."""
    return re.sub(r"([\\`*_\[\]<>!#|])", r"\\\1", redact(clean(text)))


def _code(text: str, limit: int = 300) -> str:
    text = redact(clean(text.removesuffix(" ..."))).replace("`", "'")
    return "`" + (text[:limit - 3] + "..." if len(text) > limit else text) + "`"


def case_file(timeline: Timeline, analysis: Analysis, stats: list[FileStats]) -> str:
    """A short summary to share. Secrets, e-mails and IPs are always masked here."""
    first = min(p.first for p in timeline.patterns.values())
    last = max(p.last for p in timeline.patterns.values())
    out = [OUTPUT_MARKER, "# Outage case file", "",
           f"- Period: {format_utc(first)} to {format_utc(last)} UTC",
           f"- Entries: {timeline.count:,}, of which {count_errors(timeline):,} errors",
           f"- Lines skipped: {sum(s.skipped for s in stats):,}",
           f"- Error spikes: {len(analysis.spikes)}"]
    out += [f"- Note: {note}" for note in filter(None, [*analysis.notes, zone_note(stats)])]
    # Fewer details per spike when there are many, to stay within the line limit.
    detail = 5 if len(analysis.spikes) <= 2 else 3
    for number, spike in enumerate(analysis.spikes, 1):
        out += _case_spike(number, spike, detail)
    if not analysis.spikes:
        out += ["", "No error spike was found. Most frequent errors:", ""]
        errors = sorted((p for p in timeline.patterns.values() if p.is_error),
                        key=lambda p: -p.count)
        out += [f"- {p.count:,} x {_code(p.service, 60)} {_code(p.template)}" for p in errors[:10]]
    out += ["", "## Files", ""]
    for s in stats[:20]:
        remarks = file_remarks(s)
        out.append(f"- {_code(s.path)}: {s.entries:,} entries" + (f" ({_plain(remarks)})" if remarks else ""))
    if len(stats) > 20:
        out.append(f"- ... and {len(stats) - 20} more files")
    out += ["", "Suspects are ranked by timing and wording. They are leads to check, not proof."]
    if len(out) > MAX_CASE_LINES:
        out = out[:MAX_CASE_LINES - 1] + ["(shortened)"]
    return "\n".join(out) + "\n"  # every value above was masked before it was formatted


def _case_spike(number: int, spike: Spike, detail: int) -> list[str]:
    out = ["", f"## Spike {number}: {format_utc(spike.onset)} UTC", "",
           f"- Duration: {duration(spike.end - spike.onset)}",
           f"- Errors: {spike.errors:,}"]
    if spike.services:
        out.append("- Order of failure: " + ", ".join(
            f"{_code(name, 60)} at {format_utc(at)[11:]} ({n:,} errors)"
            for name, at, n in spike.services[:8]))
    out += ["", "### Suspects", ""]
    if not spike.suspects:
        out.append("No new message pattern appeared shortly before this spike.")
    for rank, s in enumerate(spike.suspects[:detail], 1):
        p = s.pattern
        out += [f"{rank}. **{s.score}/100** {p.level} {_code(p.service, 60)} at {format_utc(s.first)}",
                f"   - Pattern: {_code(s.template)}",
                f"   - Why: {_plain('; '.join(s.reasons))}",
                f"   - Sample: {_code(s.sample.text, 400)}",
                f"   - Source: {_code(s.sample.path)} line {s.sample.line}"]
    out += ["", "### Most frequent errors", ""]
    out += [f"- {n:,} x {_code(p.service, 60)} {_code(p.template)}"
            for p, n in spike.top_errors[:detail]]
    return out
