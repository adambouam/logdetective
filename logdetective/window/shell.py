"""Run the user's own shell commands from the interactive mode (!ls, !cd logs).

Commands get no terminal: they cannot draw over the window, ask for a password or read keys. Only
what the user types is ever run, never pasted text or anything from a log.
"""

from __future__ import annotations

import glob
import io
import os
import select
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

from logdetective.output.report import _CONTROL
from logdetective.reading.grep import GrepLines, is_grep
from logdetective.reading.pipe import program
from logdetective.reading.reader import _GENERIC_STEMS, LogReader, service_from_path
from logdetective.reading.remote import AfterMark, Machine
from logdetective.redact import EMAIL, IP, SECRET, redact

HEAD = 1000  # lines shown at once; of longer output, the last lines follow at the end
TAIL = 1000
MAX_LINE = 2000  # characters shown of one line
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
    survivor: int = 0  # process ID of a command that could not be stopped
    unsure: bool = False  # another machine did not confirm that it was stopped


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


def cd_words(command: str) -> str:
    """What stands after a plain cd."""
    match = _CD.fullmatch(command)
    return (match["folder"] or match["short"] or "").strip()


def cd_target(command: str, before: str) -> str:
    """The folder a plain cd leads to. `before` is where 'cd -' goes."""
    wanted = cd_words(command)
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
    """The complete output of a command, in a nameless temporary file that vanishes with it.
    Raises OSError when there is no room for one."""

    _file = None

    def __init__(self, command: str, machine: Machine | None = None):
        self.command = command
        self.machine = machine.label if machine else ""
        self.folder = machine.folder if machine else here()  # both must stay the same after a later !cd
        self.service = service_of(command, self.folder, not machine)
        self.added = self.forgotten = self.cut = False
        self.size = 0
        self._file = tempfile.TemporaryFile(buffering=0)  # its position is shared with read()

    def write(self, data: bytes) -> None:
        if self.cut:
            return
        try:
            written = self._file.write(data[:KEEP_BYTES - self.size]) or 0
        except OSError:  # the disk is full; the output is still shown
            written = 0
        self.size += written
        self.cut = written < len(data)

    def forget(self) -> None:
        if not self.added and not self.forgotten:
            self.forgotten = True
            self._file.close()

    def __del__(self):
        if self._file:
            self._file.close()

    def lines_of_log(self) -> bool:
        """Does it look like a log, rather than a list that happens to contain a date?"""
        self._file.seek(0)
        sample = self._file.read(65536)
        if len(sample) == 65536:
            sample = sample[:sample.rfind(b"\n") + 1] or sample
        reader = LogReader()
        entries = list(self._entries(reader, io.BufferedReader(io.BytesIO(sample))))
        lines = sum(1 for line in sample.splitlines() if line.strip())
        return len(entries) >= 2 and (entries[0].line == 1 or
                                      (len(entries) + reader.stats[0].attached) * 4 >= lines)

    def read(self, reader):
        """The entries in it. May be called again, for tracing and /reload."""
        self._file.seek(0)
        with open(os.dup(self._file.fileno()), "rb") as again:
            yield from self._entries(reader, again)

    def _entries(self, reader, stream):
        grep = GrepLines(self.folder, not self.machine) if is_grep(self.command) else None
        name = f"{self.machine}: !{self.command}" if self.machine else f"!{self.command}"
        yield from reader.read_stream(stream, name, self.service, grep, machine=self.machine)


# Options without a value. After any other one, the next word is its value: "-n prod".
_SWITCHES = {"-t", "-f", "-F", "-tf", "-ft", "-it", "-r", "-R", "--timestamps", "--follow", "--previous", "--no-pager"}
_READERS = {"cat", "zcat", "tail", "head", "less", "more", "type", "tac", "sort", "uniq", "sed", "awk", "cut"}
_LOG_COMMANDS = {"docker", "podman", "kubectl", "oc", "nerdctl"}


def service_of(command: str, folder: str, here: bool = True) -> str:
    """What a command is about: 'docker logs -t shop' -> shop. Never a secret from its options."""
    hidden = redact(command)
    for mark in (SECRET, EMAIL, IP):
        hidden = hidden.replace(mark, "=")
    parts, words = shlex.shlex(hidden, posix=not WINDOWS, punctuation_chars=True), []
    parts.whitespace_split, parts.commenters = True, ""
    try:
        for word in parts:
            if not word.strip("();<>|&"):  # only the first command, without its redirections
                break
            words.append(word.strip("\"'"))
    except ValueError:  # an open quote
        pass
    while words and (words[0] == "sudo" or re.match(r"\w+=", words[0])):
        words.pop(0)
    if not words:
        return ""
    program = re.split(r"[/\\]", words[0])[-1]
    reads_files = program in _READERS or is_grep(program + " ")
    names, option, unit = [], "", ""
    for word in words[1:]:
        if word.startswith("-") and word != "-":
            unit = word.partition("=")[2] if word.startswith("--unit=") else unit
            option = "" if "=" in word or word in _SWITCHES or reads_files else word
            continue
        if option in ("-u", "--unit") and program == "journalctl":
            unit = word
        if not option and not re.fullmatch(r"\+?\d+", word):
            names.append(word)
        option = ""
    if program == "journalctl":
        names = [unit.removesuffix(".service")] if unit else []
    elif program == "ssh" and len(names) > 1:
        return service_of(" ".join(names[1:]), "/", False)  # its files are not here
    elif program in _LOG_COMMANDS:
        after = names.index("logs") + 1 if "logs" in names else len(names)
        names = names[after:after + 1]
    elif is_grep(program + " "):
        names = names[1:]  # the first one is what it looks for
    if names and re.fullmatch(r"(?:[A-Za-z]:)?[\w.@/\\~+ -]{1,300}", names[-1]):
        name = service_from_path(os.path.join(folder, names[-1]), here)
        if name.lower() not in _GENERIC_STEMS:
            return name
    return program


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
        self._tail.extend(map(_last_state, lines[room:]))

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


def _last_state(raw: bytes) -> bytes:
    """Of a progress bar, only how it ended; of a very long line, only the beginning."""
    return raw.rstrip(b"\r").rsplit(b"\r", 1)[-1][:MAX_LINE * 4]


def _text(raw: bytes) -> str:
    raw = _last_state(raw)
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


_left: dict[int, object] = {}  # what may still run, by process group: the process, or on Windows its job


def _stop(process: subprocess.Popen) -> bool:
    """End the command and everything it started, politely at first. False if it still runs."""
    if WINDOWS:
        job = _left.pop(process.pid, None)
        if job:
            job.end()
        else:
            try:
                subprocess.run([program("taskkill"), "/T", "/F", "/PID", str(process.pid)],
                               stdin=subprocess.DEVNULL, capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
            except (OSError, subprocess.SubprocessError):
                process.kill()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            return False
        return True
    return _stop_group(process)


def _stop_group(process: subprocess.Popen) -> bool:
    group = process.pid
    for sign in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(group, sign)
        except ProcessLookupError:
            break
        except PermissionError:  # it runs as another user, for example through sudo
            return False
        until = time.monotonic() + 0.5
        while time.monotonic() < until:  # time to clean up, also for what the command started
            process.poll()  # until then, one that has ended counts as alive
            if not _is_alive(group):
                break
            time.sleep(0.02)
        else:
            continue
        break
    alive = _is_alive(group)
    if not alive:
        _left.pop(group, None)
    return not alive


def _is_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def stop_all() -> None:
    """Called when logdetective ends: programs left in the background end with it."""
    for group in list(_left):
        if WINDOWS:
            _left.pop(group).end()
        else:
            _stop_group(_left[group])


class _Job:
    """A Windows job object. All that a command starts belongs to it, and Windows ends it together
    with logdetective, whatever way that ends."""

    def __init__(self, process: subprocess.Popen):
        import ctypes
        from ctypes import wintypes

        size, number = ctypes.c_size_t, wintypes.DWORD

        class Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            _fields_ = [("times", ctypes.c_int64 * 2), ("flags", number), ("working_set", size * 2),
                        ("processes", number), ("affinity", size), ("priority", number), ("scheduling", number),
                        ("io", ctypes.c_uint64 * 6), ("memory", size * 4)]

        self._api = api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, number]
        api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        limits = Limits(flags=0x2000)  # KILL_ON_JOB_CLOSE
        self._handle = api.CreateJobObjectW(None, None)
        if not (self._handle and api.SetInformationJobObject(self._handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                and api.AssignProcessToJobObject(self._handle, int(process._handle))):
            error = ctypes.WinError(ctypes.get_last_error())
            if self._handle:
                api.CloseHandle(self._handle)
            raise error

    def end(self) -> None:
        self._api.TerminateJobObject(self._handle, 1)
        self._api.CloseHandle(self._handle)


def _stop_there(process: subprocess.Popen, take_output) -> bool:
    """End a command on another machine: our side closes its input, the other side ends it. False
    when the machine did not confirm that. ssh cannot end before somebody took all its output."""
    try:
        process.stdin.close()
    except OSError:
        pass
    until = time.monotonic() + 4
    while process.poll() is None and time.monotonic() < until:
        take_output()
    if process.poll() is not None:
        return process.returncode != 255  # this is what ssh says when the connection was lost
    process.kill()
    process.wait()
    return False


def run(command: str, width: int, show, progress, stopped, kept: Kept | None = None,
        machine: Machine | None = None) -> Ended:
    """Run a command and hand over its output: `show(lines)` as it comes, `progress(count)` now and
    then. It ends early once `stopped()` is true. `kept` gets a copy of all output."""
    process = machine.command(command, width) if machine else _start(command, width)
    arrived = AfterMark(machine.mark) if machine else None
    if not machine:  # one on another machine ends by itself once we are gone
        try:
            _left[process.pid] = _Job(process) if WINDOWS else process
        except OSError:  # taskkill has to do
            pass
    chunks: queue.Queue[bytes] = queue.Queue(maxsize=32)  # full while we are busy, so it has to wait
    finished, abandoned = threading.Event(), threading.Event()

    def pump() -> None:
        while True:
            try:
                # Whoever survives a stop gets a closed pipe, which ends most programs that write.
                while not WINDOWS and not abandoned.is_set() and not select.select([process.stdout], [], [], 0.2)[0]:
                    pass
                data = b"" if abandoned.is_set() else os.read(process.stdout.fileno(), 65536)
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
    output, ended, quiet, reported, survivor, unsure = _Output(show, kept), False, 0, 0.0, 0, False

    def take_output(wait: float = 0.05) -> bytes | None:
        try:
            data = chunks.get(timeout=wait)
        except queue.Empty:
            return None
        output.feed(arrived.feed(data) if arrived else data)
        return data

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
            data = take_output()
            if data is None:
                # Something in the background may keep the output open after the command has ended.
                quiet = quiet + 1 if process.poll() is not None else 0
                if quiet > 5:
                    break
                continue
            ended = not data
            time.sleep(0.0005)  # whatever it prints, the window gets a turn
        was_stopped = stopped()
    except BaseException:
        was_stopped = True
        raise
    finally:
        try:
            if was_stopped:
                if machine:
                    unsure = not _stop_there(process, take_output)
                else:
                    survivor = 0 if _stop(process) else process.pid
                time.sleep(0.05)
                for _ in range(chunks.qsize()):  # last words, such as the statistics of ping
                    take_output()
                abandoned.set()
        finally:
            finished.set()
            if machine:
                process.stdin.close()
        if not machine and not WINDOWS and process.poll() is not None and not _is_alive(process.pid):
            _left.pop(process.pid, None)
    left_out = output.close()
    return Ended(process.poll() or 0, output.count, left_out, was_stopped, survivor, unsure)
