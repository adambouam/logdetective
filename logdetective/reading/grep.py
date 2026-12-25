"""Log lines found by grep: "app.log:12:2026-03-10 ..." is the file, the line number and the line.

Only the output of a grep command is read this way. In an ordinary log, "user.id:1234567890" is text.
"""

from __future__ import annotations

import os
import re

from logdetective.reading.reader import service_from_path
from logdetective.reading.timestamps import TimeParser

_COMMAND = re.compile(r"(?:^|[\s|;&(/\\])(?:[efz]|bz|xz|rip)?grep\b|(?:^|[\s|;&(/\\])(?:rg|ag|findstr)(?:\.exe)?\s", re.I)
_NUMBER = re.compile(r"\d{1,9}(?=([:-]))")
_LOG_NAME = re.compile(r"[/\\]|\.(?:log|out|err|txt|jsonl?|gz)\b", re.I)
_EPOCH = re.compile(r"\d{9,}")
_GIVE_UP = 500  # lines without a time, after which the output is taken as it is


def is_grep(command: str) -> bool:
    return bool(_COMMAND.search(command))


class GrepLines:
    """Takes off what grep puts in front. It does so for every line or for none, so the first line
    with a time decides. `folder` is where the command ran, and not `here` means on another machine."""

    def __init__(self, folder: str, here: bool = True):
        self.folder, self.here = folder, here
        self._shape: tuple[bool, bool] | None = None  # (names a file, has a line number)
        self._undecided = 0
        self._last = ""
        self._known: dict[str, bool] = {}  # is there such a file?
        self._services: dict[str, str] = {}

    def service(self, path: str) -> str:
        if path and path not in self._services:
            self._services[path] = service_from_path(os.path.join(self.folder, path), self.here)
        return self._services.get(path, "")

    def split(self, line: str) -> tuple[str, str]:
        """The file it names, or '', and the line as it was in the file."""
        if self._shape is None:
            found = self._decide(line)
            if found is None:
                self._undecided += 1
                if self._undecided > _GIVE_UP:
                    self._shape = (False, False)
                return "", line
            self._last, numbered, body = found
            self._shape = (bool(self._last), numbered)
            return self._last, body
        named, numbered = self._shape
        if not named:
            number = _NUMBER.match(line) if numbered else None
            return "", line[number.end() + 1:] if number else line
        at = len(self._last)
        if line.startswith(self._last) and line[at:at + 1] in (":", "-"):
            number = _NUMBER.match(line, at + 1) if numbered else None
            if not numbered or number and number[1] == line[at]:
                return self._last, line[(number.end() if number else at) + 1:]
        fitting = [c for c in _candidates(line) if c[0] and c[1] == numbered]
        found = (next((c for c in fitting if self._exists(c[0])), None)
                 or next((c for c in fitting if self._plausible(c) and _starts_with_time(c[2])), None)
                 or next((c for c in fitting if _LOG_NAME.search(c[0])), None))
        if found is None:
            return "", line
        self._last = found[0]
        return found[0], found[2]

    def _decide(self, line: str):
        if _starts_with_time(line):
            return "", False, line
        candidates = list(_candidates(line))
        timed = [c for c in candidates if _starts_with_time(c[2]) and self._plausible(c)]
        # "ERROR 2026-..." or an access log: the time comes later in the line.
        later = [c for c in sorted(candidates, key=lambda c: not c[1])
                 if (c[1] or self._exists(c[0]) or _LOG_NAME.search(c[0])) and _has_time(c[2])]
        for found in (*(c for c in timed if c[0] and self._exists(c[0])), *timed, *later):
            return found
        return ("", False, line) if _has_time(line) else None

    def _plausible(self, candidate) -> bool:
        path, numbered, body = candidate
        if path and self._exists(path):
            return True
        if _EPOCH.match(body):  # too easily just a number
            return False
        return numbered or "." in path or _LOG_NAME.search(path) is not None

    def _exists(self, path: str) -> bool:
        if path not in self._known:
            self._known[path] = self.here and bool(path) and os.path.isfile(os.path.join(self.folder, path))
        return self._known[path]


def _candidates(line: str):
    """Every way to read the beginning as (file, has a number, rest)."""
    first = re.match(r"\S{0,300}", line)[0]
    number = _NUMBER.match(first)
    if number:
        yield "", True, line[number.end() + 1:]
    places = [m.start() for m in re.finditer(r"[:-]", first) if m.start()]
    for at in places[:12]:
        yield line[:at], False, line[at + 1:]
        number = _NUMBER.match(line, at + 1)
        if number and number[1] == line[at]:  # grep writes the same sign twice
            yield line[:at], True, line[number.end() + 1:]


def _starts_with_time(body: str) -> bool:
    if not body or body[0].isspace():
        return False
    if body[0] == "{":
        return '"' in body
    found = TimeParser().find(body)
    return found is not None and found[1] == 0


def _has_time(body: str) -> bool:
    return TimeParser().find(body) is not None
