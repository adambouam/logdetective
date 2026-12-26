"""Read the systemd journal, where many Linux machines keep their logs.

The journal's own files are binary. Its command journalctl, which only reads, turns them into JSON.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass

from logdetective.reading.remote import Machine

FIELDS = "MESSAGE,PRIORITY,SYSLOG_IDENTIFIER,SYSLOG_PID,_PID,_SYSTEMD_UNIT,UNIT,_COMM,CONTAINER_NAME"
DEFAULT_PERIOD = "24h"
PERIOD = re.compile(r"(\d+(?:\.\d+)?)\s*(m|min|h|d|w)|boot", re.I)
_SECONDS = {"m": 60, "min": 60, "h": 3600, "d": 86400, "w": 7 * 86400}


@dataclass(frozen=True)
class Journal:
    name: str
    arguments: tuple[str, ...]  # fixed start and end, so reading again gives the same entries
    machine: Machine | None = None  # None is this computer

    @contextmanager
    def open(self, choose_fields: bool = True):
        """Yield (process, function that returns its error messages)."""
        command = ["journalctl", "--output=json", "--all", "--no-pager", *self.arguments]
        if choose_fields:  # about a third of the data; unknown to systemd before 2017
            command.append(f"--output-fields={FIELDS}")
        if self.machine:
            with self.machine.run(f"exec {shlex.join(command)}") as running:
                yield running, running.messages
            return
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=errors, env={**os.environ, "LC_ALL": "C"})
            def messages() -> str:
                errors.seek(0)
                return errors.read(10_000).decode("utf-8", "replace").strip()
            try:
                yield process, messages
            finally:
                process.kill()
                process.stdout.close()
                process.wait()


def available() -> bool:
    return shutil.which("journalctl") is not None


def seconds(match: re.Match) -> float:
    return float(match[1]) * _SECONDS[match[2].lower()]


def period(text: str, machine: Machine | None = None) -> Journal:
    """'30m', '2h', '7d' or 'boot' (since the machine started)."""
    match = PERIOD.fullmatch(text.strip())
    if not match:
        raise ValueError(f"'{text}' is not a period. Use for example 30m, 2h, 7d or boot.")
    now = time.time() + (machine.clock if machine else 0)
    where = f"{machine.label}: " if machine else ""
    until = f"--until=@{int(now) + 1}"
    if not match[1]:
        return Journal(f"{where}system journal (this boot)", ("--boot", until), machine)
    return Journal(f"{where}system journal (last {match[1]}{match[2].lower()})",
                   (f"--since=@{max(0, int(now - seconds(match)))}", until), machine)


def service_of(data: dict) -> str:
    """The unit or program an entry is about, without '.service'."""
    unit = data.get("_SYSTEMD_UNIT")
    program = data.get("SYSLOG_IDENTIFIER") or data.get("_COMM")
    names = [data.get("CONTAINER_NAME"),
             data.get("UNIT") if program == "systemd" else None,  # systemd reports about a unit
             unit if isinstance(unit, str) and unit.endswith(".service")
             and not unit.startswith("user@") else None, program, unit]
    name = next((n for n in names if isinstance(n, str) and n), "journal")
    return name.removesuffix(".service")[:300]


def message_of(data: dict) -> str:
    """The text. Messages with colour codes or odd bytes arrive as a list of byte values."""
    value = data.get("MESSAGE")
    if isinstance(value, list):
        if all(isinstance(b, int) and 0 <= b < 256 for b in value):
            return bytes(value).decode("utf-8", "replace")
        return "\n".join(message_of({"MESSAGE": part}) for part in value)
    return value if isinstance(value, str) else ""
