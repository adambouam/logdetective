"""The full window of the interactive mode: results that scroll, and a bar that stays put.

The window runs in the main thread and only draws and reads keys. Commands run in a second thread
(see `Shell` in interactive.py), so the bar keeps working during a long scan. The two meet in
`Screen.events` (what the user decided) and `Screen.append` (what to show).
"""

from __future__ import annotations

import asyncio
import base64
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from bisect import bisect_right
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from prompt_toolkit.application import Application, in_terminal
from prompt_toolkit.application.current import set_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (ConditionalContainer, Dimension, HSplit, Layout, UIContent,
                                   UIControl, VSplit, Window)
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.processors import AfterInput, Processor, Transformation
from prompt_toolkit.layout.utils import explode_text_fragments
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from logdetective.output.hints import over_ssh
from logdetective.output.report import clean
from logdetective.reading.pipe import program
from logdetective.window import fun
from logdetective.window.session import Line, Stopped

try:
    import termios
except ImportError:  # Windows
    termios = None

STYLE = Style.from_dict({
    "strong": "bold", "dim": "ansibrightblack", "good": "ansigreen", "warn": "ansiyellow",
    "bad": "ansired", "code": "ansicyan", "quote": "ansibrightblack", "accent": "ansicyan bold",
    "border": "ansibrightblack", "shell": "ansimagenta bold", "remote": "ansicyan bold",
    "button": "", "chosen": "reverse bold",
    # Both colors are set, so the band is readable whatever the terminal's own background is.
    "command": "bg:#303030 #ffffff bold", "command.mark": "#5fd7d7", "command.where": "bg:#303030 #5fd7d7",
    "bark": "#005fd7", "cut": "#0087d7", "leaf": "#00af00", "lens": "#5fafff", "face": "bold",
    # The light is the terminal's own text color, so it shows on dark and light backgrounds.
    "shine": "#005fd7", "shine.near": "#5fafff", "shine.peak": "noinherit bold",
})
# For terminals that cannot show Unicode.
ASCII = str.maketrans({"\u256d": "+", "\u256e": "+", "\u2570": "+", "\u256f": "+", "\u2500": "-",
                       "\u2502": "|", "\u276f": ">", "\u2191": "^", "\u2193": "v", "\u00b7": "-",
                       "\u252c": "+", "\u25a6": "#", "\u25c9": "o",
                       "\u2534": "+", "\u25a0": "o", **dict(zip("▗▞▘▝▚▖╱╲", "./''\\./\\")), "\u25ce": "@", "\u25bd": "v", "\u266a": "*", "\u2026": "...",
                       **dict(zip("\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588", "_..::==#"))})
PASTE = re.compile(r"\[Pasted (?:[\d,]+ lines|1 line) #(\d+)\]")
MENU_ROWS = 10
MAX_LINES = 20_000  # result lines kept for scrolling back
WHEEL_ROWS = 3
SPACE_FROM = 20  # rows a window needs for an empty one between the choices and the input box


def _is_command(row: Line) -> bool:
    return bool(row) and row[0][0].startswith("class:command")


def _cells(text: str) -> int:
    return len(text) if text.isascii() else get_cwidth(text)


def wrap(line: Line, width: int) -> list[Line]:
    """Break a long line between words. A quoted log line keeps its bar on every row."""
    width = max(8, width)
    if sum(_cells(text) for _, text in line) <= width:
        return [line]
    lead = (line[0] if line[0][0] == "class:quote" else
            ("class:command", "  ") if _is_command(line) else ("", "  "))
    indent = get_cwidth(lead[1])
    rows: list[Line] = [[]]
    used = 0

    def new_row():
        nonlocal used
        rows.append([lead])
        used = indent

    for style, text in line:
        for word in re.findall(r"\s+|\S+", text):
            size = _cells(word)
            if used + size > width and word.isspace():
                continue
            if used + size > width and used > indent and size <= width - indent:
                new_row()
            start = 0
            while used + size > width:  # longer than a whole row
                end, space = start, width - used
                while end < len(word):
                    space -= get_cwidth(word[end])
                    if space < 0:
                        break
                    end += 1
                if end > start:
                    rows[-1].append((style, word[start:end]))
                    size -= _cells(word[start:end])
                    start = end
                new_row()
            rows[-1].append((style, word[start:]))
            used += size
    return rows


# ---------------------------------------------------------------- menus

@dataclass
class Option:
    label: Line
    action: Callable[[], "Menu | None"]

    @property
    def text(self) -> str:
        return "".join(text for _, text in self.label).strip()


def option(text: str, action) -> Option:
    return Option([("", text)], action)


@dataclass
class Menu:
    """A list of items above a row of buttons. Exactly one of them is selected."""

    title: str = ""
    items: list[Option] = field(default_factory=list)
    buttons: list[Option] = field(default_factory=list)
    selected: int = 0

    @property
    def options(self) -> list[Option]:
        return self.items + self.buttons

    @property
    def current(self) -> Option | None:
        return self.options[self.selected] if self.options else None

    def move_row(self, step: int) -> None:
        """Up and down: through the items, with the whole button row as the last stop."""
        rows = len(self.items) + bool(self.buttons)
        if rows:
            row = (min(self.selected, len(self.items)) + step) % rows
            self.selected = row

    def move_column(self, step: int) -> None:
        """Left and right: along the buttons, entering the row from an item."""
        if not self.buttons:
            return
        first = len(self.items)
        if self.selected < first:
            self.selected = first if step > 0 else first + len(self.buttons) - 1
        else:
            self.selected = first + (self.selected - first + step) % len(self.buttons)

    def move_any(self, step: int) -> None:
        if self.options:
            self.selected = (self.selected + step) % len(self.options)

    def render(self, width: int, rows: int, click, active: bool = True) -> list[tuple]:
        """Return prompt_toolkit fragments. `click(option)` makes a mouse handler. Nothing is marked
        as chosen unless `active`: while there is text in the input box, Enter is about that text."""
        out: list[tuple] = []
        if self.title:
            out.append(("class:strong", clean(self.title, width - 1) + "\n"))
        rows = max(3, min(rows, MENU_ROWS))
        focus = min(self.selected, len(self.items) - 1)
        top = max(0, min(focus - rows // 2, len(self.items) - rows))
        if top:
            out.append(("class:dim", f"  \u2191 {top} more\n"))
        for i in range(top, min(top + rows, len(self.items))):
            chosen, handler = active and i == self.selected, click(self.items[i])
            out.append(("class:accent", "\u276f " if chosen else "  ", handler))
            number = f"{i + 1}. "
            out.append(("class:dim", number, handler))
            space = width - 3 - len(number)
            for style, text in self.items[i].label:
                text = text[:max(0, space)]
                space -= len(text)
                # In one color: inverting each part's own would make a patchwork of blocks.
                out.append(("class:chosen" if chosen else style, text, handler))
            out.append(("", "\n"))
        below = len(self.items) - top - rows
        if below > 0:
            out.append(("class:dim", f"  \u2193 {below} more\n"))
        if self.buttons:
            used = 0
            for i, button in enumerate(self.buttons, len(self.items)):
                chosen = active and i == self.selected
                text = f"[{chr(0x276f) if chosen else ' '}{button.text} ]"
                if used and used + len(text) + 2 > width:
                    out.append(("", "\n"))
                    used = 0
                out.append(("", "  "))
                out.append(("class:chosen" if chosen else "class:button", text, click(button)))
                used += len(text) + 2
            out.append(("", "\n"))
        return out if active else [("class:dim", *rest) for _, *rest in out]

# ---------------------------------------------------------------- the window

class OutputPane(UIControl):
    """The scrolling results."""

    def __init__(self, screen: "Screen"):
        self.screen = screen

    def create_content(self, width: int, height: int) -> UIContent:
        since = self.screen.since_opening()
        rows = [self.screen.fit(self._band(row, width) if _is_command(row) else fun.face(row, self.screen.move, since))
                for row in self.screen.visible_rows(width, height)]
        return UIContent(lambda i: rows[i], line_count=len(rows), show_cursor=False)

    def _band(self, row: Line, width: int) -> Line:
        """What the user asked for stands on a band, so it is easy to see where a result begins."""
        space = width - sum(get_cwidth(text) for _, text in row)
        if self.screen.app.color_depth in (ColorDepth.DEPTH_1_BIT, ColorDepth.DEPTH_4_BIT):  # no grey there
            return [*row, ("class:border", " " + "\u2500" * (space - 1))] if space > 1 else row
        return [*row, ("class:command", " " * space)]

    def mouse_handler(self, event):
        return self.screen.wheel(event)


class HideMark(Processor):
    """Leaves the ! out of a shell command, because it stands in the place of the prompt."""

    def __init__(self, screen: "Screen"):
        self.screen = screen

    def apply_transformation(self, given):
        hidden = self.screen.mark_end()
        return Transformation(explode_text_fragments(given.fragments)[hidden:],
                              source_to_display=lambda at: max(0, at - hidden),
                              display_to_source=lambda at: at + hidden)


class Screen:
    def __init__(self, shell, input, output, completer, history):
        self.shell = shell
        self.output = output
        self.plain = "utf" not in (output.encoding() or "").lower()
        self.events: queue.Queue = queue.Queue()  # (kind, value): option, text, back or quit
        self.busy = True  # a command runs; decisions have to wait
        self.scanning = False
        self.stop = False  # the user wants the scan to end
        self.closing = False  # and never True again after False, unlike stop
        self._mark_typed = False  # the ! at the start came from the keyboard
        self.leaving = False
        self.status = ""
        self.verb = ""  # shines in front of the status
        self._verb_since = 0.0
        self.move: list[fun.Look] = []  # how The Log greets this time
        self._opened = 0.0  # when The Log began to greet, or 0
        self._ticking = False

        self._lock = threading.Lock()
        self._lines: list[Line] = []
        self._result_start = 0  # line where the latest result begins
        self._scroll: int | None = None  # first row to show, once the user has scrolled
        self._rows: list[Line] = []  # the lines, wrapped to the current width
        self._row_of: list[int] = []  # first row of each line
        self._wrapped_for = 0
        self._top = self._height = 0

        self.buffer = Buffer(completer=completer, history=history, multiline=False,
                             complete_while_typing=Condition(lambda: self.buffer.text.startswith("/")))
        self.buffer.on_text_changed += lambda _: self._text_changed()
        self.buffer.on_cursor_position_changed += lambda _: self._stay_behind_the_mark()
        self.app = self._application(input)

    # ------------------------------------------------------------ called by the shell's thread

    def append(self, lines: list[Line]) -> None:
        with self._lock:
            self._lines += [self.fit(line) for line in lines]
            surplus = len(self._lines) - MAX_LINES
            if surplus > 0:
                del self._lines[:surplus + MAX_LINES // 10]
                self._result_start = max(0, self._result_start - surplus - MAX_LINES // 10)
                self._wrapped_for = 0
        self.app.invalidate()

    def begin_result(self) -> None:
        """What follows is a new result: show it from its first line."""
        with self._lock:
            self._result_start = len(self._lines)
            self._scroll = None

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
            self._result_start = self._wrapped_for = 0
            self._scroll = None

    def result_text(self) -> str:
        """The latest result as plain text, without the command that asked for it."""
        with self._lock:
            lines = self._lines[self._result_start + 1:]
        return "\n".join("".join(text for _, text in line).rstrip() for line in lines).strip("\n")

    def show_status(self, text: str, verb: str = "") -> None:
        if verb != self.verb:
            self.verb, self._verb_since = verb, time.monotonic()
        self.status = text
        if verb:
            self.in_window_thread(self._start_ticking)
        self.app.invalidate()

    def greet(self) -> None:
        self.move, self._opened = fun.any_move(), time.monotonic()
        self.in_window_thread(self._start_ticking)

    def ready(self) -> None:
        self.busy = False
        self.app.invalidate()

    def in_window_thread(self, action) -> None:
        try:
            self.app.loop.call_soon_threadsafe(action)
        except (AttributeError, RuntimeError):  # the window is already closed
            pass

    def close(self) -> None:
        self.in_window_thread(self._exit)

    @contextmanager
    def step_aside(self, note: str) -> Iterator[None]:
        """Leave the terminal to another program, which asks the user something, and come back."""
        away, returned, done = threading.Event(), threading.Event(), asyncio.Event()

        async def leave():
            try:
                with set_app(self.app):  # this was started from a thread that does not know it
                    async with in_terminal():
                        away.set()
                        await done.wait()
            finally:
                returned.set()

        self.in_window_thread(lambda: self.app.create_background_task(leave()))
        while not away.wait(0.1):
            if self.closing:
                raise Stopped
        self.output.write(f"{note}\n")
        self.output.flush()
        modes = self._terminal_modes()
        try:
            yield
        finally:
            if modes:  # a program that was ended at its question leaves the terminal without echo
                termios.tcsetattr(self.app.input.fileno(), termios.TCSAFLUSH, modes)
            self.in_window_thread(done.set)
            while not returned.wait(0.1) and not self.closing:
                pass

    def _terminal_modes(self) -> list | None:
        try:
            return termios.tcgetattr(self.app.input.fileno()) if termios else None
        except (termios.error, OSError, NotImplementedError):  # not a terminal
            return None

    def terminal_clipboard(self, text: str) -> None:
        """Ask the terminal itself to fill the clipboard (OSC 52); works over SSH too."""
        code = base64.b64encode(text.encode("utf-8", "replace")).decode()
        def send():
            self.output.write_raw(f"\x1b]52;c;{code}\x07")
            self.output.flush()
        self.in_window_thread(send)

    # ------------------------------------------------------------ motion

    @property
    def can_move(self) -> bool:
        return self.app.color_depth != ColorDepth.DEPTH_1_BIT  # also when NO_COLOR is set

    def since_opening(self) -> float:
        return time.monotonic() - self._opened if self._opened and self.can_move else -1

    def _start_ticking(self) -> None:
        if not self._ticking and self.can_move:
            self._ticking = True
            self.app.create_background_task(self._tick())

    async def _tick(self) -> None:
        """Redraw regularly, but only while something moves."""
        pause = 0.2 if over_ssh() else 0.1
        try:
            while self.verb or 0 <= self.since_opening() <= fun.move_seconds(self.move):
                self.app.invalidate()
                await asyncio.sleep(pause)
            self.app.invalidate()
        finally:
            self._ticking = False

    # ------------------------------------------------------------ drawing

    def fit(self, line: list) -> list:
        """Replace symbols that this terminal cannot show."""
        return [(f[0], f[1].translate(ASCII), *f[2:]) for f in line] if self.plain else list(line)

    @property
    def width(self) -> int:
        return self.output.get_size().columns

    def visible_rows(self, width: int, height: int) -> list[Line]:
        with self._lock:
            reading = None
            if width != self._wrapped_for:
                if self._scroll is not None and self._wrapped_for:  # stay at the same line
                    reading = max(0, bisect_right(self._row_of, self._scroll) - 1)
                self._rows, self._row_of, self._wrapped_for = [], [], width
            for line in self._lines[len(self._row_of):]:
                self._row_of.append(len(self._rows))
                self._rows += wrap(line, width)
            if reading is not None:
                self._scroll = self._row_of[reading] if reading < len(self._row_of) else None
            last = max(0, len(self._rows) - height)
            start = self._scroll
            if start is None:  # the end, but a long result is read from its beginning
                start = (self._row_of[self._result_start]
                         if self._result_start < len(self._row_of) else last)
            self._top, self._height = min(start, last), height
            return self._rows[self._top:self._top + height]

    def scroll(self, rows: int) -> None:
        last = max(0, len(self._rows) - self._height)
        self._scroll = self._top = max(0, min(last, self._top + rows))

    def wheel(self, event):
        if event.event_type == MouseEventType.SCROLL_UP:
            self.scroll(-WHEEL_ROWS)
        elif event.event_type == MouseEventType.SCROLL_DOWN:
            self.scroll(WHEEL_ROWS)
        else:
            return NotImplemented
        return None

    @property
    def in_shell_mode(self) -> bool:
        return self.buffer.text.lstrip().startswith("!")

    def mark_end(self) -> int:
        """Where the command starts in the text. The ! before it is shown as the prompt."""
        return self.buffer.text.index("!") + 1 if self.in_shell_mode else 0

    def _stay_behind_the_mark(self) -> None:
        """Text typed in front of a ! that is not in the text on screen would end the shell mode."""
        if self.buffer.cursor_position < self.mark_end():
            self.buffer.cursor_position = self.mark_end()

    def _prompt(self) -> list:
        return self.fit([(self._box_style(), " ! ") if self.in_shell_mode else ("class:accent", " \u276f ")])

    def _text_changed(self) -> None:
        self.leaving = False
        self._stay_behind_the_mark()
        if not self.in_shell_mode:
            self._mark_typed = False
        elif self.buffer.text.strip() in self.shell.typed_commands:  # from the history
            self._mark_typed = True

    def _box_style(self) -> str:
        """The input box changes its color when Enter would run a shell command, to red for root."""
        return "class:border" if not self.in_shell_mode else "class:bad" if self.shell.root else "class:shell"

    def _box_top(self) -> list:
        title = "\u2500 shell " if self.in_shell_mode and self.width > 14 else ""
        sign = self._remote_sign(self.width - len(title) - 6)
        line = "\u2500" * max(0, self.width - 2 - len(title) - sum(len(text) for _, text in sign))
        return self.fit([("", "\u256d" + title + line), *sign, ("", "\u256e")])

    def _remote_sign(self, room: int) -> list:
        """Whose machine the commands run on. In the edge of the box it is always visible, also
        during a scan, and nothing has to move for it."""
        machine = self.shell.machine
        if not machine:
            return []
        lost = "" if machine.connected else " (not connected)"
        start = f"{fun.SATELLITE} " if self.shell.fun and not self.plain and room >= 24 else "remote: "
        name = clean(machine.target, max(4, room - len(start + lost)))
        style = "class:bad" if lost else "class:remote"
        return [("", " "), (style, start + name + lost), ("", " \u2500")]

    def _divider(self) -> list:
        """An empty row between the results and the choices. It becomes a line when more follows
        below: long results open at their first line, so that is easy to miss. A click on it goes
        to the end."""
        below = max(0, len(self._rows) - self._top - self._height)
        if not below:
            return [("", " " * (self.width - 1), self.wheel)]
        text = f"\u2500\u2500 \u2193 {below:,} more line{'s' * (below > 1)} "[:self.width]

        def to_the_end(event):
            if event.event_type == MouseEventType.MOUSE_UP:
                self.scroll(len(self._rows))
                return None
            return self.wheel(event)

        return self.fit([("class:warn", text, to_the_end),
                         ("class:border", "\u2500" * (self.width - len(text)), self.wheel)])

    def _status_line(self) -> list:
        if self.leaving:
            return [("class:warn", "  Press Ctrl+C again to leave")]
        if self.status:
            if self.verb:
                verb = self.verb + "\u2026"
                since = time.monotonic() - self._verb_since if self.can_move else -1
                shown = fun.shine(verb, since) if since >= 0 else [("class:shine", verb)]
                return self.fit([("", "  "), *shown,
                                 ("", "  " + clean(self.status, max(10, self.width - len(verb) - 7)))])
            return self.fit([("class:accent", "  " + clean(self.status, max(10, self.width - 3)))])
        left = ("Enter run  Tab complete  Esc leave" if self.in_shell_mode else
                "Enter confirm  Tab complete  \u2191\u2193 history  Esc clear" if self.buffer.text else
                "\u2191\u2193 choose  Enter confirm  Esc back  / commands  ! shell")
        right = clean(self.shell.summary, max(10, self.width - 4))
        root = "root \u00b7 " if self.shell.root else ""
        folder = clean(self.shell.folder_name()) + " \u00b7 "
        if self.width - len(left) - len(root + folder + right) < 6:
            folder = ""  # the first to go in a narrow window
        space = self.width - len(root + right) - 6
        left = left if len(left) <= space else "/ commands" if space >= 10 and not self.in_shell_mode else ""
        gap = " " * max(2, self.width - len(left) - len(root + folder + right) - 4)
        return self.fit([("class:dim", "  " + left + gap), ("class:bad", root), ("class:dim", folder), ("", right)])

    def _menu(self) -> list:
        rows = (self.output.get_size().rows - 9 - self._has_room()) // 2
        return self.fit(self.shell.menu.render(self.width, rows, self._clickable, not self.buffer.text)[:-1])

    def _has_room(self) -> bool:
        return self.output.get_size().rows >= SPACE_FROM

    def _clickable(self, chosen: Option):
        def handler(event):
            if event.event_type == MouseEventType.MOUSE_UP:
                self._decide("option", chosen)
                return None
            return self.wheel(event)
        return handler

    def _completions(self) -> list:
        state = self.buffer.complete_state
        if not state:
            return []
        at = state.complete_index
        top = max(0, min((at or 0) - 4, len(state.completions) - 8))
        out = []
        for i, c in enumerate(state.completions[top:top + 8], top):
            # An earlier shell command may be long, and its end is what tells it from the next one.
            room = max(40, self.width - 18) if self.in_shell_mode else 40
            out.append(("class:accent" if i == at else "", f"  {clean(c.display_text, room):<26}"))
            out.append(("class:dim", "  " + clean(c.display_meta_text, max(10, self.width - 32))))
            out.append(("", "\n"))
        return self.fit(out[:-1])

    # ------------------------------------------------------------ keys

    def _decide(self, kind: str, value=None) -> bool:
        """Hand a decision to the shell, unless it is still busy with the last one."""
        if self.busy:
            return False
        self.busy = True
        self.leaving = False
        self.events.put((kind, value))
        return True

    def _exit(self) -> None:
        if self.app.future and not self.app.future.done():
            self.app.exit()

    def _interrupt(self) -> None:
        if self.scanning and not self.stop:
            self.stop = True
            self.status, self.verb = "Stopping...", ""
        elif self.buffer.text:
            self.buffer.reset()
        elif self.leaving:
            self._exit()
        else:
            self.leaving = True

    def _enter(self) -> None:
        buffer, menu = self.buffer, self.shell.menu
        completion = buffer.complete_state and buffer.complete_state.current_completion
        if completion:
            command = None if self.in_shell_mode else self.shell.commands.get(buffer.text.strip()[1:])
            if command is None or command.argument.isupper() and command.argument[0] != "[":
                # A path or a command that needs more: accept it and keep typing.
                buffer.complete_state = None
                if command:
                    buffer.insert_text(" ")
                return
        text = buffer.text.strip()
        if text:
            if self._decide("text" if self._mark_typed or not self.in_shell_mode else "untyped", text):
                # A paste marker means nothing once its text is loaded.
                buffer.reset(append_to_history=not PASTE.search(text))
        elif menu.current and not self.scanning:
            self._decide("option", menu.current)

    def _keys(self) -> KeyBindings:
        keys, buffer = KeyBindings(), self.buffer
        empty = Condition(lambda: not buffer.text)
        completing = Condition(self._is_completing)

        def move(step: int) -> None:
            menu = self.shell.menu
            if completing():
                (buffer.complete_next if step > 0 else buffer.complete_previous)()
            elif buffer.text or not menu.options:
                (buffer.history_forward if step > 0 else buffer.history_backward)()
            else:
                menu.move_row(step)

        keys.add("enter")(lambda event: self._enter())
        keys.add("up")(lambda event: move(-1))
        keys.add("down")(lambda event: move(1))
        keys.add("left", filter=empty)(lambda event: self.shell.menu.move_column(-1))
        keys.add("right", filter=empty)(lambda event: self.shell.menu.move_column(1))
        keys.add("c-p")(lambda event: buffer.history_backward())
        keys.add("c-n")(lambda event: buffer.history_forward())
        keys.add("pageup")(lambda event: self.scroll(2 - self._height))
        keys.add("pagedown")(lambda event: self.scroll(self._height - 2))
        keys.add("s-up")(lambda event: self.scroll(-1))
        keys.add("s-down")(lambda event: self.scroll(1))
        keys.add("home", filter=empty)(lambda event: self.scroll(-len(self._rows)))
        keys.add("end", filter=empty)(lambda event: self.scroll(len(self._rows)))
        keys.add("c-c")(lambda event: self._interrupt())
        keys.add("<sigint>")(lambda event: self._interrupt())
        keys.add("c-d", filter=empty)(lambda event: self._exit())

        @keys.add("tab")
        def _(event):
            if not buffer.text:
                self.shell.menu.move_any(1)
            elif completing():
                buffer.complete_next()
            else:
                buffer.start_completion(insert_common_part=True)

        @keys.add("s-tab")
        def _(event):
            if completing():
                buffer.complete_previous()
            elif not buffer.text:
                self.shell.menu.move_any(-1)

        @keys.add("escape", eager=True)  # do not wait to see whether an Alt shortcut follows
        def _(event):
            if buffer.complete_state:
                buffer.cancel_completion()
            elif buffer.text:
                buffer.reset()
            else:
                self._decide("back")

        @keys.add("backspace")
        def _(event):
            before = buffer.document.text_before_cursor
            marker = next((m for m in PASTE.finditer(before) if m.end() == len(before)), None)
            buffer.delete_before_cursor(len(marker[0]) if marker else 1)

        @keys.add("!")
        def _(event):
            at_start = not buffer.document.text_before_cursor.strip()
            buffer.insert_text("!")
            self._mark_typed = self._mark_typed or at_start

        @keys.add(Keys.BracketedPaste)
        def _(event):
            buffer.insert_text(self.shell.pasted(event.data))

        return keys

    def _is_completing(self) -> bool:
        return self.buffer.complete_state is not None and bool(self.buffer.complete_state.completions)

    # ------------------------------------------------------------ layout

    def _application(self, input) -> Application:
        def symbol(char):
            return char.translate(ASCII) if self.plain else char

        def bottom():
            return VSplit([Window(width=1, char=symbol("\u2570")), Window(char=symbol("\u2500")),
                           Window(width=1, char=symbol("\u256f"))], height=1, style=self._box_style)

        def side():
            return Window(width=1, char=symbol("\u2502"), style=self._box_style)

        completing = Condition(self._is_completing)
        has_menu = Condition(lambda: bool(self.shell.menu.options) and not self.scanning)
        hint = AfterInput(lambda: [("class:dim", self.shell.input_hint() if self.buffer.text in ("", "!") else "")])
        entry = BufferControl(self.buffer, input_processors=[HideMark(self), hint])

        blank = FormattedTextControl(lambda: [("", " " * (self.width - 1), self.wheel)])
        root = HSplit([
            Window(OutputPane(self), height=Dimension(min=1, weight=1)),
            Window(FormattedTextControl(self._divider), height=1),
            # Suggestions take the menu's place, so the input box never moves.
            ConditionalContainer(Window(FormattedTextControl(self._completions), dont_extend_height=True),
                                 completing),
            ConditionalContainer(Window(FormattedTextControl(self._menu), dont_extend_height=True),
                                 has_menu & ~completing),
            ConditionalContainer(Window(blank, height=1), Condition(self._has_room) & (has_menu | completing)),
            Window(FormattedTextControl(self._box_top), height=1, style=self._box_style),
            VSplit([side(), Window(FormattedTextControl(self._prompt), width=3),
                    Window(entry, height=1), side()]),
            bottom(),
            Window(FormattedTextControl(self._status_line), height=1),
        ])
        app: Application = Application(
            layout=Layout(root, focused_element=entry), key_bindings=self._keys(), style=STYLE,
            full_screen=True, mouse_support=Condition(lambda: self.shell.mouse), input=input,
            output=self.output)
        app.ttimeoutlen = 0.05  # react to Esc at once
        return app


def copy_to_clipboard(text: str) -> bool:
    """Fill the desktop's clipboard. False when there is no tool for it."""
    if over_ssh():  # the clipboard that matters is on the user's own computer
        return False
    if os.name == "nt" or shutil.which("clip.exe"):  # Windows, also from inside WSL
        command, data = ["clip" if os.name == "nt" else "clip.exe"], text.encode("utf-16-le", "replace")
    else:
        data = text.encode("utf-8", "replace")
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
            command = ["wl-copy"]
        elif os.environ.get("DISPLAY") and shutil.which("xclip"):
            command = ["xclip", "-selection", "clipboard"]
        elif os.environ.get("DISPLAY") and shutil.which("xsel"):
            command = ["xsel", "-ib"]
        else:
            return False
    try:
        return subprocess.run([program(command[0]), *command[1:]], input=data, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
