"""Working on another machine with /remote. A script stands in for ssh and runs everything here,
with another home folder, so these tests need no network and no SSH server."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from logdetective.reading import journal, remote
from logdetective.reading.reader import LogReader
from logdetective.reading.remote import AfterMark, Files, Machine, RemoteError, known_machines
from logdetective.window import shell
from logdetective.window.session import Investigation, Stopped
from tests.helpers import TempDirTest
from tests.test_interactive import DOWN, ENTER, ESC, TAB, SessionTest  # makes the bundled packages importable

from logdetective.window.screen import Screen

LOG = "2026-03-10 09:00:00 INFO start\n2026-03-10 09:00:01 ERROR disk full\n"
FAKE_SSH = r'''#!/bin/sh
[ "$1" != -G ] || { printf 'user me\nidentityfile ~/.ssh/id_rsa\nidentityfile ~/.ssh/id_ed25519\n'; exit; }
while [ "$1" = -o ]; do
    case $2 in ControlMaster=yes) link=yes ;; BatchMode=no) asks=yes ;;
        PreferredAuthentications=none) nothing=yes ;; esac
    shift 2
done
home="FOLDER/${1##*@}"; shift
[ -d "$home" ] || { echo "ssh: Could not resolve hostname ${home##*/}: Name or service not known" >&2; exit 255; }
[ ! -f "$home/refuse" ] || { cat "$home/refuse" >&2; exit 255; }
if [ -f "$home/unknown" ]; then  # what this file says is the answer of the user
    [ -n "$asks" ] && grep -q yes "$home/unknown" ||
        { echo "Host key verification failed." >&2; exit 255; }
    rm "$home/unknown"
fi
[ -z "$nothing" ] || { echo "me@vm: Permission denied (publickey,password)." >&2; exit 255; }
grep -q "^ssh-ed25519 " "$home/.ssh/authorized_keys" 2>/dev/null && key=yes
if [ -f "$home/password" ] && [ -z "$key" ]; then  # only a login that may ask gets in, and what shares its connection
    if [ -n "$asks" ]; then echo asked >> "$home/asked"; cat "$home/password" >&2; [ ! -s "$home/password" ] || exit 255
    elif [ -n "$link" ] || ! kill -0 "$(cat "$home/link")" 2>/dev/null; then
        echo "me@vm: Permission denied (publickey,password)." >&2; exit 255
    fi
fi
[ -z "$link" ] || echo $$ > "$home/link"
echo "Welcome to this machine!"
[ -n "$link" ] || [ ! -f "$home/slow" ] || sleep 0.4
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

    def test_a_port_behind_the_name(self):
        for typed, address, by_hand in (
                ("me@vm1:2222", "ssh://me@vm1:2222", "-p 2222 me@vm1"), ("vm1:22", "ssh://vm1:22", "-p 22 vm1"),
                ("ssh://me@vm1:2222", "ssh://me@vm1:2222", "-p 2222 me@vm1"), ("ssh://vm1", "ssh://vm1", "vm1"),
                ("me@[fe80::1]:2222", "ssh://me@[fe80::1]:2222", "-p 2222 me@fe80::1"),
                ("me@fe80::1", "me@fe80::1", "me@fe80::1"), ("::1", "::1", "::1"), ("vm1", "vm1", "vm1")):
            with self.subTest(typed), mock.patch.object(subprocess, "Popen") as popen:
                Machine(typed).popen()
                self.assertEqual(popen.call_args[0][0][-2:], [address, "sh"])
                # This is what the user has to type, also behind ssh-copy-id.
                self.assertTrue(remote._explained(typed, "Host key verification failed.").endswith(f": ssh {by_hand}"))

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
                               ("ssh: Could not resolve hostname vm1: No address associated with hostname",
                                "no machine named vm1. "),
                               ("ssh: Could not resolve hostname vm1: Temporary failure in name resolution",
                                "Temporary failure"),  # the name may be right
                               ("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nHost key verification failed.",
                                "not the machine it was"),
                               ("me@vm1: Permission denied (publickey).", "IdentityFile"),
                               ("", "did not answer")):
            self.assertIn(expected, remote._explained("me@vm1", said))

    def test_how_to_set_up_a_key(self):
        refused = "me@vm1: Permission denied (publickey,password)."
        with tempfile.TemporaryDirectory() as home, mock.patch.object(remote.Path, "home", lambda: Path(home)):
            for windows in (False, True):
                with mock.patch.object(remote, "WINDOWS", windows):
                    self.assertIn("ssh-keygen", remote._explained("me@vm1", refused))  # there is none yet
            (Path(home) / ".ssh").mkdir()
            (Path(home) / ".ssh/id_ed25519.pub").touch()
            with mock.patch.object(remote, "WINDOWS", False):
                self.assertIn("ssh-copy-id me@vm1", remote._explained("me@vm1", refused))
            with mock.patch.object(remote, "WINDOWS", True):  # it has no ssh-copy-id
                said = remote._explained("me@vm1", refused)
            self.assertIn("id_ed25519.pub\" | ssh me@vm1", said)
            self.assertIn("tr -cd '\\12\\40-\\176' >>", said)  # without the mark that PowerShell adds
            self.assertNotIn("ssh-copy-id", said)
            self.assertNotIn("ssh-keygen", said)
        wrong = "Permission denied, please try again.\n" * 2 + refused
        self.assertIn("did not accept that login", remote._explained("me@vm1", wrong, asked=True))

    def test_a_missing_ssh_is_explained(self):
        with mock.patch.dict(os.environ, {"LOGDETECTIVE_SSH": "no-such-ssh"}):
            with self.assertRaisesRegex(RemoteError, "no-such-ssh is missing on this computer"):
                Machine("vm1").connect()

    def test_which_key_is_used(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(remote, "ssh_folder", lambda: Path(home, ".ssh")):
            machine, folder = Machine("vm1"), Path(home, ".ssh")
            folder.mkdir()
            tried = [folder / name for name in ("id_rsa", "id_ed25519_sk", "id_ed25519")]
            with mock.patch.object(machine, "_key_files", lambda: tried):
                for name in ("id_ed25519_sk", "id_rsa", "id_other", "id_ed25519"):  # the last one is the best
                    (folder / name).touch()
                    (folder / f"{name}.pub").touch()
                    if name in ("id_rsa", "id_ed25519"):
                        self.assertEqual(machine.own_key(), (folder / f"{name}.pub", False))
                for path in folder.glob("id_*"):
                    path.unlink()
                (folder / "id_ed25519").write_text("half of a key")
                with self.assertRaisesRegex(RemoteError, "IdentityFile"):
                    machine.own_key()
                self.assertEqual((folder / "id_ed25519").read_text(), "half of a key")  # never replaced

    def test_windows_waits_without_a_limit_of_ours(self):
        """With one, its ssh never tried the second address of localhost."""
        self.assertEqual(any(o.startswith("ConnectTimeout") for o in remote.OPTIONS), os.name != "nt")

    def test_no_ssh_moves_into_the_background(self):
        self.assertIn("ControlPersist=no", remote.OPTIONS)  # whatever the user's own settings say

    def test_ssh_never_asks_and_gets_no_password(self):
        with mock.patch.object(subprocess, "Popen") as popen:
            Machine("vm1").popen()
        command = popen.call_args[0][0]
        self.assertIn("BatchMode=yes", command)
        self.assertEqual(command[-2:], ["vm1", "sh"])

    def test_ssh_may_ask_on_the_terminal_but_not_through_us(self):
        with mock.patch.object(subprocess, "Popen") as popen:
            Machine("vm1").popen(asking=True)
        self.assertIn("BatchMode=no", popen.call_args[0][0])
        self.assertNotIn("BatchMode=yes", popen.call_args[0][0])
        self.assertEqual(popen.call_args[1]["stdin"], subprocess.PIPE)  # so ssh asks on the terminal itself
        self.assertFalse(popen.call_args[1].get("start_new_session"))


class KnownMachines(TempDirTest):
    def names(self, text):
        self.write(".ssh/config", text)
        with mock.patch.object(remote, "ssh_folder", lambda: self.dir / ".ssh"):
            return known_machines()

    def test_names_and_where_they_lead(self):
        self.assertEqual(self.names("""
# Host comment
Host shop db
    HostName 10.0.0.5
    User me
    Port 2222
host=plain
Host "quoted" *.example.com !no web-?
  User x
Host shop
  User other
Match host nothing
  User nobody
Host *
  User everyone
"""), [("shop", "me@10.0.0.5:2222"), ("db", "me@10.0.0.5:2222"), ("plain", ""), ("quoted", "x@quoted")])

    def test_no_code_hosts_and_nothing_that_is_no_name(self):
        self.assertEqual(self.names("Host github.com\n User git\nHost -oProxyCommand=x $(id) vm;ls ok\n"), [("ok", "")])

    def test_included_files(self):
        self.write(".ssh/more/a.conf", "Host a\n")
        self.write(".ssh/more/b.conf", "Include config\nHost b\n")  # in a circle
        self.assertEqual(self.names("Include more/*.conf missing\nHost c\n"), [("a", ""), ("b", ""), ("c", "")])

    def test_strange_files(self):
        for text in ("", "Host", "Host \"", "Include", "Include \0", "\0\xff" * 50, "HostName x\nUser y"):
            self.assertEqual(self.names(text), [], text)
        with mock.patch.object(remote, "ssh_folder", lambda: self.dir / "nowhere"):
            self.assertEqual(known_machines(), [])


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

    def test_every_way_to_write_a_path_means_the_same_file(self):
        home = self.machine("vm1")
        (home / "logs/sub").mkdir()
        (home / "linked").symlink_to("logs")
        vm = self.connect()
        vm.change_folder("logs/sub")
        for word in ("../shop.log", "../*.log", "..", f"{home}/logs/sub/../shop.log", "../../linked",
                     "../../linked/shop.log", "./../shop.log", "~/logs//shop.log"):
            self.assertEqual(vm.find([word])[0], [(f"{home}/logs/shop.log",) * 2], word)
            self.assertEqual(len(self.load(vm, word)[0]), 2, word)

    def test_many_files_by_wildcard_are_found_quickly(self):
        home = self.machine("vm1")
        for i in range(4000):
            (home / f"logs/{i}.txt").touch()
        vm, began = self.connect(), time.monotonic()
        self.assertEqual(len(vm.find(["logs/*.txt"])[0]), 4000)
        self.assertLess(time.monotonic() - began, 4)  # twice as many files once took 24 seconds

    def test_a_huge_header_is_not_read_into_memory(self):
        name = tarfile.TarInfo("x")
        name.type, name.size = tarfile.GNUTYPE_LONGNAME, 1 << 40
        with self.assertRaises(tarfile.ReadError):
            tarfile.open(fileobj=io.BytesIO(name.tobuf(tarfile.GNU_FORMAT)), mode="r|", tarinfo=remote._Header).next()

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
            "this compression is not supported", "data.log": "binary file", "pipe": "not a regular file"})

    @unittest.skipIf(shell.is_root(), "root may read everything")
    def test_protected_files_and_folders(self):
        home = self.machine("vm1")
        (home / "logs/secret.log").write_text(LOG)
        (home / "logs/secret.log").chmod(0)
        (home / "logs/ü secret.log").write_text(LOG)
        (home / "logs/ü secret.log").chmod(0)
        (home / "logs/closed").mkdir(mode=0)
        self.addCleanup((home / "logs/closed").chmod, 0o700)
        case = Investigation()
        messages = "\n".join(case.add_remote(self.connect(), ["logs"]))
        self.assertIn("logs/closed (no permission)", messages)
        self.assertIn("may not read some logs on vm1", messages)
        self.assertNotIn("usermod", messages)  # advice for this computer would be wrong
        self.assertEqual([s.denied for s in case.stats if s.path.endswith("secret.log")], [True, True])
        self.assertEqual(case.timeline.count, 2)
        # Another user of the same machine reads what is missing, and nothing twice.
        for name in ("secret.log", "ü secret.log"):
            (home / "logs" / name).chmod(0o600)
        root = Machine("root@vm1")
        root.connect()
        self.addCleanup(root.close)
        self.assertIn("1 already loaded", "\n".join(case.add_remote(root, ["logs"])))
        self.assertEqual(case.timeline.count, 6)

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

    def test_stopping_endless_output_is_quick_and_certain(self):
        self.machine("vm1")
        vm, began = self.connect(), time.monotonic()
        ended = self.run_it(vm, "yes", lambda: time.monotonic() - began > 1)
        self.assertEqual((ended.stopped, ended.unsure), (True, False))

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
        for expected in ("Write a machine after /remote", "is not a machine", "me@vm2 did not accept your key",
                         "knows no machine named nobody",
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

    def test_old_menus_never_act_on_the_wrong_machine(self):
        for name in ("vm1", "vm2"):
            self.machine(name)
        self.write("mine.log", LOG)
        self.play("/remote me@vm1", ENTER, ESC, "/remote me@vm2", ENTER, ESC, "/remote off", ENTER, ESC)
        self.assertIn("Leave me@vm1", self.screens[3])
        self.assertIn("Leave me@vm2", self.screens[6])
        self.assertNotIn("Leave", self.screens[9].split("back on this computer")[-1])

    def test_a_search_never_loads_files(self):
        self.machine("vm1")
        self.play("/remote me@vm1 logs/shop.log", ENTER, "cannot open ~/logs", ENTER, "disk * full", ENTER)
        self.assertEqual(self.shell.case.timeline.count, 2)
        self.assertEqual(len(self.shell.case.stats), 1)
        self.assertIn("No pattern or sample contains 'disk * full'", self.results)

    def test_a_search_works_without_a_connection(self):
        home = self.machine("vm1")

        def lose():
            (home / "refuse").write_text("no route to host")
            os.kill(int((home / "link").read_text()), 9)
            while self.shell.machine.connected:
                time.sleep(0.01)

        self.play("/remote me@vm1 logs", ENTER, lose, "disk.full", ENTER)
        self.assertIn("No pattern or sample contains 'disk.full'", self.results)

    def test_changing_the_folder_after_and_with_ctrl_c(self):
        home = self.machine("vm1")
        (home / "slow").touch()

        def interrupt():
            time.sleep(1)
            self.shell.screen.app.loop.call_soon_threadsafe(self.shell.screen._interrupt)

        def hang():
            (home / "hang").touch()
            self.began = time.monotonic()

        keys = threading.Timer(3, lambda: interrupt())
        self.play("/remote me@vm1", ENTER, lambda: threading.Thread(target=interrupt).start(), "!sleep 30", ENTER,
                  "!cd logs", ENTER, hang, lambda: keys.start(), "!cd ..", ENTER)
        self.assertIn(f"Now in {home}/logs", self.results)
        self.assertLess(time.monotonic() - self.began, 30)
        self.assertIn("! Stopped.", self.results)

    def test_an_unreachable_machine_is_mentioned_whatever_the_reason(self):
        home = self.machine("10.0.0.5")
        refused = "Permission denied (publickey)."
        self.play("/remote me@10.0.0.5 logs", ENTER, lambda: (home / "refuse").write_text(refused),
                  "/reload", ENTER, "/files", ENTER)
        self.assertIn("Not everything was read.", self.results)
        listing = self.results.split("/files\n")[-1]
        self.assertIn("did not accept your key", listing)
        self.assertNotIn("10.0.0.5", listing)

    def test_a_path_is_no_request_id(self):
        self.machine("vm1")
        self.write("machines/vm1/logs/b.log", LOG)
        self.play("/remote me@vm1 logs/shop.log", ENTER, "/trace", ENTER, "logs/b.log", ENTER,
                  "/trace", ENTER, "a.b", ENTER)
        self.assertEqual(self.shell.case.timeline.count, 4)
        self.assertIn("No log entry mentions 'a.b'", self.results)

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

    def test_ssh_asks_for_a_password_and_the_window_comes_back(self):
        home = self.machine("vm1")
        (home / "password").touch()
        self.play("/remote me@vm1 logs", ENTER, "!pwd", ENTER, "/remote off", ENTER, "/trace disk", ENTER,
                  "/trace disk", ENTER)
        self.assertIn("Now on me@vm1", self.results)
        self.assertIn("Read 2 entries from 1 source", self.results)
        self.assertIn(f"\n{home}", self.results)
        self.assertNotIn("could not be read", self.results)
        # Once for all commands, and once more for all that is read after leaving.
        self.assertEqual((home / "asked").read_text(), "asked\n" * 2)
        self.ends((home / "link").read_text().strip())  # also when it was not the current machine any more

    def test_a_list_of_machines_to_choose_from(self):
        for name in ("vm1", "vm2", "off"):
            self.machine(name)
        self.write(".ssh/config", "Host vm1\n HostName 10.0.0.5\nHost off\nHost gone\n")
        self.play("/remote me@vm2", ENTER, "/remote", ENTER, DOWN, DOWN, ENTER, "1", ENTER,
                  "/remote", ENTER, "/remote off", ENTER, "/remote", ENTER, "3", ENTER)
        self.assertIn("Which machine?", self.screens[4])
        self.assertIn("1. vm1  10.0.0.5", self.screens[4])
        self.assertNotIn("me@vm2\n", self.screens[4].split("Which machine?")[-1])  # we are there
        self.assertIn("knows no machine named gone", self.screens[7])
        self.assertIn("1. vm1", self.screens[7])  # still there to choose another one
        self.assertIn("Now on vm1", self.results)
        self.assertRegex(self.screens[11].split("Which machine?")[-1], r"\d\. me@vm2")  # used before
        self.assertIn("Now on off", self.results)  # a machine by that name can be chosen

    def test_tab_completes_machines(self):
        self.write(".ssh/config", "Host shop-1 shop-2 db\n")
        self.play("/remote sh", TAB)
        self.assertIn("/remote shop-", self.screens[-1])
        self.assertIn("shop-2", self.screens[-1])
        self.assertNotIn("db", self.screens[-1])

    def test_a_machine_with_a_port(self):
        self.machine("vm1:2222")
        self.play("/remote me@vm1:2222 logs", ENTER, "/files", ENTER)
        self.assertIn("Now on me@vm1:2222", self.results)
        self.assertIn("vm1:2222/logs/shop.log", self.results)

    def test_a_wrong_password_and_a_key_that_works(self):
        home = self.machine("vm1")
        (home / "password").write_text("me@vm1: Permission denied (publickey,password).\n")
        self.machine("vm2")
        with mock.patch.object(Screen, "step_aside", autospec=True, side_effect=Screen.step_aside) as aside:
            self.play("/remote me@vm1", ENTER, "/remote me@vm2", ENTER)
            self.assertEqual(aside.call_count, 1)  # not for the second one: its key works
        self.assertIn("me@vm1 did not accept", self.results)
        self.assertIn("Now on me@vm2", self.results)

    def one_login_for_each_command(self):
        """As on Windows, where ssh cannot share a connection: here because the name of its folder is too long."""
        def folder(prefix=""):
            path = self.dir / f"{prefix}{'x' * 90}{time.monotonic_ns()}"
            path.mkdir()
            return str(path)
        patched = mock.patch.object(remote.tempfile, "mkdtemp", folder)
        patched.start()
        self.addCleanup(patched.stop)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
    def test_the_first_login_and_a_key_with_two_clicks(self):
        self.one_login_for_each_command()
        home = self.machine("vm1")
        (home / "password").touch()
        (home / "unknown").write_text("yes")
        self.write("machines/vm1/.ssh/authorized_keys", "# without a line end")
        self.play("/remote me@vm1 logs", ENTER, ENTER, ENTER, "!pwd", ENTER)
        self.assertIn("[❯Connect for the first time ]", self.screens[2])
        self.assertIn("[❯Set up a key ]", self.screens[3])
        self.assertIn("Made a key without a passphrase", self.results)
        self.assertIn("Added your key to me@vm1", self.results)
        self.assertIn("Read 2 entries from 1 source", self.results)
        self.assertIn(f"\n{home}", self.results)
        self.assertEqual((home / "asked").read_text(), "asked\n")  # for a password, once
        ours = (self.dir / ".ssh/id_ed25519.pub").read_text()
        self.assertEqual((home / ".ssh/authorized_keys").read_text(), f"# without a line end\n{ours}")

    def test_ctrl_c_after_a_wrong_password(self):
        home = self.machine("vm1")
        (home / "password").write_text("Permission denied, please try again.\n")  # all that ssh has said by then
        self.play("/remote me@vm1", ENTER)
        self.assertIn("Stopped.", self.results)
        self.assertNotIn("Cannot connect", self.results)

    def test_a_first_login_that_the_user_refuses(self):
        self.one_login_for_each_command()
        home = self.machine("vm1")
        (home / "unknown").write_text("no")
        self.play("/remote me@vm1", ENTER, ENTER)
        self.assertIn("did not confirm that this is me@vm1", self.results)
        self.assertNotIn("Now on", self.results)

    def test_a_key_that_does_not_help(self):
        self.one_login_for_each_command()
        home = self.machine("vm1")
        (home / "password").touch()
        self.write(".ssh/id_rsa", "secret")
        self.write(".ssh/id_rsa.pub", f"ssh-rsa {'A' * 60} me@here\n")  # the stand-in takes no such key
        self.play("/remote me@vm1", ENTER, ENTER)
        self.assertIn("has your key now, but ssh could not log in with it", self.results)
        self.assertEqual((home / ".ssh/authorized_keys").read_text(), f"ssh-rsa {'A' * 60} me@here\n")
        self.assertFalse((self.dir / ".ssh/id_ed25519").exists())

    def test_a_key_is_added_once_only(self):
        self.machine("vm1")
        file = self.write("key.pub", f"ssh-ed25519 {'B' * 60} it's $(touch /tmp/no) me\n")
        machine = self.connect()
        machine.ask = contextlib.nullcontext
        for _ in range(2):
            machine.add_key(file)
        keys = self.machines / "vm1/.ssh/authorized_keys"
        self.assertEqual(keys.read_text(), file.read_text())
        self.assertEqual((keys.stat().st_mode & 0o777, keys.parent.stat().st_mode & 0o777), (0o600, 0o700))
        with self.assertRaisesRegex(RemoteError, "is no public key"):
            machine.add_key(self.write("bad.pub", "command=\"x\" ssh-ed25519 AAAA\n"))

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
