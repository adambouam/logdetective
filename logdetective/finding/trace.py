"""Follow one request ID across all files."""

from __future__ import annotations

import re
from collections.abc import Iterable

from logdetective.reading.reader import Entry

MAX_ENTRIES = 5000


def masked_lines(entry: Entry, hide) -> tuple[str, list[str]]:
    """The message and its attached lines, masked together: a private key or a "password:"
    with its value on the next line can only be recognised as a whole."""
    message, *extra = hide("\n".join([entry.message, *entry.extra])).split("\n")
    return message, extra


def find_trace(entries: Iterable[Entry], trace_id: str) -> tuple[list[Entry], int]:
    """Return the entries that mention the ID in time order, and how many were left out."""
    # "req-1" must not match "req-12".
    whole = re.compile(r"(?<![A-Za-z0-9])" + re.escape(trace_id) + r"(?![A-Za-z0-9])")
    found: list[Entry] = []
    dropped = 0
    for entry in entries:
        lines = [entry.raw, *entry.extra]
        if any(trace_id in line and whole.search(line) for line in lines):
            if len(found) < MAX_ENTRIES:
                found.append(entry)
            else:
                dropped += 1
    found.sort(key=lambda e: (e.ts, e.path, e.line))
    return found, dropped
