"""The Windows event log. A script stands in for wevtutil, except in the tests that need the real one."""

import hashlib
import io
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from logdetective.reading import events, reader
from logdetective.reading.pipe import TAIL, Output, hidden
from logdetective.reading.reader import LogReader
from tests.helpers import TempDirTest
from tests.test_interactive import DOWN, ENTER, SessionTest

STAND_IN = r'''
import os, sys, time
folder = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(folder, "asked"), "a") as asked:
    print(sys.argv[1:], file=asked)
if os.path.exists(os.path.join(folder, "slow")):
    time.sleep(60)
if os.path.exists(os.path.join(folder, "refuse-" + sys.argv[2])):
    sys.stderr.buffer.write("Access is denied.\r\n".encode("utf-16"))
    sys.exit(5)
with open(os.path.join(folder, sys.argv[2] + ".xml"), encoding="utf-8", newline="") as log:
    sys.stdout.buffer.write(log.read().encode("utf-16"))
'''


def event(second, message=None, level=4, source="Shop", number=7, data=""):
    shown = message and message.replace("&", "&amp;").replace("<", "&lt;").replace("\n", "&#13;&#10;")
    return (f"<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='{source}' "
            f"Guid='{{1}}'/><EventID Qualifiers='0'>{number}</EventID><Level>{level}</Level><TimeCreated "
            f"SystemTime='2026-12-20T09:{second // 60:02}:{second % 60:02}.1234567Z'/></System><EventData>"
            f"<Data Name='a'>{data}</Data></EventData>" + (
                f"<RenderingInfo Culture='en-US'><Message>{shown}</Message><Level>Error</Level></RenderingInfo>"
                if message else "") + "</Event>")


class Exported(TempDirTest):
    def entries(self, text):
        found, (self.stats,) = self.read(self.write("events.xml", text))
        return found

    def test_events_without_line_ends(self):
        """Windows writes all events into one line. Only the first one used to be read."""
        many = [event(i, f"Payment {i} failed") for i in range(1000)]
        for name, text in {"wevtutil": "".join(many), "one per line": "\n".join(many),
                           "Event Viewer": f'<?xml version="1.0" encoding="utf-8"?>\n<Events>{"".join(many)}</Events>',
                           "in one line": f'<?xml version="1.0"?><Events>{"".join(many)}</Events>\r\n',
                           "PowerShell": ("\r\n".join(many)).encode("utf-16")}.items():
            with self.subTest(name):
                found = self.entries(text)
                self.assertEqual([e.message for e in found], [f"Payment {i} failed" for i in range(1000)])
                self.assertEqual((self.stats.skipped, [e.line for e in found[:3]]), (0, [1, 2, 3]))

    def test_the_message_is_what_the_event_viewer_shows(self):
        stopped, crashed, dated, bare, empty = self.entries("".join([
            event(1, "The Shop service terminated with the following error: \n\nThe request is not supported.", 2),
            event(2, "Faulting application name: shop.exe, version: 1.2\nFaulting module: a<b> & c\n\nPath: C:\\x", 1),
            event(3, "The shutdown at 11:41 on \u200e12/\u200e26 was unexpected, and nobody knows why"),
            event(4, data="Shop &amp; Co</Data><Data>stopped"), event(5)]))
        self.assertEqual((stopped.level, stopped.service, stopped.message), (
            "ERROR", "Shop", "The Shop service terminated with the following error: The request is not supported."))
        self.assertTrue(stopped.raw.startswith("Shop (event 7): The Shop service"))
        self.assertEqual((crashed.level, crashed.message),
                         ("FATAL", "Faulting application name: shop.exe, version: 1.2"))
        self.assertEqual(crashed.extra, ["Faulting module: a<b> & c", "Path: C:\\x"])
        self.assertIn("on 12/26 was", dated.message)
        self.assertEqual((bare.message, empty.message), ("Event 7: Shop & Co stopped", "Event 7:"))

    def test_what_is_no_event_is_counted(self):
        found = self.entries("<Events>" + event(1, "a") + event(2, "cut off")[:-60] + "\n" + event(3, "b")
                             + "\nAccess is denied.\n2026-12-20 09:15:30 ERROR an ordinary line\n" + event(4, "c")[:200])
        messages = [e.message for e in found]
        self.assertEqual((messages[0], messages[-2:]), ("a", ["b", "an ordinary line"]))
        self.assertEqual(self.stats.bad["no timestamp"], 2)  # the denied access, and the last event without a time

    def test_other_xml_is_read_as_before(self):
        found = self.entries('<?xml version="1.0"?>\n<log>\n2026-12-20 09:15:30 ERROR x\n</log>\n')
        self.assertEqual(([e.line for e in found], self.stats.skipped), ([3], 3))

    def test_borders_of_what_is_read_at_once(self):
        with mock.patch.object(reader, "MAX_LINE", 5000):
            found = self.entries(event(1, "x" * 9000) + "\n" + "".join(event(i, "y" * i) for i in range(100, 900)))
        self.assertEqual([len(e.message) for e in found[-800:]], list(range(100, 900)))

    def test_no_line_takes_long(self):
        n = 1_000_000
        for name, text in {"starts": "<Event>" * (n // 7) + "</Event>", "ends": "<Event>" + "</Event>" * (n // 8),
                           "frames": "<Event>" + "<Events " * (n // 8), "messages": event(1, "x")[:-8]
                           + "<Message>" * (n // 9) + "</Event>", "pairs": "<Event></Event>" * (n // 15)}.items():
            with self.subTest(name):
                began = time.process_time()
                self.entries(text + event(2, "done"))
                self.assertLess(time.process_time() - began, 5)

    def test_a_file_of_the_log_itself_elsewhere(self):
        with mock.patch.object(events, "available", lambda: False):
            _, (stats,) = self.read(self.write("System.evtx", events.FILE_START + bytes(5000)))
        self.assertIn("read it on Windows", stats.problem)


class Pipes(unittest.TestCase):
    def start(self, code):
        process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, bufsize=0, **hidden())
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_all_of_it_arrives(self):
        process = self.start("import sys\nfor i in range(300000): sys.stdout.write(f'{i}\\n')")
        output = Output(process.stdout, lambda: None)
        data = io.BufferedReader(output, 1 << 16).read()
        self.assertEqual([int(x) for x in data.split()], list(range(300000)))
        self.assertEqual((output.tail, output.ended), (data[-TAIL:], True))

    def test_a_silent_program_can_be_stopped(self):
        """On Windows, Ctrl+C had no effect while docker was looking through a large log."""
        process, threads = self.start("import time; time.sleep(60)"), threading.active_count()
        asked = []

        def waiting():
            asked.append(1)
            if len(asked) == 3:
                raise KeyboardInterrupt
        output, began = Output(process.stdout, waiting), time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            output.read(1)
        self.assertLess(time.monotonic() - began, 30)
        output.close()
        process.kill()
        until = time.monotonic() + 30
        while threading.active_count() > threads and time.monotonic() < until:
            time.sleep(0.01)
        self.assertLessEqual(threading.active_count(), threads)

    def test_a_slow_program_can_be_stopped(self):
        """wevtutil is never silent, but takes long for the 20,000 lines after which a scan reports."""
        process = self.start("import os, time\nwhile True: os.write(1, b'x' * 100); time.sleep(0.01)")
        with self.assertRaises(KeyboardInterrupt):
            io.BufferedReader(Output(process.stdout, mock.Mock(side_effect=KeyboardInterrupt))).read(100_000)


class InTheWindow(SessionTest):
    def setUp(self):
        super().setUp()
        self.write("tool/System.xml", "".join(event(i, f"Request {i} done") for i in range(300)) + "".join(
            event(300 + i // 10, "The disk has a bad block", 2, "disk") for i in range(100)))
        self.write("tool/Application.xml", event(298, "Configuration changed: cache is off", source="Shop"))
        script = str(self.write("tool/wevtutil.py", STAND_IN))
        for name, value in (("_program", lambda: [sys.executable, script]), ("available", lambda: True),
                            ("_running_for", lambda: 7200)):
            stand_in = mock.patch.object(events, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)

    def test_button_periods_and_no_double_loading(self):
        text = self.play("/events", ENTER, DOWN, ENTER, "/events 2h", ENTER, "/events soon", ENTER, "/reload", ENTER,
                         "/files", ENTER)
        self.assertIn("Event log", self.screens[0])
        self.assertIn("Last 6 hours", text)
        self.assertIn("Read 401 entries from 2 sources, 100 errors", text)
        self.assertIn("event log is loaded already", text)
        self.assertIn("'soon' is not a period", text)
        self.assertIn("event log Application (last 6h)", text)
        asked = (self.dir / "tool/asked").read_text().splitlines()
        self.assertEqual(asked[:2], asked[2:])  # reading again asks for the same time

    def test_a_log_that_may_not_be_read(self):
        self.write("tool/refuse-System", "")
        text = " ".join(self.play("/events boot", ENTER, columns=200).split())
        self.assertIn("event log System (since the last start): cannot read: your user may not read it", text)
        self.assertIn("Read 1 entry from 1 source", text)

    def test_ctrl_c_while_windows_is_searching(self):
        self.write("tool/slow", "")
        stop = threading.Timer(2, lambda: self.shell.screen.app.loop.call_soon_threadsafe(self.shell.screen._interrupt))
        began = time.monotonic()
        text = self.play(stop.start, "/events 2h", ENTER)
        self.assertLess(time.monotonic() - began, 30)
        self.assertIn("Stopped early", text)

    def test_a_system_without_one(self):
        with mock.patch.object(events, "available", lambda: False):
            text = self.play("/events 2h", ENTER)
        self.assertIn("no Windows event log", text)
        self.assertNotIn("Event log", self.screens[0])


@unittest.skipUnless(events.available(), "needs the event log of Windows")
class RealWindows(TempDirTest):
    def test_the_log_of_this_computer(self):
        log = LogReader()
        for part in events.period("2h"):
            for entry in log.read_events(part):
                self.assertLess(abs(entry.ts - time.time()), 3 * 3600)
        self.assertEqual([(s.problem, s.skipped) for s in log.stats], [("", 0)] * 2)

    def test_a_log_file_stays_as_it_is(self):
        path = self.dir / "saved.evtx"
        subprocess.run([*events._program(), "epl", "System", str(path), "/q:*[System[TimeCreated[timediff(@SystemTime) "
                        "<= 86400000]]]"], check=True, capture_output=True, **hidden())
        before = hashlib.sha256(path.read_bytes()).digest(), path.stat().st_mtime_ns
        _, (stats,) = self.read(path)
        self.assertEqual((stats.problem, stats.skipped, stats.failed), ("", 0, False))
        self.assertEqual((hashlib.sha256(path.read_bytes()).digest(), path.stat().st_mtime_ns), before)

    def test_a_damaged_file_and_a_log_that_does_not_exist(self):
        log = LogReader()
        found = [*log.read([self.write("bad.evtx", events.FILE_START + bytes(9000))]),
                 *log.read_events(events.Events("x", ("No-Such-Log",)))]
        self.assertEqual(found, [])
        for stats in log.stats:
            self.assertTrue(stats.failed)
            self.assertRegex(stats.problem, "cannot read: .+")


if __name__ == "__main__":
    unittest.main()
