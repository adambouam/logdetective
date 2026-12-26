"""Read what Docker containers write to their output, here or on another machine.

Only `docker ps` and `docker logs` are run. Both only read.
"""

from __future__ import annotations

import io
import json
import os
import re
import select
import shlex
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from logdetective.reading import journal
from logdetective.reading.remote import Machine

WINDOWS = os.name == "nt"
PATIENCE = 20  # seconds for the list of containers
MAX_CONTAINERS = 1000
TAIL = 2000  # bytes at the end of the output, where docker says what went wrong
_MISSING = (FileNotFoundError, PermissionError)  # the second when it finds only a folder of that name
_NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,250}", re.A)
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT")
# As JSON, because the labels are free text from whoever made the image.
_FORMAT = ('[{{json .Names}},{{json .Status}},{{json (.Label "com.docker.compose.project")}},'
           '{{json (.Label "com.docker.compose.service")}}]')


@dataclass(frozen=True)
class Container:
    name: str
    status: str = ""  # such as "Up 5 minutes" or "Exited (1) 2 hours ago"
    project: str = ""  # of Docker Compose
    service: str = ""

    @property
    def running(self) -> bool:
        return self.status.startswith("Up")


def containers(machine: Machine | None = None) -> list[Container]:
    """All of them, also stopped ones: what has crashed is worth reading. Raises ValueError with
    a text for the user."""
    command = ["docker", "ps", "--all", "--no-trunc", "--format", _FORMAT]
    try:
        if machine:
            with machine.run(f"exec {shlex.join(command)}") as running:
                output = running.stdout.read(1 << 24)
                code, said = running.wait(), running.messages()
        else:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=PATIENCE, **_hidden())
            output, code, said = done.stdout, done.returncode, done.stderr.decode("utf-8", "replace")
    except _MISSING:
        code, said = 127, ""
    except subprocess.TimeoutExpired:
        raise ValueError(f"Docker did not answer within {PATIENCE} seconds.") from None
    if code != 0:
        raise ValueError(_explained(code, said, machine))
    found = []
    for line in output.decode("utf-8", "replace").splitlines()[:MAX_CONTAINERS]:
        try:
            names, status, project, service = map(str, json.loads(line))
        except ValueError:
            continue
        name = next((n for n in names.split(",") if _NAME.fullmatch(n)), "")  # not the names of links: a/b
        if name:
            found.append(Container(name, status, *(v if _NAME.fullmatch(v) else "" for v in (project, service))))
    return sorted(found, key=lambda c: (not c.running, c.project, c.name))


def named(word: str, among: list[Container]) -> list[Container]:
    """The containers a word means: one by its name, a whole project, or a service of one."""
    return next(filter(None, ([c for c in among if word == c.name], [c for c in among if word == c.project],
                              [c for c in among if word == c.service])), [])


def since(period: str, machine: Machine | None = None) -> str:
    """'2h' or 'all' as docker wants it: the start stays the same when the logs are read again."""
    if period == "all":
        return ""
    match = journal.PERIOD.fullmatch(period)
    if not match or not match[1]:
        raise ValueError(f"'{period}' is not a period. Use for example 30m, 2h, 7d or all.")
    return str(max(0, int(time.time() + (machine.clock if machine else 0) - journal.seconds(match))))


@dataclass(frozen=True)
class Logs:
    """The logs of some containers as a source of entries. Reading again also gets newer lines."""

    containers: tuple[Container, ...]
    start: str = ""  # seconds since 1970, or everything
    machine: Machine | None = None

    def name(self, container: Container) -> str:
        return f"{self.machine.label}: docker {container.name}" if self.machine else f"docker {container.name}"

    def read(self, reader) -> Iterator:
        for container in self.containers:
            yield from self._read(reader, container)

    def _read(self, reader, container: Container) -> Iterator:
        label = self.machine.label if self.machine else ""
        command = ["docker", "logs", "--timestamps", *([f"--since={self.start}"] if self.start else []), container.name]
        code, tail = 0, b""
        before = len(reader.stats)
        try:
            with self._open(command) as (pipe, wait):
                output = _Output(pipe, None if self.machine else reader.progress)
                yield from reader.read_stream(io.BufferedReader(output, 1 << 16), self.name(container),
                                              container.service or container.name, machine=label)
                if output.ended:  # it is not read to the end when it is no text
                    code, tail = wait(), output.tail
        except _MISSING:
            code = 127
        except OSError:
            code = None
        if code == 0:
            return
        reader.progress()  # raises when it was the user who ended it
        if len(reader.stats) == before:
            reader.unread(self.name(container), "", label)
        stats, said = reader.stats[-1], tail.decode("utf-8", "replace")
        stats.failed, stats.lost = True, code is None
        stats.problem = f"cannot read: {_explained(code, said, self.machine)}"

    @contextmanager
    def _open(self, command: list[str]):
        """Yield (output with the errors in it, function that waits for the exit code)."""
        if self.machine:
            with self.machine.run(f"exec {shlex.join(command)} 2>&1") as running:
                yield running.stdout, running.wait
            return
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, bufsize=0, **_hidden())
        try:
            yield process.stdout, process.wait
        finally:
            process.kill()
            process.stdout.close()
            process.wait()


class _Output(io.RawIOBase):
    """Remembers the end of what docker prints. While docker looks for the start in a large log, it
    prints nothing for a while, so `waiting` is called, which raises when the user wants to stop."""

    def __init__(self, pipe, waiting=None):
        self._pipe, self._waiting, self.tail, self.ended = pipe, waiting, b"", False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        while self._waiting and not WINDOWS and not select.select([self._pipe], [], [], 0.2)[0]:
            self._waiting()
        count = self._pipe.readinto(buffer)
        self.ended = not count
        self.tail = (self.tail + bytes(buffer[max(0, count - TAIL):count]))[-TAIL:]
        return count


def _hidden() -> dict:
    """No window of its own on Windows, and Ctrl+C stays ours."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {"start_new_session": True}


def _explained(code: int | None, said: str, machine: Machine | None) -> str:
    where = machine.label if machine else "this computer"
    if code == 127:
        return f"There is no docker program on {where}."
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    if code is None:
        return f"the connection to {where} was lost"
    if not lines or _STAMP.match(lines[-1]):  # the last line is one of the container
        return f"docker ended with exit code {code}"
    if "permission denied" in lines[-1].lower():
        return (f"Your user may not use Docker on {where}. " + (
            "Connect as a user who may." if machine else
            "Start logdetective with sudo, or join the group docker, whose members can do everything on it."))
    return lines[-1][:300]
