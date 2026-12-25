"""Run the user's own shell commands from the interactive mode (!ls, !cd logs).

Commands get no terminal: they cannot draw over the window, ask for a password or read keys. Only
what the user types is ever run, never pasted text or anything from a log.
"""

from __future__ import annotations

import glob
import os
import queue
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass

from logdetective.reader import _GENERIC_STEMS, _GREP, service_from_path
from logdetective.report import _CONTROL
from logdetective.session import is_log_line
from logdetective.timestamps import TimeParser

HEAD = 1000  # lines shown at once; of longer output, the last lines follow at the end
TAIL = 1000
MAX_LINE = 5000  # characters shown of one line
MAX_OPEN_LINE = 200_000  # bytes without a line end
KEEP_BYTES = 200_000_000  # of one command's output, in case it is added as logs
WINDOWS = os.name == "nt"

# These draw on the whole screen or wait for keys.
_FULL_SCREEN = {"vi", "vim", "nvim", "nano", "emacs", "top", "htop", "btop", "atop", "watch", "tmux", "screen",
                "mc", "ncdu"}
_CODES = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-9;:?<=>]*[ -/]*[@-~]|\x1b[ -/]*[0-~]")
_CD = re.compile(r"cd(?:\s+(?P<folder>.*)|(?P<short>\.\.|[/\\].*))?", re.S)
_COMPOUND = re.compile(r"[;&|<>`\n]|\$\(")


@dataclass
class Ended:
    code: int
    lines: int
    left_out: int
    stopped: bool


def is_root() -> bool:
    return not WINDOWS and os.geteuid() == 0


def here() -> str:
    """The current folder, or '' when it was deleted."""
    try:
        return os.getcwd()
    except OSError:
        return ""


def full_screen_program(command: str) -> str:
    """The name of the program if it needs a whole terminal of its own."""
    words = command.split()
    while words and (words[0] == "sudo" or re.fullmatch(r"\w+=\S*", words[0])):
        words.pop(0)
    name = os.path.basename(words[0]) if words else ""
    return name if name in _FULL_SCREEN and not (name == "top" and any(w.startswith("-b") for w in words)) else ""


def is_cd(command: str) -> bool:
    """True for a plain cd. One inside a longer command only counts for that command."""
    return bool(_CD.fullmatch(command)) and not _COMPOUND.search(command)


def cd_target(command: str, before: str) -> str:
    """The folder a plain cd leads to. `before` is where 'cd -' goes."""
    match = _CD.fullmatch(command)
    wanted = (match["folder"] or match["short"] or "").strip()
    if WINDOWS:
        wanted = re.sub(r"^/d\s+", "", wanted, flags=re.I).strip('"')
    else:
        try:
            parts = shlex.split(wanted)
        except ValueError:
            raise ValueError("A quotation mark is missing.") from None
        if len(parts) > 1:
            raise ValueError("cd takes one folder. Put quotes around a name with spaces.")
        wanted = parts[0] if parts else ""
    if wanted == "-":
        if not before:
            raise ValueError("There is no earlier folder to go back to.")
        return before
    folder = os.path.expandvars(os.path.expanduser(wanted or "~"))
    if not os.path.exists(folder):
        matches = [m for m in glob.glob(folder) if os.path.isdir(m)]
        if len(matches) == 1:
            return matches[0]
    return folder


class Kept:
    """The complete output of a command, in a nameless temporary file that vanishes with it."""

    def __init__(self, command: str):
        self.command = command
        self.added = self.forgotten = self.cut = False
        self._file = tempfile.TemporaryFile(buffering=0)  # its position is shared with read()
        self._size = 0

    def write(self, data: bytes) -> None:
        if self.cut:
            return
        room = KEEP_BYTES - self._size
        try:
            written = self._file.write(data[:room]) or 0
        except OSError:  # the disk is full; the output is still shown
            written = 0
        self._size += written
        self.cut = written < len(data)

    def forget(self) -> None:
        if not self.added and not self.forgotten:
            self.forgotten = True
            self._file.close()

    def __del__(self):
        self._file.close()

    def lines_of_log(self) -> bool:
        """Does it look like a log, rather than a list that happens to contain a date?"""
        self._file.seek(0)
        text = _CODES.sub("", self._file.read(65536).decode("utf-8", "replace"))
        lines = [line for line in text.splitlines() if line.strip()][:200]
        parser = TimeParser()
        hits = [is_log_line(line, parser) or is_log_line(_GREP.sub("", line, count=1), parser) for line in lines]
        return sum(hits) >= 2 and (hits[0] or sum(hits) * 4 >= len(hits))

    def read(self, reader):
        """The entries in it. May be called again, for tracing and /reload."""
        self._file.seek(0)
        with open(os.dup(self._file.fileno()), "rb") as again:
            yield from reader.read_stream(again, f"!{self.command}", self.service)

    @property
    def service(self) -> str:
        """What the command is about: 'docker logs -t shop' -> shop."""
        words = []
        parts = shlex.shlex(self.command, posix=not WINDOWS, punctuation_chars=True)
        parts.whitespace_split, parts.commenters = True, ""
        try:
            for word in parts:
                if not word.strip("();<>|&"):  # only the first command, without its redirections
                    break
                words.append(word.strip("\"'"))
        except ValueError:  # an open quote
            pass
        names = [w for w in words[1:] if w.strip() and not re.match(r"[-\d+]|\w+=", w)]
        name = service_from_path(names[-1].split()[-1]) if names else ""
        return name if name and name.lower() not in _GENERIC_STEMS | {"*"} else words[0] if words else ""


class _Output:
    """Shows the first lines at once and keeps the last ones, so endless output needs little memory."""

    def __init__(self, show, kept: Kept | None):
        self.show, self.kept = show, kept
        self.count = 0
        self._open = b""
        self._tail: deque[bytes] = deque(maxlen=TAIL)

    def feed(self, data: bytes) -> None:
        if self.kept:
            self.kept.write(data)
        *lines, self._open = (self._open + data).split(b"\n")
        if len(self._open) > MAX_OPEN_LINE:
            lines.append(self._open)
            self._open = b""
        self._add(lines)

    def _add(self, lines: list[bytes]) -> None:
        room = max(0, HEAD - self.count)
        self.count += len(lines)
        if room and lines:
            self.show([_text(line) for line in lines[:room]])
        self._tail.extend(lines[room:])

    def close(self) -> int:
        """Show the rest. Returns how many lines were left out."""
        if self._open:
            self._add([self._open])
            self._open = b""
        left_out = max(0, self.count - HEAD - len(self._tail))
        if left_out:
            self.show([f"... {left_out:,} lines left out ..."])
        self.show([_text(line) for line in self._tail])
        return left_out


def _text(raw: bytes) -> str:
    raw = raw.rstrip(b"\r").rsplit(b"\r", 1)[-1][:MAX_LINE * 4]  # of a progress bar, only its last state
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("oem" if WINDOWS else "utf-8", "replace")
    text = _CONTROL.sub("", _CODES.sub("", text).expandtabs()).rstrip()
    return text[:MAX_LINE] + "..." if len(text) > MAX_LINE else text


def _start(command: str, width: int) -> subprocess.Popen:
    # Without a terminal, a pager would wait for keys that never come.
    env = {**os.environ, "PAGER": "cat", "GIT_PAGER": "cat", "SYSTEMD_PAGER": "cat", "COLUMNS": str(width)}
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, bufsize=0)
    if WINDOWS:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        return subprocess.Popen(command, shell=True, creationflags=flags, **options)
    shell = os.environ.get("SHELL", "")
    if not os.access(shell, os.X_OK):
        shell = "/bin/sh"
    return subprocess.Popen([shell, "-c", command], start_new_session=True, **options)


def _stop(process: subprocess.Popen) -> None:
    """End the command and everything it started, politely at first."""
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], stdin=subprocess.DEVNULL,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        process.wait(5)
        return
    for sign in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sign)
        except ProcessLookupError:
            return
        try:
            process.wait(0.5)
        except subprocess.TimeoutExpired:
            continue
        try:
            os.killpg(process.pid, 0)  # did something it started survive?
        except (ProcessLookupError, PermissionError):
            return


def run(command: str, width: int, show, progress, stopped, kept: Kept | None = None) -> Ended:
    """Run a command and hand over its output: `show(lines)` as it comes, `progress(count)` now and
    then. It ends early once `stopped()` is true. `kept` gets a copy of all output."""
    process = _start(command, width)
    chunks: queue.Queue[bytes] = queue.Queue(maxsize=32)  # full while we are busy, so it has to wait
    finished = threading.Event()

    def pump() -> None:
        while True:
            try:
                data = os.read(process.stdout.fileno(), 65536)
            except (OSError, ValueError):
                data = b""
            # A program left in the background may go on writing. Nobody reads that any more.
            while not finished.is_set():
                try:
                    chunks.put(data, timeout=0.2)
                    break
                except queue.Full:
                    pass
            if not data:
                process.stdout.close()
                return

    threading.Thread(target=pump, daemon=True).start()
    output, ended, quiet, reported = _Output(show, kept), False, 0, 0.0
    try:
        while not stopped():
            if time.monotonic() - reported > 0.1:
                reported = time.monotonic()
                progress(output.count)
            if ended:  # it closed its output, but may still run
                if process.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            try:
                data = chunks.get(timeout=0.05)
            except queue.Empty:
                # Something in the background may keep the output open after the command has ended.
                quiet = quiet + 1 if process.poll() is not None else 0
                if quiet > 5:
                    break
                continue
            output.feed(data)
            ended = not data
            time.sleep(0.0005)  # whatever it prints, the window gets a turn
        was_stopped = stopped()
    except BaseException:
        was_stopped = True
        raise
    finally:
        if was_stopped:
            _stop(process)
            time.sleep(0.05)
            while not chunks.empty():  # last words, such as the statistics of ping
                output.feed(chunks.get())
        finished.set()
    left_out = output.close()
    return Ended(process.poll() or 0, output.count, left_out, was_stopped)
