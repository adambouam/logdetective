"""Logs of Docker containers. A script stands in for docker, so no Docker is needed."""

import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

from logdetective.reading import docker
from logdetective.reading.docker import Container, Logs
from logdetective.reading.reader import LogReader
from tests.helpers import TempDirTest
from tests.test_interactive import DOWN, ENTER, SessionTest
from tests.test_remote import Remote

# Prints the file "ps", or the file with the name of the container. "NAME.err" goes to the errors and fails.
FAKE_DOCKER = r'''#!/bin/sh
cd "$(dirname "$0")/../docker" || exit 1
echo "$@" >> asked
if [ -f refuse ]; then cat refuse >&2; exit 1; fi
if [ "$1" = ps ]; then cat ps; exit; fi
for name; do :; done
[ ! -f "$name.slow" ] || exec sleep 60
[ ! -f "$name" ] || cat "$name"
[ ! -f "$name.err" ] || { cat "$name.err" >&2; exit 1; }
'''
ROWS = [["web-1", "Up 5 minutes", "shop", "web"], ["db-1", "Exited (1) 2 minutes ago", "shop", "db"],
        ["alone", "Up 2 hours", "", ""]]


def line(second, text):
    return f"2026-03-10T09:00:{second:02}.123456789Z {text}\n"


class Docker:
    def docker(self, place=""):
        """Install the stand-in. Its files are in the folder this returns."""
        tool = self.write(f"{place}bin/docker", FAKE_DOCKER)
        tool.chmod(0o755)
        folder = tool.parent.parent / "docker"
        self.write(f"{place}docker/ps", "".join(json.dumps(row) + "\n" for row in ROWS))
        self.write(f"{place}docker/web-1", line(1, "INFO started") + line(5, "2026-03-10 09:00:05 ERROR no database"))
        self.write(f"{place}docker/db-1", line(3, "FATAL out of memory"))
        self.write(f"{place}docker/alone", line(4, '{"level":"info","msg":"hello"}'))
        return folder

    def here(self):
        folder = self.docker()
        path = mock.patch.dict(os.environ, {"PATH": f"{folder.parent}/bin:/usr/bin:/bin"})
        path.start()
        self.addCleanup(path.stop)
        return folder


@unittest.skipUnless(os.name == "posix", "the stand-in for docker is a Unix script")
class Reading(Docker, TempDirTest):
    def read(self, *names):
        reader = LogReader()
        entries = list(Logs(tuple(Container(n) for n in names)).read(reader))
        return entries, reader.stats

    def test_the_list(self):
        folder = self.here()
        found = docker.containers()
        self.assertEqual([c.name for c in found], ["alone", "web-1", "db-1"])  # running ones first
        self.assertEqual([[c.name for c in docker.named(n, found)] for n in ("db-1", "shop", "web", "x")],
                         [["db-1"], ["web-1", "db-1"], ["web-1"], []])
        rows = ("no json", "[1]", "{}", '["-v","Up","",""]', '["a b","Up","",""]', '["x/alias,x","Up","a\\nb","$(id)"]')
        (folder / "ps").write_text("\n".join(rows))
        self.assertEqual(docker.containers(), [Container("x", "Up")])

    def test_entries_of_several_containers(self):
        self.here()
        entries, stats = self.read("web-1", "db-1", "alone")
        self.assertEqual([(e.service, e.level) for e in entries],
                         [("web-1", "INFO"), ("web-1", "ERROR"), ("db-1", "FATAL"), ("alone", "INFO")])
        self.assertEqual([s.problem for s in stats], [""] * 3)

    def test_a_container_that_is_gone(self):
        folder = self.here()
        (folder / "gone.err").write_text("Error response from daemon: No such container: gone\n")
        (folder / "web-1.err").write_text("")
        entries, stats = self.read("gone", "web-1")
        self.assertEqual(len(entries), 2)
        self.assertIn("No such container: gone", stats[0].problem)
        self.assertIn("exit code 1", stats[1].problem)  # and not its last log line

    def test_output_that_is_no_text_does_not_block(self):
        folder = self.here()
        (folder / "web-1").write_bytes(b"\0\1\2\3" * 500_000)
        began = time.monotonic()
        entries, stats = self.read("web-1", "alone")
        self.assertEqual((len(entries), stats[0].problem), (1, "binary file, skipped"))
        self.assertLess(time.monotonic() - began, 30)

    def test_why_it_does_not_work(self):
        folder = self.here()
        for said, expected in (("permission denied while trying to connect to the socket", "group docker"),
                               ("Cannot connect to the Docker daemon", "Cannot connect to the Docker daemon"),
                               ("", "exit code 1")):
            (folder / "refuse").write_text(said)
            with self.assertRaisesRegex(ValueError, expected):
                docker.containers()
        with mock.patch.dict(os.environ, {"PATH": str(self.dir)}):
            with self.assertRaisesRegex(ValueError, "no docker program on this computer"):
                docker.containers()

    def test_periods(self):
        self.assertEqual(docker.since("all"), "")
        self.assertAlmostEqual(int(docker.since("2h")), time.time() - 7200, delta=60)
        for bad in ("boot", "soon", ""):
            with self.assertRaises(ValueError):
                docker.since(bad)


@unittest.skipUnless(sys.platform.startswith("linux"), "the stand-ins need Linux")
class InTheWindow(Docker, Remote, SessionTest):
    def test_choose_a_project_and_a_period(self):
        folder = self.here()
        self.play("/docker", ENTER, ENTER, DOWN, DOWN, DOWN, DOWN, ENTER, "/files", ENTER)
        self.assertIn("1. All of shop  2 containers", self.screens[2])
        self.assertIn("2. alone  Up 2 hours", self.screens[2])
        self.assertIn("db-1  Exited (1) 2 minutes ago", self.screens[2])
        self.assertIn("How far back?", self.screens[3])
        self.assertIn("Read 3 entries from 2 sources", self.results)
        self.assertEqual(self.shell.case.services(), ["db", "web"])  # as Compose calls them
        self.assertEqual((folder / "asked").read_text().split("\n")[1:3],
                         ["logs --timestamps web-1", "logs --timestamps db-1"])

    def test_names_and_a_period_in_one_command(self):
        folder = self.here()
        self.play("/docker db alone 2h", ENTER, "/docker db-1 all", ENTER, "/docker nope", ENTER,
                  "/docker x soon", ENTER)
        self.assertIn("Read 2 entries from 2 sources", self.results)
        self.assertRegex((folder / "asked").read_text(), r"--since=\d{10} db-1\n")
        self.assertIn("1 already loaded", self.results)
        self.assertIn("No container, project or service is named nope", self.results)
        self.assertIn("named x, soon", self.results)

    def test_tracing_and_reloading_read_newer_lines(self):
        folder = self.here()

        def more():
            (folder / "alone").write_text(line(4, "INFO a") + line(9, "ERROR code-4711 failed"))

        self.play("/docker alone all", ENTER, more, "/trace code-4711", ENTER, "/reload", ENTER)
        self.assertIn("1 entries mention code-4711", self.results)
        self.assertIn("Read 2 entries from 1 source", self.results)

    def test_a_problem_is_told(self):
        folder = self.here()
        (folder / "web-1").unlink()
        (folder / "web-1.err").write_text("Error response from daemon: can not get logs\n")
        self.play("/docker shop all", ENTER, "/docker web-1 all", ENTER)
        self.assertIn("docker web-1: cannot read: Error response from daemon: can not get logs", self.results)
        self.assertNotIn("already loaded", self.results)  # it may be tried again

    def test_ctrl_c_while_docker_is_silent(self):
        folder = self.here()
        (folder / "web-1.slow").touch()
        stop = threading.Timer(2, lambda: self.shell.screen.app.loop.call_soon_threadsafe(self.shell.screen._interrupt))
        began = time.monotonic()
        self.play(stop.start, "/docker web-1 all", ENTER)
        self.assertLess(time.monotonic() - began, 30)
        self.assertIn("Stopped early", self.results)

    def test_on_another_machine(self):
        self.machine("vm1")
        folder = self.docker("machines/vm1/")
        self.play("/remote me@vm1", ENTER, "/docker shop all", ENTER, "/remote off", ENTER, "/files", ENTER,
                  "/trace database", ENTER)
        self.assertIn("Read 3 entries from 2 sources", self.results)
        self.assertIn("vm1: docker web-1", self.results)
        self.assertIn("mention database", self.results.replace("mentions", "mention"))  # also after leaving
        (folder / "refuse").write_text("permission denied while trying to connect")
        self.play("/remote me@vm1", ENTER, "/docker", ENTER)
        self.assertIn("may not use Docker on vm1", self.results)


if __name__ == "__main__":
    unittest.main()
