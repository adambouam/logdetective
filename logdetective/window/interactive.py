"""The interactive mode: what each command does. The window itself is in screen.py."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from prompt_toolkit import print_formatted_text
from prompt_toolkit.completion import Completer, Completion, PathCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.output import create_output

from logdetective import __version__
from logdetective.finding.analysis import Suspect
from logdetective.finding.timeline import Pattern
from logdetective.output import hints
from logdetective.output.report import OutputError, check_output, clean
from logdetective.reading import docker, events, journal
from logdetective.reading.docker import Container
from logdetective.reading.remote import LoginNeeded, Machine, RemoteError, known_machines
from logdetective.reading.timestamps import format_utc, parse_tz
from logdetective.window import fun, shell
from logdetective.window.screen import MENU_ROWS, PASTE, STYLE, Menu, Option, Screen, copy_to_clipboard, option
from logdetective.window.session import (Investigation, Line, Stopped, level_piece, looks_like_log,
                                         looks_like_path, plural, split_paths)

REPORT_NAME, DEMO_NAME = "logdetective-report.html", "logdetective-demo"
AI_NOTE = "Masking is best effort: read it before you paste it."
MAX_LISTED = 200


@dataclass
class Command:
    name: str
    argument: str
    help: str
    run: Callable[[str], "Menu | None"]


class Quit(Exception):
    pass


class Shell:
    """Reads what the user enters, runs it, prints the result and offers the next menu."""

    def __init__(self, case: Investigation, input=None, output=None, open_file=None, copy_text=None):
        self.case = case
        self.output = output or create_output(stdout=sys.stdout)
        self.open_file = open_file or open_in_browser
        self.copy_text = copy_text or copy_to_clipboard
        self.mouse = True
        self.fun = fun.wanted()
        self._first_verb = 0
        self.pastes: dict[int, str] = {}
        self._paste_count = 0
        self._outdated = False  # set when the data changed, so earlier menus no longer fit
        self.menu = Menu()
        self.previous: list[Menu] = []
        self.waiting_for_id = False
        self.summary = ""  # what is loaded, for the status line
        self.saved: list[Path] = []
        self._copyable = ""
        self._last_folder = ""  # where '!cd -' goes
        self.machine: Machine | None = None  # where commands run and paths are, or None for this computer
        self._here_is_root = shell.is_root()  # worth knowing before running a shell command
        self._machines: list[Machine] = []  # all of this session: logs are read again after leaving one
        self._root_allowed = False
        self._root_question: Menu | None = None  # belongs to one command, so it is asked and forgotten
        self.typed_commands: set[str] = set()  # they may be repeated from the history
        self._output: shell.Kept | None = None  # of the last command, until the next one
        self._crash: BaseException | None = None
        self.screen = Screen(self, input, self.output, ShellCompleter(self), InMemoryHistory())
        self.commands = {c.name: c for c in (
            Command("scan", "PATH", "Load a file, folder or glob", self.cmd_scan),
            Command("journal", "[PERIOD]", "Load the system journal, such as 2h, 7d or boot", self.cmd_journal),
            Command("events", "[PERIOD]", "Load the Windows event log, such as 2h, 7d or boot", self.cmd_events),
            Command("docker", "[NAME [PERIOD]]", "Load the logs of containers, such as shop 2h", self.cmd_docker),
            Command("remote", "[USER@HOST]", "Run commands and read logs there; off comes back", self.cmd_remote),
            Command("suspects", "", "What probably caused the outage", self.cmd_suspects),
            Command("errors", "", "Most frequent errors", lambda _: self.list_patterns(True)),
            Command("patterns", "", "All message patterns", lambda _: self.list_patterns(False)),
            Command("trace", "ID", "Follow one request through all files", self.cmd_trace),
            Command("service", "NAME", "Show one service only", self.cmd_service),
            Command("level", "NAME", "Show one level only", self.cmd_level),
            Command("time", "FROM-TO", "Show a time range, such as 10:10-10:20 or spike", self.cmd_time),
            Command("reset", "", "Remove all filters", self.cmd_reset),
            Command("report", "[FILE]", "Write the HTML report and open it", self.cmd_report),
            Command("files", "", "Files read and lines skipped", self.cmd_files),
            Command("lookback", "MINUTES", "How long before a spike to look for causes", self.cmd_lookback),
            Command("tz", "ZONE", "Zone of timestamps that name none, such as +02:00", self.cmd_tz),
            Command("reload", "", "Read all files again", self.cmd_reload),
            Command("new", "", "Forget everything and start over", self.cmd_new),
            Command("demo", "", "Try it on sample logs with a known cause", self.cmd_demo),
            Command("copy", "[ai [FILE.md]]", "Copy the last result; ai copies evidence for an AI chat",
                    self.cmd_copy),
            Command("mouse", "", "Turn the mouse off to select text, or on again", self.cmd_mouse),
            Command("fun", "", "Turn the mascot and the shining words off, or on again", self.cmd_fun),
            Command("help", "", "Show all commands", self.cmd_help),
            Command("exit", "", "Leave", self.cmd_exit),
        )}

    # ------------------------------------------------------------ main loop

    def run(self, paths: list[str] = (), sources: list = (), title: str = "") -> int:
        """Show the window until the user leaves. Commands run in a thread of their own. `sources`
        are read at the start like the paths, and `title` says what they are."""
        worker = threading.Thread(target=self._work, args=(list(paths), list(sources), title), daemon=True)
        # With Python's normal 5 ms, a scan that reads files can keep the window waiting for
        # seconds: every read restarts the time after which it must let the other thread run.
        # Not less than 1 ms: Windows rounds that down to 0, and on one processor core the threads
        # then do nothing but interrupt each other.
        interval = sys.getswitchinterval()
        sys.setswitchinterval(0.001)
        signals = self._watch_signals()
        try:
            self.screen.app.run(pre_run=worker.start)
        except EOFError:  # the terminal is gone
            pass
        finally:
            self.screen.closing = True
            self.screen.events.put(("quit", None))
            worker.join(timeout=3)
            shell.stop_all()
            for machine in self._machines:
                machine.close()
            sys.setswitchinterval(interval)
            for number, handler in signals.items():
                signal.signal(number, handler)
        if self._crash:
            raise self._crash
        if not worker.is_alive():
            self.farewell()
        return 0

    def _watch_signals(self) -> dict:
        """Leave no shell command behind when the terminal is closed or logdetective is ended."""
        if threading.current_thread() is not threading.main_thread():
            return {}

        def end(number, _):
            self.screen.closing = True
            if number == signal.SIGTERM:
                self.screen.close()
                return
            shell.stop_all()  # the terminal is gone, so there is no window to close
            for machine in self._machines:
                machine.close()
            signal.signal(number, signal.SIG_DFL)
            os.kill(os.getpid(), number)

        return {number: signal.signal(number, end)
                for number in (signal.SIGTERM, getattr(signal, "SIGHUP", None)) if number}

    def _work(self, paths: list[str], sources: list, title: str) -> None:
        try:
            self.menu = self.home()
            self.banner()
            if self.fun:
                self.screen.greet()
            if paths or sources:
                self.echo(" ".join(filter(None, [title, *paths])))
                self._perform(lambda: self.load(lambda: self.case.add(paths, sources)))
            while True:
                self.summary = self.describe()
                self.screen.ready()
                kind, value = self.screen.events.get()
                if kind == "quit":
                    break
                if kind == "back":
                    self.waiting_for_id = False
                    if self.previous:
                        self.menu = self.previous.pop()
                elif kind == "option":
                    self.waiting_for_id = False
                    self.echo(value.text)
                    self._perform(value.action)
                else:
                    self.echo(value)
                    self._perform(lambda: self.submit(value, typed=kind == "text"))
        except Quit:
            pass
        except BaseException as exc:  # shown once the window is closed
            self._crash = exc
        finally:
            self.screen.close()

    def describe(self) -> str:
        if not self.case.loaded:
            return "Nothing loaded"
        filters = self.case.filter_text()
        return " \u00b7 ".join([plural(sum(1 for s in self.case.stats if s.entries), "source"),
                                plural(len(self.case.analysis.spikes), "spike"),
                                *([f"Filter: {filters}"] if filters else [])])

    def farewell(self) -> None:
        """The window is gone after leaving, so repeat what matters in the normal terminal."""
        lines: list[Line] = []
        if self.case.loaded:
            lines.append([("class:strong", "logdetective"), ("", f"  {self.case.timeline.count:,} entries, "
                          f"{plural(len(self.case.analysis.spikes), 'error spike')}")])
            spike = self.case.spike
            if spike and spike.suspects:
                top = spike.suspects[0]
                lines.append([("", f"Top suspect for the spike at {format_utc(spike.onset)} UTC: "),
                              ("class:strong", f"[{top.score}] "),
                              ("", f"{clean(top.pattern.service, 40)}: {clean(top.template, 200)}")])
        lines += [[("", f"Saved: {clean(str(path))}")] for path in dict.fromkeys(self.saved)]
        command = hints.fetch(list(dict.fromkeys(self.saved)))
        if command:
            lines.append([("", "Copy to your computer, from there:  "), ("class:strong", clean(command))])
        for line in lines:
            print_formatted_text(FormattedText(self.screen.fit(line)), style=STYLE, output=self.output)

    def _perform(self, action) -> None:
        self._outdated = self._keep_copy = False
        question, self._root_question = self._root_question, None
        if question and self.menu is question:  # Enter must never answer it for a later command
            self.menu = self.previous.pop() if self.previous else self.home()
        menu = self._attempt(action)
        if self._outdated:  # Esc must not lead back to patterns and numbers that are gone
            self.previous = []
            self.menu = menu or (Menu("", [], self.main_buttons()) if self.case.loaded else self.home())
        elif menu is not None:
            self.previous = (self.previous + [self.menu])[-20:]
            self.menu = menu
        if not self._keep_copy:
            choices = [o.text for o in menu.items] if menu else []
            self._copyable = "\n".join([self.screen.result_text(), *([menu.title, *choices] if choices else [])])

    def _attempt(self, action) -> Menu | None:
        try:
            return action()
        except (ValueError, OutputError) as exc:
            self.error(str(exc))
            return
        except OSError as exc:
            self.error(f"{exc.strerror or exc}: {exc.filename}" if exc.filename else str(exc))
            return
        except Quit:
            raise
        except Exception as exc:  # a bug must not throw away a long scan
            self.error(f"Unexpected problem ({type(exc).__name__}: {exc})."
                       + (" Your logs are still loaded." if self.case.loaded else ""))
        return None

    def submit(self, text: str, typed: bool = True) -> Menu | None:
        """Decide what the user meant. Order matters: the most explicit form wins. `typed` is False
        when the text starts with a ! that was pasted."""
        text = text.strip()
        waiting, self.waiting_for_id = self.waiting_for_id, False
        if not text:
            return None
        numbers = [int(n) for n in PASTE.findall(text)]
        if text.startswith("!") or any(re.fullmatch("!.*", self.pastes.get(n, "")) for n in numbers):
            if numbers or not typed:
                raise ValueError("Pasted lines are never run. To run a command, type ! yourself, then type or "
                                 "paste the command on one line.")
            self.typed_commands.add(text)
            return self.cmd_shell(text[1:].strip())
        pasted = [self.pastes.pop(n) for n in numbers if n in self.pastes]
        if pasted:
            return self.load(lambda: self.case.add_paste("\n".join(pasted)))
        if numbers:
            raise ValueError("That pasted text is no longer available. Paste it again.")

        name, _, rest = text.partition(" ")
        command = self.find_command(name) if name.startswith("/") else None
        if command and (name[1:] == command.name or self.machine or not split_paths(text)):
            return command.run(rest.strip())
        if text.lower() in ("exit", "quit", "help", "?"):
            return self.commands["help" if text.lower() in ("help", "?") else "exit"].run("")
        like_a_path = re.search(r"[\\/.*]", text)
        if waiting and not (like_a_path and (self.machine.connected if self.machine else split_paths(text))):
            return self.cmd_trace(text)
        if text.isdigit() and 0 < int(text) <= len(self.menu.items):
            return self.menu.items[int(text) - 1].action()

        # Once logs are loaded, a bare word is a search even if a file has that name.
        if self.machine:
            surely = looks_like_path(text) or not self.case.loaded
            # Without a connection a search must not have to wait for one.
            if not looks_like_log(text) and (surely or like_a_path and self.machine.connected):
                try:
                    return self.load_there(text, all_of_them=True)
                except ValueError as exc:  # there are no such files
                    if waiting:
                        return self.cmd_trace(text)
                    if surely:
                        raise ValueError(self._maybe_here(exc, text)) from None
        elif not self.case.loaded or like_a_path:
            paths = split_paths(text)
            if paths:
                return self.load(lambda: self.case.add_files(paths))
        if looks_like_path(text):
            if re.fullmatch(r"/\w+", name):
                raise ValueError(f"Unknown command or missing file: {name}. Type /help for commands.")
            raise ValueError(f"Nothing found at: {text}")
        if looks_like_log(text):
            return self.load(lambda: self.case.add_paste(text))
        return self.search(text)

    def find_command(self, name: str) -> Command | None:
        """Accept a full name or an unambiguous beginning, such as /tr for /trace."""
        name = name[1:].lower()
        if name in self.commands:
            return self.commands[name]
        close = [c for n, c in self.commands.items() if name and n.startswith(name)]
        return close[0] if len(close) == 1 else None

    # ------------------------------------------------------------ printing

    def print(self, lines: list[Line]) -> None:
        self.screen.append(lines)

    def say(self, text: str, style: str = "") -> None:
        self.print([[(style, clean(text))]])

    def error(self, text: str) -> None:
        self.print([[("class:bad", "! "), ("", clean(text))]])

    def echo(self, text: str) -> None:
        self.print([[]])
        self.screen.begin_result()
        where = [("class:command.where", f"{clean(self.machine.target, 40)} ")] if (
            self.machine and text.startswith("!")) else []
        self.print([[("class:command.mark", "\u276f "), *where, ("class:command", clean(text, 500))]])

    def banner(self) -> None:
        columns = self.output.get_size().columns
        if self.fun and columns >= 78:
            texts = [[("class:strong", f"logdetective {__version__}")],
                     [("", "Finds what caused an outage in your logs.")],
                     [("", "Drop a file or folder, paste logs, or type / for commands.")],
                     [("class:dim", "Not an AI: commands and text search, all on this computer.")]]
            self.print([[*art, ("", "   "), *text] for art, text in zip(fun.MASCOT, texts)])
            return
        rows = [f"logdetective {__version__}", "Finds what caused an outage in your logs.",
                "Drop a file or folder here, paste log lines, or type / for commands.",
                "This is not an AI: it runs commands and searches text, all on this computer."]
        width = min(max(map(len, rows)) + 4, max(20, columns - 1))
        border = "class:border"
        self.print([[(border, "\u256d" + "\u2500" * (width - 2) + "\u256e")]]
                   + [[(border, "\u2502 "), ("class:strong" if i == 0 else "",
                                              clean(r, width - 4).ljust(width - 4)), (border, " \u2502")]
                      for i, r in enumerate(rows)]
                   + [[(border, "\u2570" + "\u2500" * (width - 2) + "\u256f")]])

    @property
    def width(self) -> int:
        return self.output.get_size().columns

    # ------------------------------------------------------------ menus and views

    def home(self) -> Menu:
        if self.machine:
            machine, folder = self.machine, self.machine.folder
            folder = "/var/log" if folder in (machine.home, "/") else folder  # all of these would be too much
            return Menu("", [], [
                option(f"Scan {clean(folder, 30)}", lambda: self.load_there(shlex.quote(folder))),
                *([option("System journal", lambda: self.cmd_journal(""))] if machine.has_journal else []),
                self._leave_button(), option("Help", lambda: self.cmd_help(""))])
        return Menu("", [], [
            option("Scan this folder", lambda: self.load(lambda: self.case.add_files(["."]))),
            option("Try the demo", lambda: self.cmd_demo("")),
            *([option("System journal", lambda: self.cmd_journal(""))] if journal.available() else []),
            *([option("Event log", lambda: self.cmd_events(""))] if events.available() else []),
            option("Help", lambda: self.cmd_help("")), option("Exit", lambda: self.cmd_exit(""))])

    def need_logs(self) -> None:
        if not self.case.loaded:
            raise ValueError("Load some logs first: drop a file or folder here, or type its path.")

    def load(self, action) -> Menu | None:
        """Run a scan with a progress line. Ctrl+C keeps what was read so far."""
        self.case.on_progress = self._progress
        self._scan_started = time.monotonic()
        self._outdated = True
        with self._scanning():
            messages = action()
        for message in messages:
            self.say(message, "class:warn")
        if not self.case.stats:
            if not messages:
                self.say("There are no files to read there.", "class:warn")
            return None
        return self.cmd_suspects("")

    @contextmanager
    def _scanning(self, verb: str = ""):
        """While this runs, Ctrl+C stops the scan at its next progress report. The verb is shown
        in place of the usual ones."""
        self._verb, self._first_verb = verb, fun.any_verb()
        self.case.on_analysis = lambda: self._show_progress("", fun.RANKING)
        self.screen.stop = False
        self.screen.scanning = True
        self._show_progress("")
        try:
            yield
        finally:
            self.screen.scanning = False
            self.screen.show_status("")

    def _progress(self, stats) -> None:
        if self.screen.stop or self.screen.closing:
            raise Stopped
        time.sleep(0.001)  # whatever the scan does, the window gets a turn here
        seconds = time.monotonic() - self._scan_started
        name = clean(self.case._hide(stats.path), max(12, self.width - (76 if self.fun else 50)))
        self._show_progress(f"{name}: {stats.lines:,} lines, {seconds:.0f}s (Ctrl+C stops)")

    def _show_progress(self, text: str, verb: str = "") -> None:
        if self.fun:
            verb = verb or self._verb or fun.reading_verb(self._first_verb, time.monotonic() - self._scan_started)
            self.screen.show_status(text or " ", verb)
        else:
            self.screen.show_status(f"Reading {text}" if text else "Working..." if verb else "Reading...")

    def main_buttons(self) -> list[Option]:
        buttons = []
        if self.case.analysis.spikes:
            buttons.append(option("Suspects", lambda: self.cmd_suspects("")))
        return buttons + [
            option("Errors", lambda: self.list_patterns(True)),
            option("Trace a request", lambda: self.cmd_trace("")),
            option("Open report", lambda: self.cmd_report("")),
            option("Copy for AI", lambda: self.cmd_copy("ai")),
            *([self._leave_button()] if self.machine else [])]

    def pattern_option(self, p: Pattern, lead: str, suspect: Suspect | None = None) -> Option:
        return Option([("class:strong", lead), level_piece(p.level), ("class:code", f" {clean(p.service, 24)}: "),
                       ("", clean((suspect or p).template, 300))], lambda: self.show_pattern(p, suspect))

    def suspect_option(self, s: Suspect) -> Option:
        return self.pattern_option(s.pattern, f"[{s.score}] ", s)

    def show_pattern(self, p: Pattern, suspect: Suspect | None = None) -> Menu:
        self.need_logs()
        self.print(self.case.pattern_view(p, suspect))
        items = [option(f"Trace {i}", lambda i=i: self.cmd_trace(i)) for i in self.case.ids_in([p])]
        return Menu("Follow one of these requests?" if items else "", items, self.main_buttons())

    def list_patterns(self, errors_only: bool, text: str = "") -> Menu | None:
        self.need_logs()
        found = self.case.patterns(errors_only, text)
        filters = self.case.filter_text()
        scope = (f" matching '{text}'" if text else "") + (
            f" ({filters}; /reset shows all)" if filters else "")
        if not found:
            self.say(f"No {'errors' if errors_only else 'patterns'}{scope}.")
            return None
        kind = "error pattern" if errors_only else "pattern"
        self.print([[("class:strong", plural(len(found), kind)), ("", scope)]])
        if len(found) > MAX_LISTED:
            self.say(f"The menu lists the first {MAX_LISTED}.", "class:dim")
        if self.case.period and self.case.timeline.width > 1:
            self.say(f"Counted in steps of {self.case.timeline.width} seconds.", "class:dim")
        size = len(f"{found[0][1]:,}")
        return Menu("Pick one to see sample lines",
                    [self.pattern_option(p, f"{n:>{size},}x ") for p, n in found[:MAX_LISTED]],
                    self.main_buttons())

    def search(self, text: str) -> Menu | None:
        self.need_logs()
        every_line = option("Search every log line", lambda: self.cmd_trace(text))
        if self.case.patterns(text=text):
            menu = self.list_patterns(False, text)
            menu.buttons.insert(0, every_line)
            return menu
        self.say(f"No pattern or sample contains '{text}'.")
        if text.endswith("?"):
            self.say("I match text, I do not answer questions. /help lists what I can do.", "class:dim")
            return None
        return Menu("Most lines are only counted, not kept. Read the files again to look for it?",
                    [], [every_line, *self.main_buttons()])

    # ------------------------------------------------------------ commands

    def cmd_scan(self, argument: str) -> Menu | None:
        if not argument:
            raise ValueError("Write a path after /scan, such as /scan logs/")
        if self.machine:
            return self.load_there(argument)
        paths = split_paths(argument)
        if not paths:
            raise ValueError(f"Nothing found at: {argument}")
        return self.load(lambda: self.case.add_files(paths))

    def cmd_journal(self, period: str) -> Menu | None:
        if not (self.machine.has_journal if self.machine else journal.available()):
            raise ValueError("This system has no systemd journal (journalctl is missing).")
        if period:
            journal.period(period)  # complain before anything is loaded
            self.reconnect()
            return self.load(lambda: self.case.add_journal(period, self.machine))
        return self._choose_period("How much of the system journal?", self.cmd_journal)

    def cmd_events(self, period: str) -> Menu | None:
        if self.machine:
            raise ValueError("The Windows event log is only read on this computer. /remote off comes back to it.")
        if not events.available():
            raise ValueError("This system has no Windows event log. /journal loads the system journal of Linux.")
        if not period:
            return self._choose_period("How much of the Windows event log?", self.cmd_events)
        events.period(period)  # complain before anything is loaded
        return self.load(lambda: self.case.add_events(period))

    @staticmethod
    def _choose_period(question: str, command) -> Menu:
        choices = (("Last hour", "1h"), ("Last 6 hours", "6h"), ("Last 24 hours", "24h"),
                   ("Last 7 days", "7d"), ("Since the last start of this machine", "boot"))
        return Menu(question, [option(text, lambda p=p: command(p)) for text, p in choices])

    def cmd_docker(self, argument: str) -> Menu | None:
        """Load containers by name, project or service. What is missing is asked."""
        *names, last = argument.split() or [""]
        period = last if last.lower() == "all" or journal.PERIOD.fullmatch(last) else ""
        names += [] if period else [last] if last else []
        if period:
            docker.since(period.lower())  # complain before anything is asked
        self.reconnect()
        with self._scanning(fun.LISTING):
            found = docker.containers(self.machine)
        if not found:
            raise ValueError(f"There are no containers on {self.machine.label if self.machine else 'this computer'}.")
        if not names:
            return self.choose_containers(found, period)
        chosen, unknown = {}, []
        for name in names:
            meant = docker.named(name, found)
            chosen |= {c.name: c for c in meant}
            unknown += [] if meant else [name]
        if unknown:
            raise ValueError(f"No container, project or service is named {', '.join(unknown)}. /docker lists them.")
        return self.load_containers(list(chosen.values()), period)

    def choose_containers(self, found: list[Container], period: str) -> Menu:
        projects = {c.project: [other for other in found if other.project == c.project] for c in found if c.project}
        def item(name: str, about: str, chosen: list[Container]) -> Option:
            shown = clean(name, 60)
            about = clean(about, max(4, self.width - len(shown) - 12))
            return Option([("", shown), ("class:dim", f"  {about}")], lambda: self.load_containers(chosen, period))
        return Menu("Which containers?",
                    [item(f"All of {name}", plural(len(of), "container"), of) for name, of in projects.items()
                     if len(of) > 1] + [item(c.name, c.status, [c]) for c in found],
                    self.main_buttons() if self.case.loaded else self.home().buttons)

    def load_containers(self, chosen: list[Container], period: str) -> Menu | None:
        if period:
            start = docker.since(period.lower(), self.machine)
            return self.load(lambda: self.case.add_docker(chosen, start, self.machine))
        choices = (("Last hour", "1h"), ("Last 6 hours", "6h"), ("Last 24 hours", "24h"), ("Last 7 days", "7d"),
                   ("Everything", "all"))
        return Menu("How far back?", [option(text, lambda p=p: self.load_containers(chosen, p)) for text, p in choices])

    def cmd_suspects(self, _: str) -> Menu | None:
        if not self.case.stats:
            self.need_logs()
        self.print(self.case.overview(self.width))
        if not self.case.loaded:
            return None
        spike = self.case.spike
        buttons = self.main_buttons()[bool(spike):]
        if spike is None:
            errors = self.case.patterns(errors_only=True)[:MENU_ROWS]
            return Menu("Most frequent errors" if errors else "",
                        [self.pattern_option(p, f"{n:,}x ") for p, n in errors], buttons)
        if len(self.case.analysis.spikes) > 1:
            buttons.insert(0, option("Next spike", self.next_spike))
        if not spike.suspects:
            self.say("No new message pattern appeared shortly before this spike.")
        return Menu(f"What probably caused spike {self.case.spike_index + 1}?" if spike.suspects else "",
                    [self.suspect_option(s) for s in spike.suspects], buttons)

    def next_spike(self) -> Menu | None:
        self.case.spike_index = (self.case.spike_index + 1) % len(self.case.analysis.spikes)
        return self.cmd_suspects("")

    def cmd_trace(self, trace_id: str) -> Menu | None:
        self.need_logs()
        if not trace_id:
            self.waiting_for_id = True
            spike = self.case.spike
            near = [p for p, _ in spike.top_errors] if spike else [p for p, _ in self.case.patterns()]
            items = [option(i, lambda i=i: self.cmd_trace(i)) for i in self.case.ids_in(near, 6)]
            self.say("Type or paste a request ID" + (", or pick one that failed." if items else "."))
            return Menu("Requests seen in the errors" if items else "", items, self.main_buttons())
        self.case.on_progress = self._progress
        self._scan_started = time.monotonic()
        try:
            with self._scanning(fun.TRACING):
                found, dropped = self.case.trace(trace_id)
        except Stopped:
            self.say("Search stopped.")
            return None
        for name in self.case.missed:
            self.say(f"{name} could not be read completely, so entries may be missing.", "class:warn")
        if not found:
            self.say(f"No log entry mentions '{trace_id}'.")
            return None
        self.print(self.case.trace_view(trace_id, found, dropped))
        return Menu("", [], self.main_buttons())

    def _choose(self, title: str, names: list[str], action) -> Menu:
        return Menu(title, [option(n, lambda n=n: action(n)) for n in names], self.main_buttons())

    def cmd_service(self, name: str) -> Menu | None:
        self.need_logs()
        if not name:
            return self._choose("Which service?", self.case.services()[:MAX_LISTED], self.cmd_service)
        self.case.set_service(name)
        return self.list_patterns(False)

    def cmd_level(self, name: str) -> Menu | None:
        self.need_logs()
        if not name:
            return self._choose("Which level?", self.case.levels(), self.cmd_level)
        self.case.set_level(name)
        return self.list_patterns(False)

    def cmd_time(self, text: str) -> Menu | None:
        self.need_logs()
        self.case.set_period(text)
        return self.list_patterns(False)

    def cmd_reset(self, _: str) -> Menu | None:
        self.need_logs()
        self.case.reset_filters()
        self.say("All filters removed.")
        return self.cmd_suspects("")

    def cmd_report(self, name: str) -> None:
        self.need_logs()
        path = Path(name.strip("\"'") or REPORT_NAME).expanduser()
        self.case.write_html(path)
        self.saved.append(path.absolute())
        opened = self.open_file(path)
        self.print([[("class:good", "Report written: "), ("", clean(str(path.absolute())))]]
                   + ([] if opened else self.fetch_lines(path)
                      or [[("class:dim", "Open it in a browser to see it.")]]))

    def copy_for_ai(self, name: str) -> None:
        """Evidence to paste into an AI chat, or with a name, saved as a file. Nothing is sent anywhere."""
        self.need_logs()
        if name and not name.strip("\"'"):
            raise ValueError("Type /copy ai, or /copy ai FILE.md to save it as a file.")
        path = Path(name.strip("\"'")).expanduser() if name else None
        if path:
            check_output(path)  # before reading everything again, not after
        self.case.on_progress = self._progress
        self._scan_started = time.monotonic()
        try:
            with self._scanning(fun.PACKING):
                text = self.case.for_ai()
                if self.screen.stop:  # Ctrl+C after the last progress report: still a no
                    raise Stopped
        except Stopped:
            self.say("Stopped. Nothing was copied or saved.")
            return
        for machine in self.case.missed:
            self.say(f"{machine} could not be read completely, so lines may be missing.", "class:warn")
        size = plural(text.count("\n"), "line")
        if path:
            self.case.write_text(path, text)
            self.saved.append(path.absolute())
            self.print([[("class:good", f"Saved {size} for an AI chat: "), ("", clean(str(path.absolute())))],
                        *self.fetch_lines(path), [("class:dim", AI_NOTE)]])
        elif self.copy_text(text):
            self.say(f"Copied {size} to paste into an AI chat. {AI_NOTE}")
        else:
            self.screen.terminal_clipboard(text)
            self.say(f"Sent {size} to your terminal's clipboard. If nothing arrives, /copy ai FILE.md saves it "
                     f"as a file. {AI_NOTE}")

    def fetch_lines(self, path: Path) -> list[Line]:
        command = hints.fetch([path])
        return [[("", "To copy it to your computer, run there:")], [("class:code", clean(command))],
                [("class:dim", "If that address does not work, use the one you connect with.")]] if command else []

    def folded(self) -> Menu | None:
        """Only the row of buttons, to leave room for something to read. Esc brings the list back."""
        return Menu("", [], self.main_buttons()) if self.case.loaded and self.menu.items else None

    def cmd_files(self, _: str) -> Menu | None:
        self.print(self.case.files_view())
        return self.folded()

    def cmd_lookback(self, text: str) -> Menu | None:
        self.need_logs()
        try:
            minutes = float(text)
        except ValueError:
            minutes = 0
        if not 0 < minutes <= 100_000:
            raise ValueError("Write a number of minutes, such as /lookback 30")
        self.case.lookback = minutes * 60
        self.case.analyse(keep_spike=True)
        self._outdated = True
        return self.cmd_suspects("")

    def cmd_tz(self, name: str) -> Menu | None:
        if not name:
            raise ValueError("Write a zone, such as /tz +02:00 or /tz Europe/Paris")
        self.case.tz = parse_tz(name)
        self.say(f"Timestamps without a zone are now read as {name}. Times are still shown in UTC.")
        return self.load(self.case.reload) if self.case.stats else None

    def cmd_reload(self, _: str) -> Menu | None:
        if not self.case.stats:
            self.need_logs()
        return self.load(self.case.reload)

    def cmd_new(self, _: str) -> Menu:
        self.case.clear()
        self._outdated = True
        self.screen.clear()
        self.banner()
        self.say("Case closed. Drop a file or folder to open a new one." if self.fun else
                 "Started over. Drop a file or folder here.")
        return self.home()

    def cmd_demo(self, _: str) -> Menu | None:
        from logdetective.cli import create_demo
        create_demo(Path(DEMO_NAME))
        self.case.clear()
        self.say(f"Created logs of 3 made-up services in {DEMO_NAME}/logs. "
                 f"The real cause is in {DEMO_NAME}/ANSWER.md.")
        return self.load(lambda: self.case.add_files([str(Path(DEMO_NAME, "logs"))]))

    def cmd_copy(self, argument: str) -> None:
        self._keep_copy = True  # a second /copy copies the same result
        what, _, name = argument.strip().partition(" ")
        if what.lower() == "ai":
            return self.copy_for_ai(name.strip())
        if what:
            raise ValueError("Type /copy for the last result, or /copy ai for evidence to paste into an AI chat.")
        if not self._copyable.strip():
            raise ValueError("There is no result to copy yet.")
        size = plural(self._copyable.count("\n") + 1, "line")
        if self.copy_text(self._copyable):
            self.say(f"Copied {size}.")
        else:
            self.screen.terminal_clipboard(self._copyable)
            self.say(f"Sent {size} to your terminal's clipboard. Some terminals do not allow that.")

    def cmd_mouse(self, _: str) -> None:
        self.mouse = not self.mouse
        self.say("The mouse is on: click choices, scroll with the wheel, and hold Shift while dragging "
                 "to select text." if self.mouse else
                 "The mouse is off: drag to select text, and scroll with PgUp and PgDn. "
                 "/mouse turns it on again.")

    def cmd_fun(self, choice: str) -> None:
        if choice.lower() not in ("", "on", "off"):
            raise ValueError("Type /fun on or /fun off.")
        self.fun = choice.lower() == "on" if choice else not self.fun
        stored = fun.remember(self.fun)
        self.say(("The Log is back on duty." if self.fun else "Strictly business from now on. /fun brings The Log back.")
                 + ("" if stored else " This could not be saved, so it lasts until you leave."))

    def cmd_help(self, _: str) -> Menu | None:
        self.print([[("class:strong", "Drop or paste"), ("", " a file, folder or log lines to add them. "
                     "Any other text searches the patterns.")], []]
                   + [[("class:code", f"  /{c.name + ' ' + c.argument:<20}"), ("", c.help)]
                      for c in self.commands.values()]
                   + [[("class:code", f"  {'!COMMAND':<21}"), ("", "Run a shell command, such as !ls or !cd logs. "
                        "It can change files, unlike logdetective itself.")]]
                   + ([[("", f"  Commands, paths and /journal now mean {clean(self.machine.target, 60)}. "
                             "Reports are saved on this computer.")]] if self.machine else [])
                   + [[], [("class:dim", "Arrow keys choose, Enter confirms, Tab completes, Esc goes back, "
                                         "Ctrl+D leaves.")],
                      [("class:dim", "Scroll with the mouse wheel, PgUp and PgDn, Home and End. "
                                     "Hold Shift while dragging to select text, or use /copy.")]])
        return self.folded()

    # ------------------------------------------------------------ another machine

    def cmd_remote(self, argument: str) -> Menu | None:
        target, _, rest = argument.partition(" ")
        if not target:
            return self.choose_machine()
        if target.lower() == "off":
            return self.leave_machine()
        return self.go_to(target, rest.strip())

    def machines(self) -> dict[str, str]:
        """Those reached in this session, the latest first, then those that ssh knows by name. With where
        each leads, if that is known."""
        configured = dict(known_machines())
        used = [m.target for m in reversed(self._machines) if m.home]
        return {name: configured.get(name, "") for name in [*used, *configured]}

    def choose_machine(self) -> Menu:
        here = self.machine.target if self.machine else ""

        def item(name: str, where: str) -> Option:
            shown = clean(name, 60)
            where = clean(where, max(4, self.width - len(shown) - 12))
            return Option([("", shown), ("class:dim", f"  {where}" if where else "")], lambda: self.go_to(name))

        items = [item(name, where) for name, where in self.machines().items() if name != here]
        back = " /remote off comes back to this computer." if here else ""
        if not items:
            raise ValueError("Write a machine after /remote, such as /remote me@my-vm, or me@my-vm:2222 for another "
                             "port. Machines with a name in ~/.ssh/config are listed here." + back)
        self.say("Choose a machine, or write another one, such as /remote me@my-vm or me@my-vm:2222." + back)
        return Menu("Which machine?", items, self.main_buttons() if self.case.loaded else self.home().buttons)

    def go_to(self, target: str, rest: str = "", has_key: bool = False) -> Menu | None:
        """Connect, and then load what `rest` names there. `has_key`: ours was just added there."""
        machine = Machine(target)
        machine.stopped = lambda: self.screen.stop or self.screen.closing
        machine.on_lost = self.screen.app.invalidate
        machine.ask = lambda: self.screen.step_aside(
            f"Connecting to {clean(target, 60)}.\nThe questions come from ssh. logdetective does not see your answers.\n"
            "If it asks for a password again, the last one was wrong. Ctrl+C goes back.\n")
        try:
            self._connect(machine)
        except LoginNeeded as problem:
            return self._first_login(machine, problem, rest, has_key)
        if self.machine:
            self.machine.close()
        self.machine = machine
        self._outdated = True  # earlier menus belong to where we were
        self.say(f"Now on {target}, in {machine.folder}. Commands with ! run there, and paths are read there. "
                 "/remote off comes back.")
        if rest.split(" ")[0] == "journal":
            return self.cmd_journal(rest.removeprefix("journal").strip())
        return self.load_there(rest) if rest else self.home()

    def _first_login(self, machine: Machine, problem: LoginNeeded, rest: str, has_key: bool) -> Menu:
        """ssh has a question, and one answer would not do for all commands, as on Windows. Offer a way
        to answer it once and for all."""
        name = machine.target
        if problem.can_ask or not (problem.unknown or problem.takes_password):
            raise problem
        if has_key:
            raise RemoteError(f"{name} has your key now, but ssh could not log in with it. If the key has a passphrase, "
                              "load it with ssh-add first. Otherwise that machine may not allow keys.")
        if problem.unknown:
            self.say(f"This computer does not know {name} yet. ssh will show its fingerprint and ask whether it is the "
                     "right machine.")
            button = option("Connect for the first time", lambda: self.confirm_machine(machine, rest))
        else:
            self.say(f"{name} wants a password, and ssh would ask for it again with every command. A key replaces it: "
                     "you type the password once more, and one line is added to ~/.ssh/authorized_keys there. If you "
                     "have no key yet, one is made on this computer.")
            button = option("Set up a key", lambda: self.set_up_key(machine, rest))
        return Menu("", [], [button, *(self.main_buttons() if self.case.loaded else self.home().buttons)])

    def confirm_machine(self, machine: Machine, rest: str) -> Menu | None:
        with self._connecting(machine):
            machine.confirm()
        return self.go_to(machine.target, rest)

    def set_up_key(self, machine: Machine, rest: str) -> Menu | None:
        with self._connecting(machine):
            file, made = machine.own_key()
            if made:
                self.say(f"Made a key without a passphrase. Never give away this file: {file.with_suffix('')}")
            machine.add_key(file)
        self.say(f"Added your key to {machine.target}. From now on you need no password. To undo that, remove its line "
                 "from ~/.ssh/authorized_keys there.")
        return self.go_to(machine.target, rest, has_key=True)

    def _connect(self, machine: Machine) -> None:
        with self._connecting(machine):
            machine.connect()

    @contextmanager
    def _connecting(self, machine: Machine):
        if machine not in self._machines:
            self._machines.append(machine)
        with self._scanning(fun.CONNECTING):
            self._show_progress(f"{clean(machine.target, 60)} (Ctrl+C stops)", fun.CONNECTING)
            yield

    def reconnect(self) -> None:
        """Before anything is done there: a lost connection gets a second chance."""
        if self.machine and not self.machine.connected:
            self._connect(self.machine)

    def leave_machine(self) -> Menu:
        if not self.machine:
            raise ValueError("You are on this computer already.")
        self.machine.close()
        left, self.machine = self.machine, None
        self._outdated = True
        self.say(f"Left {left.target}. You are back on this computer, in {shell.here()}."
                 + (" The loaded logs stay." if self.case.loaded else ""))
        return Menu("", [], self.main_buttons()) if self.case.loaded else self.home()

    def _leave_button(self) -> Option:
        return option(f"Leave {clean(self.machine.target, 30)}", self.leave_machine)

    def load_there(self, text: str, all_of_them: bool = False) -> Menu | None:
        """Read files of the other machine. Raises ValueError when there are none by that name, or not
        `all_of_them`."""
        try:
            words = shlex.split(text)
        except ValueError:  # an open quote
            words = [text]
        self.reconnect()
        machine, outdated = self.machine, self._outdated
        try:
            return self.load(lambda: self.case.add_remote(machine, words, all_of_them))
        except (ValueError, OSError):  # nothing was loaded, so the menus still fit
            self._outdated = outdated
            raise

    def _maybe_here(self, problem: ValueError, text: str) -> str:
        """The path of a file that was dropped into the window belongs to this computer."""
        return f"{problem}" + (". It is on this computer: type /remote off first, then try again."
                               if split_paths(text) else "")

    # ------------------------------------------------------------ shell commands

    @property
    def root(self) -> bool:
        """Do commands run as root, wherever they run now?"""
        return self.machine.root if self.machine else self._here_is_root

    def cmd_shell(self, command: str) -> Menu | None:
        if not command:
            raise ValueError("Write a command after the !, such as !ls or !cd logs")
        if self.machine and command in ("exit", "logout"):
            return self.leave_machine()
        self.reconnect()
        if self.machine and shell.is_cd(command):
            with self._scanning(fun.MOVING):
                self.machine.change_folder(shell.cd_words(command))
            return self.say(f"Now in {self.machine.folder} on {self.machine.target}")
        if shell.is_cd(command):
            return self.change_folder(shell.cd_target(command, self._last_folder))
        program = shell.full_screen_program(command)
        if program:
            raise ValueError(f"{program} needs a whole terminal. Run it in a normal terminal window.")
        machine = self.machine
        if self.root and not (machine.root_allowed if machine else self._root_allowed):
            def allowed():
                if machine:
                    machine.root_allowed = True
                else:
                    self._root_allowed = True
                return self.run_shell(command)
            who = f"You are root on {clean(machine.target, 60)}" if machine else "logdetective runs as root"
            self._root_question = Menu(
                f"{who}, so this command would run as root: {clean(command, 200)}" if machine else
                f"{who}, so this command would too: {clean(command, 200)}",
                [], [option("Run it as root", allowed)])
            return self._root_question
        return self.run_shell(command)

    def run_shell(self, command: str) -> Menu | None:
        screen, began = self.screen, time.monotonic()
        if self._output:
            self._output.forget()
        try:
            output = shell.Kept(command, self.machine)
        except OSError:  # no room for a temporary file, just when df -h is needed most
            output = None
        self._output = output
        screen.stop, screen.scanning = False, True
        try:
            ended = shell.run(
                command, self.width, lambda lines: self.print([[("", line)] for line in lines]),
                lambda count: screen.show_status(f"Running {clean(command, 40)}: {count:,} lines, "
                                                 f"{time.monotonic() - began:.0f}s (Ctrl+C stops)"),
                lambda: screen.stop or screen.closing, output, self.machine)
        finally:
            screen.scanning = False
            screen.show_status("")
        if ended.survivor:
            self.say(f"It could not be stopped and still runs as process {ended.survivor}. Commands under another "
                     "user, such as with sudo, have to be stopped by that user.", "class:warn")
        elif ended.unsure:
            self.say(f"{self.machine.target} did not confirm that it was stopped, so it may still run there.",
                     "class:warn")
        elif ended.stopped:
            self.say("Stopped.", "class:warn")
        elif ended.code:
            self.say(f"Exit code {ended.code}", "class:warn")
            if re.search(r"\b(?:sudo|su|ssh|passwd)\b", command):
                self.say("Commands that ask for a password need a normal terminal window.", "class:dim")
        elif not ended.lines:
            self.say("No output.", "class:dim")
        if self.machine and not self.machine.connected:
            self.say(f"The connection to {self.machine.target} was lost. The next command connects again, and "
                     "/remote off comes back to this computer.", "class:warn")
        if re.match(r"cd\b", command):
            folder = self.machine.folder if self.machine else shell.here()
            self.say(f"The folder is still {folder}. Use !cd on its own to change it.", "class:dim")
        if output is None or not output.lines_of_log():
            if output:
                output.forget()
            return self.folded()
        return Menu("", [], [option("Add as logs", lambda: self.add_output(output)),
                             *(self.main_buttons() if self.case.loaded else self.home().buttons)])

    def add_output(self, output: shell.Kept) -> Menu | None:
        """Put the output of a command on the timeline, like a file."""
        if output.read in self.case.sources:
            raise ValueError("That output is on the timeline already.")
        if output.forgotten:
            raise ValueError("Only the output of the latest command can be added. Run it again.")
        output.added = True
        if output.cut:
            self.say(f"Only the first {output.size / 1e6:,.1f} MB of the output were kept.", "class:warn")
        return self.load(lambda: self.case.add([], [output.read]))

    def change_folder(self, folder: str) -> None:
        before = shell.here()
        os.chdir(folder)
        if before:
            self.case.pin_paths(Path(before))
            self._last_folder = before
        self.say(f"Now in {shell.here()}")

    def folder_name(self) -> str:
        """The current folder, short enough for the status line."""
        folder, home, sep = shell.here(), os.path.expanduser("~"), os.sep
        if self.machine:
            folder, home, sep = self.machine.folder, self.machine.home, "/"
        if folder == home or folder.startswith(home + sep):
            folder = "~" + folder[len(home):]
        return folder if len(folder) <= 30 else "\u2026" + folder[-29:]

    def cmd_exit(self, _: str) -> None:
        raise Quit

    # ------------------------------------------------------------ the input box

    def input_hint(self) -> str:
        if self.screen.in_shell_mode:
            return "Type a shell command, such as ls -lh or cd logs"
        return ("Type or paste a request ID" if self.waiting_for_id else
                "Search, type a path there, or type /" if self.machine and self.case.loaded else
                "Type a path there, ! and a command, or /" if self.machine else
                "Search, drop another file, or type /" if self.case.loaded else
                "Drop a file, paste logs, search, or type /")

    def pasted(self, data: str) -> str:
        """What to put in the input box for pasted text. Long logs become a short marker."""
        data = data.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        # Text from elsewhere must not become a command by itself: the ! has to be typed.
        command = data.lstrip().startswith("!") and not self.screen.buffer.document.text_before_cursor.strip()
        if command:
            data = data.lstrip()
        if "\n" not in data and len(data) < 2000 and not command:
            return data
        paths = split_paths(data)
        if paths:
            return " ".join(f'"{p}"' for p in paths)
        self._paste_count += 1
        number = self._paste_count
        self.pastes[number] = data
        lines = data.count("\n") + 1
        return f"[Pasted {lines:,} lines #{number}]" if lines > 1 else f"[Pasted 1 line #{number}]"


class ShellCompleter(Completer):
    """Completes commands, their arguments and paths."""

    def __init__(self, shell: Shell):
        self.shell = shell
        self.paths = PathCompleter(expanduser=True)
        self.folders = PathCompleter(expanduser=True, only_directories=True)

    def get_completions(self, document, event):
        text = document.text_before_cursor
        name, space, rest = text.partition(" ")
        shell = self.shell
        if text.lstrip().startswith("!"):
            text = text.lstrip()
            start, word = last_word(text)
            found = []
            if event.completion_requested and len(text) > 1 and not shell.machine:  # its files are not here
                paths = self.folders if re.match(r"!\s*cd\b", text) else self.paths
                for c in paths.get_completions(Document(word), event):
                    path = quoted(word + c.text)
                    if path:
                        found.append(Completion(path, start_position=start - len(text), display=c.display))
            if event.completion_requested:  # commands used before, the latest first
                known = {text, *(text[:start] + c.text for c in found)}
                earlier = dict.fromkeys(h for h in reversed(shell.screen.buffer.history.get_strings())
                                        if h.startswith(text) and h not in known)
                for line in list(earlier)[:20]:
                    yield Completion(line, start_position=-len(text), display_meta="used before")
            yield from found
            return
        if text.startswith("/") and not space:
            for c in shell.commands.values():
                if c.name.startswith(text[1:].lower()):
                    yield Completion(f"/{c.name}", start_position=-len(text),
                                     display=f"/{c.name} {c.argument}".strip(), display_meta=c.help)
        command = shell.find_command(name) if name.startswith("/") else None
        if command and space:
            choices = {"service": shell.case.services, "level": shell.case.levels,
                       "time": lambda: ["spike"],
                       "trace": lambda: shell.case.ids_in([p for p, _ in shell.case.patterns(True)], 8),
                       "copy": lambda: ["ai"],
                       "remote": lambda: [*shell.machines(), *(["off"] if shell.machine else [])]}
            if command.name in choices:
                if shell.screen.busy:  # a scan is changing the data right now
                    return
                for value in choices[command.name]():
                    if value.lower().startswith(rest.lower()):
                        yield Completion(value, start_position=-len(rest), display=clean(value, 40))
                return
            if command.name not in ("scan", "report"):
                return
            if command.name == "scan" and shell.machine:
                return
            text = rest
        elif shell.machine:
            return
        elif not looks_like_path(text) and not event.completion_requested:
            return
        word = text.lstrip("\"'")
        if event.completion_requested or len(word) > 1:
            yield from self.paths.get_completions(Document(word), event)


def last_word(text: str) -> tuple[int, str]:
    """Where the last word of a shell command starts, and what it means without its quotes."""
    start, word, quote, escaped = 1, "", "", False
    for i, char in enumerate(text[1:], 1):
        if escaped:
            word, escaped = word + char, False
        elif char == "\\" and os.name != "nt" and quote != "'":
            escaped = True
        elif quote:
            word, quote = (word, "") if char == quote else (word + char, quote)
        elif char == '"' or char == "'" and os.name != "nt":
            quote = char
        elif char.isspace() or char in ";|&()<>":
            start, word = i + 1, ""
        else:
            word += char
    return start, word


def quoted(path: str) -> str:
    """A file name as one word of a shell command. Others may have chosen it, so nothing in it may
    act as a command or an option. Returns '' for a name that cannot be written safely."""
    if not path.isprintable():
        return ""
    if path.startswith("-"):
        path = os.path.join(".", path)
    if os.name == "nt":
        if "%" in path or '"' in path or "!" in path:
            return ""
        return path if re.fullmatch(r"[\w.:\\/~+@-]+", path) else f'"{path}"'
    if path.startswith("~/"):
        return "~/" + (shlex.quote(path[2:]) if path[2:] else "")
    return shlex.quote(path)


def open_in_browser(path: Path) -> bool:
    """Open a file with the desktop's browser. False when there is no desktop."""
    if hints.over_ssh():
        return False
    target = str(path.absolute())
    try:
        if os.name == "nt":
            os.startfile(target)
            return True
        if shutil.which("wslpath") and shutil.which("explorer.exe"):
            target = subprocess.run(["wslpath", "-w", target], capture_output=True, text=True,
                                    timeout=10, check=True).stdout.strip()
            command = ["explorer.exe", target]
        elif (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("xdg-open"):
            command = ["xdg-open", target]
        else:
            return False
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
