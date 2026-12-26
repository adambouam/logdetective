import codecs
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from logdetective.cli import load_toolkit

load_toolkit()

from prompt_toolkit.data_structures import Size  # noqa: E402
from prompt_toolkit.input import create_pipe_input  # noqa: E402
from prompt_toolkit.output import ColorDepth  # noqa: E402
from prompt_toolkit.output.vt100 import Vt100_Output  # noqa: E402
from prompt_toolkit.utils import get_cwidth  # noqa: E402

from logdetective.reading import remote  # noqa: E402
from logdetective.window import fun  # noqa: E402
from logdetective.demo import generate  # noqa: E402
from logdetective.window.interactive import Shell  # noqa: E402
from logdetective.window.screen import ASCII, Menu, option, wrap  # noqa: E402
from logdetective.window.session import Investigation  # noqa: E402
from tests.helpers import Terminal, TempDirTest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MOVES = fun.MOVES
UP, DOWN, RIGHT, LEFT = "\x1b[A", "\x1b[B", "\x1b[C", "\x1b[D"
ENTER, TAB, CTRL_C, CTRL_D, BACKSPACE = "\r", "\t", "\x03", "\x04", "\x7f"
ESC, PAGE_UP, PAGE_DOWN, HOME, END = "\x1b", "\x1b[5~", "\x1b[6~", "\x1b[H", "\x1b[F"

PATIENCE = 120  # seconds until something counts as hanging, also on a slow and busy computer


def paste(text):
    return f"\x1b[200~{text}\x1b[201~"


class Menus(unittest.TestCase):
    def menu(self):
        return Menu("t", [option(f"i{n}", None) for n in range(3)], [option(f"b{n}", None) for n in range(3)])

    def test_moving(self):
        m, seen = self.menu(), []
        for _ in range(5):
            seen.append(m.current.text)
            m.move_row(1)
        self.assertEqual(seen, ["i0", "i1", "i2", "b0", "i0"])
        m.selected = 1
        for step, expected in ((1, "b0"), (1, "b1"), (-1, "b0"), (-1, "b2"), (1, "b0")):
            m.move_column(step)
            self.assertEqual(m.current.text, expected)
        m.move_row(-1)
        self.assertEqual(m.current.text, "i2")

    def test_rendering_fits_the_window(self):
        menu = Menu("title", [option("x" * 300, None) for _ in range(50)], self.menu().buttons)
        for selected in (0, 25, 49, 51):
            menu.selected = selected
            for width, rows in ((40, 5), (120, 30), (20, 1)):
                text = "".join(f[1] for f in menu.render(width, rows, lambda o: None))
                self.assertEqual(text.count("\u276f"), 1)
                self.assertTrue(all(len(line) <= width for line in text.splitlines()))
                self.assertLessEqual(len(text.splitlines()), 18)

    def test_words_are_not_broken(self):
        rows = wrap([("a", "one two three"), ("b", " four five")], 10)
        self.assertEqual(["".join(t for _, t in r).strip() for r in rows], ["one two", "three", "four", "five"])

    def test_nothing_is_lost_or_too_wide(self):
        for text in ("long log line " * 9, "x" * 95, "\u65e5\u672c\u8a9e" * 20, "a " + "b" * 40 + " c"):
            rows = wrap([("class:quote", "| "), ("", text)], 20)
            joined = ["".join(t for _, t in r) for r in rows]
            self.assertTrue(all(r.startswith("| ") and get_cwidth(r) <= 20 for r in joined), joined)
            self.assertEqual("".join(r[2:] for r in joined).replace(" ", ""), text.replace(" ", ""))


class SessionTest(TempDirTest):
    """Feeds real key presses to the shell and reads what it prints."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.demo = generate(Path(folder.name), 7)

    def setUp(self):
        super().setUp()
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        settings = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.dir / "data"),
                                                "LOCALAPPDATA": str(self.dir / "data")})
        settings.start()  # never read or change what the user chose with /fun
        self.addCleanup(settings.stop)
        ssh = mock.patch.object(remote, "ssh_folder", lambda: self.dir / ".ssh")  # nor which machines they use
        ssh.start()
        self.addCleanup(ssh.stop)
        still = mock.patch.object(fun, "MOVES", {"none": []})  # no test may depend on a random move
        still.start()
        self.addCleanup(still.stop)
        self.opened = []

    def play(self, *keys, paths=(), encoding="utf-8", columns=100, rows=40, colors=None):
        """Press the keys one after the other, each once the last one has had its effect.
        Returns all results, everything that was on the screen, and what is left after closing."""
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding=encoding, errors="replace", write_through=True)
        output = Vt100_Output(stream, lambda: Size(rows=rows, columns=columns), term="xterm",
                              enable_cpr=False, default_color_depth=colors)
        self.terminal, self.screens, self.copied = Terminal(rows, columns), [], []
        problems, read, read_keys = [], 0, []

        def look():
            nonlocal read
            data = raw.getvalue()[read:]
            read += len(data)
            self.terminal.feed(data.decode(encoding))

        def in_window(action=lambda: None):
            done = threading.Event()
            self.shell.screen.app.loop.call_soon_threadsafe(lambda: (action(), done.set()))
            self.assertTrue(done.wait(PATIENCE), "the window hangs")

        def send(text):
            """Wait until the window has read it. On a slow computer that can take a moment."""
            before, deadline = len(read_keys), time.monotonic() + PATIENCE
            pipe.send_text(text)
            while len(read_keys) == before and not self.shell.screen.app.is_done:
                self.assertLess(time.monotonic(), deadline, f"the window did not read {text!r}")
                time.sleep(0.001)

        def settle():
            for _ in range(3):  # let the window act on the keys
                in_window()
            deadline = time.monotonic() + PATIENCE
            while self.shell.screen.busy:
                self.assertLess(time.monotonic(), deadline, "the command hangs")
                time.sleep(0.005)
            in_window(self.shell.screen.app._redraw)
            look()
            self.assertTrue(self.terminal.full_window)
            self.screens.append(self.terminal.text)

        def press_keys():
            try:
                settle()
                for key in keys:
                    if callable(key):
                        key()
                        continue
                    send(key)
                    if key == ESC:
                        time.sleep(0.2)
                    if key in (CTRL_C, CTRL_D) or key == ENTER and "/exit" in keys[-2:]:
                        time.sleep(0.2)
                        if self.shell.screen.app.is_done or not self.shell.screen.app.is_running:
                            return
                    settle()
                pipe.send_text(BACKSPACE * 500 + CTRL_D)
            except BaseException as exc:
                problems.append(exc)
                self.shell.screen.close()

        with create_pipe_input() as pipe:
            self.shell = Shell(Investigation(), pipe, output,
                               open_file=lambda path: self.opened.append(path) or True,
                               copy_text=lambda text: self.copied.append(text) or True)
            driver = threading.Thread(target=press_keys, daemon=True)
            self.shell.screen.app.after_render += lambda _: driver.ident or driver.start()
            self.shell.screen.app.key_processor.after_key_press += lambda _: read_keys.append(1)
            self.assertEqual(self.shell.run(list(paths)), 0)
            driver.join(PATIENCE)
        if problems:
            raise problems[0]
        look()
        self.assertFalse(self.terminal.full_window)
        self.results = "\n".join("".join(t for _, t in line) for line in self.shell.screen._lines)
        text = "\n".join([self.results, *self.screens, self.terminal.text])
        self.assertNotIn("Unexpected problem", text)
        return text

    def demo_logs(self):
        shutil.copytree(self.demo.folder, self.dir / "logs", dirs_exist_ok=True)
        return ["logs"]

    def assertIn(self, member, container, msg=None):  # keep failure messages readable
        if member not in container:
            self.fail(f"{member!r} not in: ...{str(container)[-1500:]}")


class Sessions(SessionTest):

    def test_demo_button_leads_to_the_cause_and_its_samples(self):
        text = self.play(RIGHT, ENTER, ENTER)
        self.assertIn("What probably caused spike 1?", text)
        self.assertIn("db.pool.max=5 previous=50", text)

    def test_choose_by_number_then_trace_a_request(self):
        text = self.play("3", ENTER, ENTER, paths=self.demo_logs())
        self.assertRegex(text, r"5 entries mention req-\w+")
        self.assertIn("orders > payments > gateway", text)

    def test_drop_a_file_then_another(self):
        self.demo_logs()
        text = self.play(paste(f"'{self.dir}/logs/orders.log' "), ENTER,
                         paste(f"{self.dir}/logs/gateway.log"), ENTER)
        self.assertIn("from 1 source,", text)
        self.assertIn("from 2 sources,", text)

    def test_paste_log_lines(self):
        logs = "2026-03-10 09:00:00 ERROR disk full on db1\r\tat a.b(C.java:1)\rnot a log line"
        text = self.play(paste(logs), ENTER)
        self.assertIn("[Pasted 3 lines #1]", text)
        self.assertIn("Read 1 entry from", text)
        self.assertIn("1 line skipped", text)
        text = self.play(paste(logs), BACKSPACE, "x", ENTER)
        self.assertIn("Load some logs first", text)

    def test_one_pasted_line_and_several_pasted_paths(self):
        self.demo_logs()
        self.assertIn("1 error,", self.play(paste("2026-03-10 09:00:00 ERROR disk full"), ENTER))
        text = self.play(paste(f"{self.dir}/logs/orders.log\n{self.dir}/logs/gateway.log"), ENTER)
        self.assertIn("from 2 sources", text)

    def test_search_and_questions(self):
        text = self.play("declined", ENTER, "why did it fail?", ENTER, paths=self.demo_logs())
        self.assertIn("1 pattern matching 'declined'", text)
        self.assertIn("I do not answer questions", text)

    def test_search_every_line(self):
        self.demo_logs()
        text = self.play(self.demo.sample_request, ENTER, ENTER, paths=["logs"])
        self.assertIn(f"mention {self.demo.sample_request}", text)

    def test_shortened_commands(self):
        text = self.play("/serv pay", ENTER, "/lev warn", ENTER, "/reset", ENTER,
                         "/time 10:16-10:20", ENTER, "/files", ENTER, "/lookback 5", ENTER,
                         paths=self.demo_logs())
        self.assertIn("(payments; /reset shows all)", text)
        self.assertIn("(payments, WARN; /reset shows all)", text)
        self.assertIn("(2026-03-10 10:16:00 to 2026-03-10 10:20:00", text)
        self.assertIn("4 invalid JSON", text)
        self.assertEqual(self.shell.case.lookback, 300)


class State(SessionTest):
    """What is on offer must always match what is loaded."""

    def test_escape_after_new_does_not_reach_old_results(self):
        text = self.play("/new", ENTER, "\x1b", ENTER, paths=self.demo_logs())
        self.assertNotIn("NoneType", text)
        self.assertEqual(self.shell.previous, [])

    def test_reading_folds_the_suspects_and_escape_unfolds_them(self):
        shown, choice = "What probably caused spike 1?", lambda: chosen.append(self.shell.menu.selected)
        for command in ("/files", "/help"):
            with self.subTest(command):
                chosen = []
                self.play("\x1b[B", choice, command, ENTER, command, ENTER, ESC, choice, paths=self.demo_logs())
                before, _, _, folded, _, folded_again, unfolded = self.screens
                self.assertIn(shown, before)
                for text in (folded, folded_again):
                    self.assertNotIn(shown, text)
                    self.assertIn("[\u276fSuspects ]", text)
                self.assertIn(shown, unfolded)
                self.assertEqual(chosen, [1, 1])  # still at the same suspect

    def test_the_suspects_button_unfolds_too(self):
        self.play("/files", ENTER, ENTER, paths=self.demo_logs())
        self.assertIn("What probably caused spike 1?", self.screens[-1])

    def test_the_list_stays_after_small_commands(self):
        self.play("/copy", ENTER, "/mouse", ENTER, paths=self.demo_logs())
        self.assertIn("What probably caused spike 1?", self.screens[-1])

    def test_help_keeps_the_first_choices_when_nothing_is_loaded(self):
        self.play("/help", ENTER)
        self.assertIn("Try the demo", self.screens[-1])

    def test_choosing_a_button_ends_the_request_for_an_id(self):
        text = self.play("/trace", ENTER, RIGHT, RIGHT, ENTER, "declined", ENTER, paths=self.demo_logs())
        self.assertIn("matching 'declined'", text)

    def test_a_file_dropped_at_the_trace_prompt_is_loaded(self):
        self.demo_logs()
        text = self.play("/trace", ENTER, paste(f"{self.dir}/logs/orders.log"), ENTER,
                         paths=["logs/gateway.log"])
        self.assertIn("from 2 sources", text)

    def test_a_loaded_paste_is_not_searched_again(self):
        log = "2026-03-10 09:00:00 ERROR disk full\r2026-03-10 09:00:01 ERROR disk full"
        text = self.play(paste(log), ENTER, "x\x10", ENTER, paste(log), ENTER, "[Pasted 2 lines #1]", ENTER)
        self.assertIn("[Pasted 2 lines #2]", text)
        self.assertIn("no longer available", text)


@unittest.skipIf(os.name == "nt", "the journal exists on Linux only")
class SystemJournal(SessionTest):
    def test_button_period_and_no_double_loading(self):
        row = ('{"__REALTIME_TIMESTAMP":"%d","MESSAGE":"%s","PRIORITY":"%d","SYSLOG_IDENTIFIER":"app"}\n')
        self.write("rows", "".join(row % (1.7731e15 + i * 1e7, "ok" if i < 300 else "disk gone", 6 if i < 300 else 3)
                                   for i in range(340)))
        tool = self.write("bin/journalctl", f"#!/bin/sh\ncat '{self.dir}/rows'\n")
        tool.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{tool.parent}:/usr/bin:/bin"}):
            text = self.play(RIGHT, RIGHT, ENTER, ENTER, "/journal 2h", ENTER, "/journal soon", ENTER)
        self.assertIn("Last 6 hours", text)
        self.assertIn("Read 340 entries from 1 source, 40 errors", text)
        self.assertIn("loaded already", text)
        self.assertIn("'soon' is not a period", text)
        with mock.patch.dict(os.environ, {"PATH": str(self.dir)}):
            text = self.play("/journal", ENTER)
        self.assertIn("no systemd journal", text)
        self.assertNotIn("System journal", self.screens[0])

    def test_over_ssh_a_saved_file_comes_with_its_copy_command(self):
        with mock.patch.dict(os.environ, {"SSH_CONNECTION": "9.9.9.9 5 10.0.0.5 22"}):
            self.play("/copy ai out.md", ENTER, paths=self.demo_logs())
        self.assertIn("@10.0.0.5:", self.results)
        self.assertIn("scp ", self.terminal.text)


class EveryCommand(SessionTest):
    def test_every_command_runs_without_logs(self):
        for name in self.shell_commands():
            with self.subTest(name):
                self.play(f"/{name}", ENTER)
        self.assertEqual(self.opened, [])

    def test_every_command_runs_with_logs(self):
        self.demo_logs()
        names = [n for n in self.shell_commands() if n not in ("exit", "new", "demo")]
        self.play(*(f"/{name}\r" for name in names), paths=["logs"])
        self.assertTrue(Path("logdetective-report.html").exists())
        self.assertEqual(self.opened, [Path("logdetective-report.html")])

    def shell_commands(self):
        self.play()
        return list(self.shell.commands)


class Mistakes(SessionTest):
    def test_clear_messages_for_mistakes(self):
        text = self.play("/nope", ENTER, "/no/such/file.log", ENTER, "/scan", ENTER, "/tz Mars", ENTER)
        for message in ("Unknown command or missing file: /nope", "Nothing found at: /no/such/file.log",
                        "Write a path after /scan", "unknown time zone"):
            self.assertIn(message, text)

    def test_a_log_is_never_overwritten(self):
        self.demo_logs()
        log = Path("logs/gateway.log")
        before = log.read_bytes()
        self.play("/report logs/gateway.log", ENTER, "/copy ai logs/gateway.log", ENTER, paths=["logs"])
        self.assertEqual(self.results.count("is not a logdetective report"), 2)
        self.assertEqual(log.read_bytes(), before)

    def test_ctrl_c_twice_leaves(self):
        self.play("abc", CTRL_C, CTRL_C, CTRL_C, "/demo", ENTER)
        self.assertFalse(Path("logdetective-demo").exists())

    def test_ascii_terminals_and_narrow_windows(self):
        text = self.play(ENTER, paths=self.demo_logs(), encoding="ascii")
        self.assertNotIn("?", text.replace("spike 1?", "").replace("requests?", ""))
        self.play(ENTER, "/help", ENTER, paths=["logs"], columns=30)


class Playful(SessionTest):
    def test_the_light_passes_slowly_and_changes_no_letter(self):
        def peak(seconds):
            at = 0
            for style, text in fun.shine("Collecting evidence", seconds):
                if style == "class:shine.peak":
                    return at
                at += len(text)
        for tenth in range(200):
            self.assertEqual("".join(t for _, t in fun.shine("Collecting evidence", tenth / 10)), "Collecting evidence")
        self.assertLess(peak(1), peak(1.5))
        self.assertGreaterEqual(sum(peak(t / 10) is not None for t in range(40)), 24)  # over 2 seconds of light

    def test_the_drawing_keeps_its_shape(self):
        for name, move in MOVES.items():
            seen = set()
            for tenth in range(-1, 60):
                drawn = [fun.face(row, move, tenth / 10) for row in fun.MASCOT]
                rows = ["".join(t for _, t in row) for row in drawn]
                self.assertEqual({get_cwidth(r) for r in rows}, {fun.MASCOT_WIDTH}, rows)
                seen.add("\n".join(rows))
                "".join(rows).translate(ASCII).encode("ascii")  # terminals without Unicode show it too
            self.assertGreater(len(seen), 1, name)
            self.assertEqual(drawn, fun.MASCOT, name)  # at rest again
            self.assertLess(fun.move_seconds(move), 4)

    def test_a_wink_closes_one_eye_only(self):
        self.assertEqual("".join(t for _, t in fun.face(fun.MASCOT[2], MOVES["wink"], 1.0))[:9], " \u2502  \u25a0  \u2500 ")

    def test_the_magnifying_glass_visits_both_eyes(self):
        rows = [["".join(t for _, t in fun.face(row, MOVES["magnifying glass"], s)) for row in fun.MASCOT[2:]]
                for s in (1, 2, 3, 9)]
        self.assertEqual([r[0][2:9] for r in rows], ["  \u25a0 (\u25a0)", " (\u25a0) \u25a0 ", "  \u25a0 (\u25a0)", "  \u25a0  \u25a0 "])
        self.assertEqual(["\u2572" in r[1] or "\u2571" in r[1] for r in rows], [True, True, True, False])

    def test_only_the_drawing_changes(self):
        beside = [("", "   "), ("class:strong", "\u25a0 text \u25a0")]
        for moment in (0, 1, 2, 9):
            self.assertEqual(fun.face([*fun.MASCOT[2], *beside], MOVES["smile"], moment)[-2:], beside)
            self.assertEqual(fun.face(beside, MOVES["smile"], moment), beside)

    def test_every_move_gets_its_turn(self):
        with mock.patch.object(fun, "MOVES", MOVES):
            self.assertEqual(len({id(fun.any_move()) for _ in range(300)}), len(MOVES))
        self.assertLessEqual(max(map(len, [*fun.READING, fun.RANKING, fun.TRACING])), 26)

    def faces(self, **options):
        def after(seconds):  # set the clock instead of waiting, so that a slow computer sees the same
            return lambda: setattr(self.shell.screen, "_opened", time.monotonic() - seconds)
        with mock.patch.object(fun, "MOVES", {"smile": [fun.Look(60), fun.Look(60, *(l.cells for l in MOVES["smile"]))]}):
            self.play("a", after(90), "b", after(150), lambda: time.sleep(0.5), "c", **options)
        return [s.split("\n")[2][:16] for s in self.screens[1:4]]

    def test_it_smiles_once_and_rests(self):
        first, then, last = self.faces()
        self.assertIn("\u25a0  \u25a0", first)
        self.assertIn("^  ^", then)
        self.assertEqual(last, first)
        self.assertFalse(self.shell.screen._ticking)
        self.assertEqual(len(set(self.faces(colors=ColorDepth.DEPTH_1_BIT))), 1)

    def test_other_terminals(self):
        self.play(encoding="ascii")
        self.assertIn("|  o  o  ~ |@|", self.screens[0])
        self.assertNotIn("?", self.screens[0])
        self.play(columns=50)
        self.assertNotIn("\u25a0", self.screens[0])
        self.assertIn("logdetective", self.screens[0])
        for columns in (78, 80):
            self.play(columns=columns)
            rows = self.screens[0].split("\n")
            self.assertTrue(rows[3].endswith("all on this computer."), rows[3])
            self.assertEqual(rows[4], "")

    def scan(self, *keys):
        """What the bottom row shows during a scan, in the order it was shown."""
        seen, before = [], Investigation.add
        def slow(case, paths, sources):
            for _ in range(8):
                time.sleep(0.1)
                case.on_progress(mock.Mock(path="logs/orders.log", lines=1_204_000))
                seen.append(self.shell.screen._status_line())
            return before(case, paths, sources)
        with mock.patch.object(Investigation, "add", slow):
            self.play(*keys, "logs", ENTER)
        return seen, ["".join(t for _, t in row) for row in seen]

    def test_words_shine_next_to_the_real_numbers(self):
        self.demo_logs()
        rows, texts = self.scan()
        self.assertRegex(texts[0], r"^  (%s)\u2026  logs/orders.log: 1,204,000 lines, \ds \(Ctrl" % "|".join(fun.READING))
        self.assertGreater(len({str(row) for row in rows}), 4)  # the light moves
        self.assertEqual(self.shell.screen.verb, "")
        self.assertFalse(self.shell.screen._ticking)

    def test_it_can_be_turned_off_and_that_is_remembered(self):
        self.demo_logs()
        text = self.play("/fun", ENTER, "/fun maybe", ENTER)
        self.assertIn("Strictly business", text)
        self.assertIn("Type /fun on or /fun off", text)
        _, texts = self.scan()
        self.assertNotIn("\u25a0", self.screens[0])
        self.assertTrue(texts[0].startswith("  Reading logs/orders.log: 1,204,000 lines"), texts[0])
        self.play("/fun on", ENTER)
        self.play()
        self.assertIn("\u25a0  \u25a0", self.screens[0])

    def test_a_choice_that_cannot_be_saved(self):
        self.write("data", "a file where the folder should be")
        self.assertIn("could not be saved", self.play("/fun off", ENTER))


class FullWindow(SessionTest):
    def bar(self, screen):
        """Row of the input box, which must never move."""
        return next(i for i, row in enumerate(screen.split("\n")) if row.startswith(("\u2502 \u276f", "| >")))

    def test_the_bar_stays_at_the_bottom(self):
        self.play(ENTER, "/lev", ESC, ESC, "/help", ENTER, PAGE_UP, PAGE_DOWN, "/new", ENTER,
                  paths=self.demo_logs())
        self.assertEqual({self.bar(s) for s in self.screens}, {40 - 3})
        self.assertIn("3 sources", self.screens[0].split("\n")[-1])
        self.assertIn("Show one level only", self.screens[2])
        self.assertIn("Nothing loaded", self.screens[-1].split("\n")[-1])

    def test_nothing_is_marked_while_typing(self):
        self.play("disk", ESC, "!", ESC, paths=self.demo_logs())
        loaded, typed, cleared, shell, left = self.screens
        for screen in (loaded, cleared, left):
            self.assertIn("\u276f 1. ", screen)
            self.assertIn("\u2191\u2193 choose", screen)
        for screen in (typed, shell):
            self.assertIn("  1. ", screen)  # still there to click
        # Only the input box has one, and in the shell mode the ! takes its place.
        self.assertEqual([s.split("What probably")[-1].count("\u276f") for s in (typed, shell)], [1, 0])
        self.assertIn("\u2502 ! Type a shell command", shell)
        self.assertIn("Enter confirm  Tab complete  \u2191\u2193 history  Esc clear", typed)

    def test_there_is_some_space_around_the_choices(self):
        logs = self.demo_logs()
        for rows, above_box in ((30, True), (20, True), (18, False)):
            self.play("/help", ENTER, END, paths=logs, rows=rows)
            for text, more in ((self.screens[2], True), (self.screens[3], False)):
                screen, box = text.split("\n"), self.bar(text) - 1
                buttons = next(i for i, row in enumerate(screen) if "Suspects ]" in row)
                self.assertEqual(box - buttons - 1, above_box, rows)
                if more:
                    self.assertRegex(screen[buttons - 1], r"^\u2500\u2500 \u2193 \d+ more lines \u2500+$")
                else:
                    self.assertEqual(screen[buttons - 1].strip(), "")
                self.assertTrue(screen[buttons - 2].strip())  # and not more than that

    def test_the_chosen_row_has_one_color(self):
        self.play(paths=self.demo_logs())
        self.shell.menu.selected = 0
        label = self.shell.menu.items[0].label
        shown = self.shell.menu.render(100, 10, lambda _: None)
        self.assertGreater(len(label), 2)
        self.assertEqual(sum(style == "class:chosen" for style, *_ in shown), len(label))

    def test_small_windows(self):
        logs = self.demo_logs()
        for rows, columns in ((24, 80), (14, 40), (10, 30)):
            with self.subTest(rows=rows, columns=columns):
                self.play(ENTER, "/help", ENTER, paths=logs, rows=rows, columns=columns)
                self.assertEqual({self.bar(s) for s in self.screens}, {rows - 3})

    def test_long_results_start_at_the_top_and_scroll(self):
        wheel_up, wheel_down = "\x1b[<64;5;5M", "\x1b[<65;5;5M"
        self.play("/help", ENTER, END, PAGE_UP, HOME, wheel_down, wheel_up, paths=self.demo_logs(), rows=24)
        loaded, _, start, end, up, home, down, back = self.screens
        self.assertTrue(start.startswith("\u276f /help"), start)
        def divider(screen):
            return next(row for row in screen.split("\n") if row.startswith("\u2500\u2500"))
        self.assertRegex(divider(start), r"^\u2500\u2500 \u2193 \d+ more lines \u2500+$")
        self.assertIn("use /copy", end)
        self.assertNotIn("\n\u2500\u2500", end)  # older text needs no hint
        self.assertNotEqual(up, end)
        self.assertIn("logdetective", home.split("\n")[0])
        self.assertEqual(down.split("\n")[0], home.split("\n")[3])
        self.assertEqual(back, home)

    def test_a_command_stands_out_with_and_without_color(self):
        long = "payment failed because nothing is available"
        def rows():
            screen = self.screens[-1].split("\n")
            at = next(i for i, row in enumerate(screen) if row.startswith("\u276f payment"))
            return screen[at:at + 2]
        self.play(long, ENTER, paths=self.demo_logs(), columns=40)
        self.assertEqual(rows(), ["\u276f payment failed because nothing is", "  available"])
        line = self.shell.screen.app.layout.find_all_windows().__next__().content.create_content(40, 30)
        bands = [line.get_line(i) for i in range(line.line_count) if line.get_line(i)[:1]
                 and line.get_line(i)[0][0].startswith("class:command")]
        self.assertTrue(bands)
        self.assertEqual({sum(len(text) for _, text in band) for band in bands}, {40})  # the whole width
        self.play(long, ENTER, paths=self.demo_logs(), columns=40, colors=ColorDepth.DEPTH_1_BIT)
        self.assertRegex(rows()[1], r"^  available \u2500+$")

    def test_clicking_the_line_goes_to_the_end(self):
        logs = self.demo_logs()
        self.play("/help", ENTER, paths=logs, rows=20)
        y = next(i for i, row in enumerate(self.screens[-1].split("\n"), 1) if "more lines" in row)
        self.play("/help", ENTER, f"\x1b[<0;8;{y}M\x1b[<0;8;{y}m", paths=logs, rows=20)
        self.assertIn("use /copy", self.screens[-1])
        self.assertNotIn("more line", self.screens[-1])

    def test_clicking_a_choice(self):
        logs = self.demo_logs()
        self.play(paths=logs)
        rows = self.screens[0].split("\n")
        def click(word):
            y = next(i for i, row in enumerate(rows) if word in row)
            x = rows[y].index(word) + 1
            return f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m"
        self.assertIn("db.pool.max=5 previous=50", self.play(click("configuration reloaded"), paths=logs))
        self.assertIn("error patterns", self.play(click("[ Errors ]"), paths=logs))

    def test_keys_while_a_command_runs(self):
        started, go_on = threading.Event(), threading.Event()
        logs, before = self.demo_logs(), Investigation.add
        def slow(case, paths, sources):
            started.set()
            go_on.wait(PATIENCE)
            return before(case, paths, sources)
        seen = []
        def during():  # runs while the scan is held up
            started.wait(PATIENCE)
            self.shell.screen.in_window_thread(self.shell.screen._enter)
            self.shell.screen.in_window_thread(lambda: self.shell.screen.buffer.insert_text("/files"))
            typed = threading.Event()
            self.shell.screen.in_window_thread(typed.set)
            typed.wait(PATIENCE)
            seen.append((self.shell.screen.scanning, self.shell.screen.buffer.text, self.shell.screen.events.qsize()))
            go_on.set()
        with mock.patch.object(Investigation, "add", slow):
            helper = threading.Thread(target=during)
            helper.start()
            text = self.play(ENTER, paths=logs)
            helper.join()
        self.assertEqual(seen, [(True, "/files", 0)])
        self.assertIn("invalid JSON", text)

    def test_threads_do_not_only_interrupt_each_other(self):
        """Windows rounds less than a millisecond down to nothing. On one processor core a scan then never ended."""
        seen, before = [], sys.getswitchinterval()
        self.play(lambda: seen.append(sys.getswitchinterval()))
        self.assertGreaterEqual(seen[0], 0.001)
        self.assertEqual(sys.getswitchinterval(), before)

    def test_the_window_answers_at_once_during_a_scan(self):
        line = "2026-03-10 09:00:00 INFO request {} from 10.0.0.7 took {}ms\n"
        self.write("big.log", "".join(line.format(i, i % 900) for i in range(200_000)))
        waits = []
        def measure():
            while not (getattr(self, "shell", None) and self.shell.screen.scanning):
                time.sleep(0.01)
            while self.shell.screen.scanning:
                answered, asked = threading.Event(), time.monotonic()
                self.shell.screen.in_window_thread(answered.set)
                answered.wait(10)
                waits.append(time.monotonic() - asked)
                time.sleep(0.05)
        helper = threading.Thread(target=measure, daemon=True)
        helper.start()
        self.play(paths=["big.log"])
        helper.join(10)
        self.assertGreater(len(waits), 10)
        self.assertLess(max(waits), 0.5)

    def test_copy_takes_the_whole_last_result(self):
        self.play("/copy", ENTER, "/copy", ENTER, "/copy ai", ENTER, "/copy", ENTER, paths=self.demo_logs(),
                  columns=50)
        overview, again, for_ai, after = self.copied
        self.assertEqual(overview, again)
        self.assertTrue(overview.startswith("Read 39,111 entries from 3 sources, 3,373 errors, 20"))
        self.assertIn("[75] INFO  payments: configuration reloaded", overview)
        self.assertIn("# Outage logs for an AI assistant", for_ai)
        self.assertEqual(after, overview)  # /copy ai leaves the last result alone

    def test_leaving_repeats_what_matters(self):
        self.play("/copy ai saved.md", ENTER, "/exit", ENTER, paths=self.demo_logs())
        after = self.terminal.text
        self.assertIn("39,111 entries, 1 error spike", after)
        self.assertIn("[75] payments: configuration reloaded", after)
        self.assertIn("Saved:", after)
        self.play()
        self.assertEqual(self.terminal.text.strip(), "")

    def test_a_crash_restores_the_terminal(self):
        with mock.patch.object(Shell, "describe", side_effect=RuntimeError("broken")):
            stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True)
            output = Vt100_Output(stream, lambda: Size(rows=20, columns=80), term="xterm", enable_cpr=False)
            with create_pipe_input() as pipe, self.assertRaisesRegex(RuntimeError, "broken"):
                Shell(Investigation(), pipe, output).run([])
        self.assertIn(b"\x1b[?1049l", stream.buffer.getvalue())


@unittest.skipIf(os.name == "nt", "uses a Unix pseudo-terminal")
class RealTerminal(TempDirTest):
    """Starts the program the way a user does, inside a real terminal device."""

    def session(self, command, steps, **environment):
        import pty
        import select
        master, slave = pty.openpty()
        import fcntl, struct, termios  # noqa: E401
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
        process = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, cwd=self.dir,
                                   start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
                                   env={**os.environ, "TERM": "xterm-256color", "LANG": "C.UTF-8",
                                        "XDG_DATA_HOME": str(self.dir), **environment})
        os.close(slave)
        self.addCleanup(os.close, master)
        self.addCleanup(process.kill)
        terminal, decoder = Terminal(40, 100), codecs.getincrementaldecoder("utf-8")("replace")
        def wait_for(text):
            deadline = time.monotonic() + 20
            while text not in terminal.text:
                self.assertLess(time.monotonic(), deadline, f"no {text!r} in\n{terminal.text}")
                if select.select([master], [], [], 0.2)[0]:
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        break
                    if b"\x1b[6n" in data:  # the terminal is asked where the cursor is
                        os.write(master, b"\x1b[1;1R")
                    terminal.feed(decoder.decode(data))
        for expected, keys in steps:
            wait_for(expected)
            time.sleep(0.3)
            os.write(master, keys.encode())
        wait_for("logdetective  ")  # the summary in the normal terminal
        self.assertFalse(terminal.full_window)
        return process.wait(timeout=20)

    def test_project_folder_with_escape(self):
        generate(self.dir / "logs", 7)
        steps = [("Drop a file, paste", "logs\r"), ("What probably caused", "\r"),
                 ("previous=50", "\x1b"), ("What probably caused", "2\r"),
                 ("waiting for a free", "/exit\r")]
        code = self.session([sys.executable, "-m", "logdetective"], steps, PYTHONPATH=str(ROOT))
        self.assertEqual(code, 0)

    def test_tab_completion_and_leaving(self):
        generate(self.dir / "logs", 7)
        steps = [("Drop a file, paste", "logs\r"), ("What probably caused", "/lev"),
                 ("Show one level only", "\t"), ("/level", " warn\r"), ("(WARN; /reset", CTRL_C), ("Press Ctrl+C again", CTRL_C)]
        code = self.session([sys.executable, "-m", "logdetective"], steps, PYTHONPATH=str(ROOT))
        self.assertEqual(code, 0)

    def test_piped_logs_in_the_window(self):
        generate(self.dir / "logs", 7)
        steps = [("What probably caused", "/reload\r"), ("/reload", "/trace " + "req-e0233b24a549" + "\r"),
                 ("mention req-e0233b24a549", "/exit\r")]
        command = f"cat logs/orders.log | {sys.executable} -m logdetective -i -"
        self.assertEqual(self.session(["sh", "-c", command], steps, PYTHONPATH=str(ROOT)), 0)

    def test_packed_program_contains_everything(self):
        target = self.dir / "logdetective.pyz"
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_pyz.py"), str(target)], check=True)
        generate(self.dir / "logs", 7)
        steps = [("Drop a file, paste", "\x1b[200~logs/\x1b[201~\r"), ("What probably caused", "\x04")]
        self.assertEqual(self.session([sys.executable, "-I", str(target)], steps), 0)

    def test_ctrl_c_stops_a_scan_but_not_the_session(self):
        with open(self.dir / "big.log", "w") as f:
            f.writelines(f"2026-03-10 09:00:00 INFO request {i} ok\n" for i in range(400_000))
        steps = [("lines,", "\x03"), ("Stopped early", "/exit\r")]
        code = self.session([sys.executable, "-m", "logdetective", "-i", "big.log"], steps, PYTHONPATH=str(ROOT))
        self.assertEqual(code, 0)


class CommandLine(unittest.TestCase):
    def run_piped(self, *args):
        return subprocess.run([sys.executable, "-m", "logdetective", *args], cwd=ROOT, text=True,
                              capture_output=True, stdin=subprocess.DEVNULL)

    def test_scripts_never_get_the_interactive_mode(self):
        self.assertIn("required: PATH", self.run_piped().stderr)
        self.assertIn("needs a full terminal", self.run_piped("-i", "tests").stderr)
        self.assertIn("cannot be combined", self.run_piped("-i", "tests", "--trace", "x").stderr)
