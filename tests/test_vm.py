"""Working on a remote machine: the system journal, piped logs, protected logs, installing over SSH."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path, PurePosixPath
from unittest import mock

from logdetective.reading import journal
from logdetective.output import hints
from logdetective.reading.reader import LogReader
from logdetective.window.session import Investigation
from tests.helpers import TempDirTest, epoch

ROOT = Path(__file__).resolve().parent.parent
T = epoch("2026-03-10T09:15:30")


def entry(message, seconds=0.0, **fields):
    return json.dumps({"__REALTIME_TIMESTAMP": str(int((T + seconds) * 1e6)), "MESSAGE": message,
                       "PRIORITY": "6", "SYSLOG_IDENTIFIER": "app", "_PID": "812",
                       "_SYSTEMD_UNIT": "shop.service", **fields}) + "\n"


def run(*args, stdin=None):
    """Run the program with real pipes, the way a shell does."""
    result = subprocess.run([sys.executable, "-m", "logdetective", *args], input=stdin, capture_output=True,
                            env={**os.environ, "PYTHONPATH": str(ROOT)})
    return result.returncode, result.stdout.decode(), result.stderr.decode()


class InFolder(TempDirTest):
    def setUp(self):
        super().setUp()
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)


class JournalEntries(TempDirTest):
    def one(self, *args, **fields):
        entries, stats = self.read(self.write("j.json", entry(*args, **fields)))
        self.assertEqual((len(entries), stats[0].skipped), (1, 0))
        return entries[0]

    def test_time_service_and_severity(self):
        for priority, level in zip("01234567", "FATAL FATAL FATAL ERROR WARN INFO INFO DEBUG".split()):
            e = self.one("pool resized", PRIORITY=priority)
            self.assertEqual((e.ts, e.service, e.level, e.message), (T, "shop", level, "pool resized"))
        self.assertEqual(e.raw, "shop[812]: pool resized")

    def test_the_text_decides_when_systemd_only_knows_info(self):
        for message, level in (("ERROR cannot connect", "ERROR"), ("warn: pool almost empty", "WARN"),
                               ('{"level":"error","msg":"boom"}', "ERROR"), ("login failed for x", "ERROR"),
                               ("all good", "INFO")):
            self.assertEqual(self.one(message).level, level, message)
        self.assertEqual(self.one("INFO said the program", PRIORITY="3").level, "ERROR")

    def test_out_of_memory_is_an_error_in_every_format(self):
        text = "Out of memory: Killed process 812 (java)"
        self.assertEqual(self.one(text, PRIORITY="3", SYSLOG_IDENTIFIER="kernel", _SYSTEMD_UNIT=None).service, "kernel")
        for line in (f"2026-03-10T09:15:30+0000 vm1 kernel: {text}", f"Mar 10 09:15:30 vm1 kernel: {text}"):
            self.assertEqual(self.read(self.write("s.log", line + "\n"))[0][0].level, "ERROR", line)

    def test_messages_that_arrive_as_bytes(self):
        self.assertEqual(self.one(list("\x1b[31mERROR\x1b[0m caf\u00e9 down".encode())).message, "caf\u00e9 down")
        self.assertEqual(self.one(None).message, "(empty message)")

    def test_who_an_entry_is_about(self):
        for fields, service in (
                (dict(SYSLOG_IDENTIFIER="systemd", _SYSTEMD_UNIT="init.scope", UNIT="shop.service"), "shop"),
                (dict(SYSLOG_IDENTIFIER="sudo", _SYSTEMD_UNIT="session-3.scope"), "sudo"),
                (dict(CONTAINER_NAME="cart", _SYSTEMD_UNIT="docker.service"), "cart"),
                (dict(SYSLOG_IDENTIFIER=None, _SYSTEMD_UNIT=None), "journal")):
            self.assertEqual(self.one("x", **fields).service, service)

    def test_the_journals_time_wins_and_needs_no_zone(self):
        entries, stats = self.read(self.write("j.json", entry("2026-03-10 11:15:29 ERROR gone")))
        self.assertEqual((entries[0].ts, entries[0].level, stats[0].assumed_zone), (T, "ERROR", 0))

    def test_stack_traces_stay_with_their_service(self):
        lines = [entry("ERROR broken"), entry("    at a.b(C.java:1)", 0.1),
                 entry("fine", 0.2, _SYSTEMD_UNIT="other.service"), entry("two\nlines", 0.3)]
        entries, _ = self.read(self.write("j.json", "".join(lines)))
        self.assertEqual([(e.service, e.extra) for e in entries],
                         [("shop", ["    at a.b(C.java:1)"]), ("other", []), ("shop", ["lines"])])

    def test_notes_of_journalctl_are_no_bad_lines(self):
        _, stats = self.read(self.write("s.log", "-- Boot 3f2a --\nMar 10 09:15:30 vm1 app[1]: x\n-- No entries --\n"))
        self.assertEqual((stats[0].entries, stats[0].skipped), (1, 0))


class ContainerOutput(TempDirTest):
    def test_docker_and_kubectl_with_timestamps(self):
        stamp = "2026-03-10T09:15:30.000000000Z "
        lines = [stamp + '{"level":"error","msg":"boom","service":"cart"}', stamp + "ERROR broken",
                 stamp + "    at a.b(C.java:1)", stamp + "Caused by: x.y.ZError: no"]
        entries, _ = self.read(self.write("c.log", "\n".join(lines)))
        self.assertEqual([(e.service, e.level, e.message, len(e.extra)) for e in entries],
                         [("cart", "ERROR", "boom", 0), ("c", "ERROR", "broken", 2)])


@unittest.skipIf(os.name == "nt", "the journal exists on Linux only")
class JournalCommand(InFolder):
    """Uses a stand-in for journalctl, so the result does not depend on this machine."""

    def fake(self, body):
        tools = self.dir / "tools"
        tools.mkdir(exist_ok=True)
        tool = tools / "journalctl"
        tool.write_text("#!/bin/sh\n" + body)
        tool.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PATH": f"{tools}:/usr/bin:/bin"})
        patch.start()
        self.addCleanup(patch.stop)

    def outage(self):
        rows = [entry("request ok", s) for s in range(0, 3600, 10)]
        rows += [entry("pool config changed", 2400, SYSLOG_IDENTIFIER="systemd", UNIT="shop.service")]
        rows += [entry("no connection", 2430 + s, PRIORITY="3") for s in range(90)]
        self.write("rows.json", "".join(rows))
        self.fake(f'echo "$@" >> "{self.dir}/calls"\ncat "{self.dir}/rows.json"\n')

    def test_command_line(self):
        self.outage()
        code, out, err = run("--journal", "2h", "--case-file")
        self.assertEqual(code, 0, err)
        self.assertIn("1. ", out)
        self.assertIn("pool config changed", out)
        call = (self.dir / "calls").read_text()
        for part in ("--output=json", "--since=@", "--until=@"):
            self.assertIn(part, call)
        code, out, _ = run("--journal", "--trace", "nothing")
        self.assertEqual(code, 1)
        self.write("a.log", "2026-03-10 09:00:00 INFO x\n")
        self.assertIn("from 2 files", run("--journal", "a.log")[1])

    def test_session_reads_it_again_and_only_once(self):
        self.outage()
        case = Investigation()
        case.add_journal("boot")
        first = case.timeline.count
        self.assertEqual(first, 451)
        self.assertEqual(len(case.trace("connection")[0]), 90)
        case.reload()
        self.assertEqual(case.timeline.count, first)
        self.assertEqual(len(set((self.dir / "calls").read_text().splitlines())), 1)
        with self.assertRaisesRegex(ValueError, "loaded already"):
            case.add_journal("2h")
        self.assertEqual(case.arguments(), ["-i", "--journal=boot"])

    def test_old_systemd(self):
        self.write("row.json", entry("x"))
        self.fake(f'''case "$*" in *output-fields*) echo "journalctl: unrecognized option '--output-fields=x'" >&2; exit 1;;
                      esac; cat "{self.dir}/row.json"''')
        self.assertIn("Read 1 entries", run("--journal")[1])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root may read everything")
    def test_missing_rights(self):
        self.write("row.json", entry("x"))
        self.fake(f'cat "{self.dir}/row.json"; echo "Hint: You are currently not seeing messages from other users" >&2')
        code, out, err = run("--journal", "2h")
        self.assertIn("only see part of the journal", out)
        self.assertRegex(err, r"sudo \S*logdetective --journal 2h")
        self.assertIn("usermod -aG systemd-journal", err)

    def test_an_endless_journal_can_be_stopped(self):
        self.fake("while :; do echo '" + entry("x").strip() + "'; done")
        reader = LogReader()
        entries = reader.read_journal(journal.period("1h"))
        next(entries)
        entries.close()  # must end the command, or this would hang

    def test_no_journal(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.dir)}):
            self.assertFalse(journal.available())
            code, out, _ = run("--journal")
        self.assertEqual(code, 2)
        self.assertIn("no systemd journal", out)

    def test_periods(self):
        for text in ("", "2", "h", "-1h", "2h; rm", "yesterday"):
            with self.assertRaises(ValueError):
                journal.period(text)
        for text in ("30m", "1.5h", "7D", "2 h", "boot"):
            journal.period(text)


class PipedLogs(InFolder):
    LOG = b"2026-03-10 09:00:00 ERROR disk full\n2026-03-10 09:00:01 INFO req-77 ok\nbad\n"

    def test_pipes(self):
        import gzip
        for args, data in (((), self.LOG), (("-",), self.LOG), (("-",), gzip.compress(self.LOG))):
            code, out, err = run(*args, stdin=data)
            self.assertEqual(code, 0, err)
            self.assertIn("Read 2 entries from 1 files", out)
            self.assertIn("piped logs: 1 no timestamp", out)
        self.assertIn("1 entries for req-77", run("-", "--trace", "req-77", stdin=self.LOG)[1])
        self.assertEqual(run("-", stdin=b"")[0], 2)

    def test_waiting_for_input_is_not_silent(self):
        with subprocess.Popen([sys.executable, "-m", "logdetective"], stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(ROOT)}) as program:
            self.assertIn(b"reading piped logs", program.stderr.readline())  # while the pipe is open
            self.assertIn(b"Read 2 entries", program.communicate(self.LOG)[0])

    def test_together_with_files_and_redirected(self):
        path = self.write("a.log", self.LOG)
        self.assertIn("from 2 files", run("-", "a.log", stdin=self.LOG)[1])
        with open(path, "rb") as f:
            result = subprocess.run([sys.executable, "-m", "logdetective"], stdin=f, capture_output=True,
                                    env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.assertIn(b"Read 2 entries", result.stdout)
        self.assertEqual(path.read_bytes(), self.LOG)


class Hints(InFolder):
    def test_fetching_files_over_ssh(self):
        cases = {"9.9.9.9 50000 10.0.0.5 22": "scp me@10.0.0.5:/r/a.html .",
                 "9.9.9.9 50000 10.0.0.5 2222": "scp -P 2222 me@10.0.0.5:/r/a.html .",
                 "::1 50000 fd00::5 22": "scp 'me@[fd00::5]:/r/a.html' .", "": ""}
        for connection, command in cases.items():
            with mock.patch.dict(os.environ, {"SSH_CONNECTION": connection, "SUDO_USER": "me"}):
                self.assertEqual(hints.fetch([mock.Mock(absolute=lambda: PurePosixPath("/r/a.html"))]), command)

    def test_the_command_line_shows_it(self):
        self.write("a.log", "2026-03-10 09:00:00Z INFO x\n")
        with mock.patch.dict(os.environ, {"SSH_CONNECTION": "9.9.9.9 50000 10.0.0.5 22"}):
            self.assertIn(f":{Path.cwd().as_posix()}/logdetective-report.html", run("a.log")[1])
        with mock.patch.dict(os.environ, {"SSH_CONNECTION": ""}):
            self.assertNotIn("scp", run("a.log")[1])

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0, "root may read everything")
    def test_protected_files_and_folders(self):
        self.write("logs/a.log", "2026-03-10 09:00:00Z INFO x\n")
        closed = self.write("logs/b.log", "x")
        closed.chmod(0)
        code, out, err = run("logs", "--no-html")
        self.assertEqual(code, 1)
        self.assertRegex(err, r"Some logs need more rights. Run: sudo \S*logdetective logs --no-html")
        messages = Investigation().add_files(["logs"])
        self.assertIn(f"-i {self.dir.resolve()}/logs", messages[-1])
        closed.unlink()
        folder = self.dir / "logs/private"
        folder.mkdir(mode=0)
        self.addCleanup(folder.chmod, 0o755)
        self.assertIn("more rights", run("logs", "--no-html")[2])
        folder.chmod(0o755)
        self.assertNotIn("rights", run("logs", "--no-html")[2])

    @unittest.skipIf(os.name == "nt", "Windows has no such groups")
    def test_the_group_that_may_read_a_file(self):
        import grp
        other = next(g for g in grp.getgrall() if g.gr_gid and g.gr_gid not in os.getgroups())
        stats = mock.Mock(denied=True, journal=False, path="x", machine="")
        with mock.patch.object(hints.os, "stat", return_value=mock.Mock(st_mode=0o100640, st_gid=other.gr_gid)), \
                mock.patch.object(hints.os, "geteuid", return_value=1000):
            self.assertIn(f"usermod -aG {other.gr_name} ", hints.access([stats], [], ["x"]))


@unittest.skipUnless(sys.platform.startswith("linux"), "install.sh is for Linux and WSL")
class InstallOverSsh(TempDirTest):
    """Replaces ssh by a script that runs the command here, with another home folder."""

    def setUp(self):
        super().setUp()
        self.ssh = self.dir / "ssh"
        self.ssh.write_text(f'''#!/bin/sh
while [ "${{1#-}}" != "$1" ]; do case "$1" in -O) exit 0;; esac; shift 2; done
home="{self.dir}/$1"; shift
[ -d "$home" ] || {{ echo "no route to host" >&2; exit 255; }}
echo "Welcome!"
exec env -i HOME="$home" SHELL=/bin/bash PATH="$(cat "$home/path")" sh -c "cd; $*"
''')
        self.ssh.chmod(0o755)

    def machine(self, name, path="/usr/bin:/bin"):
        (self.dir / name).mkdir()
        (self.dir / name / "path").write_text(path)
        return self.dir / name

    def install(self, *args, **environment):
        return subprocess.run(["sh", ROOT / "install.sh", *args], capture_output=True, text=True, timeout=120,
                              env={"HOME": str(self.dir / "nobody"), "PATH": "/usr/bin:/bin",
                                   "LOGDETECTIVE_SSH": str(self.ssh), **environment})

    def test_several_machines_then_uninstall(self):
        homes = [self.machine("vm1"), self.machine("vm2")]
        done = self.install("--to", "vm1", "gone", "vm2")
        self.assertEqual(done.returncode, 1)
        self.assertIn("not done on: gone", done.stderr)
        for home in homes:
            result = subprocess.run([home / ".local/bin/logdetective", "--version"], capture_output=True, text=True)
            self.assertIn("logdetective ", result.stdout)
            self.assertEqual(sorted(p.name for p in (home / ".local/share/logdetective").iterdir()),
                             [".installed-by-logdetective", "logdetective.pyz"])
        self.assertFalse((self.dir / "nobody").exists())
        self.assertEqual(self.install("--uninstall", "--to", "vm1", "vm2").returncode, 0)
        for home in homes:
            self.assertEqual({p.name for p in home.rglob("*") if p.is_file()} - {".bashrc"}, {"path"})

    def test_a_machine_without_python_gets_one(self):
        tools = self.dir / "tools"
        tools.mkdir()
        for name in ("sh env uname ls ldd cat grep sed tar gzip mkdir mktemp rm mv cp dirname basename "
                     "chmod sleep").split():
            os.symlink(shutil.which(name, path="/usr/bin:/bin"), tools / name)
        home = self.machine("bare", str(tools))
        # Stands in for uv: "installs" a link to this Python, plus the link with a local path that
        # the real one adds and that must not be sent.
        uv = self.dir / "local"
        uv.mkdir()
        (uv / "curl").write_text(f'''#!/bin/sh
for last; do :; done
cat > "$last" <<'END'
mkdir -p "$UV_UNMANAGED_INSTALL"
cat > "$UV_UNMANAGED_INSTALL/uv" <<'UV'
#!/bin/sh
for kind; do :; done
mkdir -p "$UV_PYTHON_INSTALL_DIR/$kind.9/bin"
printf '#!/bin/sh\\nexec {sys.executable} "$@"\\n' > "$UV_PYTHON_INSTALL_DIR/$kind.9/bin/python3"
chmod +x "$UV_PYTHON_INSTALL_DIR/$kind.9/bin/python3"
ln -s "$UV_PYTHON_INSTALL_DIR/$kind.9" "$UV_PYTHON_INSTALL_DIR/$kind"
UV
chmod +x "$UV_UNMANAGED_INSTALL/uv"
END
''')
        (uv / "curl").chmod(0o755)
        done = self.install("--to", "bare", PATH=f"{uv}:/usr/bin:/bin")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("no Python 3.11", done.stdout)
        sent = list((home / ".local/share/logdetective/python").iterdir())
        self.assertEqual(len(sent), 1)
        self.assertRegex(sent[0].name, r"cpython-3\.13-linux-(x86_64|aarch64)-(gnu|musl)\.9")
        self.assertFalse(sent[0].is_symlink())

    def test_odd_names_are_refused(self):
        for name in ("-oProxyCommand=touch x", "a;b", "$(x)"):
            done = self.install("--to", name)
            self.assertEqual(done.returncode, 1)
            self.assertIn("not a machine name", done.stderr)
