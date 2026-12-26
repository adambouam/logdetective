"""Log formats of many programs, and files that are damaged or odd."""

import json
import os
import random
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from logdetective.finding.analysis import analyse
from logdetective.reading.reader import LogReader
from logdetective.finding.timeline import Timeline
from tests.generate_logs import FORMATS, story

WHEN = datetime(2026, 12, 20, 9, 15, 30, tzinfo=timezone.utc).timestamp()
FAILED = "Payment 7 failed"


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def read(self, content, name="shop.log"):
        path = self.folder / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        os.utime(path, (WHEN + 3600, WHEN + 3600))
        self.reader = LogReader()
        entries = list(self.reader.read([path]))
        self.stats = self.reader.stats[0]
        return entries


class OneLine(Case):
    LINES = {
        "jboss": "2026-12-20 09:15:30,000 ERROR [com.shop.Payment] (default task-1) Payment 7 failed",
        "logback": "2026-12-20 09:15:30.000 [http-nio-1] ERROR com.shop.Payment - Payment 7 failed",
        "spring": "2026-12-20 09:15:30.000 ERROR 123 --- [nio-8080-exec-1] com.shop.Payment : Payment 7 failed",
        "rails": "E, [2026-12-20T09:15:30.000000 #42] ERROR -- : Payment 7 failed",
        "redis": "4123:M 20 Dec 2026 09:15:30.000 # Payment 7 failed",
        "american": "12/20/2026 09:15:30 AM [Error] Payment 7 failed",
        "european": "20.12.2026 09:15:30 ERROR Payment 7 failed",
        "day first": "20/12/2026 09:15:30 ERROR Payment 7 failed",
        "time of day": "09:15:30.000 ERROR Payment 7 failed",
        "serilog console": "[09:15:30 ERR] Payment 7 failed",
        "serilog json": json.dumps({"@t": "2026-12-20T09:15:30Z", "@l": "Error", "@m": FAILED}),
        "windows event": "<Event><System><Provider Name='Shop'/><Level>2</Level><TimeCreated "
                         "SystemTime='2026-12-20T09:15:30.000Z'/></System><EventData><Data>Payment 7 failed"
                         "</Data></EventData></Event>",
    }

    def test_every_format(self):
        for name, line in self.LINES.items():
            with self.subTest(name):
                entries = self.read(line + "\n")
                self.assertEqual(len(entries), 1, self.stats.bad)
                self.assertEqual((entries[0].ts, entries[0].level), (WHEN, "ERROR"))
                self.assertIn(entries[0].message, (FAILED, "Payment: " + FAILED))

    def test_the_thread_does_not_make_a_message_new(self):
        entries = self.read("".join(
            f"2026-12-20 09:15:3{i},000 INFO [com.shop.Cache] ({thread}) Cache refreshed\n"
            for i, thread in enumerate(("default task-1", "scheduler-2", "main", "ForkJoinPool.commonPool-worker-3"))))
        self.assertEqual({e.message for e in entries}, {"Cache: Cache refreshed"})

    def test_afternoon_and_midnight_on_a_twelve_hour_clock(self):
        entries = self.read("12/20/2026 12:00:00 AM INFO a\n12/20/2026 1:00:00 PM INFO b\n")
        self.assertEqual([e.ts - (WHEN - 33330) for e in entries], [0, 13 * 3600])

    def test_dates_with_unclear_order_are_mentioned(self):
        self.read("05/06/2026 09:15:30 ERROR x\n")
        self.assertEqual(self.stats.unclear_dates, 1)

    def test_a_time_of_day_after_midnight_belongs_to_the_next_day(self):
        first, second = self.read("23:59:59 INFO a\n00:00:01 INFO b\n")
        self.assertEqual(second.ts - first.ts, 2)
        self.assertEqual(self.stats.assumed_date, 2)

    def test_a_time_of_day_in_a_dated_file_is_no_entry(self):
        entries = self.read("2026-12-20 09:15:30 INFO a\n09:15:31 something else\n")
        self.assertEqual((len(entries), self.stats.skipped), (1, 1))


class SeveralLines(Case):
    def test_java_util_logging(self):
        entries = self.read("Dec 20, 2026 9:15:30 AM com.shop.Payment pay\nSEVERE: Payment 7 failed\n"
                            "java.lang.IllegalStateException: x\n\tat com.shop.Payment.pay(Payment.java:1)\n"
                            "Dec 20, 2026 9:15:31 AM com.shop.Payment pay\nINFO: fine\n")
        self.assertEqual([(e.level, e.message) for e in entries],
                         [("ERROR", "Payment: Payment 7 failed"), ("INFO", "Payment: fine")])
        self.assertEqual(len(entries[0].extra), 2)

    def test_json_in_every_layout(self):
        rows = [{"time": f"2026-12-20T09:15:3{i}Z", "level": "error", "message": f"{FAILED} {{[{i}"} for i in range(3)]
        for name, text in {"array": json.dumps(rows), "pretty array": json.dumps(rows, indent=2),
                           "pretty objects": "\n".join(json.dumps(r, indent=2) for r in rows),
                           "row per line": "[\n" + ",\n".join(map(json.dumps, rows)) + "\n]\n"}.items():
            with self.subTest(name):
                entries = self.read(text)
                self.assertEqual([(e.ts, e.level) for e in entries], [(WHEN + i, "ERROR") for i in range(3)])
                self.assertEqual(self.stats.lines, len(text.splitlines()))

    def test_one_broken_object_does_not_hide_the_others(self):
        good = '{\n  "time": "2026-12-20T09:15:30Z",\n  "message": "ok"\n}\n'
        self.assertEqual(len(self.read(good + '{\n  "time": oops\n}\n' + good)), 2)
        self.assertGreater(self.stats.skipped, 0)

    def test_a_stray_brace_does_not_swallow_the_log(self):
        lines = "".join(f"2026-12-20 09:15:30 INFO line {i}\n" for i in range(5000))
        for first in ("{", "[", "{ no json"):
            with self.subTest(first):
                self.assertEqual(len(self.read(first + "\n" + lines)), 5000)

    def test_csv_and_iis_name_their_columns(self):
        table = self.read('time,level,service,message\n2026-12-20T09:15:30Z,ERROR,shop,"Payment 7, failed"\n')
        self.assertEqual([(e.ts, e.level, e.service, e.message) for e in table],
                         [(WHEN, "ERROR", "shop", "Payment 7, failed")])
        web = self.read("#Software: IIS\n#Fields: date time cs-method cs-uri-stem sc-status\n"
                        "2026-12-20 09:15:30 GET /pay 503\n2026-12-20 09:15:30 GET /pay 200\n")
        self.assertEqual([(e.ts, e.level) for e in web], [(WHEN, "ERROR"), (WHEN, "INFO")])
        self.assertEqual(self.stats.skipped, 0)

    def test_old_mac_line_ends(self):
        self.assertEqual(len(self.read("2026-12-20 09:15:30 INFO a\r2026-12-20 09:15:31 INFO b\r")), 2)

    def test_journal_errors_are_not_joined_to_what_came_before(self):
        def row(ms, priority, text):
            return json.dumps({"__REALTIME_TIMESTAMP": str(int(WHEN * 1e6) + ms * 1000), "PRIORITY": priority,
                               "SYSLOG_IDENTIFIER": "shop", "MESSAGE": text})
        error = "java.lang.IllegalStateException: bad state"
        entries = self.read("\n".join([row(0, "6", "all fine"), row(100, "3", error), row(200, "3", error)]))
        self.assertEqual([e.level for e in entries], ["INFO", "ERROR", "ERROR"])


class TwoTimestamps(Case):
    """The time that Docker or syslog puts in front of a line that has its own."""

    def docker(self, *rows, first=0.0):
        """What docker logs -t prints. A row is a text, or (seconds later, text)."""
        lines = []
        for i, row in enumerate(rows):
            later, text = row if isinstance(row, tuple) else (first + i / 1000, row)
            at = datetime.fromtimestamp(WHEN + later, timezone.utc)
            lines.append(f"{at:%Y-%m-%dT%H:%M:%S}.{at.microsecond:06d}123Z {text}\n")
        return self.read("".join(lines))

    def test_every_format_reads_the_same_behind_the_time_of_docker(self):
        for name, form in FORMATS.items():
            if name in ("windows-event.xml", "kubernetes-cri.log", "docker-compose.log", "docker.json"):
                continue  # no program in a container writes these
            random.seed(3)
            some = story()[::40]
            with self.subTest(name):
                plain = self.read("\n".join(map(form, some)))
                if name in ("iis-w3c.log", "csv.csv", "tab-separated.tsv"):
                    self.assertTrue(plain)  # no header here, so there is little to compare
                wrapped = self.docker(*[((e.at - some[0].at).total_seconds(), row)
                                        for e in some for row in form(e).split("\n")])
                self.assertEqual([(e.level, e.message, len(e.extra)) for e in wrapped],
                                 [(e.level, e.message, len(e.extra)) for e in plain])

    def test_real_programs(self):
        spring = ("2026-12-20T09:15:30.624Z  WARN 1 --- [shop] [ntainer#0-0-C-1] o.a.k.c.NetworkClient    "
                  "                : Node 7 disconnected.")
        for text, level, message in (
                (spring, "WARN", "NetworkClient: Node 7 disconnected."),
                ("[2026-12-20 09:15:30,211] INFO [GroupCoordinator 1]: Elected for partition 14 "
                 "(kafka.GroupCoordinator)", "INFO", "GroupCoordinator: Elected for partition 14"),
                ("1:C 20 Dec 2026 09:15:30.472 # WARNING Memory overcommit must be enabled! Saving may fail", "WARN",
                 "Memory overcommit must be enabled! Saving may fail"),
                ("1:M 20 Dec 2026 09:15:30.399 * Server initialized", "INFO", "Server initialized"),
                ("2026/12/20 09:15:30 [notice] 1#1: worker process 33 exited", "INFO",
                 "1#1: worker process 33 exited")):
            entry, = self.docker(text)
            self.assertEqual((entry.level, entry.message), (level, message))
            self.assertEqual(entry.raw, f"2026-12-20T09:15:30.000000123Z {text}")  # as it stands in the file
        entry, = self.docker('10.0.0.9 - - [20/Dec/2026:09:15:30 +0000] "GET /ws HTTP/1.1" 502 559 "-" "x"')
        self.assertEqual(entry.level, "ERROR")
        self.assertNotIn("Dec", entry.message)

    def test_a_printed_configuration_belongs_to_its_message(self):
        found = self.docker("[2026-12-20 09:15:30,000] INFO KafkaConfig values: ", "\tlog.dirs = /x", "\tssl = null",
                            "", "  WARN padded", "INFO plain", (5, "\tmuch later"))
        self.assertEqual([(e.level, e.message, len(e.extra)) for e in found], [
            ("INFO", "KafkaConfig values", 2), ("WARN", "padded", 0), ("INFO", "plain", 0),
            ("UNKNOWN", "much later", 0)])

    def test_the_time_of_the_container_is_exact(self):
        """A program in another zone that does not name it: only the outer time can be trusted."""
        inner = "2026-12-20 14:45:30,000 ERROR no disk"
        stamp = "2026-12-20T09:15:30.000000000Z"
        for line in (f"{stamp} {inner}", f"{stamp} stdout F {inner}",
                     json.dumps({"log": inner + "\n", "stream": "stdout", "time": stamp})):
            entry, = self.read(line + "\n")
            self.assertEqual((entry.ts, entry.message), (WHEN, "no disk"))
            self.assertEqual((self.stats.assumed_zone, self.stats.assumed_date), (0, 0))

    def test_ordinary_lines_with_nine_digits(self):
        stamp = "2026-12-20T09:15:30.123456789Z"
        found = self.read(f"{stamp} INFO one\n{stamp}  INFO two\n{stamp} ERROR retry at 2026-12-20 10:00:00 failed\n")
        self.assertEqual([(e.level, e.message) for e in found], [
            ("INFO", "one"), ("INFO", "two"), ("ERROR", "retry at 2026-12-20 10:00:00 failed")])

    def test_syslog_with_a_second_time(self):
        found = self.read("Dec 20 09:15:30 host shop[7]: 2026-12-20 10:15:30,123 ERROR [main] com.shop.Pay - No disk\n"
                          "Dec 20 09:15:30 host shop[7]: \tat com.shop.Pay.run(Pay.java:7)\n"
                          "Dec 20 09:15:30 host cron[8]: \tat x.Y.z(Y.java:1)\n"
                          "Dec 20 09:15:31 host cron[8]: backup of 2026-12-20 10:15:30 done\n")
        self.assertEqual([(e.ts - WHEN, e.level, e.service, e.message, len(e.extra)) for e in found], [
            (0, "ERROR", "shop", "Pay: No disk", 1), (0, found[1].level, "cron", found[1].message, 0),
            (1, "UNKNOWN", "cron", "backup of 2026-12-20 10:15:30 done", 0)])

    def test_short_lines_with_a_time(self):
        found = self.read("09:15:30 INFO started\n09:15:31 x\n[09:15:33]\n")
        self.assertEqual([e.message for e in found], ["started", "x", "(empty message)"])
        self.assertEqual(len(self.read("1766222130\n")), 1)
        self.assertFalse(self.stats.bad)

    def test_json_in_local_time_without_its_zone(self):
        stamp, inner = "2026-12-20T09:15:30.000000000Z", '{"time":"2026-12-20 14:45:30","level":"error","msg":"x"}'
        for line in (f"{stamp} {inner}", f"{stamp} stdout F {inner}", json.dumps({"log": inner, "time": stamp})):
            entry, = self.read(line + "\n")
            self.assertEqual((entry.ts, entry.level, self.stats.assumed_zone), (WHEN, "ERROR", 0))
            entry, = self.read(line.replace("14:45:30", "14:45:30+05:30") + "\n")
            self.assertEqual((entry.ts, self.stats.assumed_zone), (WHEN, 0))

    def test_an_unclear_date_does_not_beat_the_exact_one(self):
        entry, = self.read("2026-06-05T09:15:30.1Z stdout F 06/05/2026 09:15:30 +0000 ERROR x\n")
        self.assertEqual(datetime.fromtimestamp(entry.ts, timezone.utc).month, 6)

    def test_the_priority_of_syslog_counts_if_the_program_names_no_level(self):
        for text, level in (("2026-12-20 09:15:30 No disk", "ERROR"), ('{"msg":"No disk"}', "ERROR"),
                            ("2026-12-20 09:15:30 INFO No disk", "INFO")):
            entry, = self.read(f"<11>Dec 20 09:15:30 host shop[7]: {text}\n")
            self.assertEqual((entry.level, entry.message), (level, "No disk"))

    def test_a_long_configuration(self):
        rows = [(i / 10, f"\tlog.dir.failure.timeout.ms{i} = 3") for i in range(1, 25)]
        entry, = self.docker("INFO KafkaConfig values:", *rows)
        self.assertEqual((entry.level, len(entry.extra)), ("INFO", 24))
        indented = self.docker("INFO start", *[(i / 2, f"  request {i}") for i in range(1, 100)])
        self.assertGreater(len(indented), 4)  # a program that indents everything keeps its times

    def test_every_wrapper_with_a_second_time(self):
        inner = "2026-12-20 10:15:30,123 ERROR [main] com.x.Pay - No disk"
        for before, service in (("2026-12-20T09:15:30.000000+00:00 host web[7]: ", "web"),
                                ("web-1  | 2026-12-20T09:15:30.000000000Z ", "web"),
                                ("[pod/web-7/web] 2026-12-20T09:15:30.000000000Z ", "web")):
            entry, = self.read(before + inner + "\n")
            self.assertEqual((entry.ts, entry.level, entry.service, entry.message, entry.raw),
                             (WHEN, "ERROR", service, "Pay: No disk", before + inner))

    def test_a_number_behind_the_time_is_no_second_time(self):
        for before in ("2026-12-20T09:15:30.000000000Z ", "2026-12-20T09:15:30.000000000Z stdout F "):
            for text in ("1234567890 bytes failed", "1234567890.5 bytes failed"):
                entry, = self.read(f"{before}{text}\n")
                self.assertEqual((entry.ts, entry.message), (WHEN, text))

    def test_a_level_before_the_program(self):
        for stamp in ("2026-12-20 09:15:30", "2026-12-20T09:15:30.000000+00:00"):
            for text in ("No disk", "2026-12-20 09:15:30 No disk"):
                entry, = self.read(f"{stamp} ERROR shop[7]: {text}\n")
                self.assertEqual((entry.level, entry.service), ("ERROR", "shop"))
            entry, = self.read(f"{stamp} INFO shop[7]: ERROR could not save\n")
            self.assertEqual(entry.level, "ERROR")

    def test_programs_with_their_own_time_in_syslog(self):
        for text, level, message in (
                ('time="2026-12-20T09:15:30.1Z" level=error msg="No disk"', "ERROR", "No disk"),
                ("E1220 09:15:30.123456       1 pay.go:12] No disk", "ERROR", "1 pay.go:12] No disk"),
                ('{"time":"2026-12-20T10:15:30Z","level":"error","msg":"No disk"}', "ERROR", "No disk"),
                ("java.io.IOException: error 7", "ERROR", "java.io.IOException: error 7")):  # not part of the first
            row = f"Dec 20 09:15:30 host shop[7]: {text}\n"
            for entry in self.read(row + row):
                self.assertEqual((entry.ts, entry.level, entry.service, entry.message), (WHEN, level, "shop", message))
                self.assertEqual(entry.raw, row.strip())
            self.assertEqual(self.stats.entries, 2)


class Hostile(Case):
    def test_no_line_takes_long(self):
        stamp, n = "2026-12-20 09:15:30,123 INFO ", 500_000
        for name, text in {
                "event": "<Event>" + "<Provider Name='a" * (n // 17),
                "event levels": "<Event><Provider Name='a'>" + "<Level>2" * (n // 8),
                "brackets": stamp + "[a] " * (n // 4), "spaces": stamp + "x" + " " * n + "y",
                "padded error": "2026-12-20T09:15:30.000000000Z INFO a\n2026-12-20T09:15:30.000000001Z  error: "
                                + " " * n + "x",
                "spaces kept": stamp[:24] + " " * 15_000 + "y",
                "spaces after a label": stamp[:24] + "[a]" + " " * 15_000 + "y",
                "crashes": "2026-12-20 09:15:30 x failed\n" + ("\t" + "a." * 250 + "\n") * 100
                           + "KeyError: x\n" * 20_000,
                "long name": "2026-12-20T09:15:30.000000000Z INFO a\n2026-12-20T09:15:30.000000001Z " + "a.B" * (n // 3)
                             + "Error x",
                "parentheses": stamp + "x (a.b" * (n // 6), "nested json": "[\n" + '{"a":' * (n // 5),
                "quotes": 'time,message\n' + '"' * n}.items():
            with self.subTest(name):
                began = time.process_time()
                self.read(f"{text}\n{stamp}done\n")
                self.assertLess(time.process_time() - began, 3)
                self.assertGreaterEqual(self.stats.entries, 1)


class Crashes(Case):
    """A program that dies prints its last words without a level, often right after a harmless message."""
    CRASHES = {
        "go": ("panic: index out of range", "", "goroutine 1 [running]:", "main.main()", "\t/app/main.go:7 +0x1d"),
        "node": ("TypeError: x is not a function", "    at f (/a.js:1:2)", "    at g (/a.js:3:4)"),
        "python": ("Traceback (most recent call last):",
                   '  File "a.py", line 1, in f', "    foo()", "ValueError: disk"),
        "java": ('Exception in thread "main" java.lang.OutOfMemoryError: heap', "\tat a.B.c(B.java:1)")}
    WRAPPERS = {
        "plain": lambda i, text: text if i else f"2026-12-20 09:15:30 {text}",
        "docker": lambda i, text: f"2026-12-20T09:15:30.{i:03d}000000Z {text}",
        "kubernetes": lambda i, text: f"2026-12-20T09:15:30.{i:03d}000000Z stderr F {text}",
        "docker json": lambda i, text: json.dumps({"log": text + "\n", "time": f"2026-12-20T09:15:30.{i:03d}000000Z"}),
        "compose": lambda i, text: f"web-1  | 2026-12-20T09:15:30.{i:03d}000000Z {text}",
        "pod": lambda i, text: f"[pod/web-7/web] 2026-12-20T09:15:30.{i:03d}000000Z {text}"}

    def wrapped(self, wrapper, *texts):
        found = self.read("".join(self.WRAPPERS[wrapper](i, text) + "\n" for i, text in enumerate(texts)))
        self.assertFalse(self.stats.bad)
        return [(e.level, e.message, len(e.extra)) for e in found]

    def test_a_crash_after_a_harmless_message_is_an_error(self):
        for wrapper in self.WRAPPERS:
            for name, crash in self.CRASHES.items():
                with self.subTest(wrapper=wrapper, crash=name):
                    info, error, after = self.wrapped(wrapper, "INFO start", *crash, *(
                        ["2026-12-20 09:15:31 INFO again"] if wrapper == "plain" else ["INFO again"]))
                    self.assertEqual((info, after), (("INFO", "start", 0), ("INFO", "again", 0)))
                    self.assertEqual((error[0], error[2]), ("ERROR", len([x for x in crash if x]) - 1))
                    self.assertIn(crash[0].rstrip(":")[:20], error[1])

    def test_a_crash_after_a_message_without_a_level(self):
        for name, crash in self.CRASHES.items():
            with self.subTest(name):  # Python's says little without the message above, which becomes the error
                self.assertEqual([level for level, _, _ in self.wrapped("docker", "listening on 80", *crash)],
                                 ["ERROR"] if name == "python" else ["UNKNOWN", "ERROR"])

    def test_an_exception_that_was_logged_belongs_to_its_message(self):
        java = "java.io.IOException: Connection to 2 was lost", "\tat a.B.c(B.java:1)", "Caused by: a.b.CError: x"
        python = self.CRASHES["python"]
        for wrapper in self.WRAPPERS:
            for first, trace in (("INFO Fetch failed", java), ("WARN Fetch failed", java), ("WARN retry", python),
                                 ("ERROR no", python), ("ERROR no", self.CRASHES["node"]), ("could not save", python)):
                with self.subTest(wrapper=wrapper, first=first, trace=trace[0]):
                    (_, _, attached), = self.wrapped(wrapper, first, *trace)
                    self.assertEqual(attached, len(trace))

    def test_an_indented_error_in_a_container(self):
        for text in ("  error: disk full", "  [error] disk full", "\tError: disk full", "          ERROR disk full",
                     "  2026-12-20 09:15:30,005 ERROR disk full"):
            with self.subTest(text):
                self.assertEqual(self.wrapped("docker", "INFO start", text),
                                 [("INFO", "start", 0), ("ERROR", "disk full", 0)])
        for text in ("  error: null,", "  error: 0", "  error: {", "  error: [", "\terror.log = /x",
                     "    Error: inner"):
            with self.subTest(text):
                first = "ERROR start" if "inner" in text else "INFO start"
                self.assertEqual(self.wrapped("docker", first, text), [(first[:-6], "start", 1)])

    def test_many_crashes_in_quick_succession(self):
        """Each is an error. Merged into a few entries, a spike would be gone."""
        java = "java.io.IOException: x", "\tat a.B.c(B.java:1)", "Caused by: java.io.IOException: y", "\tat d"
        group = ("  + Exception Group Traceback (most recent call last):", "  | ExceptionGroup: two (1 sub-exception)",
                 "  +-+---------------- 1 ----------------", "    | ValueError: disk", "    +----------------")
        for name, crash in {**self.CRASHES, "java, logged": java, "python, group": group}.items():
            rows = [text for _ in range(30) for text in crash]
            lines = [f"2026-12-20T09:15:{30 + i // 100}.{i % 100:02d}0000000Z {text}\n" for i, text in enumerate(rows)]
            with self.subTest(name):
                self.assertEqual([e.level for e in self.read("".join(lines))], ["ERROR"] * 30)

    def test_causes_stay_in_their_traceback(self):
        python = self.CRASHES["python"]
        for between in ("During handling of the above exception, another exception occurred:",
                        "The above exception was the direct cause of the following exception:"):
            for wrapper in self.WRAPPERS:
                with self.subTest(wrapper=wrapper):
                    (_, _, attached), = self.wrapped(wrapper, "ERROR no", *python, "", between, "", *python)
                    self.assertEqual(attached, 9)

    def test_python_groups(self):
        group = ("  + Exception Group Traceback (most recent call last):", '  |   File "a.py", line 1, in f',
                 "  | ExceptionGroup: two (2 sub-exceptions)", "  +-+---------------- 1 ----------------",
                 "    | ValueError: disk", "    +------------------------------------")
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper):
                self.assertEqual([(level, n) for level, _, n in self.wrapped(wrapper, "INFO start", *group)],
                                 [("INFO", 0), ("ERROR", 5)])

    def journal(self, *rows, priority=6):
        """Each row is a text, or (seconds later, text)."""
        rows = [row if isinstance(row, tuple) else (i / 1000, row) for i, row in enumerate(rows)]
        return self.read("".join(json.dumps({
            "__REALTIME_TIMESTAMP": str(int((WHEN + later) * 1e6)), "PRIORITY": str(priority),
            "SYSLOG_IDENTIFIER": "shop", "MESSAGE": text}) + "\n" for later, text in rows if text))

    def test_one_crash_is_one_error(self):
        python, node = self.CRASHES["python"], self.CRASHES["node"]
        for level, rows in (("ERROR", ("Exception in thread Thread-1 (run):", *python)),
                            ("ERROR", ("ERROR ValueError: disk", *python)), ("ERROR", ("ERROR TypeError: x", *node)),
                            ("WARN", ("WARN ConnectionError: timed out, retrying", *python))):
            for wrapper in self.WRAPPERS:
                with self.subTest(wrapper=wrapper, first=rows[0]):
                    self.assertEqual([(a, n) for a, _, n in self.wrapped(wrapper, *rows)], [(level, len(rows) - 1)])
            with self.subTest(wrapper="journal", first=rows[0]):
                self.assertEqual([(e.level, len(e.extra)) for e in self.journal(*rows)], [(level, len(rows) - 1)])

    def test_one_crash_with_a_group_or_a_level_with_a_colon(self):
        group = "  + Exception Group Traceback (most recent call last):", "  | ExceptionGroup: two (1 sub-exception)"
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper):
                self.assertEqual(len(self.wrapped(wrapper, "Exception in thread T-1 (run):" if wrapper != "plain" else
                                                  "ERROR no", *group)), 1)
        self.assertEqual(len(self.journal("ERROR: TypeError: x", *self.CRASHES["node"])), 1)
        self.assertEqual(len(self.journal("MemoryError", "MemoryError")), 2)

    def test_an_exception_with_a_code_in_brackets(self):
        frame = "   at Shop.Pay.Run()"
        for text in ("System.Data.SqlClient.SqlException (0x80131904): Timeout",
                     "System.Net.Sockets.SocketException (111): Connection refused"):
            for wrapper in self.WRAPPERS:
                for level in ("WARN", "ERROR"):
                    with self.subTest(wrapper=wrapper, level=level, text=text):
                        self.assertEqual([(a, n) for a, _, n in self.wrapped(wrapper, f"{level} no", text, frame)],
                                         [(level, 2)])
            for header in ("Dec 20 09:15:30 host shop[7]: ", "2026-12-20T09:15:30.123456+00:00 host shop[7]: "):
                with self.subTest(header=header, text=text):
                    entry, = self.read(f"{header}WARN no\n{header}{text}\n{header}{frame}\n")
                    self.assertEqual((entry.level, len(entry.extra)), ("WARN", 2))
        node = "TypeError [ERR_INVALID_ARG_TYPE]: x", "    at f (/a.js:1:2)"
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper=wrapper, text=node[0]):
                self.assertEqual([x[0] for x in self.wrapped(wrapper, "INFO start", *node)], ["INFO", "ERROR"])
                self.assertEqual([x[0] for x in self.wrapped(wrapper, "ERROR no", *node)], ["ERROR"])
        self.assertEqual([e.level for e in self.journal("INFO start", *node)], ["INFO", "ERROR"])

    def test_a_sentence_that_starts_with_an_exception_is_a_message(self):
        for text in ("PaymentError for order 7 failed", "NetworkError while saving: refused",
                     "a.b.PayException thrown, order failed"):
            for first in ("INFO request done", "WARN pool low"):
                for wrapper in self.WRAPPERS:
                    if wrapper != "plain":  # there it has no time
                        with self.subTest(wrapper=wrapper, first=first, text=text):
                            self.assertEqual([x[0] for x in self.wrapped(wrapper, first, text)], [first[:4], "ERROR"])
                for header in ("Dec 20 09:15:30 host shop[7]: ", "2026-12-20T09:15:30.123456+00:00 host shop[7]: "):
                    with self.subTest(header=header, first=first, text=text):
                        found = self.read(f"{header}{first}\n{header}{text}\n")
                        self.assertEqual([e.level for e in found], [first[:4], "ERROR"])
                with self.subTest(wrapper="journal", first=first, text=text):
                    self.assertEqual([e.level for e in self.journal(first, text)], [first[:4], "ERROR"])

    def test_an_exception_logged_as_information_in_syslog(self):
        """With an exact time it is clear that both were written at once."""
        rows = "INFO Fetch failed, retrying", "java.io.IOException: lost", "\tat a.B.c(B.java:1)"
        entry, = self.read("".join(f"2026-12-20T09:15:30.12345{i}+00:00 host shop[7]: {x}\n"
                                   for i, x in enumerate(rows)))
        self.assertEqual((entry.level, len(entry.extra)), ("INFO", 2))
        for stamp in ("Dec 20 09:15:30", "2026-12-20T09:15:30+0000"):  # no fractions
            found = self.read("".join(f"{stamp} host shop[7]: {x}\n" for x in rows))
            self.assertEqual([e.level for e in found], ["INFO", "ERROR"])

    def test_the_program_itself_says_it_is_a_warning(self):
        text = "ConnectionError: timed out, retry 1 of 5"
        self.assertEqual([e.level for e in self.journal(text, priority=4)], ["WARN"])
        for priority, level in ((12, "WARN"), (11, "ERROR"), (14, "ERROR")):
            entry, = self.read(f"<{priority}>Dec 20 09:15:30 host shop[7]: {text}\n")
            self.assertEqual(entry.level, level)

    def test_counters_are_no_crashes(self):
        rows = "INFO summary:", "TimeoutError: 0", "LastError: none", "RetryError: 1.5", "panic: false"
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper):
                self.assertEqual(self.wrapped(wrapper, *rows), [("INFO", "summary", 4)])
        self.assertEqual([x[0] for x in self.wrapped("docker", "INFO start", "KeyError: 0")], ["INFO", "ERROR"])

    def test_a_crash_in_the_journal(self):
        for pause in (0.001, 5):  # right after a message, or on its own
            for name, crash in self.CRASHES.items():
                with self.subTest(name, pause=pause):
                    rows = [(pause + i / 1000, text) for i, text in enumerate(crash)]
                    self.assertEqual([(e.level, len(e.extra)) for e in self.journal((0, "INFO start"), *rows)],
                                     [("INFO", 0), ("ERROR", len([x for x in crash if x]) - 1)])

    def test_the_error_after_a_traceback(self):
        trace = self.CRASHES["python"]
        for rows in ((*trace, "  detail", "ERROR: disk full"), (*trace[:2], "ERROR: disk full"),
                     (*trace, "  ERROR disk full")):
            for header in ("Dec 20 09:15:30 host shop[7]: ", "2026-12-20T09:15:30.123456789Z "):
                with self.subTest(header=header, rows=rows[-2:]):
                    found = self.read("".join(f"{header}{x}\n" for x in rows))
                    self.assertEqual([(e.level, len(e.extra)) for e in found], [("ERROR", len(rows) - 2), ("ERROR", 0)])

    def test_the_text_of_a_crash_does_not_set_its_level(self):
        self.assertEqual(self.wrapped("docker", "ValueError: Unknown level: DEBUG")[0][0], "ERROR")

    def test_a_crash_of_one_line_in_syslog(self):
        for header in ("Dec 20 09:15:30 host shop[7]: ", "2026-12-20T09:15:30.123456+00:00 host shop[7]: "):
            for text in ("KeyError: 'x'", "java.io.IOException: lost"):
                entry, = self.read(f"{header}{text}\n")
                self.assertEqual((entry.level, entry.service, entry.message, entry.raw),
                                 ("ERROR", "shop", text, header + text))
        self.assertEqual(self.read("2026-12-20 09:15:30 WARN shop[7]: KeyError: x\n")[0].level, "WARN")

    def test_other_services_in_between(self):
        rows = ("web", "TypeError: x"), ("web", "    at f (/a.js:1:2)"), ("db", ""), ("web", "    at g (/a.js:3:4)")
        found = self.read("".join(f"{who}-1  | 2026-12-20T09:15:30.{i:03d}000000Z {text}\n"
                                  for i, (who, text) in enumerate(rows)))
        self.assertEqual([(e.service, e.level, len(e.extra)) for e in found], [("web", "ERROR", 2)])
        self.assertFalse(self.stats.bad)

    def test_traces_in_syslog(self):
        for header in ("Dec 20 09:15:30 host shop[7]: ", "2026-12-20T09:15:30.123456+00:00 host shop[7]: "):
            for name, crash in self.CRASHES.items():
                with self.subTest(header=header, crash=name):
                    found = self.read("".join(f"{header}{x}\n" for x in ("INFO start", *crash, "INFO again")))
                    self.assertEqual([(e.level, len(e.extra)) for e in found],
                                     [("INFO", 0), ("ERROR", len([x for x in crash if x]) - 1), ("INFO", 0)])
            java = ("java.io.IOException: lost", "\tat a.B.c(B.java:1)", "Caused by: a.b.CError: x",
                    "\tat a.B.d(B.java:2)")
            python = self.CRASHES["python"]
            chained = *python, "", "During handling of the above exception, another exception occurred:", "", *python
            for first, trace in (("WARN Fetch failed", java), ("ERROR Fetch failed", java), ("ERROR no", chained),
                                 ("ERROR TypeError: x", self.CRASHES["node"]), ("WARN retry", python)):
                with self.subTest(header=header, first=first, trace=trace[0]):
                    entry, = self.read("".join(f"{header}{x}\n" for x in (first, *trace)))
                    self.assertEqual((entry.level, len(entry.extra)), (first.split()[0], len([x for x in trace if x])))


class Ranking(Case):
    def suspects(self, strays):
        """An hour of traffic, a changed setting at 40:00, and a flood of errors from 40:20."""
        begin, lines = datetime(2026, 12, 20, 9), []
        def say(second, text):
            lines.append((second, f"{(begin + timedelta(seconds=second)).isoformat(' ')} {text}\n"))
        for second in range(0, 3600, 3):
            say(second, f"INFO request {second} done")
        for second, text in strays:
            say(second, text)
        say(2400, "INFO Configuration reloaded: pool size 5")
        for i in range(600):
            say(2420 + i // 2, f"ERROR Payment {i} failed: no connection available")
        timeline = Timeline()
        for entry in self.read("".join(text for _, text in sorted(lines, key=lambda x: x[0]))):
            timeline.add(entry)
        spike, = analyse(timeline).spikes
        return [s.template for s in spike.suspects[:3]]

    def test_unrelated_errors_just_before_do_not_hide_the_cause(self):
        strays = [(2369, "ERROR Thumbnail missing"), (2378, "ERROR Thumbnail missing"), (2391, "ERROR Mail bounced")]
        self.assertTrue(any("Configuration reloaded" in s for s in self.suspects(strays)))

    def test_deployment_in_a_class_name_is_no_change(self):
        strays = [(2350, "ERROR org.jboss.as.server.deployment.DeploymentUnitProcessingException: x")]
        self.assertIn("Configuration reloaded", self.suspects(strays)[0])


if __name__ == "__main__":
    unittest.main()
