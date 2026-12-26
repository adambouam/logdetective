"""Work on another machine through the user's own ssh program. Nothing is installed or written there,
except for one line with the user's key, when they click "Set up a key".

Every script goes to a plain `sh` on the machine through its input, so no login shell and no Windows
command line can change its quoting. The input then stays open: when it closes, for whatever reason,
the script ends what it started. Ending ssh alone would leave a command running over there.
"""

from __future__ import annotations

import glob
import io
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from logdetective.reading.pipe import hidden, program

WINDOWS = os.name == "nt"
# With ConnectTimeout, the ssh of Windows takes a refused connection for a good one. So it never tried the second
# address of localhost, where a container is reached. Without it, Windows gives up after 21 seconds.
OPTIONS = (*(() if WINDOWS else ("ConnectTimeout=10",)), "ServerAliveInterval=5", "ServerAliveCountMax=3",
           "LogLevel=ERROR", "ControlPersist=no", "RequestTTY=no", "RemoteCommand=none", "ClearAllForwardings=yes")
BATCH_FILES, BATCH_BYTES = 500, 40_000  # for one tar: all names have to fit into a pipe of 64 KB
MAX_GREETING = 1 << 20  # bytes that a login may print before our script starts
MAX_MESSAGES = 200_000
MAX_CONFIGS, MAX_CONFIG = 100, 1 << 20  # files of the ssh configuration, and characters of each
_CHANGED = "HOST IDENTIFICATION HAS CHANGED"
MAX_HEADER = 1 << 20  # bytes of one header of tar, such as a very long name
_TARGET = re.compile(r"(?!-)[\w.%:@/\[\]-]{1,300}", re.A)
# A port behind the name, but not the end of an IPv6 address without brackets such as fe80::1.
_WITH_PORT = re.compile(r"(?P<user>[^@/]*@)?(?P<host>[^:@/\[\]]+|\[[^\[\]]+\]):(?P<port>\d+)")
_WILDCARD = re.compile(r"([*?]|\[[\w!^.-]+\])", re.A)

# Files that never hold readable log lines are not even sent: some are huge.
_USELESS = ((re.compile(r"\.journal~?$"), "systemd journal file, read the journal with /journal"),
            (re.compile(r"(?:^|/)(?:lastlog|faillog|[wb]tmp)(?:[-.]\d+)*$"), "binary file, skipped"),
            (re.compile(r"\.(?:xz|bz2|zst|zip|7z)$"), "this compression is not supported, unpack it first"))

_WRAPPER = r"""{
exec 3<&0
printf '\n%s\n' MARK
$(command -v setsid || echo env) sh -c BODY </dev/null 3<&- &
child=$!
(cat <&3; kill -TERM -$child || kill -TERM $child; sleep 2; kill -KILL -$child || kill -KILL $child) >/dev/null 2>&1 &
watcher=$!
wait $child 2>/dev/null
code=$?
kill $watcher 2>/dev/null
if kill -0 -$child 2>/dev/null; then
    sleep 1; kill -TERM -$child 2>/dev/null; sleep 0.2 || sleep 1
    if kill -0 -$child 2>/dev/null; then sleep 1; kill -KILL -$child 2>/dev/null; fi
fi 2>/dev/null
END
exit $code
}
"""
_HELLO = r"""{
printf '\n%s\n' MARK
pwd
printf '%s\n' "$HOME" "$(id -u)" "$(date +%s)" "$(command -v journalctl)"
exec cat
}
"""
# Adds a line to the keys that may log in, unless it is there. The last line may lack its end.
_ADD_KEY = r"""
umask 077
cd && mkdir -p .ssh || exit 1
file=.ssh/authorized_keys
if ! grep -qF KEY "$file" 2>/dev/null; then
    if [ -s "$file" ] && [ -n "$(tail -c 1 "$file")" ]; then echo >> "$file" || exit 1; fi
    printf '%s\n' LINE >> "$file" || exit 1
fi
if command -v restorecon; then restorecon -F .ssh "$file"; fi >/dev/null 2>&1
exit 0
"""
_PUBLIC_KEY = re.compile(r"((?:ssh|ecdsa)-[\w@.-]{1,60} [A-Za-z0-9+/=]{40,20000})(?: [ -~]*)?", re.A)
# Tells for each path what it is: m = missing, f = a file, l and r = a link to a file and its real path.
# Folders are written without links and "..", so that each file has one name only.
_FIND = r"""
folder= shown=
look() {
    for p; do
        if [ -d "$p" ]; then
            p=$(cd -- "$p" 2>/dev/null && pwd -P || printf %s "$p")
            find "$p" ! -type d -exec sh -c 'for f; do
                if [ ! -L "$f" ]; then printf "f%s\0" "$f"
                elif [ ! -d "$f" ]; then printf "l%s\0r%s\0" "$f" "$(readlink -f "$f")"
                fi
            done' sh {} +
            continue
        elif [ ! -e "$p" ] && [ ! -L "$p" ]; then printf 'm%s\0' "$p"; continue
        fi
        case $p in */*) ;; *) p=./$p ;; esac
        if [ "$folder" != "${p%/*}/" ]; then
            folder=${p%/*}/
            shown=$(cd -- "$folder" && pwd -P)
        fi
        name=${shown%/}/${p##*/}
        if [ -L "$p" ]; then printf 'l%s\0r%s\0' "$name" "$(readlink -f "$name")"
        else printf 'f%s\0' "$name"
        fi
    done
}
"""


class RemoteError(ConnectionError):
    """The machine cannot be reached or did not do what was asked. The text is for the user."""


class LoginNeeded(RemoteError):
    """It can be reached, but ssh has a question: is this the right machine, or what is the password?"""

    can_ask = False  # does one answer do for everything that follows?
    unknown = False  # nobody has confirmed yet that this is the right machine
    takes_password = False


class Machine:
    """Another computer. `folder` is the current folder there."""

    def __init__(self, target: str):
        if not _TARGET.fullmatch(target):
            raise ValueError(f"'{target}' is not a machine. Write for example /remote me@my-vm")
        self.target = target
        self._address = f"ssh://{target}" if _WITH_PORT.fullmatch(target) else target  # as ssh wants a port
        self.label = target.removeprefix("ssh://").rpartition("@")[2]  # in front of its files
        self.folder = self.home = self.previous = ""
        self.root = self.root_allowed = self.has_journal = False
        self.clock = 0.0  # seconds its clock is ahead of ours
        self.stopped = lambda: False  # asked again and again: does the user want to stop?
        self.on_lost = lambda: None
        self.ask = None  # returns a context in which ssh has the terminal for itself
        self._asks = False  # its login did need the user
        self.mark = f"logdetective-{secrets.token_hex(8)}"
        self._link: Running | None = None
        self._sockets = ""

    # ------------------------------------------------------------ the connection

    @property
    def connected(self) -> bool:
        return self._link is not None and self._link.process.poll() is None

    def connect(self) -> None:
        """Log in, and stay logged in. On Linux everything else then shares this connection, so there
        ssh may ask for a password once. On Windows it would ask again for every command."""
        try:
            return self._log_in()
        except LoginNeeded as problem:
            if not self.ask or not problem.can_ask:
                raise
        with self.ask():
            self._log_in(asking=True)
        self._asks = True

    def _log_in(self, asking: bool = False) -> None:
        self.close()
        if not WINDOWS:  # the ssh of Windows cannot share one
            folder = tempfile.mkdtemp(prefix="logdetective-")
            if len(folder) < 80:  # the system allows about 100 characters
                self._sockets = folder
            else:
                os.rmdir(folder)
        try:
            link = Running(self, _HELLO.replace("MARK", self.mark), ("ControlMaster=yes",) if self._sockets else (),
                           asking)
            self._link = link  # from here on, close() ends it
            answers = [link.stdout.readline(65536).decode("utf-8", "surrogateescape").rstrip("\n") for _ in range(5)]
            folder, self.home, user, clock, journalctl = answers
            if not folder.startswith("/") or not clock.isdigit():
                raise RemoteError(f"{self.target} gave no usable answer. It has to be a Linux machine.")
        except BaseException as problem:
            if isinstance(problem, LoginNeeded):
                problem.can_ask = bool(self._sockets)
            self.close()
            raise
        self.folder = self.folder or folder  # stays the same when connecting again
        self.root, self.has_journal = user == "0", bool(journalctl)
        ahead = float(clock) - time.time()
        self.clock = ahead if abs(ahead) > 5 else 0.0  # it told us whole seconds only
        link.watched.set()
        threading.Thread(target=self._wait_for_end, args=(link,), daemon=True).start()

    def _wait_for_end(self, link: Running) -> None:
        try:
            while link.stdout.read(4096):
                pass
            link.process.wait()
        except (OSError, ValueError):  # closed by us
            pass
        if self._link is link:
            self.on_lost()

    def close(self) -> None:
        link, self._link = self._link, None
        if link:
            link.close()
        if self._sockets:
            shutil.rmtree(self._sockets, ignore_errors=True)
            self._sockets = ""

    # ------------------------------------------------------------ the first login, where the user is asked

    def confirm(self) -> None:
        """Let ssh ask whether this is the right machine, and nothing else: this logs in without anything."""
        try:
            with self.ask(), Running(self, "", ("PreferredAuthentications=none",), asking=True):
                pass
        except LoginNeeded as problem:
            if problem.unknown:  # the user said no
                raise

    def own_key(self) -> tuple[Path, bool]:
        """The file with the public key that ssh uses for this machine, and whether it was made just now."""
        files = self._key_files()
        usable = [f for f in files if f.is_file() and _public(f).is_file()
                  and not f.name.endswith("_sk")]  # those want to be touched for every login
        if usable:
            return _public(min(usable, key=lambda f: "ed25519" not in f.name)), False
        new = ssh_folder() / "id_ed25519"
        if new not in files or new.exists() or _public(new).exists():  # never replace a key
            raise RemoteError(f"There is no complete key that ssh would use for {self.target}. Name the file of your "
                              "key in ~/.ssh/config with IdentityFile, with its .pub file next to it.")
        try:
            new.parent.mkdir(mode=0o700, exist_ok=True)
            done = subprocess.run([program("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-f", str(new)],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=60, **hidden())
        except (OSError, subprocess.SubprocessError) as problem:
            raise RemoteError(f"No key could be made: {problem}") from None
        if done.returncode:
            raise RemoteError(f"No key could be made: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
        return _public(new), True

    def _key_files(self) -> list[Path]:
        """What ssh itself says it would try, after reading its configuration. This connects to nothing."""
        command = [*self._ssh(), "-G", self._address]
        try:
            said = subprocess.run([program(command[0]), *command[1:]], stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=20, **hidden()).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError) as problem:
            raise RemoteError(f"ssh does not say which key it uses: {problem}") from None
        names = re.findall(r"^identityfile (.+?)\r?$", said, re.M)
        return [ssh_folder().parent / n[2:] if n.startswith("~/") else Path(n) for n in names]

    def add_key(self, file: Path) -> None:
        """Let this public key log in there from now on. ssh asks for the password."""
        with open(file, encoding="utf-8", errors="replace") as lines:
            key = _PUBLIC_KEY.fullmatch(lines.readline(32768).strip())
        if not key:
            raise RemoteError(f"{file} is no public key that ssh can use.")
        parts = {"KEY": shlex.quote(key[1]), "LINE": shlex.quote(key[0])}
        body = re.sub(r"\b(?:KEY|LINE)\b", lambda m: parts[m[0]], _ADD_KEY)
        with self.ask(), Running(self, self._wrapped(body, self._report_end()), asking=True) as running:
            running.stdout.read()
            code, said = running.wait(), running.messages()
        if code != 0:
            last = said.splitlines()[-1] if said else "nothing"
            raise RemoteError(f"The key was not added. {self.target} says: {last}")

    # ------------------------------------------------------------ starting ssh

    @staticmethod
    def _ssh() -> list[str]:
        return [w.replace('"', "") if WINDOWS else w
                for w in shlex.split(os.environ.get("LOGDETECTIVE_SSH") or "ssh", posix=not WINDOWS)]

    def popen(self, options=(), asking: bool = False, **streams) -> subprocess.Popen:
        ssh = self._ssh()
        options = [f"BatchMode={'no' if asking else 'yes'}", *OPTIONS, *options]
        if self._sockets:
            options.append(f"ControlPath={self._sockets.replace('%', '%%')}/s")
        command = [*ssh, *(word for o in options for word in ("-o", o)), self._address, "sh"]
        # In a session of its own, ssh finds no terminal to ask questions on. When it may ask, it opens the
        # terminal itself. Its input is our pipe, so a password never passes through logdetective.
        flags = {"start_new_session": not asking} if not WINDOWS else {} if asking else {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        try:
            command[0] = program(command[0])
            return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, **flags, **streams)
        except FileNotFoundError:
            raise RemoteError(f"The program {ssh[0]} is missing on this computer.") from None

    # ------------------------------------------------------------ running something there

    def run(self, body: str) -> Running:
        """Run our own script there, at low priority. Use it in a `with` block."""
        if self._asks and not self.connected:  # logs are read again after leaving, and only connect() can ask
            self.connect()
        # Through a variable: the nice of newer systems refuses arguments with bytes that are no UTF-8.
        body = f"export LC_ALL=C SCRIPT={shlex.quote(body)}\nexec nice sh -c 'eval \"$SCRIPT\"'"
        return Running(self, self._wrapped(body, self._report_end()))

    def _report_end(self) -> str:
        return f"printf '\\n%s %s\\n' {self.mark} $code >&2"

    def command(self, command: str, width: int) -> subprocess.Popen:
        """Start a command of the user there. Its output follows after the mark."""
        body = (f"cd -- {shlex.quote(self.folder)} || exit 1\n"
                f"export PAGER=cat GIT_PAGER=cat SYSTEMD_PAGER=cat COLUMNS={width}\n"
                f'exec "${{SHELL:-/bin/sh}}" -c {shlex.quote(command)} 2>&1')
        process = self.popen(stderr=subprocess.STDOUT, bufsize=0)
        _send(process, self._wrapped(body, ":"))
        return process

    def _wrapped(self, body: str, end: str) -> str:
        parts = {"MARK": self.mark, "BODY": shlex.quote(body), "END": end}
        return re.sub(r"\b(?:MARK|BODY|END)\b", lambda m: parts[m[0]], _WRAPPER)

    def change_folder(self, wanted: str) -> None:
        """`wanted` is what the user typed after cd; the shell there expands it."""
        if wanted == "-":
            if not self.previous:
                raise ValueError("There is no earlier folder to go back to.")
            wanted = shlex.quote(self.previous)
        with self.run(f"unset CDPATH\ncd -- {shlex.quote(self.folder)} 2>/dev/null\ncd {wanted}\n"
                      "[ $? = 0 ] || exit 1\npwd") as running:
            folder = running.stdout.read(65536).decode("utf-8", "surrogateescape").rstrip("\n")
            code, said = running.wait(), running.messages()
        if code is None:
            raise RemoteError(said)
        if code or not folder:
            last = said.splitlines()[-1] if said else "there is no such folder"
            raise ValueError(re.sub(r"^(?:.*cd: |sh: (?:line )?\d+: )", "", last))
        self.previous, self.folder = self.folder, folder

    # ------------------------------------------------------------ files

    def find(self, words: list[str]) -> tuple[list[tuple[str, str]], list[str], list[str]]:
        """The files that paths, folders and wildcards mean there. Returns (path, real path) of each,
        the words that mean nothing, and warnings."""
        choices = []
        for word in words:
            exact, open_ = _quoted(word, wildcards=False), _quoted(word)
            choices.append(f"look {exact}" if exact == open_ else
                           f"if [ -e {exact} ]; then look {exact}; else look {open_}; fi")
        found, missing, link = {}, [], ""
        with self.run("\n".join([_FIND, f"cd -- {shlex.quote(self.folder)} || exit 1", *choices])) as running:
            for item in _split(running.stdout):
                kind, path = item[:1], item[1:]
                if kind == "m":
                    missing.append(path)
                elif kind == "l":
                    link = path
                elif kind == "r":
                    found.setdefault(path or link, link)
                elif kind == "f":
                    found[path] = path  # the file itself rather than a link to it
            code, said = running.wait(), running.messages()
        if code is None:
            raise RemoteError(said)
        if code and not found and not missing and "ermission denied" not in said:
            raise RemoteError(f"{self.label}: {said.splitlines()[-1] if said else 'the search for files failed'}")
        closed = re.findall(r"^find: (.+): Permission denied$", said, re.M)
        warnings = [f"cannot read folder: {self.label}:" + c.strip("'`\"") + " (no permission)" for c in closed]
        return sorted((path, real) for real, path in found.items()), missing, warnings


class Running:
    """A script that runs on a machine. Leaving the `with` block ends it, there too."""

    def __init__(self, machine: Machine, script: str, options=(), asking: bool = False):
        self.machine, self._asking = machine, asking
        self.watched = threading.Event()  # set when nobody has to watch for Ctrl+C any more
        self._errors = tempfile.TemporaryFile()
        try:
            self.process = machine.popen(options, asking, stderr=self._errors, bufsize=0)
        except BaseException:
            self._errors.close()
            raise
        self._stopped = threading.Event()
        self.stdout = io.BufferedReader(_Output(self.process.stdout.fileno(), self._stopped, self.watched), 1 << 16)
        threading.Thread(target=self._watch, daemon=True).start()
        try:
            _send(self.process, script)
            self._skip_greeting()
        except BaseException:
            self.close()
            raise

    def _watch(self) -> None:
        """Reading waits for as long as the connection hangs, so somebody else has to look for Ctrl+C."""
        while not self.watched.wait(0.1):
            if self.machine.stopped():
                self._stopped.set()
                self.process.kill()
                return

    def _skip_greeting(self) -> None:
        mark, seen = f"{self.machine.mark}\n".encode(), 0
        while seen < MAX_GREETING:
            line = self.stdout.readline(65536)
            if line == mark:
                return
            if not line:
                break
            seen += len(line)
        self.process.kill()
        self.process.wait()
        said = self._said()
        # Ctrl+C at a question reaches ssh itself, often before we notice it. On Windows it then ends without a word.
        silent = not said.replace("Permission denied, please try again.", "").strip()
        if self._stopped.is_set() or self._asking and (self.process.returncode == -signal.SIGINT or silent):
            raise RemoteError("Stopped.")
        text = _explained(self.machine.target, said, self._asking)
        unknown, refused = "ost key verification failed" in said, re.search(r"Permission denied \(([^)]*)\)", said)
        if _CHANGED in said or not (unknown or refused):
            raise RemoteError(text)
        problem = LoginNeeded(text)
        problem.unknown = unknown
        problem.takes_password = bool(refused and re.search("password|keyboard", refused[1]))
        raise problem

    def wait(self) -> int | None:
        """The exit code of the script, or None when the connection was lost before its end."""
        self.process.wait()
        end = re.search(rf"^{self.machine.mark} (\d+)$", self._said(), re.M)
        return int(end[1]) if end else None

    def messages(self) -> str:
        """What the script complained about, once it has ended."""
        said = self._said()
        if self.machine.mark not in said:
            return "Stopped." if self._stopped.is_set() else f"the connection to {self.machine.label} was lost"
        return said[:said.rindex(self.machine.mark)].strip()

    def _said(self) -> str:
        size = self._errors.seek(0, os.SEEK_END)
        self._errors.seek(max(0, size - MAX_MESSAGES))
        return self._errors.read().decode("utf-8", "surrogateescape").replace("\r\n", "\n")

    def close(self) -> None:
        self.watched.set()
        self.process.kill()
        for stream in (self.process.stdin, self.stdout, self.process.stdout):
            try:
                stream.close()
            except OSError:
                pass
        self.process.wait()
        self._errors.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class _Output(io.RawIOBase):
    """What a script prints. On a shared connection the pipe stays open after ssh was killed, because
    another ssh holds it too. So reading looks by itself whether it has to stop."""

    def __init__(self, pipe: int, stopped: threading.Event, unwatched: threading.Event):
        self._pipe, self._stopped, self._unwatched = pipe, stopped, unwatched

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        while not WINDOWS and not select.select([self._pipe], [], [], None if self._unwatched.is_set() else 0.1)[0]:
            if self._stopped.is_set():
                return 0
        data = os.read(self._pipe, len(buffer))
        buffer[:len(data)] = data
        return len(data)


class Files:
    """Files of a machine as a source of entries. They are read again for tracing and /reload,
    also after leaving the machine."""

    def __init__(self, machine: Machine, paths: list[str]):
        self.machine, self.paths = machine, paths

    def read(self, reader) -> Iterator:
        wanted = []
        for path in self.paths:
            reason = next((text for pattern, text in _USELESS if pattern.search(path)), "")
            if reason:
                reader.unread(self._name(path), reason, self.machine.label)
            else:
                wanted.append(path)
        lost = ""
        for batch in _batches(wanted):
            if not lost:
                lost = yield from self._read(reader, batch)
            else:
                self._unread(reader, batch, lost)

    def _name(self, path: str) -> str:
        return f"{self.machine.label}:{path}"

    def _unread(self, reader, paths, reason: str) -> None:
        for path in paths:
            reader.unread(self._name(path), f"cannot read: {reason}", self.machine.label, failed=True, lost=True)

    def _read(self, reader, paths: list[str]):
        """Read them as one stream of tar, which is never unpacked. Returns why the rest is lost, or ''."""
        waiting, lost, said, code = {p.lstrip("/"): p for p in paths}, "", "", None
        try:
            with self.machine.run("exec tar -chf - " + " ".join(map(shlex.quote, paths))) as running:
                try:
                    with tarfile.open(fileobj=running.stdout, mode="r|", encoding="utf-8",
                                      tarinfo=_Header) as archive:
                        for member in archive:
                            path = waiting.pop(member.name, None)
                            if path is None or member.islnk():  # a second name of a file that was read already
                                continue
                            if not member.isreg():
                                reader.unread(self._name(path), "not a regular file, skipped", self.machine.label)
                            else:
                                yield from reader.read_stream(
                                    io.BufferedReader(_Member(archive.extractfile(member)), 1 << 16),
                                    self._name(path), mtime=member.mtime, machine=self.machine.label)
                except tarfile.TarError:  # cut off, or no archive at all; the exit code tells why
                    pass
                while running.stdout.read(65536):  # tar fills up its last block
                    pass
                code, said = running.wait(), running.messages()
                if code is None:
                    lost = said
        except OSError as exc:
            lost = str(exc)
        if lost:
            reader.progress()  # raises when it was the user who ended it
            if reader.stats and reader.stats[-1].failed:
                reader.stats[-1].lost = True  # the file it was in
            self._unread(reader, waiting.values(), lost)
            return lost
        refused = [line for line in said.splitlines() if "ermission denied" in line]
        for path in waiting.values():
            names = [f"{name}{end}" for name in (path, _as_tar_says(path)) for end in ":'"]
            denied = any(name in line for name in names for line in refused)
            reader.unread(self._name(path), "cannot read: " + (
                "Permission denied" if denied else "tar is missing on that machine" if code == 127 else
                "it is gone or cannot be opened"), self.machine.label, failed=True, denied=denied)
        return ""


class _Header(tarfile.TarInfo):
    """Python reads long names into memory in one piece, however long they claim to be."""

    @classmethod
    def frombuf(cls, buf, encoding, errors):
        header = super().frombuf(buf, encoding, errors)
        if header.size > MAX_HEADER and header.type not in tarfile.REGULAR_TYPES:
            raise tarfile.ReadError("a header is too large")
        return header


class _Member(io.RawIOBase):
    """One file inside the stream. Python's own object for it lacks what a text reader asks for."""

    def __init__(self, file):
        self._file = file

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        try:
            data = self._file.read(len(buffer))
        except tarfile.TarError:
            raise ConnectionError("the connection was lost") from None
        buffer[:len(data)] = data
        return len(data)


class AfterMark:
    """Takes away what a login prints before the output of a command starts."""

    def __init__(self, mark: str):
        self._mark, self._before, self.seen = f"\n{mark}\n".encode(), b"", False

    def feed(self, data: bytes) -> bytes:
        """`data` is empty at the end. If the mark never came, ssh has said why."""
        if self.seen:
            return data
        self._before += data
        at = self._before.find(self._mark)
        if at < 0:
            self._before = self._before[-MAX_GREETING:]
            return b"" if data else self._before
        self.seen = True
        return self._before[at + len(self._mark):]


def ssh_folder() -> Path:
    return Path.home() / ".ssh"


def known_machines() -> list[tuple[str, str]]:
    """The machines that the user's own ssh configuration names, and where each leads if it says so."""
    found: dict[str, dict[str, str]] = {}
    _read_config(ssh_folder() / "config", found, set())
    machines = []
    for name, says in found.items():
        user, host, port = (says.get(key, "") for key in ("user", "hostname", "port"))
        if user != "git":  # a place for code, where nobody can log in
            where = f"{user}@{host or name}" if user else host
            machines.append((name, f"{where or name}:{port}" if port else where))
    return machines


def _read_config(path: Path, found: dict, seen: set) -> None:
    if path in seen or len(seen) >= MAX_CONFIGS:
        return
    seen.add(path)
    try:
        if not path.is_file():
            return
        with open(path, encoding="utf-8-sig", errors="replace") as file:
            text = file.read(MAX_CONFIG)
    except (OSError, ValueError):  # ssh itself will say what is wrong with it
        return
    names: list[str] = []
    for line in text.splitlines():
        parts = re.match(r"\s*(\w+)(?:\s*=\s*|\s+)(.+)", line)
        if not parts:
            continue
        key, values = parts[1].lower(), [a or b for a, b in re.findall(r'"([^"]*)"|([^\s"]+)', parts[2])]
        if key == "host":  # patterns such as * or !x are no machines
            names = [v for v in values if _TARGET.fullmatch(v) and "%" not in v]
            for name in names:
                found.setdefault(name, {})
        elif key == "match":
            names = []
        elif key == "include":
            for value in values:
                try:
                    files = sorted(glob.glob(str(ssh_folder() / os.path.expanduser(value))))
                except (OSError, ValueError):
                    continue
                for file in files:
                    _read_config(Path(file), found, seen)
        elif key in ("hostname", "user", "port") and values:
            for name in names:
                found[name].setdefault(key, values[0])  # as in ssh, the first one counts


def _send(process: subprocess.Popen, script: str) -> None:
    data = script.encode("utf-8", "surrogateescape")
    try:
        while data:
            data = data[process.stdin.write(data):]
    except OSError:  # ssh has ended already, and its message says why
        pass


def _as_tar_says(path: str) -> str:
    """The path as tar writes it in its messages, where only plain letters stay as they are."""
    return "".join(chr(b) if 32 <= b < 127 else "\\n" if b == 10 else f"\\{b:03o}"
                   for b in path.replace("\\", "\\\\").encode("utf-8", "surrogateescape"))


def _batches(paths: list[str]) -> Iterator[list[str]]:
    batch, size = [], 0
    for path in paths:
        length = len(shlex.quote(path).encode("utf-8", "surrogateescape"))
        if batch and (len(batch) == BATCH_FILES or size + length > BATCH_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += length
    if batch:
        yield batch


def _split(stream) -> Iterator[str]:
    """Texts that end with a zero byte."""
    rest = b""
    while data := stream.read(65536):
        *items, rest = (rest + data).split(b"\0")
        for item in items:
            yield item.decode("utf-8", "surrogateescape")


def _quoted(word: str, wildcards: bool = True) -> str:
    """A path for the shell there, which may only expand ~ and wildcards in it."""
    home = re.match(r"~[\w.-]*(?=/|$)", word, re.A)
    start = home[0] if home else ""
    parts = _WILDCARD.split(word[len(start):]) if wildcards else [word[len(start):]]
    return start + "".join(part if i % 2 else shlex.quote(part) for i, part in enumerate(parts) if part) or "''"


def _explained(target: str, said: str, asked: bool = False) -> str:
    """The message of ssh, with what to do about it. `asked` tells whether it could ask the user."""
    by_hand = _by_hand(target)
    if _CHANGED in said:
        return (f"{target} is not the machine it was: its key has changed. After a new installation that is normal, "
                f"otherwise somebody may be in between. For the details, run this in a normal terminal: ssh {by_hand}")
    if "ost key verification failed" in said:
        return (f"Not connected, because you did not confirm that this is {target}." if asked else
                f"This computer does not know {target} yet. Run this once in a normal terminal and check what it "
                f"asks: ssh {by_hand}")
    refused = re.search(r"Permission denied \(([^)]*)\)", said)  # with the ways to log in that it offers
    if refused and not re.search("password|keyboard", refused[1]):
        return (f"{target} did not accept your key, and it takes no passwords. If you have a key file for it, name "
                "it in ~/.ssh/config with IdentityFile."
                + ("" if asked else " If your key has a passphrase, load it with ssh-add first."))
    if refused:
        return f"{target} did not accept that login." if asked else (
            f"{target} did not accept a key, and the window cannot ask for a password here. " + _key_setup(target))
    unknown = re.search(r"Could not resolve hostname (\S+): (?!Temporary failure)", said)
    if unknown:
        return (f"This computer knows no machine named {unknown[1]}. Check the name or use the IP address. A Docker "
                "container is reached through this computer and the port it was given: /remote root@localhost:2222")
    lines = [line for line in said.splitlines() if line.strip()]
    return f"Cannot connect to {target}: {lines[-1].strip()}" if lines else (
        f"{target} did not answer. Check the name and the port, and whether an SSH server runs there.")


def _public(key: Path) -> Path:
    return key.with_name(f"{key.name}.pub")


def _by_hand(target: str) -> str:
    """The machine as ssh and ssh-copy-id take it on a command line."""
    name = target.removeprefix("ssh://")
    found = _WITH_PORT.fullmatch(name)
    return f"-p {found['port']} {found['user'] or ''}{found['host'].strip('[]')}" if found else name


def _key_setup(target: str) -> str:
    target = _by_hand(target)
    keys = sorted(ssh_folder().glob("id_*.pub"))
    if not keys:
        return "Make a key in a normal terminal with ssh-keygen, then try again to see the next step."
    # PowerShell puts an invisible mark in front of the text, and sshd would ignore the key: tr removes it.
    copy = (f'type "{keys[0]}" | ssh {target} "umask 077; mkdir -p .ssh; '
            "tr -cd '\\12\\40-\\176' >> .ssh/authorized_keys\"" if WINDOWS else f"ssh-copy-id {target}")
    return f"To add your key there, run this once in a normal terminal: {copy}"
