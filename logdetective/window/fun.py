"""The playful part of the interactive mode: The Log, who greets you, and the shining verbs.

It never delays a result. `/fun off` removes all of it and is remembered.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

LEAF, BARK, CUT, FACE, LENS = "class:leaf", "class:bark", "class:cut", "class:face", "class:lens"
MARK = "class:mascot"  # starts each line of the drawing, followed by its row number

# The Log: a wooden log with a leaf.
MASCOT = [[(f"{MARK}{row}", ""), *line] for row, line in enumerate([
    [(LEAF, "       ▗▞▘     ")],
    [(BARK, " ╭─────"), (LEAF, "┴"), (BARK, "────┬"), (CUT, "─╮")],
    [(BARK, " │  "), (FACE, "■"), ("", "  "), (FACE, "■"), (CUT, "  ~"), (BARK, " │"), (CUT, "◎│")],
    [(BARK, " ╰────"), (FACE, "─"), (BARK, "─────┴"), (CUT, "─╯")],
])]
MASCOT_WIDTH = 15
SATELLITE = "▦─◉─▦"  # in the edge of the input box while commands run on another machine


class Look:
    """What The Log shows for some seconds: characters that replace those of the drawing."""

    def __init__(self, seconds: float, *changes: dict):
        self.seconds = seconds
        self.cells = {cell: new for change in changes for cell, new in change.items()}  # (row, column)


def _eyes(left: str, right: str) -> dict:
    return {(2, 4): (FACE, left), (2, 7): (FACE, right)}


def _mouth(char: str) -> dict:
    return {(3, 6): (FACE, char)}


def _note(char: str) -> dict:
    return {(2, 10): (CUT, char)}


_LENS_RIGHT = {(2, 6): (LENS, "("), (2, 8): (LENS, ")"), (3, 9): (LENS, "╲")}
_LENS_LEFT = {(2, 3): (LENS, "("), (2, 5): (LENS, ")"), (3, 2): (LENS, "╱")}
_LEAF_LEFT = {(0, 5 + i): (LEAF, char) for i, char in enumerate("▝▚▖  ")}

# When the window opens, The Log makes one of these moves and then rests for good.
WAIT = Look(0.8)
MOVES = {
    "magnifying glass": [WAIT, Look(1.1, _LENS_RIGHT), Look(1.1, _LENS_LEFT), Look(0.6, _LENS_RIGHT)],
    "wink": [WAIT, Look(0.5, _eyes("■", "─"))],
    "smile": [WAIT, Look(1.8, _eyes("^", "^"), _mouth("▽"))],
    "yawn": [Look(1.0, _eyes("─", "─")), Look(1.2, _eyes("─", "─"), _mouth("o")), Look(0.5, _eyes("─", "─"))],
    "whistle": [WAIT, *(Look(seconds, _mouth("o"), _note(char))
                        for seconds, char in ((0.5, "♪"), (0.3, " "), (0.5, "♪"), (0.3, " "), (0.6, "♪")))],
    "rustle": [WAIT, Look(0.35, _LEAF_LEFT), Look(0.35), Look(0.35, _LEAF_LEFT)],
}

READING = ["Dusting for fingerprints", "Collecting evidence", "Interviewing the logs", "Canvassing the scene",
           "Checking alibis", "Following the paper trail", "Reading between the lines"]
RANKING, TRACING, PACKING = "Lining up the suspects", "Tailing the request", "Bagging the evidence"
CONNECTING, MOVING = "Connecting", "Changing the folder"  # on another machine
LISTING = "Looking for containers"
VERB_SECONDS = 9  # before the next verb: time for two passes of the light

SHINE_SPEED = 8  # letters per second
SHINE_PAUSE = 8  # letters' worth of rest between two passes


def any_move() -> list[Look]:
    return random.choice(list(MOVES.values()))


def move_seconds(move: list[Look]) -> float:
    return sum(look.seconds for look in move)


def face(line: list, move: list[Look], elapsed: float) -> list:
    """A line of the drawing as it looks this long after the move began. Other lines stay as they are."""
    if elapsed < 0 or not line or not line[0][0].startswith(MARK):
        return line
    for look in move:
        if elapsed < look.seconds:
            break
        elapsed -= look.seconds
    else:
        return line
    row = int(line[0][0].removeprefix(MARK))
    changes = {column: new for (r, column), new in look.cells.items() if r == row}
    out, column = [], 0
    for style, text, *rest in line:
        if column >= MASCOT_WIDTH or not text:  # the words next to the drawing
            out.append((style, text, *rest))
        else:
            out += [changes.get(column + i, (style, char)) for i, char in enumerate(text)]
        column += len(text)
    return out


def reading_verb(first: int, elapsed: float) -> str:
    return READING[(first + int(elapsed / VERB_SECONDS)) % len(READING)]


def any_verb() -> int:
    return random.randrange(len(READING))


def shine(text: str, elapsed: float) -> list[tuple[str, str]]:
    """The text with a light passing slowly from left to right."""
    light = elapsed * SHINE_SPEED % (len(text) + 6 + SHINE_PAUSE) - 3
    out: list[tuple[str, str]] = []
    for i, char in enumerate(text):
        distance = abs(i - light)
        style = "class:shine.peak" if distance < 1.5 else "class:shine.near" if distance < 3 else "class:shine"
        if out and out[-1][0] == style:
            out[-1] = (style, out[-1][1] + char)
        else:
            out.append((style, char))
    return out


# ---------------------------------------------------------------- /fun off

def _off_switch() -> Path:
    """An empty file in the program's own folder, so uninstalling removes it too."""
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_DATA_HOME")
    default = Path.home() / ("AppData/Local" if os.name == "nt" else ".local/share")
    return Path(base or default) / "logdetective" / "fun-off"


def wanted() -> bool:
    try:
        return not _off_switch().exists()
    except (OSError, RuntimeError):  # no home folder
        return True


def remember(on: bool) -> bool:
    """False when the choice could not be stored."""
    try:
        switch = _off_switch()
        if on:
            switch.unlink(missing_ok=True)
        else:
            switch.parent.mkdir(parents=True, exist_ok=True)
            switch.touch()
        return True
    except (OSError, RuntimeError):
        return False
