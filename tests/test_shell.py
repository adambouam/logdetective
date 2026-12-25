"""Shell commands inside the window: !ls, !cd, and what must never be run."""

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from logdetective import shell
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
