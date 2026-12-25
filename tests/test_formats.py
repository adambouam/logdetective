"""Log formats of many programs, and files that are damaged or odd."""

import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from logdetective.finding.analysis import analyse
from logdetective.reading.reader import LogReader
from logdetective.finding.timeline import Timeline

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


class Hostile(Case):
    def test_no_line_takes_long(self):
        stamp, n = "2026-12-20 09:15:30,123 INFO ", 500_000
        for name, text in {
                "event": "<Event>" + "<Provider Name='a" * (n // 17),
                "event levels": "<Event><Provider Name='a'>" + "<Level>2" * (n // 8),
                "brackets": stamp + "[a] " * (n // 4), "spaces": stamp + "x" + " " * n + "y",
                "parentheses": stamp + "x (a.b" * (n // 6), "nested json": "[\n" + '{"a":' * (n // 5),
                "quotes": 'time,message\n' + '"' * n}.items():
            with self.subTest(name):
                began = time.process_time()
                self.read(f"{text}\n{stamp}done\n")
                self.assertLess(time.process_time() - began, 3)
                self.assertGreaterEqual(self.stats.entries, 1)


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
