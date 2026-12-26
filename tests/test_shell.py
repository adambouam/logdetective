"""Shell commands inside the window: !ls, !cd, and what must never be run."""

import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from logdetective.window import shell
from logdetective.reading import docker
from logdetective.reading.reader import LogReader
from logdetective.reading.remote import Machine, RemoteError
from logdetective.redact import redact
from tests.helpers import TempDirTest
# This also makes the bundled packages importable.
from tests.test_interactive import BACKSPACE, ENTER, ESC, HOME, SessionTest, paste

from logdetective.window.interactive import last_word, quoted
from logdetective.window.screen import copy_to_clipboard, wrap

POSIX = os.name == "posix"


def python(code: str) -> str:
    """A command that works in every shell."""
    return f'"{sys.executable}" -c "{code}"'


class Running(TempDirTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, os.getcwd())
        self.addCleanup(shell.stop_all)
        os.chdir(self.dir)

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

    def alive(self, proof):
        """Is something still writing to this file?"""
        size = proof.stat().st_size
        time.sleep(0.4)
        return proof.stat().st_size > size

    def background(self):
        """A command that leaves a program behind."""
        proof = self.dir / "proof"
        (self.dir / "child.py").write_text(
            f"import time\nwhile True:\n open('{proof.as_posix()}', 'a').write('x'); time.sleep(.05)")
        (self.dir / "parent.py").write_text(
            "import subprocess, sys, os, time\n"
            f"subprocess.Popen([sys.executable, r'{self.dir / 'child.py'}'], stdout=subprocess.DEVNULL, "
            "stderr=subprocess.DEVNULL)\ntime.sleep(1)")
        self.run_it(f'"{sys.executable}" "{self.dir / "parent.py"}"')
        return proof

    def test_programs_in_the_background_end_with_logdetective(self):
        proof = self.background()
        self.assertTrue(self.alive(proof))
        shell.stop_all()
        self.assertFalse(self.alive(proof))
        self.assertFalse(shell._left)

    @unittest.skipUnless(POSIX, "needs Unix signals")
    def test_a_command_of_another_user_is_reported(self):
        threads = threading.active_count()
        with mock.patch.object(shell.os, "killpg", side_effect=PermissionError):
            ended = self.run_it("exec sleep 30", stop_after=0.3)
        self.assertGreater(ended.survivor, 0)
        time.sleep(0.5)
        self.assertLessEqual(threading.active_count(), threads)
        shell.stop_all()
        self.assertFalse(shell._left)

    @unittest.skipUnless(POSIX, "needs Unix signals")
    def test_everything_gets_time_to_clean_up(self):
        proof = self.dir / "clean"
        child = f"import signal,time,sys; signal.signal(2, signal.SIG_IGN); signal.signal(15, lambda *a: " \
                f"(time.sleep(.2), open('{proof}', 'w').close(), sys.exit())); time.sleep(30)"
        (self.dir / "child.py").write_text(child)
        self.run_it(f"'{sys.executable}' '{self.dir}/child.py' & sleep 30", stop_after=1)
        self.assertTrue(proof.exists())

    @unittest.skipUnless(POSIX, "needs setsid")
    def test_a_program_in_its_own_session_ends_when_it_writes(self):
        self.run_it("setsid sh -c 'echo $$ > pid; while :; do echo x; sleep .05; done'; echo", stop_after=0.5)
        time.sleep(0.6)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((Path.cwd() / "pid").read_text()), 0)

    def test_wide_output_needs_little_memory_and_time(self):
        ended = self.run_it(python("[print('a' * 100000) for i in range(3000)]"))
        self.assertEqual(ended.left_out, 1000)
        self.assertLess(sum(map(len, self.shown)), 5_000_000)
        began = time.process_time()
        for line in self.shown:
            wrap([("", line)], 80)
        self.assertLess(time.process_time() - began, 5)  # whole lines took much longer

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
                     '{"time": "2026-03-10T09:00:00Z"}\n{"time": "2026-03-10T09:00:01Z"}'):
            self.assertTrue(self.kept("x", text).lines_of_log(), text[:60])
        for text in ("", ":\n::\n", "2026-03-10 09:00:00\n", "total 4\n" * 9 + "2026-03-10 09:00:00 a\n2026-03-10 09:00:01 b",
                     "README.md\nsetup.py"):
            self.assertFalse(self.kept("x", text).lines_of_log(), text[:60])

    def test_the_service_comes_from_the_command(self):
        for command, service in (
                ("docker logs -t shop 2>&1", "shop"), ("kubectl logs deploy/shop --tail=5", "shop"),
                ("kubectl logs shop -n prod", "shop"), ("journalctl -u nginx --since yesterday", "nginx"),
                ("journalctl -u nginx.service -o short-iso", "nginx"), ("dmesg", "dmesg"), ("cat *.log", "cat"),
                ("tail -n 100 /srv/orders.log | grep x", "orders"), ("", ""), ("echo 'open", "echo"),
                ('grep -E "ERROR|WARN" jboss.log | head', "jboss"), ("ssh vm 'docker logs shop'", "shop")):
            if POSIX or "'" not in command:
                self.assertEqual(shell.service_of(command, "/srv/x"), service, command)

    def test_the_service_is_never_a_secret(self):
        for command in ("docker logs shop --token hunter2secret", "cat l.txt -u admin:hunter2secret",
                        "curl https://x/shop.log -H 'X-Api-Key: hunter2secret'", "mysql -phunter2secret",
                        "mysql -h x -phunter2secret db", "sshpass -p hunter2secret ssh vm dmesg",
                        "redis-cli -h x -a hunter2secret", "curl --user=me:hunter2secret x.log"):
            self.assertNotIn("hunter2secret", shell.service_of(command, "/srv/x"), command)
            self.assertNotIn("hunter2secret", redact(command), command)

    def test_the_service_stays_after_changing_the_folder(self):
        for name in ("shop", "orders"):
            (self.dir / name).mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.dir / "shop")
        text = "app.log:2026-03-10 09:00:00 a\napp.log:2026-03-10 09:00:01 b"
        kept = self.kept("grep -H x app.log", text)
        os.chdir(self.dir / "orders")
        self.assertEqual({e.service for e in kept.read(LogReader())}, {"shop"})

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

    def grep(self, text, command="grep -n x"):
        reader = LogReader()
        entries = list(self.kept(command, text).read(reader))
        return entries, reader.stats[0]

    def test_lines_found_by_grep(self):
        T = "2026-03-10 09:00:0"
        for name, text, expected in (
                ("numbers", f"12:{T}0 ERROR one\n14:{T}1 WARN two", ["one", "two"]),
                ("files", f"a.log:{T}0 ERROR one\nb/c.log:{T}1 WARN two", ["one", "two"]),
                ("both", f"a.log:12:{T}0 ERROR one\n/var/log/syslog:14:{T}1 WARN two", ["one", "two"]),
                ("no prefix", f"{T}0 ERROR one\n{T}1 WARN a.b:{T}1 two", ["one", f"a.b:{T}1 two"]),
                ("level first", f"a.log:12:ERROR {T}0 one\na.log:13:WARN {T}1 two", ["one", "two"]),
                ("Tomcat", "catalina.out:10-Mar-2026 09:00:00.000 INFO [main] one\n"
                           "catalina.out:10-Mar-2026 09:00:01.000 INFO [main] two", ["one", "two"]),
                ("time of day", "pay.log:09:15:30 ERROR one\npay.log:09:15:31 ERROR two", ["one", "two"]),
                ("syslog", "syslog:12:Mar 10 09:00:00 vm app[1]: one\nsyslog:15:Mar 10 09:00:01 vm app[1]: two",
                 ["one", "two"]),
                ("dated name", f"app.log.2026-03-10:{T}0 one\napp.log.2026-03-10:{T}1 two", ["one", "two"]),
                ("Windows", f"C:\\logs\\pay.log:12:{T}0 one\nC:\\logs\\pay.log:13:{T}1 two", ["one", "two"]),
                ("JSON", 'a.log:3:{"time": "2026-03-10T09:00:00Z", "msg": "one"}\n'
                         'a.log:4:{"time": "2026-03-10T09:00:01Z", "msg": "two"}', ["one", "two"])):
            with self.subTest(name):
                entries, stats = self.grep(text)
                self.assertEqual((len(entries), stats.skipped), (2, 0))
                for entry, message in zip(entries, expected):
                    self.assertIn(message, entry.message)
                    self.assertNotIn(".log:", entry.message.replace("a.b:", ""))
                self.assertTrue(self.kept("grep x", text).lines_of_log())

    def test_grep_names_the_service_and_the_date_stays_whole(self):
        entries, stats = self.grep("logs/orders.log:12:2026-03-10 09:00:00 ERROR one\npay.log:7:2026-03-10 09:00:01 WARN two")
        self.assertEqual([e.service for e in entries], ["orders", "pay"])
        self.assertEqual((entries[1].ts - entries[0].ts, stats.assumed_zone), (1, 2))

    def test_access_logs_lose_the_prefix(self):
        line = '10.0.0.1 - - [10/Mar/2026:09:00:0{} +0000] "GET /x HTTP/1.1" 500 12'
        entries, _ = self.grep("".join(f"shop.log:{i}:{line.format(i)}\n" for i in (1, 2)))
        self.assertEqual({e.service for e in entries}, {"shop"})
        self.assertNotIn("shop.log", entries[0].message)

    def test_traces_stay_with_their_own_file(self):
        entries, _ = self.grep("a.log:1:2026-03-10 09:00:00 ERROR one\n--\nb.log-40-\tat x.Y(Z.java:1)\n"
                               "b.log:41:2026-03-10 09:00:01 ERROR two\nb.log-42-\tat x.Q(Z.java:2)\n")
        self.assertEqual([len(e.extra) for e in entries], [0, 1])
        entries, stats = self.grep(
            "a.log:1:2026-03-10 09:00:00 ERROR one\na.log-2-Traceback (most recent call last):\n"
            "a.log-3-  File \"x.py\", line 1, in go\na.log-4-    go()\na.log-5-ValueError: bad\n")
        self.assertEqual((len(entries[0].extra), stats.skipped), (4, 0))

    def test_ordinary_logs_have_no_prefix(self):
        """What looks like one in a file is text, and must not disturb the lines after it."""
        for text in ("09:15:30 INFO start\nuser.id:1234567890\n09:15:31 ERROR disk full\n",
                     "09:15:30 INFO start\nbackup/db.sql:2026-03-10 09:00:00 done\n09:15:31 ERROR disk full\n",
                     "2026-03-10 09:15:30 INFO a\n404-1234567890 called\n2026-03-10 09:15:31 INFO b\n",
                     "2026-03-10 09:15:30 INFO a\ncache/42:1700000000\n--\n2026-03-10 09:15:31 INFO b\n"):
            for entries in (list(self.kept("cat x", text).read(LogReader())), list(LogReader().read_text(text, "x"))):
                self.assertEqual(len(entries), 2, text)
                self.assertLess(entries[1].ts - entries[0].ts, 2)


class Completing(unittest.TestCase):
    def test_the_last_word(self):
        for text, word in (("!cat my", "my"), ("!cat 'my d", "my d"), ("!cat 'my dir'/a", "my dir/a"), ("!a;b", "b"), ("!", "")):
            if POSIX or "'" not in text:
                self.assertEqual(last_word(text)[1], word)

    @unittest.skipUnless(POSIX, "Unix quoting")
    def test_file_names_are_only_names(self):
        for path, written in (("a.log", "a.log"), ("my dir", "'my dir'"), ("x;touch pwned", "'x;touch pwned'"),
                              ("$(id)", "'$(id)'"), ("-rf", "./-rf"), ("~/a b", "~/'a b'"), ("a\nb", ""), ("\x1bc", "")):
            self.assertEqual(quoted(path), written)

    @unittest.skipIf(POSIX, "Windows quoting")
    def test_file_names_are_only_names_on_windows(self):
        for path, written in (("a.log", "a.log"), ("my dir", '"my dir"'), ("x&calc", '"x&calc"'), ("%PATH%", "")):
            self.assertEqual(quoted(path), written)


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

    def test_a_secret_in_the_command_is_masked_in_the_text_for_an_ai(self):
        self.play(self.log_command() + " password=hunter2secret", ENTER, ENTER, "/copy ai out.md", ENTER)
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

    def test_the_mark_takes_the_place_of_the_prompt(self):
        self.play("!", "ls", HOME, "x", BACKSPACE, BACKSPACE, ESC)
        def box(screen):
            return next(row for row in screen.split("\n") if row.startswith("\u2502 ")).strip("\u2502 ")
        self.assertEqual([box(s).split("  ")[0] for s in self.screens[1:-1]],
                         ["! Type a shell command, such as ls -lh or cd logs", "! ls", "! ls", "! xls", "! ls",
                          "\u276f ls"])  # deleting the mark leaves the shell mode and keeps the text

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
        self.assertEqual(Path.cwd().resolve(), Path(self.dir).resolve())

    def test_a_wrong_folder_and_a_cd_that_does_not_last(self):
        text = self.play("!cd nowhere", ENTER, "!cd .. && echo hi", ENTER)
        self.assertIn("nowhere", text)
        self.assertIn("The folder is still", text)
        self.assertEqual(Path.cwd().resolve(), Path(self.dir).resolve())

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

    @unittest.skipUnless(POSIX, "such names do not exist on Windows")
    def test_tab_writes_names_with_quotes(self):
        (self.dir / "x;touch pwned").write_text("inside")
        (self.dir / "my dir").mkdir()
        text = self.play("!cat x", "\t", ENTER, ENTER, "!cd my", "\t", ENTER, ENTER)
        self.assertIn("inside", text)
        self.assertFalse((self.dir / "pwned").exists())
        self.assertEqual(Path.cwd().name, "my dir")

    def test_a_pasted_mark_never_counts_as_typed(self):
        with mock.patch.object(shell, "run") as run:
            text = self.play("x", paste("!echo pwned"), "\x01", "\x1b[3~", ENTER, "\x10", ENTER)
        run.assert_not_called()
        self.assertIn("Pasted lines are never run", text)

    def test_history_may_repeat_a_command(self):
        text = self.play("!echo again", ENTER, "\x10", ENTER)
        self.assertEqual(self.results.count("again"), 4)
        self.assertNotIn("never run", text)

    def test_spaces_before_the_mark(self):
        self.play("  !echo hi")
        self.assertIn("\u2500 shell \u2500", self.screens[1])

    def test_no_room_for_a_temporary_file(self):
        with mock.patch.object(shell.tempfile, "TemporaryFile", side_effect=FileNotFoundError("none")):
            text = self.play("!echo still works", ENTER)
        self.assertEqual(self.results.count("still works"), 2)
        self.assertNotIn("Add as logs", text)

    def test_a_question_as_root_is_not_asked_later(self):
        with mock.patch.object(shell, "is_root", lambda: True):
            self.play("!echo aaa >> A", ENTER, "!echo bbb", ENTER, ENTER, ENTER, ESC, ENTER)
        self.assertFalse((self.dir / "A").exists())
        self.assertNotIn("Run it as root ]", self.screens[-1])

    def test_a_command_does_not_start_after_leaving(self):
        slow = shell.Kept.__init__

        def init(kept, command):
            time.sleep(0.5)
            slow(kept, command)
        with mock.patch.object(shell.Kept, "__init__", init):
            code = f"import time; time.sleep(1); open('{(self.dir / 'late').as_posix()}', 'w')"
            self.shell = None
            self.leave_during("!" + python(code))
        time.sleep(1.5)
        self.assertFalse((self.dir / "late").exists())

    def leave_during(self, command):
        def leave():
            while not (self.shell and self.shell.screen.busy is False):
                time.sleep(0.01)
            while not self.shell.screen.busy:
                time.sleep(0.01)
            time.sleep(0.1)
            self.shell.screen.close()
        threading.Thread(target=leave, daemon=True).start()
        try:
            self.play(command, ENTER)
        except (AssertionError, AttributeError):
            pass  # the window is gone while the test still wants to look at it

    @unittest.skipUnless(POSIX, "links need rights on Windows")
    def test_a_path_behind_a_link_stays_the_same_file(self):
        (self.dir / "real" / "deep").mkdir(parents=True)
        (self.dir / "link").symlink_to(self.dir / "real" / "deep")
        (self.dir / "real" / "pay.log").write_text("\n".join(LINES))
        text = self.play("!cd real", ENTER, "/reload", ENTER, paths=["link/../pay.log"])
        self.assertNotIn("cannot read", text)
        self.assertEqual(self.shell.case.timeline.count, 70)

    def test_a_secret_in_an_option_is_in_no_report(self):
        self.play(self.log_command() + " -u admin:hunter2secret", ENTER, ENTER, "/copy ai out.md", ENTER,
                  "/report", ENTER)
        files = [p.read_text(encoding="utf-8") for p in (*self.dir.glob("*.md"), *self.dir.glob("*.html"))]
        self.assertEqual(len(files), 2)
        self.assertNotIn("hunter2secret", "".join(files))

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


@unittest.skipIf(POSIX, "only Windows looks for programs in the current folder")
class ProgramsInTheLogFolder(TempDirTest):
    """Somebody's logs may come with a docker.exe. Only a ! command may start what lies there."""

    def setUp(self):
        super().setUp()
        for name in ("docker", "ssh", "clip", "taskkill"):
            (self.dir / f"{name}.exe").write_bytes(b"MZ")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.dir)

    def started(self, action):
        """The programs that this wants to start, without starting them."""
        with mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError) as popen:
            try:
                action()
            except (OSError, ValueError):
                pass
        return [call.args[0][0] for call in popen.call_args_list]

    def test_they_are_never_started(self):
        web = docker.Logs((docker.Container("web"),))
        for name, action in {"docker ps": docker.containers, "docker logs": lambda: list(web.read(LogReader())),
                             "ssh": lambda: Machine("vm1").popen(), "clip": lambda: copy_to_clipboard("x"),
                             "taskkill": lambda: shell._stop(mock.Mock(pid=0))}.items():
            for path in (os.environ["PATH"], f".;;{os.environ['PATH']}"):
                with self.subTest(name, path=path[:3]), mock.patch.dict(os.environ, {"PATH": path}):
                    for program in self.started(action):
                        self.assertTrue(os.path.isabs(program), program)
                        self.assertNotEqual(Path(program).parent.resolve(), self.dir.resolve())

    def test_what_is_only_there_is_missing(self):
        with mock.patch.dict(os.environ, {"PATH": "."}):
            with self.assertRaisesRegex(ValueError, "no docker program on this computer"):
                docker.containers()
            with self.assertRaisesRegex(RemoteError, "ssh is missing on this computer"):
                Machine("vm1").popen()

    def test_a_program_that_is_named_with_its_folder(self):
        with mock.patch.dict(os.environ, {"LOGDETECTIVE_SSH": r"C:\tools\ssh.exe -p 22"}):
            self.assertEqual(self.started(lambda: Machine("vm1").popen()), [r"C:\tools\ssh.exe"])


if __name__ == "__main__":
    unittest.main()
