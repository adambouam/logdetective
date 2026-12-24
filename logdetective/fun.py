"""The playful part of the interactive mode: The Log, who greets you, and the shining verbs.

It never delays a result. `/fun off` removes all of it and is remembered.
"""

from __future__ import annotations

import os
import random
from dataclasses import dataclass
from pathlib import Path

# The Log. The styles also tell `face` which parts can move.
HAT, BARK, CUT, EYE, MOUTH, NOTE = ("class:hat", "class:bark", "class:cut", "class:eye", "class:mouth",
                                    "class:note")
MASCOT = [
    [(HAT, "    ▄████▄     ")],
    [(HAT, "  ▀▀▀▀▀▀▀▀▀▀   ")],
    [(BARK, " ╭──────────┬"), (CUT, "─╮")],
    [(BARK, " │  "), (EYE, "■"), ("", "  "), (EYE, "■"), (BARK, "  "), (NOTE, "~"), (BARK, " │"), (CUT, "◎│")],
    [(BARK, " ╰────"), (MOUTH, "─"), (BARK, "─────┴"), (CUT, "─╯")],
]
MASCOT_WIDTH = 15


@dataclass(frozen=True)
class Look:
    seconds: float
    left: str = "■"
    right: str = "■"
    mouth: str = "─"
    hat: int = 0  # columns the hat is moved to the right
    note: str = "~"


# When the window opens, The Log makes one of these moves and then rests for good.
WAIT = Look(1.0)
MOVES = {
    "wink": [WAIT, Look(0.5, right="─")],
    "smile": [WAIT, Look(1.8, "^", "^", "▽")],
    "hat tip": [WAIT, Look(0.2, hat=1), Look(0.9, hat=2), Look(0.2, hat=1)],
    "yawn": [Look(1.0, "─", "─"), Look(1.2, "─", "─", "o"), Look(0.5, "─", "─")],
    "whistle": [WAIT, Look(0.5, mouth="o", note="♪"), Look(0.3, mouth="o", note=" "),
                Look(0.5, mouth="o", note="♪"), Look(0.3, mouth="o", note=" "), Look(0.6, mouth="o", note="♪")],
}

READING = ["Dusting for fingerprints", "Collecting evidence", "Interviewing the logs", "Canvassing the scene",
           "Checking alibis", "Following the paper trail", "Reading between the lines"]
RANKING, TRACING = "Lining up the suspects", "Tailing the request"
VERB_SECONDS = 9  # before the next verb: time for two passes of the light

SHINE_SPEED = 8  # letters per second
SHINE_PAUSE = 8  # letters' worth of rest between two passes


def any_move() -> list[Look]:
    return random.choice(list(MOVES.values()))


def move_seconds(move: list[Look]) -> float:
    return sum(look.seconds for look in move)


def face(line: list, move: list[Look], elapsed: float) -> list:
    """The line of the drawing as it looks this long after the move began."""
    if elapsed < 0 or not any(f[0] in (EYE, MOUTH, HAT, NOTE) for f in line):
        return line
    for look in move:
        if elapsed < look.seconds:
            break
        elapsed -= look.seconds
    else:
        return line
    eyes = iter((look.left, look.right))
    out = []
    for style, text, *rest in line:
        if style == EYE:
            text = next(eyes)
        elif style == HAT and look.hat:
            text = " " * look.hat + text[:-look.hat]
        else:
            text = {MOUTH: look.mouth, NOTE: look.note}.get(style, text)
        out.append((style, text, *rest))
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
