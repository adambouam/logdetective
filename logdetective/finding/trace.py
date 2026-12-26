"""Follow one request ID across all files."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from logdetective.reading.reader import Entry

MAX_ENTRIES = 5000

_ID_FIELD = re.compile(
    r"(?:request|trace|correlation|transaction|session|span|req|order)[_-]?id[\"']?\s*[=:]\s*"
    r"[\"']?([\w.:-]{4,80})", re.I)
_UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I)
_ID_WORD = re.compile(r"(?<![\w./-])(?:req|trace|tx|txn|corr|id)[-_:][\w-]{4,80}", re.I)


def masked_lines(entry: Entry, hide) -> tuple[str, list[str]]:
    """The message and its attached lines, masked together: a private key or a "password:"
    with its value on the next line can only be recognised as a whole."""
    message = hide("\n".join([entry.message, *entry.extra])).split("\n")[0]
    # After the raw line: the message may have lost the ":" of a "password:" whose value is on the next line.
    extra = hide("\n".join([entry.raw, *entry.extra])).split("\n")[1:]
    return message, extra


def mentions(trace_id: str) -> Callable[[Entry], bool]:
    """A test whether an entry mentions the whole ID: "req-1" must not match "req-12"."""
    whole = re.compile(r"(?<![A-Za-z0-9])" + re.escape(trace_id) + r"(?![A-Za-z0-9])")
    return lambda entry: any(trace_id in line and whole.search(line) for line in [entry.raw, *entry.extra])


def find_trace(entries: Iterable[Entry], trace_id: str) -> tuple[list[Entry], int]:
    """Return the entries that mention the ID in time order, and how many were left out."""
    matches = mentions(trace_id)
    found: list[Entry] = []
    dropped = 0
    for entry in entries:
        if matches(entry):
            if len(found) < MAX_ENTRIES:
                found.append(entry)
            else:
                dropped += 1
    found.sort(key=lambda e: (e.ts, e.path, e.line))
    return found, dropped


def find_ids(text: str) -> list[str]:
    ids = _ID_FIELD.findall(text) + _ID_WORD.findall(text) + _UUID.findall(text)
    return list(dict.fromkeys(i.strip(".:-_") for i in ids if any(map(str.isdigit, i))))
