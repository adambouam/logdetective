"""Read the Windows event log, where Windows, its services and many programs report errors.

The log's own files (.evtx) are binary. Windows' command wevtutil turns them into XML. Only its
query `qe` is run, which only reads.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from logdetective.reading import journal
from logdetective.reading.pipe import WINDOWS, Output, hidden

LOGS = ("System", "Application")  # what every user may read; Security needs an administrator
FILE_START = b"ElfFile\x00"
_ACCESS_DENIED = 5


@dataclass(frozen=True)
class Events:
    name: str
    arguments: tuple[str, ...]  # fixed start and end, so reading again gives the same entries

    @contextmanager
    def open(self, waiting):
        """Yield (text stream, function that waits for the end and returns what went wrong, or '').
        `waiting` is called while nothing arrives, and may raise."""
        # With the messages people know from the Event Viewer, and in UTF-16: otherwise the encoding
        # depends on the language of Windows.
        command = [*_program(), "qe", *self.arguments, "/f:RenderedXml", "/uni:true"]
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                                       bufsize=0, **hidden())

            def problem() -> str:
                code = process.wait()
                errors.seek(0)
                return _explained(code, errors.read(10_000).decode("utf-16", "replace")) if code else ""

            output = io.BufferedReader(Output(process.stdout, waiting), 1 << 16)
            try:
                yield io.TextIOWrapper(output, "utf-16", "replace", newline="\n"), problem
            finally:
                process.kill()
                process.wait()
                output.close()
                process.stdout.close()


def _program() -> list[str]:
    # With its folder: Windows would first look for a program of that name in the current one.
    return [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wevtutil.exe")]


def available() -> bool:
    return WINDOWS and os.path.isfile(*_program())


def period(text: str) -> list[Events]:
    """'30m', '2h', '7d' or 'boot' (since Windows started), for each of the LOGS."""
    match = journal.PERIOD.fullmatch(text.strip())
    if not match:
        raise ValueError(f"'{text}' is not a period. Use for example 30m, 2h, 7d or boot.")
    now = time.time()
    begin = now - (journal.seconds(match) if match[1] else _running_for())
    what = f"last {match[1]}{match[2].lower()}" if match[1] else "since the last start"
    query = f"*[System[TimeCreated[@SystemTime>='{_utc(begin)}' and @SystemTime<='{_utc(now)}']]]"
    return [Events(f"event log {log} ({what})", (log, f"/q:{query}")) for log in LOGS]


def in_file(path: Path) -> Events:
    return Events(str(path), (os.path.abspath(path), "/lf:true"))


def is_log_file(path: Path) -> bool:
    if path.suffix.lower() != ".evtx":
        return False
    with open(path, "rb") as file:
        return file.read(len(FILE_START)) == FILE_START


def _running_for() -> float:
    import ctypes

    ticks = ctypes.WinDLL("kernel32").GetTickCount64
    ticks.restype = ctypes.c_uint64
    return ticks() / 1000


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(max(0, seconds), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _explained(code: int, said: str) -> str:
    if code == _ACCESS_DENIED:
        return "your user may not read it. Start logdetective in a terminal that was opened as administrator"
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    return lines[-1][:300] if lines else f"wevtutil ended with exit code {code}"
