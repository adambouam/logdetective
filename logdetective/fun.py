"""The playful part of the interactive mode: The Log, who greets you, and the shining verbs.

It never delays a result. `/fun off` removes all of it and is remembered.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

# The Log. The styles "class:eye" and "class:mouth" mark what `face` may change.
HAT, BARK, CUT, EYE, MOUTH = "class:hat", "class:bark", "class:cut", "class:eye", "class:mouth"
MASCOT = [
    [(HAT, "    ▄████▄     ")],
    [(HAT, "  ▀▀▀▀▀▀▀▀▀▀   ")],
    [(BARK, " ╭──────────┬"), (CUT, "─╮")],
    [(BARK, " │  "), (EYE, "■"), ("", "  "), (EYE, "■"), (BARK, "  ~ │"), (CUT, "◎│")],
    [(BARK, " ╰────"), (MOUTH, "─"), (BARK, "─────┴"), (CUT, "─╯")],
]
MASCOT_WIDTH = 15

# When the window opens: look, blink, look, smile, and then rest for good. Seconds, eyes, mouth.
OPENING = [(1.0, "■", "─"), (0.15, "─", "─"), (0.7, "■", "─"), (1.8, "^", "▽")]

READING = ["Dusting for fingerprints", "Collecting evidence", "Interviewing the logs", "Canvassing the scene",
           "Checking alibis", "Following the paper trail", "Reading between the lines"]
RANKING, TRACING = "Lining up the suspects", "Tailing the request"
VERB_SECONDS = 9  # before the next verb: time for two passes of the light

SHINE_SPEED = 8  # letters per second
SHINE_PAUSE = 8  # letters' worth of rest between two passes


def opening_seconds() -> float:
    return sum(seconds for seconds, *_ in OPENING)


def face(line: list, elapsed: float) -> list:
    """The line with the eyes and mouth The Log has this long after the window opened."""
    if elapsed < 0 or not any(f[0] in (EYE, MOUTH) for f in line):
        return line
    for seconds, eye, mouth in OPENING:
        if elapsed < seconds:
            return [(f[0], {EYE: eye, MOUTH: mouth}.get(f[0], f[1]), *f[2:]) for f in line]
        elapsed -= seconds
    return line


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
