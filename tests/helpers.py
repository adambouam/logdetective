import gzip
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from logdetective.reading.reader import LogReader


def epoch(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


class TempDirTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def write(self, name: str, content, gz: bool = False) -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode() if isinstance(content, str) else content
        path.write_bytes(gzip.compress(data) if gz else data)
        return path

    def read(self, *paths, **options):
        """Return (entries, stats) for the given files."""
        reader = LogReader(**options)
        return list(reader.read(list(paths))), reader.stats


class Terminal:
    """Just enough of a terminal to know what is on the screen after some output."""

    CODE = re.compile(r"\x1b\[([0-9;?]*)([ -/]*[@-~])|\x1b\][^\x07]*\x07|\x1b[=>78]")

    def __init__(self, rows: int, columns: int):
        self.rows, self.columns = rows, columns
        self.full_window = False
        self.rest = ""
        self.clear()

    def clear(self) -> None:
        self.cells = [[" "] * self.columns for _ in range(self.rows)]
        self.y = self.x = 0

    @property
    def text(self) -> str:
        return "\n".join("".join(row).rstrip() for row in self.cells)

    def feed(self, data: str) -> None:
        data, self.rest = self.rest + data, ""
        at = 0
        while at < len(data):
            char = data[at]
            if char == "\x1b":
                match = self.CODE.match(data, at)
                if not match:
                    if len(data) - at < 30:  # the rest of the code is still to come
                        self.rest = data[at:]
                        return
                    raise AssertionError(f"unknown terminal code {data[at:at + 30]!r}")
                if match[2]:
                    self.control(match[1], match[2])
                at = match.end()
                continue
            at += 1
            if char == "\r":
                self.x = 0
            elif char == "\n":
                self.y += 1
                if self.y == self.rows:
                    self.cells = self.cells[1:] + [[" "] * self.columns]
                    self.y -= 1
            elif char == "\b":
                self.x = max(0, self.x - 1)
            elif char >= " ":
                self.cells[self.y][min(self.x, self.columns - 1)] = char
                self.x += 1

    def control(self, arguments: str, code: str) -> None:
        numbers = [int(n) for n in arguments.strip("?").split(";") if n]
        n = numbers[0] if numbers else 0
        if arguments == "?1049":
            self.full_window = code == "h"
            self.clear()
        elif code == "H":
            self.y, self.x = (numbers[0] - 1, numbers[1] - 1) if len(numbers) > 1 else (0, 0)
        elif code in "AB":
            self.y = max(0, min(self.rows - 1, self.y + (n or 1) * (1 if code == "B" else -1)))
        elif code in "CD":
            self.x = max(0, min(self.columns - 1, self.x + (n or 1) * (1 if code == "C" else -1)))
        elif code == "K":
            self.cells[self.y][self.x:] = [" "] * (self.columns - self.x)
        elif code == "J":
            first = 0 if n == 2 else self.y + 1
            if n != 2:
                self.cells[self.y][self.x:] = [" "] * (self.columns - self.x)
            for y in range(first, self.rows):
                self.cells[y] = [" "] * self.columns
