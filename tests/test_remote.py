"""Working on another machine with /remote. A script stands in for ssh and runs everything here,
with another home folder, so these tests need no network and no SSH server."""

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from logdetective.reading import journal, remote
from logdetective.reading.reader import LogReader
from logdetective.reading.remote import AfterMark, Files, Machine, RemoteError
from logdetective.window import shell
from logdetective.window.session import Investigation, Stopped
from tests.helpers import TempDirTest
from tests.test_interactive import ENTER, TAB, SessionTest

LOG = "2026-03-10 09:00:00 INFO start\n2026-03-10 09:00:01 ERROR disk full\n"
FAKE_SSH = r'''#!/bin/sh
while [ "$1" = -o ]; do
    case $2 in ControlMaster=yes) link=yes ;; esac
    shift 2
done
home="FOLDER/${1##*@}"; shift
[ -d "$home" ] || { echo "ssh: Could not resolve hostname" >&2; exit 255; }
[ ! -f "$home/refuse" ] || { cat "$home/refuse" >&2; exit 255; }
[ -z "$link" ] || echo $$ > "$home/link"
echo "Welcome to this machine!"
[ -n "$link" ] || [ ! -f "$home/hang" ] || exec sleep 60
cd "$home"
if [ -z "$link" ] && [ -f "$home/cut" ]; then
    env -i HOME="$home" SHELL=/bin/sh PATH="$home/bin:/usr/bin:/bin" "$@" 2>/dev/null | head -c "$(cat "$home/cut")"
    exit 255
fi
exec env -i HOME="$home" SHELL=/bin/sh PATH="$home/bin:/usr/bin:/bin" "$@"
'''


class Remote:
    """Machines in folders of their own. `self.machine("vm1")` is reached as me@vm1."""

    def setUp(self):
        super().setUp()
        self.machines = self.dir / "machines"
        self.machines.mkdir()
        ssh = self.machines / "ssh"
        ssh.write_text(FAKE_SSH.replace("FOLDER", str(self.machines)))
        ssh.chmod(0o755)
        settings = mock.patch.dict(os.environ, {"LOGDETECTIVE_SSH": str(ssh)})
        settings.start()
        self.addCleanup(settings.stop)

    def machine(self, name, **files):
        home = self.machines / name
        (home / "logs").mkdir(parents=True)
        self.write(f"machines/{name}/logs/shop.log", LOG)
        return home

    def connect(self, name="vm1"):
        machine = Machine(f"me@{name}")
        machine.connect()
        self.addCleanup(machine.close)
        return machine

    def load(self, machine, *words):
        """Return (entries, stats by file name) of what these words mean on the machine."""
        reader = LogReader()
        entries = list(Files(machine, [path for path, _ in machine.find(list(words))[0]]).read(reader))
        return entries, {Path(s.path).name: s for s in reader.stats}

    def ends(self, *pids):
        """Wait until none of these processes is left."""
        until = time.monotonic() + 30
        while any(Path(f"/proc/{pid}").exists() for pid in pids):
            self.assertLess(time.monotonic(), until, "it still runs")
            time.sleep(0.05)


class Targets(unittest.TestCase):
    def test_only_a_name_can_be_a_machine(self):
        for bad in ("-oProxyCommand=touch x", "-v", "", "a b", "vm;ls", "$(id)", "vm\n", "`id`"):
            with self.assertRaises(ValueError, msg=bad):
                Machine(bad)
        for good, label in (("me@vm1", "vm1"), ("vm1", "vm1"), ("ssh://me@vm1:2222", "vm1:2222"),
                            ("me@fe80::1", "fe80::1")):
            self.assertEqual(Machine(good).label, label)

    def test_only_wildcards_and_the_home_folder_mean_something_there(self):
        for word, expected in (("/var/log/*.log", "/var/log/*.log"), ("~/x y", "~'/x y'"), ("~me/a", "~me/a"),
                               ("$(id).log", "'$(id).log'"), ("a[0-9]?", "a[0-9]?"), ("a[;id]", "'a[;id]'"),
                               ("x~", "'x~'"), ("~;id", "'~;id'"), ("it's", "'it'\"'\"'s'")):
            self.assertEqual(remote._quoted(word), expected)

    def test_what_a_login_prints_is_taken_away(self):
        for parts in ([b"Welcome\n\nmark\nout", b"put\n", b""], [b"Wel", b"come\n\nma", b"rk\noutput\n", b""]):
            after = AfterMark("mark")
            self.assertEqual(b"".join(after.feed(p) for p in parts), b"output\n")
        self.assertEqual(b"".join(map(AfterMark("mark").feed, [b"no route", b""])), b"no route")

    def test_messages_say_what_to_do(self):
        for said, expected in (("Host key verification failed.", "ssh me@vm1"),
                               ("x\nno route to host\n", "no route to host"),
                               ("me@vm1: Permission denied (publickey).", "ssh-copy-id me@vm1"),
                               ("", "did not answer")):
            self.assertIn(expected, remote._explained("me@vm1", said))

    def test_a_missing_ssh_is_explained(self):
        with mock.patch.dict(os.environ, {"LOGDETECTIVE_SSH": "no-such-ssh"}):
            with self.assertRaisesRegex(RemoteError, "no-such-ssh is missing on this computer"):
                Machine("vm1").connect()

    def test_ssh_never_asks_and_gets_no_password(self):
        with mock.patch.object(subprocess, "Popen") as popen:
            Machine("vm1").popen()
        command = popen.call_args[0][0]
        self.assertIn("BatchMode=yes", command)
        self.assertEqual(command[-2:], ["vm1", "sh"])


@unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in for the other machine needs Linux")
class Reading(Remote, TempDirTest):
    def test_files_folders_and_packed_files(self):
        self.machine("vm1")
        self.write("machines/vm1/logs/old.log.gz", LOG, gz=True)
        vm = self.connect()
        entries, stats = self.load(vm, "logs", "logs/*.log")
        self.assertEqual((len(entries), set(stats)), (4, {"shop.log", "old.log.gz"}))
        self.assertEqual({(e.service, e.message) for e in entries if e.level == "ERROR"},
                         {("shop", "disk full"), ("old", "disk full")})
        self.assertEqual(stats["shop.log"].path, f"vm1:{self.machines}/vm1/logs/shop.log")
        self.assertEqual(stats["shop.log"].machine, "vm1")

    def test_strange_names_are_only_names(self):
        home = self.machine("vm1")
        for name in ("a;touch pwned.log", "$(touch pwned).log", "it's.log", "-rf.log", "two\nlines.log", "MARK.log",
                     "BODY.log", "ü.log", "a[1].log"):
            (home / "logs" / name).write_text(LOG)
        (home / "logs" / os.fsdecode(b"\xff.log")).write_text(LOG)
        entries, stats = self.load(self.connect(), "logs")
        self.assertEqual([(s.path, s.problem) for s in stats.values() if s.entries != 2], [])
        self.assertEqual(len(entries), 22)
        self.assertEqual(len(self.load(self.connect(), "logs/a[1].log")[0]), 2)
        self.assertEqual(list(self.machines.rglob("pwned")), [])

    def test_links_do_not_count_twice(self):
        home = self.machine("vm1")
        (home / "logs/current.log").symlink_to("shop.log")
        (home / "logs/broken.log").symlink_to("nowhere")
        (home / "linked").symlink_to("logs")
        vm = self.connect()
        self.assertEqual(len(self.load(vm, "logs")[0]), 2)
        self.assertEqual(len(self.load(vm, "logs/current.log")[0]), 2)
        self.assertEqual(len(self.load(vm, "linked")[0]), 2)

    def test_what_cannot_be_read_is_listed_with_the_reason(self):
        home = self.machine("vm1")
        with open(home / "logs/lastlog", "wb") as huge:
            huge.truncate(300_000_000_000)
        (home / "logs/system.journal").write_bytes(b"LPKSHHRH")
        (home / "logs/a.log.xz").write_bytes(b"\xfd7zXZ\0")
        (home / "logs/data.log").write_bytes(b"\0\1\2" * 1000)
        os.mkfifo(home / "logs/pipe")
        _, stats = self.load(self.connect(), "logs")
        self.assertEqual({name: s.problem.split(",")[0] for name, s in stats.items() if s.problem}, {
            "lastlog": "binary file", "system.journal": "systemd journal file", "a.log.xz":
            "this compression is not supported", "data.log": "binary file"})

    @unittest.skipIf(shell.is_root(), "root may read everything")
    def test_protected_files_and_folders(self):
        home = self.machine("vm1")
        (home / "logs/secret.log").write_text(LOG)
        (home / "logs/secret.log").chmod(0)
        (home / "logs/closed").mkdir(mode=0)
        self.addCleanup((home / "logs/closed").chmod, 0o700)
        case = Investigation()
        messages = "\n".join(case.add_remote(self.connect(), ["logs"]))
        self.assertIn("logs/closed (no permission)", messages)
        self.assertIn("may not read some logs on vm1", messages)
        self.assertNotIn("usermod", messages)  # advice for this computer would be wrong
        self.assertEqual([s.denied for s in case.stats if s.path.endswith("secret.log")], [True])
        self.assertEqual(case.timeline.count, 2)

    def test_many_files_with_long_names(self):
        home = self.machine("vm1")
        for i in range(700):
            (home / f"logs/{'long' * 40}{i}.log").write_text(LOG)
        self.assertEqual(len(self.load(self.connect(), "logs")[0]), 1402)

    def test_the_date_of_a_file_tells_the_year(self):
        home = self.machine("vm1")
        (home / "logs/syslog").write_text("Mar 10 09:15:30 host1 sshd[1]: Accepted key\n")
        os.utime(home / "logs/syslog", (1_717_200_000, 1_717_200_000))  # June 2024
        entries, _ = self.load(self.connect(), "logs/syslog")
        self.assertEqual(time.gmtime(entries[0].ts).tm_year, 2024)

    def test_a_lost_connection_is_never_taken_for_the_end(self):
        home = self.machine("vm1")
        (home / "logs/a.log").write_text(LOG * 2000)
        vm = self.connect()
        paths = [path for path, _ in vm.find(["logs"])[0]]
        for cut in (0, 60, 600, 3000, 101_024):
            (home / "cut").write_text(str(cut))
            reader = LogReader()
            list(Files(vm, paths).read(reader))
            self.assertTrue(any(s.failed and s.problem for s in reader.stats), (cut, reader.stats))
            self.assertEqual(len(reader.stats), 2, cut)

    def test_ctrl_c_works_while_the_connection_hangs(self):
        home = self.machine("vm1")
        vm = self.connect()
        paths = [path for path, _ in vm.find(["logs"])[0]]
        (home / "hang").touch()
        began = time.monotonic()
        vm.stopped = lambda: time.monotonic() - began > 0.5

        def progress(_):
            if vm.stopped():
                raise Stopped

        with self.assertRaises(Stopped):
            list(Files(vm, paths).read(LogReader(on_progress=progress)))
        self.assertLess(time.monotonic() - began, 20)

    def test_the_journal(self):
        home = self.machine("vm1")
        (home / "bin").mkdir()
        (home / "bin/journalctl").write_text(
            '#!/bin/sh\necho "$@" > "$HOME/asked"\n'
            '''echo '{"__REALTIME_TIMESTAMP":"1773133200000000","MESSAGE":"failed","PRIORITY":"3",'''
            '''"_SYSTEMD_UNIT":"shop.service"}'\n''')
        (home / "bin/journalctl").chmod(0o755)
        vm, case = self.connect(), Investigation()
        self.assertTrue(vm.has_journal)
        case.add_journal("2h", vm)
        self.assertEqual((case.timeline.count, case.stats[0].path), (1, "vm1: system journal (last 2h)"))
        self.assertIn("--since=@", (home / "asked").read_text())
        with self.assertRaisesRegex(ValueError, "loaded already"):
            case.add_journal("2h", vm)
        self.assertNotIn("--journal", " ".join(case.arguments()))
        self.assertGreater(float(journal.period("1h", mock.Mock(clock=7200, label="x")).arguments[0].split("@")[1]),
                           time.time())

    def test_nothing_is_written_there(self):
        home = self.machine("vm1")
        listing = lambda: sorted((str(p), p.lstat().st_mtime_ns) for p in home.rglob("*") if p.name != "link")
        before = listing()
        vm = self.connect()
        self.load(vm, "logs")
        vm.change_folder("logs")
        vm.close()
        self.assertEqual(listing(), before)


@unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in for the other machine needs Linux")
class Commands(Remote, TempDirTest):
    def run_it(self, machine, command, stop=lambda: False):
        self.shown = []
        return shell.run(command, 80, self.shown.extend, lambda count: None, stop, None, machine)

    def test_output_quotes_and_exit_code(self):
        self.machine("vm1")
        vm = self.connect()
        ended = self.run_it(vm, "pwd; echo \"it's\" '$HOME' \\\\; echo problem >&2; exit 3")
        self.assertEqual((ended.code, self.shown), (3, [f"{self.machines}/vm1", "it's $HOME \\", "problem"]))
        self.assertEqual(self.run_it(vm, "seq 50000").left_out, 48000)
        self.assertEqual(self.run_it(vm, "cat").lines, 0)  # no keys, as on this computer

    def test_changing_the_folder(self):
        home = self.machine("vm1")
        (home / "a b").mkdir()
        vm = self.connect()
        for wanted, expected in (("logs", "logs"), ("..", ""), ("'a b'", "a b"), ("-", ""), ("lo*", "logs"), ("", "")):
            vm.change_folder(wanted)
            self.assertEqual(vm.folder, str(home / expected))
        with self.assertRaisesRegex(ValueError, "nowhere"):
            vm.change_folder("nowhere")
        self.assertEqual(vm.folder, str(home))

    def stubborn(self, home):
        """A command that ignores the polite way to end, together with a child."""
        proof = home / "pids"
        return f"trap '' TERM INT; sh -c 'echo $$ >> {proof}; while :; do sleep 0.1; done' & echo $$ >> {proof}; wait"

    def pids(self, home, count):
        until = time.monotonic() + 30
        while True:
            found = (home / "pids").read_text().split() if (home / "pids").exists() else []
            if len(found) >= count:
                return found
            self.assertLess(time.monotonic(), until)
            time.sleep(0.05)

    def test_stopping_ends_it_on_the_other_machine(self):
        home = self.machine("vm1")
        ended = self.run_it(self.connect(), self.stubborn(home), lambda: (home / "pids").exists())
        self.assertTrue(ended.stopped)
        self.assertFalse(ended.unsure)
        self.ends(*self.pids(home, 1))

    def test_a_command_ends_when_logdetective_is_killed(self):
        home = self.machine("vm1")
        process = self.connect().command(self.stubborn(home), 80)
        pids = self.pids(home, 2)
        process.stdin.close()  # as the system does it for a program that is gone
        self.ends(*pids)
        process.stdout.close()
        process.wait(30)

    def test_what_a_command_left_in_the_background_ends_too(self):
        home = self.machine("vm1")
        ended = self.run_it(self.connect(), f"sleep 60 & echo $! > {home}/pids; echo started")
        self.assertEqual((ended.code, self.shown), (0, ["started"]))
        self.ends(*self.pids(home, 1))

    def test_connecting_leaves_nothing_behind(self):
        home = self.machine("vm1")

        def folder(prefix):
            (self.dir / "s").mkdir()
            return str(self.dir / "s")

        with mock.patch.object(remote.tempfile, "mkdtemp", folder):
            vm = self.connect()
            self.assertTrue(vm.connected)
            link = (home / "link").read_text().strip()
            vm.close()
            self.assertFalse(vm.connected)
            self.ends(link)
            self.assertFalse((self.dir / "s").exists())
            for name in ("nobody", "vm2"):
                with self.assertRaises(RemoteError):
                    self.connect(name)
                self.assertFalse((self.dir / "s").exists())

    def test_a_machine_that_is_no_linux(self):
        home = self.machine("vm1")
        (home / "bin").mkdir()
        (home / "bin/sh").write_text("#!/bin/cat\n")
        (home / "bin/sh").chmod(0o755)
        with self.assertRaises(RemoteError):
            vm = Machine("me@vm1")
            began = time.monotonic()
            vm.stopped = lambda: time.monotonic() - began > 1  # it never says our word, so the user gives up
            vm.connect()


@unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in for the other machine needs Linux")
class InTheWindow(Remote, SessionTest):
    def test_commands_folders_and_paths_are_those_of_the_machine(self):
        self.machine("vm1")
        (self.dir / "here.txt").touch()
        self.play("/remote me@vm1", ENTER, "!ls", ENTER, "!cd logs", ENTER, "!pwd", ENTER, "shop.log", ENTER,
                  "/remote off", ENTER, "!ls", ENTER)
        self.assertNotIn("here.txt", self.screens[4])
        self.assertIn(f"{self.machines}/vm1/logs", self.screens[8])
        self.assertIn("~/logs", self.screens[8])  # in the status line
        self.assertIn("\u276f me@vm1 !pwd", self.results)
        self.assertIn("Read 2 entries from 1 source", self.results)
        self.assertIn("Left me@vm1. You are back on this computer", self.results)
        self.assertIn("The loaded logs stay.", self.results)
        self.assertIn("here.txt", self.screens[-1])
        self.assertIn("\u276f !ls", self.results)

    def test_the_sign_is_there_until_leaving(self):
        self.machine("vm1")
        self.play("/remote me@vm1", ENTER, "!l", "\x15", "/fun off", ENTER, "!exit", ENTER)
        sign = "\u25a6\u2500\u25c9\u2500\u25a6 me@vm1"
        top = [next(row for row in s.split("\n") if row.startswith("\u256d\u2500") and row.endswith("\u256e"))
               for s in self.screens]
        self.assertNotIn("vm1", top[0])
        self.assertTrue(top[2].endswith(f"{sign} \u2500\u256e") and len(top[2]) == 100, top[2])
        self.assertIn("shell", top[3])
        self.assertIn(sign, top[3])
        self.assertIn(" remote: me@vm1 ", top[6])
        self.assertNotIn("vm1", top[-1])

    def test_the_sign_without_unicode_and_in_a_small_window(self):
        self.machine("vm1")
        self.play("/remote me@vm1", ENTER, encoding="ascii", columns=80)
        self.assertIn("- remote: me@vm1 -+", self.screens[-1])
        self.play("/remote me@vm1", ENTER, columns=30, rows=10)
        self.assertTrue(all(len(row) <= 30 for row in self.screens[-1].split("\n")))
        self.assertIn("me@vm1", self.screens[-1])

    def test_connect_and_load_from_two_machines(self):
        for name in ("vm1", "vm2"):
            self.machine(name)
        self.play("/remote me@vm1 logs", ENTER, "/remote me@vm2 logs/*.log", ENTER, "logs/", ENTER, "/files", ENTER)
        self.assertIn("from 2 sources", self.results)
        self.assertIn("1 already loaded", self.results)
        self.assertIn(f"vm1:{self.machines}/vm1/logs/shop.log", self.results)
        self.assertIn(f"vm2:{self.machines}/vm2/logs/shop.log", self.results)

    def test_output_as_logs(self):
        self.machine("vm1")
        self.write("shop.log", "a file of the same name here")
        self.play("/remote me@vm1", ENTER, "!grep -H . logs/shop.log", ENTER, ENTER, "/files", ENTER)
        self.assertIn("Read 2 entries from 1 source", self.results)
        self.assertIn("vm1: !grep -H . logs/shop.log", self.results)

    def test_failures_leave_you_where_you_were(self):
        self.machine("vm1")
        (self.machine("vm2") / "refuse").write_text("me@vm2: Permission denied (publickey).\n")
        self.write("mine.log", LOG)
        text = self.play("/remote", ENTER, "/remote -oProxyCommand=x", ENTER, "/remote me@vm2", ENTER,
                         "/remote me@nobody", ENTER,
                         "/remote off", ENTER, "/remote me@vm1", ENTER, "/remote me@vm2", ENTER, "!pwd", ENTER,
                         "nowhere", ENTER, "./mine.log", ENTER, "!cd nowhere", ENTER)
        for expected in ("Write a machine after /remote", "is not a machine", "ssh-copy-id me@vm2",
                         "Cannot connect to me@nobody",
                         "You are on this computer already", "Nothing found on me@vm1 at: nowhere",
                         "It is on this computer: type /remote off first"):
            self.assertIn(expected, text.replace("\n  ", " "))
        self.assertIn(f"{self.machines}/vm1", self.screens[16])  # still on the first one

    def test_a_lost_connection_shows_and_comes_back(self):
        home = self.machine("vm1")

        def lose():
            os.kill(int((home / "link").read_text()), 9)
            until = time.monotonic() + 30
            while self.shell.machine.connected and time.monotonic() < until:
                time.sleep(0.01)

        self.play("/remote me@vm1", ENTER, "!cd logs", ENTER, lose, "x", "\x15", "!pwd", ENTER)
        self.assertIn("me@vm1 (not connected)", self.screens[5])
        self.assertNotIn("not connected", self.screens[-1])
        self.assertIn(f"{home}/logs", self.screens[-1])  # in the same folder

    def test_logs_of_a_machine_that_is_gone(self):
        home = self.machine("vm1")
        self.play("/remote me@vm1 logs", ENTER, "/remote off", ENTER, "/trace disk", ENTER,
                  lambda: (home / "refuse").write_text("no route to host"), "/trace disk", ENTER, "/reload", ENTER)
        self.assertIn("mention disk", self.results.replace("mentions", "mention"))  # read again after leaving
        self.assertIn("vm1 could not be read completely", self.results)
        self.assertIn("Not everything was read. vm1", self.results)

    def test_root_is_asked_once_and_shown(self):
        home = self.machine("vm1")
        (home / "bin").mkdir()
        (home / "bin/id").write_text("#!/bin/sh\necho 0\n")
        (home / "bin/id").chmod(0o755)
        with mock.patch.object(shell, "is_root", lambda: False):
            self.play("/remote me@vm1", ENTER, "!echo o''ne", ENTER, ENTER, "!echo t''wo", ENTER)
        self.assertIn("root \u00b7", self.screens[2])
        self.assertIn("You are root on me@vm1", self.screens[4])
        self.assertNotIn("\none", self.screens[4])
        self.assertIn("\none", self.results)
        self.assertIn("\ntwo", self.results)

    def test_tab_offers_no_files_of_this_computer(self):
        self.machine("vm1")
        (self.dir / "only-here.log").touch()
        self.play("/remote me@vm1", ENTER, "!cat only", TAB, "\x15", "/scan only", TAB)
        self.assertNotIn("only-here", "\n".join(self.screens))

    def test_leaving_logdetective_ends_the_connection(self):
        home = self.machine("vm1")
        self.play("/remote me@vm1", ENTER)
        self.ends((home / "link").read_text().strip())


if __name__ == "__main__":
    unittest.main()
