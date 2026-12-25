"""Shell commands inside the window: !ls, !cd, and what must never be run."""

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from logdetective import shell
from logdetective.reader import LogReader
from tests.helpers import TempDirTest
from tests.test_interactive import ENTER, ESC, SessionTest, paste

POSIX = os.name == "posix"


def python(code: str) -> str:
    """A command that works in every shell."""
    return f'"{sys.executable}" -c "{code}"'


class Running(TempDirTest):
    def run_it(self, command, stop_after=None):
        self.shown, began = [], time.monotonic()
        return shell.run(command, 80, self.shown.extend, lambda count: None,
                         lambda: stop_after is not None and time.monotonic() - began > stop_after)

    def test_output_and_exit_code(self):
        ended = self.run_it(python("import sys; print('  one'); print('two', file=sys.stderr); sys.exit(3)"))
        self.assertEqual((ended.code, ended.lines, sorted(self.shown)), (3, 2, ["  one", "two"]))

    def test_long_output_keeps_the_beginning_and_the_end(self):
        ended = self.run_it(python("[print(i) for i in range(50000)]"))
        self.assertEqual((ended.lines, ended.left_out), (50000, 48000))
        self.assertEqual((self.shown[0], self.shown[1000], self.shown[-1]),
                         ("0", "... 48,000 lines left out ...", "49999"))

    def test_codes_and_progress_bars_do_not_reach_the_window(self):
        self.run_it(python(r"print(chr(27)+'[31mred'+chr(27)+'[0m'+chr(27)+']0;x'+chr(7)); print('10%'+chr(13)+'99%')"))
        self.assertEqual(self.shown, ["red", "99%"])

    def test_a_command_gets_no_keys(self):
        self.assertEqual(self.run_it(python("import sys; print(len(sys.stdin.read()))")).code, 0)
        self.assertEqual(self.shown, ["0"])

    def test_stopping_ends_everything_it_started(self):
        proof = self.dir / "proof"
        inner = f"import time; time.sleep(3); open('{proof.as_posix()}', 'w')"
        code = f"import subprocess, sys; subprocess.run([sys.executable, '-c', '''{inner}'''])"
        (self.dir / "outer.py").write_text(code)
        ended = self.run_it(f'"{sys.executable}" "{self.dir / "outer.py"}"', stop_after=1)
        self.assertTrue(ended.stopped)
        time.sleep(3)
        self.assertFalse(proof.exists())

    @unittest.skipUnless(POSIX, "needs a Unix shell")
    def test_a_program_in_the_background_is_not_waited_for(self):
        began = time.monotonic()
        self.run_it("sleep 5 & echo started")
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(self.shown, ["started"])


class Folders(TempDirTest):
    def test_which_commands_change_the_folder(self):
        for command in ("cd", "cd logs", "cd ..", "cd -", "cd 'a b'"):
            self.assertTrue(shell.is_cd(command), command)
        for command in ("cd logs && ls", "cd a; rm b", "cdrecord x", "ls", "cd $(rm x)", "cd a | b"):
            self.assertFalse(shell.is_cd(command), command)

    def test_where_it_leads(self):
        (self.dir / "a b").mkdir()
        inside = str(self.dir / "a b")
        self.assertEqual(shell.cd_target("cd", ""), os.path.expanduser("~"))
        self.assertEqual(shell.cd_target(f'cd "{inside}"', ""), inside)
        self.assertEqual(shell.cd_target(f'cd "{self.dir}/a*"', "").replace("\\", "/"), inside.replace("\\", "/"))
        self.assertEqual(shell.cd_target("cd -", "/before"), "/before")
        for command in ("cd -", "cd 'a"):
            if POSIX or command == "cd -":
                with self.assertRaises(ValueError):
                    shell.cd_target(command, "")

    def test_programs_that_need_a_terminal(self):
        for command in ("vim x", "sudo nano x", "/usr/bin/top", "A=1 htop"):
            self.assertTrue(shell.full_screen_program(command), command)
        for command in ("top -bn1", "ls vim", "cat top", ""):
            self.assertFalse(shell.full_screen_program(command), command)


LINES = [f"2026-03-10 09:{m:02}:00 INFO ping {m}" for m in range(30)] + [
    f"2026-03-10 09:30:{s:02} ERROR disk full" for s in range(40)]


class AsLogs(TempDirTest):
    def kept(self, command, text):
        kept = shell.Kept(command)
        self.addCleanup(kept.forget)
        kept.write(text.encode())
        return kept

    def test_what_looks_like_a_log(self):
        for text in ("\n".join(LINES), "\x1b[31m2026-03-10 09:00:00\x1b[0m a\n2026-03-10 09:00:01 b",
                     '{"time": "2026-03-10T09:00:00Z"}\n{"time": "2026-03-10T09:00:01Z"}',
                     "app.log:7:2026-03-10 09:00:00 a\napp.log:9:2026-03-10 09:00:01 b"):
            self.assertTrue(self.kept("x", text).lines_of_log(), text[:60])
        for text in ("", ":\n::\n", "2026-03-10 09:00:00\n", "total 4\n" * 9 + "2026-03-10 09:00:00 a\n2026-03-10 09:00:01 b",
                     "README.md\nsetup.py"):
            self.assertFalse(self.kept("x", text).lines_of_log(), text[:60])

    def test_the_service_comes_from_the_command(self):
        for command, service in (("docker logs -t shop 2>&1", "shop"), ("kubectl logs deploy/shop --tail=5", "shop"),
                                 ("tail -n 100 /srv/orders.log | grep x", "orders"), ("dmesg", "dmesg"),
                                 ('grep -E "ERROR|WARN" jboss.log | head', "jboss"), ("ssh vm 'docker logs shop'", "shop"),
                                 ("cat *.log", "cat"), ("", "")):
            self.assertEqual(self.kept(command, "").service, service, command)

    def test_it_can_be_read_again_and_is_limited(self):
        with mock.patch.object(shell, "KEEP_BYTES", 100):
            kept = self.kept("x", "\n".join(LINES))
        self.assertTrue(kept.cut)
        first, second = (len(list(kept.read(LogReader()))) for _ in range(2))
        self.assertEqual(first, second)
        self.assertLess(0, first)
        self.assertLess(first, 10)

    def test_long_output_is_read_from_the_start(self):
        text = "".join(f"2026-03-10 09:{i // 60 % 60:02}:{i % 60:02} INFO step {i} {'x' * 90}\n" for i in range(3000))
        kept = self.kept("x", text)
        self.assertTrue(kept.lines_of_log())
        for _ in range(2):
            entries = list(kept.read(LogReader()))
            self.assertEqual((len(entries), entries[0].message[:6]), (3000, "step 0"))

    def test_lines_found_by_grep(self):
        text = ("logs/orders.log:12:2026-03-10 09:00:00 ERROR one\nlogs/orders.log-13-\tat a.b.C(D.java:1)\n--\n"
                "pay.log:2026-03-10 09:00:01 WARN two\n14:2026-03-10 09:00:02 INFO three\n")
        reader = LogReader()
        entries = list(self.kept("grep -n", text).read(reader))
        self.assertEqual((reader.stats[0].assumed_zone, reader.stats[0].skipped), (3, 0))
        self.assertEqual([(e.service, e.level, e.message.split("\n")[0]) for e in entries],
                         [("orders", "ERROR", "one"), ("pay", "WARN", "two"), ("grep", "INFO", "three")])
        self.assertEqual({e.ts // 60 for e in entries}, {entries[0].ts // 60})  # the date is not cut


class InTheWindow(SessionTest):
    def setUp(self):
        super().setUp()
        nobody = mock.patch.object(shell, "is_root", lambda: False)
        nobody.start()
        self.addCleanup(nobody.stop)

    def test_output_is_shown_and_can_be_copied(self):
        text = self.play("!" + python("print('hello from outside')"), ENTER, "/copy", ENTER, paths=self.demo_logs())
        self.assertIn("hello from outside", text)
        self.assertEqual(self.copied, ["hello from outside"])
        self.assertNotIn("What probably caused", self.screens[-1])  # folded, like after /files

    def log_command(self):
        (self.dir / "print.py").write_text(f"print({chr(10).join(LINES)!r})")
        return f'!"{sys.executable}" print.py shop'

    def test_output_becomes_part_of_the_timeline(self):
        text = self.play(self.log_command(), ENTER, ENTER, "/files", ENTER, "/reload", ENTER, "disk", ENTER)
        self.assertIn("[\u276fAdd as logs ]", self.screens[2])
        self.assertIn("70 entries", text)
        self.assertEqual(self.shell.case.timeline.count, 70)  # also after /reload
        self.assertEqual({p.service for p in self.shell.case.timeline.patterns.values()}, {"shop"})
        self.assertIn("print.py shop", self.shell.case.stats[0].path)

    def test_output_is_added_once_and_only_while_it_is_the_latest(self):
        command = self.log_command()
        text = self.play(command, ENTER, ENTER)
        self.assertEqual(self.shell.case.timeline.count, 70)
        first = shell.Kept("x")
        first.forget()
        with self.assertRaisesRegex(ValueError, "Run it again"):
            self.shell.add_output(first)
        with self.assertRaisesRegex(ValueError, "already"):
            self.shell.add_output(self.shell._output)
        self.assertIn("70 entries", text)

    def test_other_output_is_not_offered(self):
        self.assertNotIn("Add as logs", self.play("!" + python("print('just text')"), ENTER))

    def test_a_secret_in_the_command_is_masked_in_the_case_file(self):
        self.play(self.log_command() + " password=hunter2secret", ENTER, ENTER, "/case", ENTER)
        files = [p.read_text(encoding="utf-8") for p in self.dir.glob("*.md")]
        self.assertTrue(files)
        self.assertNotIn("hunter2secret", "".join(files))
        self.assertNotIn("hunter2secret", self.screens[-1].split("Add as logs")[-1])

    def test_the_box_shows_the_shell_mode(self):
        self.play("!", "ls", ESC)
        before, empty, typed, left = self.screens[:4]
        self.assertNotIn("\u2500 shell \u2500", before + left)
        self.assertIn("\u256d\u2500 shell \u2500", empty)
        self.assertIn("Type a shell command", empty)
        self.assertIn("Enter run  Tab complete  Esc leave", typed)

    def test_tab_completes_earlier_commands(self):
        first, second = (f"!echo {'long ' * 8}{word}" for word in ("one", "two"))
        self.play(first, ENTER, second, ENTER, "disk", ENTER, "!ec", "\t", "\t", ENTER, ENTER)
        rows = [row for row in self.screens[8].split("\n") if "used before" in row]
        self.assertEqual([row.split()[-3] for row in rows], ["two", "one"])  # the latest first, uncut
        self.assertEqual(self.screens[10].count("long two"), 3)  # the first Enter only accepts it
        self.assertEqual(self.results.count("long two"), 4)  # the second one runs it

    def test_a_failure_and_silence_are_mentioned(self):
        text = self.play("!" + python("raise SystemExit(7)"), ENTER, "!" + python("pass"), ENTER, "!", ENTER, "!vim x", ENTER)
        for expected in ("Exit code 7", "No output.", "Write a command after the !", "vim needs a whole terminal"):
            self.assertIn(expected, text)

    def test_changing_the_folder_keeps_the_loaded_files_reachable(self):
        self.demo_logs()
        (self.dir / "other").mkdir()
        self.play("!cd other", ENTER, self.demo.sample_request, ENTER, ENTER, "/reload", ENTER, "/files", ENTER,
                  "!cd -", ENTER, "./logs", ENTER, paths=["logs"])
        text = "\n".join(self.screens)
        self.assertIn("Now in ", text)
        self.assertIn(f"mention {self.demo.sample_request}", text)
        self.assertNotIn("No such file", text)
        self.assertEqual(self.shell.case.timeline.count, 39111)  # read once, also when named differently
        self.assertIn("3 already loaded", text)
        self.assertTrue(all(os.path.isabs(s.path) for s in self.shell.case.stats))
        self.assertEqual(Path.cwd(), Path(self.dir).resolve())

    def test_a_wrong_folder_and_a_cd_that_does_not_last(self):
        text = self.play("!cd nowhere", ENTER, "!cd .. && echo hi", ENTER)
        self.assertIn("nowhere", text)
        self.assertIn("The folder is still", text)
        self.assertEqual(Path.cwd(), Path(self.dir).resolve())

    def test_pasted_text_is_never_run(self):
        with mock.patch.object(shell, "run") as run:
            text = self.play(paste("!echo one"), ENTER, paste("  !echo two"), ENTER, "!", paste("echo a\necho b"), ENTER)
        run.assert_not_called()
        self.assertEqual(text.count("Pasted lines are never run"), text.count("! Pasted"))
        self.assertIn("Pasted lines are never run", text)

    def test_a_command_may_be_pasted_after_a_typed_mark(self):
        self.assertIn("typed mark", self.play("!", paste("echo typed mark"), ENTER))

    def test_log_text_with_a_mark_is_still_a_log(self):
        text = self.play(paste("!! start\n2026-03-10 09:00:00 ERROR disk full\n2026-03-10 09:00:01 ERROR disk full"), ENTER)
        self.assertIn("2 entries", text)

    def test_root_has_to_agree_once(self):
        command = "!" + python("print('an' + 'swer')")
        with mock.patch.object(shell, "is_root", lambda: True):
            self.play(command, ENTER, ESC, command, ENTER, ENTER, command, ENTER)
        asked, back, again, ran, ran_again = (self.screens[i] for i in (2, 3, 5, 6, 8))  # after which key
        for screen in (asked, again):
            self.assertIn("[\u276fRun it as root ]", screen)
            self.assertNotIn("answer", screen)
        self.assertNotIn("Run it as root ]", back)
        self.assertEqual((ran.count("answer"), ran_again.count("answer")), (1, 2))
        self.assertNotIn("Run it as root ]", ran_again)

    def test_ctrl_c_stops_a_command(self):
        def stop():
            while not (getattr(self, "shell", None) and self.shell.screen.scanning):
                time.sleep(0.01)
            time.sleep(0.5)
            self.shell.screen.in_window_thread(self.shell.screen._interrupt)
        threading.Thread(target=stop, daemon=True).start()
        began = time.monotonic()
        with mock.patch.object(shell, "is_root", lambda: False):
            text = self.play("!" + python("import time; print('go', flush=True); time.sleep(60)"), ENTER, "/help", ENTER)
        self.assertLess(time.monotonic() - began, 20)
        self.assertIn("Stopped.", text)
        self.assertIn("/lookback", text)  # and the session goes on

    def test_the_status_line_names_the_folder(self):
        (self.dir / "here").mkdir()
        self.play("!cd here", ENTER, columns=140)
        self.assertRegex(self.screens[-1].rstrip().split("\n")[-1], r"here \u00b7 Nothing loaded")
        self.play("!cd ..", ENTER, columns=60)
        self.assertNotIn(self.dir.name, self.screens[-1].rstrip().split("\n")[-1])


if __name__ == "__main__":
    unittest.main()
