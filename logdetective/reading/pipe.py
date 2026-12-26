"""Start a program safely, and read what it prints while the user can still stop it."""

from __future__ import annotations

import io
import os
import queue
import select
import subprocess
import threading
import time

WINDOWS = os.name == "nt"
TAIL = 2000  # bytes at the end of the output, where a program says what went wrong
PAUSE = 0.2  # seconds until the user may be asked again whether to stop
_CHUNK = 1 << 16


def program(name: str) -> str:
    """What to start for a program such as docker. Windows would look in the current folder first, and
    that may be a folder of somebody's logs, so there we search PATH ourselves. Raises FileNotFoundError."""
    if not WINDOWS or os.path.dirname(name):
        return name
    file = name if os.path.splitext(name)[1] else f"{name}.exe"
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        path = os.path.join(folder.strip('"'), file)
        if os.path.isabs(path) and os.path.isfile(path):
            return path
    raise FileNotFoundError(f"{name} was not found")


def hidden() -> dict:
    """Options for Popen: no window of its own on Windows, and Ctrl+C stays ours."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {"start_new_session": True}


class Output(io.RawIOBase):
    """Remembers the end of what a program prints. A program that searches a large log prints little or
    nothing for a while, so `waiting` is called now and then, which raises when the user wants to stop."""

    def __init__(self, pipe, waiting=None):
        self._pipe, self._waiting, self.tail, self.ended = pipe, waiting, b"", False
        self._called = time.monotonic()  # the last time that `waiting` was
        self._chunk = b""
        self._chunks: queue.Queue[bytes] | None = None
        if waiting and WINDOWS:  # it cannot wait for a pipe with a time limit, so a thread does the reading
            self._chunks = queue.Queue(maxsize=16)
            threading.Thread(target=self._pump, daemon=True).start()

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if self._waiting and time.monotonic() - self._called > PAUSE:
            self._call()
        count = self._from_thread(buffer) if self._chunks else self._from_pipe(buffer)
        self.ended = not count
        self.tail = (self.tail + bytes(buffer[max(0, count - TAIL):count]))[-TAIL:]
        return count

    def _call(self) -> None:
        self._waiting()
        self._called = time.monotonic()

    def _from_pipe(self, buffer) -> int:
        while self._waiting and not select.select([self._pipe], [], [], PAUSE)[0]:
            self._call()
        return self._pipe.readinto(buffer)

    def _from_thread(self, buffer) -> int:
        while not self._chunk and not self.ended:
            try:
                self._chunk = self._chunks.get(timeout=PAUSE)
                break
            except queue.Empty:
                self._call()
        count = min(len(buffer), len(self._chunk))
        buffer[:count] = self._chunk[:count]
        self._chunk = self._chunk[count:]
        return count

    def _pump(self) -> None:
        """Ends with the program, or once nobody reads any more."""
        data = b"x"
        while data:
            try:
                data = self._pipe.read(_CHUNK) or b""
            except (OSError, ValueError):  # closed meanwhile
                data = b""
            while not self.closed:
                try:
                    self._chunks.put(data, timeout=PAUSE)
                    break
                except queue.Full:
                    pass
            else:
                return
