"""One investigation: loaded logs, filters and the views built from them.

This is the logic behind the interactive mode. It knows nothing about keys or screens:
views are lists of lines, and each line is a list of (style, text) pieces.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from logdetective.finding.analysis import DEFAULT_LOOKBACK, Analysis, Spike, Suspect, analyse, duration
from logdetective.finding.timeline import Pattern, Timeline
from logdetective.finding.trace import find_ids, find_trace, masked_lines
from logdetective.output import hints
from logdetective.finding.evidence import gather
from logdetective.output.for_ai import MAX_SPIKES, for_ai, second_read_note
from logdetective.output.report import (clean, count_errors, file_remarks, html_report, write_output,
                                        zone_note)
from logdetective.reading import events, journal
from logdetective.reading.reader import ERROR_LEVELS, LEVELS, Entry, FileStats, LogReader, find_files
from logdetective.reading.docker import Container, Logs
from logdetective.reading.remote import Files, Machine
from logdetective.reading.timestamps import TimeParser, format_utc
from logdetective.redact import redact

Line = list[tuple[str, str]]
Source = Callable[[LogReader], Iterator[Entry]]

_CLOCK = r"\d{1,2}:\d\d(?::\d\d)?"
_MOMENT = rf"(?:(\d{{4}}-\d\d-\d\d)[ T])?({_CLOCK})"
_RANGE = re.compile(rf"\s*{_MOMENT}\s*(?:-|\u2013|to|\s)\s*{_MOMENT}\s*Z?\s*", re.I)
_DRIVE = re.compile(r"([A-Za-z]):[\\/](.*)", re.S)
_WSL_SHARE = re.compile(r"[\\/]{2}wsl(?:\.localhost|\$)[\\/][^\\/]+(.*)", re.I | re.S)


def plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}" + ("" if count == 1 else "s")


class Stopped(Exception):
    """The user interrupted a scan."""


class Investigation:
    def __init__(self, tz=timezone.utc, lookback: float = DEFAULT_LOOKBACK,
                 hide_secrets: bool = True):
        self.tz, self.lookback, self.hide_secrets = tz, lookback, hide_secrets
        self.on_progress = None  # called with FileStats; may raise Stopped
        self.clear()

    def clear(self) -> None:
        self.files: list[Path] = []
        # Everything that is not a file: pasted text, the journal, piped logs. Each function reads
        # its source again from the start.
        self.sources: list[Source] = []
        self.given: list[str] = []  # the paths as the user wrote them
        self._containers: set[tuple[str, str]] = set()  # machine and name, of all containers read
        self._events = False  # the Windows event log is loaded
        self._remote: set[tuple[str, str]] = set()  # machine and file, of all files read from machines
        self._forget_results()
        self.reset_filters()

    _pasted = 0
    missed: list[str] = []  # machines that the latest trace could not read completely
    on_analysis = None  # called when all is read and the search for causes begins

    def _forget_results(self) -> None:
        self.stats: list[FileStats] = []
        self.timeline = Timeline(self.hide_secrets)
        self.analysis: Analysis | None = None
        self.spike_index = 0

    def reset_filters(self) -> None:
        self.service = ""
        self.level = ""
        self.period: tuple[float, float] | None = None

    # ------------------------------------------------------------ loading

    @property
    def loaded(self) -> bool:
        return self.analysis is not None

    @property
    def spike(self) -> Spike | None:
        spikes = self.analysis.spikes if self.analysis else []
        return spikes[self.spike_index] if spikes else None

    def add_files(self, paths: list[str]) -> list[str]:
        """Read more files into the timeline. Returns messages for the user."""
        return self.add(paths, [])

    def add(self, paths: list[str], sources: list[Source]) -> list[str]:
        files, messages = find_files(paths)
        self.given += paths
        known = {os.path.realpath(f) for f in self.files}
        new = [f for f in files if os.path.realpath(f) not in known]
        if len(new) < len(files):
            messages.append(f"{len(files) - len(new)} already loaded. /reload reads them again.")
        if new or sources:
            self.files += new
            self.sources += sources
            messages += self._load(new, sources)
        hint = hints.access(self.stats, messages, self.arguments())
        return messages + ([hint] if hint else [])

    def add_remote(self, machine: Machine, words: list[str], all_of_them: bool = False) -> list[str]:
        """The same for files, folders and wildcards on another machine. Raises ValueError when none of
        them, or not `all_of_them`, mean something there. Then nothing was loaded."""
        files, missing, messages = machine.find(words)
        if missing and (all_of_them or not files):
            raise ValueError(f"Nothing found on {machine.target} at: {', '.join(missing)}")
        messages += [f"nothing found at: {machine.label}:{path}" for path in missing]
        new = [path for path, real in files if (machine.label, real) not in self._remote]
        if len(new) < len(files):
            messages.append(f"{len(files) - len(new)} already loaded. /reload reads them again.")
        if new:
            source = Files(machine, new).read
            self.sources.append(source)
            before = len(self.stats)
            messages += self._load([], [source])
            # What could not be read at all may be tried again, perhaps as another user.
            unread = {s.path for s in self.stats[before:] if s.failed and not s.lines}
            self._remote |= {(machine.label, real) for path, real in files
                             if f"{machine.label}:{path}" not in unread}
            hint = hints.access_there(self.stats[before:])
            messages += [hint] if hint else []
        return messages

    def pin_paths(self, folder: Path) -> None:
        """The current folder is about to change: paths relative to `folder` become full ones."""
        # Without os.path.normpath: behind a link, "link/../x" is not "x".
        moved = {str(f): str(folder / f) for f in self.files if not f.is_absolute()}
        self.files = [folder / f for f in self.files]
        self.given = [str(folder / os.path.expanduser(p)) for p in self.given]
        for s in self.stats:
            s.path = moved.get(s.path, s.path)
        for p in self.timeline.patterns.values():
            for sample in (*p.samples, *(w.sample for w in (p.wordings or {}).values())):
                sample.path = moved.get(sample.path, sample.path)

    def add_journal(self, period: str, machine: Machine | None = None) -> list[str]:
        if any(s.journal and s.machine == (machine.label if machine else "") for s in self.stats):
            raise ValueError("The journal is loaded already. /new starts over.")
        chosen = journal.period(period, machine)
        messages = self.add([], [lambda reader: reader.read_journal(chosen)])
        hint = hints.access_there(self.stats[-1:])
        return messages + ([hint] if hint else [])

    def add_events(self, period: str) -> list[str]:
        if self._events:
            raise ValueError("The event log is loaded already. /new starts over.")
        before = len(self.stats)
        messages = self.add([], [lambda reader, log=log: reader.read_events(log) for log in events.period(period)])
        failed = [s for s in self.stats[before:] if s.failed]
        self._events = len(failed) < len(self.stats) - before
        return messages + [f"{s.path}: {s.problem}" for s in failed]

    def add_docker(self, chosen: list[Container], start: str, machine: Machine | None = None) -> list[str]:
        place = machine.label if machine else ""
        new = [c for c in chosen if (place, c.name) not in self._containers]
        messages = []
        if len(new) < len(chosen):
            messages.append(f"{len(chosen) - len(new)} already loaded. /reload reads them again.")
        if new:
            before = len(self.stats)
            messages += self.add([], [Logs(tuple(new), start, machine).read])
            unread = {s.path for s in self.stats[before:] if s.failed and not s.entries}
            self._containers |= {(place, c.name) for c in new if Logs((), "", machine).name(c) not in unread}
            messages += [f"{s.path}: {s.problem}" for s in self.stats[before:] if s.failed and not s.lost]
        return messages

    def arguments(self) -> list[str]:
        """The command line that opens the same logs again."""
        period = next((s.path.split("last ")[-1].strip(")") if "last " in s.path else "boot"
                       for s in self.stats if s.journal and not s.machine), "")
        return ["-i", *([f"--journal={period}"] if period else []),
                *(os.path.abspath(os.path.expanduser(p)) for p in self.given)]

    def add_paste(self, text: str) -> list[str]:
        self._pasted += 1
        name = f"pasted-{self._pasted}"
        return self.add([], [lambda reader: reader.read_text(text, name)])

    def reload(self) -> list[str]:
        self._forget_results()
        return self._load(self.files, self.sources)

    def _reader(self) -> LogReader:
        return LogReader(self.tz, self.on_progress)

    @staticmethod
    def _entries(reader: LogReader, files, sources) -> Iterator[Entry]:
        yield from reader.read(files)
        for read in sources:
            yield from read(reader)

    def _load(self, files, sources) -> list[str]:
        reader, messages = self._reader(), []
        try:
            # Entries may arrive in any order, so new files simply join the same timeline.
            for entry in self._entries(reader, files, sources):
                self.timeline.add(entry)
        except (Stopped, KeyboardInterrupt):
            messages.append("Stopped early. The results cover only what was read so far. "
                            "/reload reads everything.")
            if reader.stats:
                reader.stats[-1].problem = "stopped before the end"
        else:
            lost = {s.machine: s.problem for s in reader.stats if s.lost}
            messages += [f"Not everything was read. {name}: {why}. /reload tries again." for name, why in lost.items()]
        finally:  # whatever happened, the numbers must match what is in the timeline
            self.stats += reader.stats
            if self.on_analysis:
                self.on_analysis()
            self.analyse()
        return messages

    def analyse(self, keep_spike: bool = False) -> None:
        before = self.spike if keep_spike else None
        self.analysis = analyse(self.timeline, self.lookback)
        spikes = self.analysis.spikes if self.analysis else []
        self.spike_index = max(range(len(spikes)), key=lambda i: spikes[i].errors, default=0)
        if before:
            self.spike_index = min(range(len(spikes)), default=0,
                                   key=lambda i: abs(spikes[i].start - before.start))

    def trace(self, trace_id: str) -> tuple[list[Entry], int]:
        """Read the logs again for one ID: only counts and samples are kept in memory."""
        reader = self._reader()
        result = find_trace(self._entries(reader, self.files, self.sources), trace_id)
        self._note_missed(reader)
        return result

    def for_ai(self) -> str:
        """Evidence to paste into an AI chat. Reads the logs again for raw lines around each spike."""
        reader = self._reader()
        evidence = gather(self._entries(reader, self.files, self.sources), self.analysis.spikes[:MAX_SPIKES],
                          self.lookback, service_name=self.timeline.service_name)
        self._note_missed(reader)
        return for_ai(self.timeline, self.analysis, self.stats, evidence, second_read_note(self.stats, reader.stats))

    def _note_missed(self, reader: LogReader) -> None:
        """A machine may be out of reach by now. Then "nothing found" would be wrong."""
        before = {s.path for s in self.stats if s.failed}
        self.missed = sorted({s.machine for s in reader.stats if s.machine and s.failed and s.path not in before})

    # ------------------------------------------------------------ filters

    def services(self) -> list[str]:
        return sorted({p.service for p in self.timeline.patterns.values()}, key=str.lower)

    def levels(self) -> list[str]:
        present = {p.level for p in self.timeline.patterns.values()}
        return [lv for lv in LEVELS if lv in present]

    def set_service(self, name: str) -> None:
        services = self.services()
        exact = [s for s in services if s.lower() == name.lower()]
        close = exact or [s for s in services if name.lower() in s.lower()]
        if len(close) != 1:
            raise ValueError(f"No single service matches '{name}'. "
                             f"Services: {', '.join(services[:12])}")
        self.service = close[0]

    def set_level(self, name: str) -> None:
        level = {"WARNING": "WARN", "ERR": "ERROR"}.get(name.upper(), name.upper())
        if level not in LEVELS:
            raise ValueError(f"Unknown level '{name}'. Levels: {', '.join(self.levels())}")
        self.level = level

    def set_period(self, text: str) -> None:
        self.period = self.parse_period(text)

    def parse_period(self, text: str) -> tuple[float, float]:
        spike = re.fullmatch(r"\s*spike\s*(\d*)\s*", text, re.I)
        if spike and self.analysis and self.analysis.spikes:
            index = int(spike[1]) - 1 if spike[1] else self.spike_index
            if not 0 <= index < len(self.analysis.spikes):
                raise ValueError(f"There are only {len(self.analysis.spikes)} spikes.")
            s = self.analysis.spikes[index]
            return float(s.start), float(s.end)
        match = _RANGE.fullmatch(text)
        if not match:
            raise ValueError("Write a time range in UTC, such as 10:10-10:20 "
                             "or 2026-03-10 23:50 to 2026-03-11 00:10.")
        from_day, from_clock, to_day, to_clock = match.groups()
        focus = self.spike.onset if self.spike else self.first
        day = from_day or format_utc(focus)[:10]
        start, end = _moment(day, from_clock), _moment(to_day or day, to_clock)
        if end <= start and not to_day:  # 23:50-00:10 crosses midnight
            end += timedelta(days=1)
        if end <= start:
            raise ValueError("The end of the time range is not after its start.")
        return start.timestamp(), end.timestamp()

    def filter_text(self) -> str:
        parts = [self.service, self.level]
        if self.period:
            parts.append(" to ".join(format_utc(t) for t in self.period))
        return ", ".join(p for p in parts if p)

    def count(self, pattern: Pattern) -> int:
        if not self.period:
            return pattern.count
        start, end = self.period
        width = self.timeline.width
        return sum(n for b, n in pattern.buckets.items() if b + width > start and b < end)

    def patterns(self, errors_only: bool = False, text: str = "") -> list[tuple[Pattern, int]]:
        """Patterns that pass the filters, most frequent first."""
        text = text.lower()
        result = []
        for p in self.timeline.patterns.values():
            if (errors_only and not p.is_error or self.service and p.service != self.service
                    or self.level and p.level != self.level):
                continue
            if text and not (text in p.template.lower() or text in p.service.lower()
                             or any(text in s.text.lower() for s in p.samples)):
                continue
            count = self.count(p)
            if count:
                result.append((p, count))
        result.sort(key=lambda item: (-item[1], item[0].first, item[0].id))
        return result

    # ------------------------------------------------------------ output files

    def write_html(self, path: Path) -> None:
        write_output(path, html_report(self.timeline, self.analysis, self.stats, self.lookback))

    @staticmethod
    def write_text(path: Path, text: str) -> None:
        write_output(path, text)

    # ------------------------------------------------------------ views

    @property
    def first(self) -> float:
        return min(p.first for p in self.timeline.patterns.values())

    @property
    def last(self) -> float:
        return max(p.last for p in self.timeline.patterns.values())

    def overview(self, width: int = 80) -> list[Line]:
        if self.analysis is None:
            return [[("class:bad", "No log entries with a timestamp were found.")],
                    *self.files_view()]
        sources = sum(1 for s in self.stats if s.entries)
        skipped = sum(s.skipped for s in self.stats)
        out: list[Line] = [
            [("class:good", "Read "), ("class:strong", f"{self.timeline.count:,} " + ("entry" if self.timeline.count == 1 else "entries")),
             ("", f" from {plural(sources, 'source')}, "
                  f"{plural(count_errors(self.timeline), 'error')}, "
                  f"{plural(len(self.timeline.patterns), 'message pattern')}")],
            [("class:dim", f"{format_utc(self.first)} to {format_utc(self.last)} UTC")]]
        problems = sum(1 for s in self.stats if s.problem)
        if skipped or problems:
            out.append([("class:dim", f"{plural(skipped, 'line')} skipped"
                         + (f", {plural(problems, 'file')} with problems" if problems else "")
                         + ". /files shows why.")])
        out += [[("class:warn", "Note: "), ("", note)] for note in filter(None, [*self.analysis.notes, zone_note(self.stats).replace("--tz", "/tz")])]
        out.append([])
        if not self.analysis.spikes:
            out.append([("class:strong", "No error spike found.")])
            return out
        out.append([("class:dim", "Errors  "), ("class:bad", self.sparkline(min(60, width - 12)))])
        for i, s in enumerate(self.analysis.spikes):
            current = i == self.spike_index
            out.append([("class:strong" if current else "", f"Spike {i + 1}  "),
                        ("", f"{format_utc(s.onset)} UTC, lasting {duration(s.end - s.onset)}, "),
                        ("class:bad", f"{s.errors:,} errors")])
            if current and s.services:
                names = ", then ".join(clean(name, 40) for name, _, _ in s.services[:6])
                out.append([("class:dim", "         Failing: "), ("", names)])
        return out

    def sparkline(self, cells: int) -> str:
        """Errors over time as one row of bars."""
        a = self.analysis
        cells = max(1, min(cells, (a.end - a.start) // a.width))
        sums = [0] * cells
        for bucket, count in a.errors.items():
            sums[min(cells - 1, (bucket - a.start) * cells // (a.end - a.start))] += count
        top = max(sums) or 1
        bars = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"
        return "".join(bars[-(-n * 7 // top)] if n else bars[0] for n in sums)

    def pattern_view(self, p: Pattern, suspect: Suspect | None = None) -> list[Line]:
        """One pattern with samples. `suspect` tells which ranking it was picked from; by
        default the current spike's, then any other spike's."""
        spikes = self.analysis.spikes
        number = self.spike_index
        if suspect is None:
            order = sorted(range(len(spikes)), key=lambda i: i != self.spike_index)
            number, suspect = next(((i, s) for i in order for s in spikes[i].suspects
                                    if s.pattern is p), (0, None))
        out: list[Line] = [
            [level_piece(p.level), ("class:strong", f" {clean(p.service, 60)}"),
             ("", f"  {p.count:,} times, {format_utc(p.first)} to {format_utc(p.last)} UTC")],
            [("class:code", clean(p.template, 600))]]
        samples = p.samples[:3]
        if suspect and suspect.wording:
            out.append([("class:dim", "New wording: "), ("class:code", clean(suspect.template, 600))])
            samples = [suspect.sample] + [s for s in samples if s.text != suspect.sample.text][:2]
        if suspect:
            which = f" for spike {number + 1}" if len(spikes) > 1 else ""
            out.append([("class:dim", f"Score {suspect.score} of 100{which}: "
                         + clean("; ".join(suspect.reasons)) + ".")])
        for s in samples:
            out += [[], [("class:dim", f"{format_utc(s.ts, True)}  {clean(self._hide(s.path))}:{s.line}")]]
            lines = s.text.split("\n")
            out += [[("class:quote", "  \u2502 "), ("", _indented(line, 1000))] for line in lines[:12]]
            if len(lines) > 12:
                out.append([("class:dim", f"  \u2502 ... {len(lines) - 12} more lines")])
        return out

    def trace_view(self, trace_id: str, found: list[Entry], dropped: int,
                   limit: int = 100) -> list[Line]:
        start = found[0].ts
        services = list(dict.fromkeys(e.service for e in found))
        out: list[Line] = [
            [("class:strong", f"{len(found) + dropped:,} entries"),
             ("", f" mention {clean(trace_id)}, over {found[-1].ts - start:.3f}s")],
            [("class:dim", "Path: "), ("", " > ".join(clean(self._hide(s), 40) for s in services[:12]))], []]
        for e in found[:limit]:
            message, extra = masked_lines(e, self._hide)
            out.append([("class:dim", f"{format_utc(e.ts, True)[11:]}  +{e.ts - start:<8.3f}"),
                        level_piece(e.level), ("class:strong", f" {clean(self._hide(e.service), 40)}  "),
                        ("", clean(message, 400))])
            out += [[("class:quote", "  \u2502 "), ("class:dim", _indented(line, 200))]
                    for line in extra[:6]]
            if len(extra) + e.extra_dropped > 6:
                out.append([("class:dim", f"  \u2502 ... {len(extra) + e.extra_dropped - 6} more lines")])
        if len(found) + dropped > limit:
            out.append([("class:dim", f"... and {len(found) + dropped - limit:,} more entries. "
                         "To see up to 5,000, leave and run: logdetective PATH --trace ID")])
        return out

    def files_view(self) -> list[Line]:
        out: list[Line] = []
        for s in self.stats[:50]:
            remarks = self._hide(file_remarks(s))
            out.append([("class:strong", clean(self._hide(s.path))),
                        ("", f"  {s.lines:,} lines, {s.entries:,} entries, {s.skipped:,} skipped"),
                        ("class:warn", f"  {clean(remarks)}" if remarks else "")])
        if len(self.stats) > 50:
            out.append([("class:dim", f"... and {len(self.stats) - 50} more files")])
        return out or [[("class:dim", "Nothing loaded yet.")]]

    def _hide(self, text: str) -> str:
        return redact(text) if self.hide_secrets else text

    def ids_in(self, patterns: list[Pattern], limit: int = 3) -> list[str]:
        """Request IDs that occur in the samples of these patterns."""
        found: dict[str, None] = {}
        for p in patterns:
            for s in p.samples:
                for trace_id in find_ids(s.text):
                    found.setdefault(trace_id)
                    if len(found) == limit:
                        return list(found)
        return list(found)


def level_piece(level: str) -> tuple[str, str]:
    style = "bad" if level in ERROR_LEVELS else "warn" if level == "WARN" else "dim"
    return f"class:{style}", f"{level:<5}"


def _indented(line: str, limit: int) -> str:
    """Clean a line but keep its indentation, which makes stack traces readable."""
    line = line.expandtabs(4)
    return " " * min(12, len(line) - len(line.lstrip(" "))) + clean(line, limit)


def _moment(day: str, clock: str) -> datetime:
    try:
        parts = [int(p) for p in clock.split(":")]
        return datetime(*map(int, day.split("-")), *parts, tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValueError(f"'{day} {clock}' is not a valid time.") from exc


# ---------------------------------------------------------------- what did the user drop here?

def to_local_path(text: str) -> str:
    """Turn what terminals paste for a dropped file into a path this system can open."""
    if text.lower().startswith("file://"):
        url = urlparse(text)
        text = unquote(url.path)
        if re.match(r"/[A-Za-z]:", text):  # file:///C:/logs
            text = text[1:]
        elif url.netloc and url.netloc.lower() != "localhost":
            text = f"//{url.netloc}{text}"
    if os.name != "nt":  # a Windows path pasted into WSL
        share = _WSL_SHARE.fullmatch(text)
        drive = _DRIVE.fullmatch(text)
        if share:
            return share[1].replace("\\", "/") or "/"
        if drive:
            return f"/mnt/{drive[1].lower()}/" + drive[2].replace("\\", "/")
    return os.path.expanduser(text)


def _exists(path: str) -> bool:
    try:
        if os.path.exists(path):
            return True
        return any(c in path for c in "*?[") and bool(find_files([path])[0])
    except (OSError, ValueError):  # e.g. too long, or a NUL byte
        return False


def split_paths(text: str) -> list[str]:
    """Return the existing files, folders or globs named in the text, or [] if it is not a list
    of paths. Handles quotes, escaped spaces, file:// links, and one path per line."""
    text = text.strip()
    if not text or len(text) > 100_000:
        return []
    whole = to_local_path(text.strip("\"'"))
    if "\n" not in text and _exists(whole):  # also covers unquoted spaces
        return [whole]
    candidates = [[line.strip().strip("\"'") for line in text.splitlines() if line.strip()]]
    # Backslashes escape spaces in Unix terminals but separate folders in Windows paths.
    for posix in (True, False):
        try:
            candidates.append([t.strip("\"'") for t in shlex.split(text, posix=posix)])
        except ValueError:  # unbalanced quotes
            pass
    for tokens in candidates:
        paths = [to_local_path(t) for t in tokens]
        if paths and all(map(_exists, paths)):
            return paths
    return []


def looks_like_path(text: str) -> bool:
    return bool(re.match(r"(?:[/~]|\.{1,2}[/\\]|[A-Za-z]:[\\/]|\\\\|file://)", text.strip("\"' ")))


def looks_like_log(text: str) -> bool:
    """True when a line starts like a log entry."""
    parser = TimeParser()
    for line in text.splitlines()[:50]:
        if line.startswith("{") and line.rstrip().endswith("}") and '"' in line:
            return True
        if parser.find(line):
            return True
    return False
