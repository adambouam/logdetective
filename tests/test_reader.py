import bz2
import json
import lzma
import os
import tracemalloc
from datetime import timedelta, timezone

from logdetective.reading import reader as reader_module
from logdetective.reading.reader import LogReader, find_files, service_from_path
from logdetective.reading.timestamps import TimeParser, parse_tz
from tests.helpers import TempDirTest, epoch

T = epoch("2026-03-10T09:15:30")


class Timestamps(TempDirTest):
    def test_common_formats_become_utc(self):
        cases = {
            "2026-03-10T09:15:30Z x": T,
            "2026-03-10T09:15:30.250Z x": T + 0.25,
            "2026-03-10 09:15:30,250 INFO x": T + 0.25,
            "2026-03-10T11:15:30+02:00 x": T,
            "2026-03-10 04:15:30 -0500 x": T,
            "2026-03-10 11:15:30+02 x": T,
            "2026-03-10 04:15:30 EST x": T,
            "2026/03/10 09:15:30 [error] x": T,
            "[2026-03-10 09:15:30] x": T,
            "INFO 2026-03-10 09:15:30 x": T,
            "[main] 2026-03-10 09:15:30 x": T,
            "time=2026-03-10T09:15:30Z level=info x": T,
            '1.2.3.4 - bob [10/Mar/2026:10:15:30 +0100] "GET / HTTP/1.1" 200 5': T,
            "[Tue Mar 10 09:15:30.000000 2026] [core:error] x": T,
            "10 Mar 2026 09:15:30 x": T,
            "Tue, 10 Mar 2026 09:15:30 GMT x": T,
            "1773134130 x": T,
            "1773134130.5 x": T + 0.5,
            "1773134130250 x": T + 0.25,
            "<34>1 2026-03-10T09:15:30Z host app 1 - - x": T,
        }

        for line, expected in cases.items():
            with self.subTest(line):
                found = TimeParser().find(line)
                self.assertIsNotNone(found)
                self.assertAlmostEqual(found[0], expected, places=3)

    def test_a_time_inside_a_sentence_is_not_the_entry_time(self):
        for line in ("Retry scheduled for 2026-03-10 09:15:30", "see 10 Mar 2026 09:15:30",
                     "2026-13-45 09:15:30 x", "2026-03-10 29:15:30 x", "123456 x"):
            with self.subTest(line):
                self.assertIsNone(TimeParser().find(line))

    def test_missing_year_uses_file_date(self):
        parser = TimeParser(mtime=epoch("2026-01-05T00:00:00"))
        self.assertEqual(parser.find("Jan  4 10:00:00 h app: x")[0], epoch("2026-01-04T10:00:00"))
        self.assertEqual(parser.find("Dec 31 10:00:00 h app: x")[0], epoch("2025-12-31T10:00:00"))
        self.assertEqual(parser.find("Feb 29 10:00:00 h app: x")[0], epoch("2024-02-29T10:00:00"))
        self.assertEqual(parser.assumed_year, 3)

    def test_zone_option_applies_only_when_the_log_has_none(self):
        parser = TimeParser(timezone(timedelta(hours=2)))
        self.assertEqual(parser.find("2026-03-10 11:15:30 x")[0], T)
        self.assertEqual(parser.find("2026-03-10 09:15:30Z x")[0], T)

    def test_zone_names(self):
        for zone, hours in (("JST", 9), ("AEST", 10), ("MSK", 3)):
            entry = self.read(self.write("z.log", f"2026-03-10 09:15:30 {zone} INFO x\n"))[0][0]
            self.assertEqual(entry.ts, T - hours * 3600, zone)
        self.assertEqual(self.read(self.write("z.log", "Tue Mar 10 09:15:30 CET 2026 x\n"))[0][0].ts, T - 3600)

    def test_an_ambiguous_zone_is_reported(self):
        entries, stats = self.read(self.write("z.log", "2026-03-10 09:15:30 IST INFO x\n"))
        self.assertEqual((entries[0].ts, stats[0].unclear_zones, stats[0].zone), (T, ("IST",), "UTC"))

    def test_parse_tz(self):
        self.assertEqual(parse_tz("-05:30").utcoffset(None), -timedelta(hours=5, minutes=30))
        for bad in ("Mars/Base", "../../etc/passwd", "+99:00", ""):
            with self.subTest(bad), self.assertRaises(ValueError):
                parse_tz(bad)


class TextLines(TempDirTest):
    def one(self, line, name="orders.log"):
        entries, _ = self.read(self.write(name, line + "\n"))
        self.assertEqual(len(entries), 1, line)
        return entries[0]

    def test_level_service_and_message(self):
        cases = [
            ("2026-03-10 09:15:30 ERROR db down", "ERROR", "orders", "db down"),
            ("2026-03-10 09:15:30,123 - web - WARNING - slow", "WARN", "orders", None),
            ("2026/03/10 09:15:30 [error] 12#0: upstream timed out", "ERROR", "orders", None),
            ('ts=2026-03-10T09:15:30Z level=warn service=pay msg="low"', "WARN", "pay", None),
            ("Mar 10 09:15:30 host1 sshd[123]: Accepted key", "UNKNOWN", "sshd", "Accepted key"),
            ("Mar 10 09:15:30 host1 kernel: disk failure", "ERROR", "kernel", "disk failure"),
            ("2026-03-10T09:15:30Z done, 0 errors", "UNKNOWN", "orders", "done, 0 errors"),
            ("E0310 09:15:30.123456    1 main.go:5] boom", "ERROR", "orders", None),
            ("<34>1 2026-03-10T09:15:30Z host auth 1 - - su failed", "FATAL", "auth", "su failed"),
            ('1.2.3.4 - - [10/Mar/2026:09:15:30 +0000] "GET /a HTTP/1.1" 502 5 "-" "x"',
             "ERROR", "orders", None),
            ('1.2.3.4 - - [10/Mar/2026:09:15:30 +0000] "GET /a HTTP/1.1" 200 5 "-" "x"',
             "INFO", "orders", None),
        ]
        for line, level, service, message in cases:
            with self.subTest(line):
                entry = self.one(line)
                self.assertEqual((entry.level, entry.service), (level, service))
                if message:
                    self.assertEqual(entry.message, message)

    def test_colour_codes_are_removed(self):
        self.assertEqual(self.one("2026-03-10 09:15:30 \x1b[31mERROR\x1b[0m db down").level, "ERROR")

    def test_hosts_named_by_ip_stay_apart(self):
        for name, service in (("10.0.4.12.log", "10.0.4.12"), ("10.0.4.12.log.3.gz", "10.0.4.12"),
                              ("web.log.12", "web")):
            self.assertEqual(service_from_path(name), service)

    def test_service_from_path(self):
        for path, name in {"orders.log.2.gz": "orders", "a/orders/app.log": "orders",
                           "pay-2026-03-10.log": "pay", "api.json": "api"}.items():
            self.assertEqual(service_from_path(path), name)


class Levels(TempDirTest):
    def level_of(self, rest):
        return self.read(self.write("x.log", f"2026-03-10 09:15:30 {rest}\n"))[0][0]

    def test_lowercase_levels_after_the_timestamp(self):
        for rest, level, message in (
                ("info: login failed for user, wrong password", "INFO", "login failed for user, wrong password"),
                ("warn: pool almost empty", "WARN", "pool almost empty"),
                ("[error] gone", "ERROR", "gone"), ("[web] warn: slow", "WARN", "[web] slow"),
                ("debug something failed", "DEBUG", None),
                ("information about a failed job", "ERROR", None)):
            with self.subTest(rest):
                entry = self.level_of(rest)
                self.assertEqual(entry.level, level)
                if message:
                    self.assertEqual(entry.message, message)

    def test_access_log_levels_come_from_the_status(self):
        for request, status, level in (("GET /logs?level=error", 200, "INFO"),
                                       ("GET /logs?level=info", 503, "ERROR"), ("TRACE /", 502, "ERROR")):
            line = f'1.2.3.4 - - [10/Mar/2026:09:15:30 +0000] "{request} HTTP/1.1" {status} 5\n'
            self.assertEqual(self.read(self.write("a.log", line))[0][0].level, level, request)

    def test_only_a_stack_trace_makes_an_entry_an_error(self):
        self.assertEqual(self.level_of("Config loaded\n  port: 80\n  host: db").level, "UNKNOWN")
        self.assertEqual(self.level_of("Oops\n    at a.b(C.java:1)").level, "ERROR")


class JsonLines(TempDirTest):
    def test_the_first_usable_time_key_counts(self):
        for fields in ('"time":0.023,"ts":"2026-03-10T09:15:30Z"',
                       '"date":"2026-03-10","time":"09:15:30","datetime":"2026-03-10T09:15:30Z"',
                       '"date":"2026-03-10","time":"09:15:30"'):
            entries, stats = self.read(self.write("j.log", '{%s,"msg":"x"}\n' % fields))
            self.assertEqual([e.ts for e in entries], [T], fields)

    def test_a_persons_name_is_no_service(self):
        lines = ('{"ts":"2026-03-10T09:15:30Z","name":"Bob","msg":"x"}\n'
                 '{"time":"2026-03-10T09:15:30Z","name":"shop","hostname":"h","pid":1,"level":30,"msg":"x"}\n')
        self.assertEqual([e.service for e in self.read(self.write("web.log", lines))[0]], ["web", "shop"])

    def test_json_behind_a_prefix_or_spaces(self):
        body = '{"ts":"2026-03-10T09:15:30Z","level":"error","msg":"boom"}'
        for prefix, service in (("web-1  | ", "web"), ("[pod/shop-5d8/api] ", "api"), ("  ", "x")):
            entries, stats = self.read(self.write("x.log", f"{prefix}{body}\n" * 2))
            self.assertEqual([(e.ts, e.level, e.service, e.message) for e in entries],
                             [(T, "ERROR", service, "boom")] * 2, prefix)

    def test_common_shapes(self):
        rows = [
            {"timestamp": "2026-03-10T09:15:30Z", "level": "error", "service": "a", "message": "m"},
            {"time": 1773134130250, "level": 50, "name": "a", "msg": "m"},
            {"@timestamp": "2026-03-10T09:15:30Z", "log": {"level": "error"},
             "service": {"name": "a"}, "message": "m"},
            {"ts": 1773134130.0, "severity": "ERROR", "service": "a", "event": "m"},
        ]
        path = self.write("x.log", "\n".join(map(json.dumps, rows)))
        entries, stats = self.read(path)
        self.assertEqual([(e.level, e.service, e.message) for e in entries], [("ERROR", "a", "m")] * 4)
        self.assertEqual(stats[0].skipped, 0)

    def test_error_field_and_status_join_the_message(self):
        row = {"ts": "2026-03-10T09:15:30Z", "msg": "call failed", "error": "refused", "status": 502}
        entries, _ = self.read(self.write("x.log", json.dumps(row)))
        self.assertEqual(entries[0].message, "call failed: refused status=502")
        self.assertEqual(entries[0].level, "ERROR")

    def test_docker_and_kubernetes_wrappers(self):
        inner = json.dumps({"level": "warn", "msg": "inside", "service": "deep"})
        lines = [
            json.dumps({"log": "ERROR plain\n", "stream": "stderr", "time": "2026-03-10T09:15:30Z"}),
            json.dumps({"log": "\tat a.b(C.java:1)\n", "stream": "stderr",
                        "time": "2026-03-10T09:15:30Z"}),
            "2026-03-10T09:15:30.1Z stdout F " + inner,
            "2026-03-10T09:15:31.1Z stdout F 2026-03-10 09:15:31 ERROR nested time",
        ]
        entries, _ = self.read(self.write("pod.log", "\n".join(lines)))
        self.assertEqual([(e.level, e.message) for e in entries],
                         [("ERROR", "plain"), ("WARN", "inside"), ("ERROR", "nested time")])
        self.assertEqual(len(entries[0].extra), 1)
        self.assertEqual(entries[1].service, "deep")


class StackTraces(TempDirTest):
    def test_java_python_and_go_traces_attach_to_the_entry_above(self):
        text = """\
2026-03-10 09:15:30 ERROR java
java.lang.IllegalStateException: boom
\tat com.x.A.run(A.java:10)
Caused by: java.io.IOException: no
\t... 3 more
2026-03-10 09:15:31 ERROR python
Traceback (most recent call last):
  File "a.py", line 1, in <module>
ValueError: bad
2026-03-10 09:15:32 ERROR go
panic: nil map
goroutine 1 [running]:
main.run(0x1)
\t/src/main.go:5 +0x1d
2026-03-10 09:15:33 INFO after
"""
        entries, stats = self.read(self.write("a.log", text))
        self.assertEqual([len(e.extra) for e in entries], [4, 3, 4, 0])
        self.assertEqual(stats[0].skipped, 0)
        self.assertEqual(stats[0].attached, 11)

    def test_huge_trace_is_capped(self):
        text = "2026-03-10 09:15:30 ERROR x\n" + "\tat a.b(C.java:1)\n" * 5000
        entries, _ = self.read(self.write("a.log", text))
        self.assertEqual(len(entries[0].extra), reader_module.MAX_EXTRA_LINES)
        self.assertIn("4900 more lines", entries[0].full_text())

    def test_trace_after_a_bad_line_is_not_given_to_an_older_entry(self):
        text = "2026-03-10 09:15:30 INFO fine\n{broken\n\tat a.b(C.java:1)\n"
        entries, stats = self.read(self.write("a.log", text))
        self.assertEqual(entries[0].extra, [])
        self.assertEqual(stats[0].skipped, 2)


class BadInput(TempDirTest):
    def test_bad_lines_are_counted_by_reason(self):
        good = "2026-03-10 09:15:30 INFO ok\n"
        text = (good + '{"level": "info", "msg": "cut o\n' + good + "random words\n" + good
                + '{"msg": "no time"}\n' + '{"ts": "yesterday", "msg": "x"}\n' + "[1, 2]\n"
                + '{"ts": 1e999, "msg": "x"}\n' + '{"a":' * 100_000 + "\n" + "\n   \n" + good)
        entries, stats = self.read(self.write("a.log", text))
        self.assertEqual(len(entries), 4)
        self.assertEqual(dict(stats[0].bad), {"invalid JSON": 2, "no timestamp": 5})

    def test_a_cut_line_does_not_end_in_half_a_secret(self):
        text = "2026-03-10 09:15:30 INFO x\n  at a.b " + "y" * 465 + " postgres://app:s3cr3tpassword@db/x\n"
        entry = self.read(self.write("c.log", text))[0][0]
        self.assertNotIn("s3cr", "".join(entry.extra))

    def test_other_compression_is_named(self):
        for name, data in (("a.xz", lzma.compress(b"x" * 99)), ("a.bz2", bz2.compress(b"x" * 99))):
            self.assertIn("compression is not supported", self.read(self.write(name, data))[1][0].problem)

    def test_random_bytes_never_crash(self):
        import random
        rng = random.Random(1)
        junk = b"\n".join(rng.randbytes(rng.randrange(1, 80)).replace(b"\0", b"") for _ in range(3000))
        entries, stats = self.read(self.write("a.log", b"2026-03-10 09:15:30 INFO ok\n" * 900 + junk))
        self.assertGreaterEqual(len(entries), 900)
        self.assertGreater(stats[0].skipped, 0)

    def test_endless_line_is_cut(self):
        text = "x" * (3 * reader_module.MAX_LINE) + "\n2026-03-10 09:15:30 INFO ok\n"
        entries, stats = self.read(self.write("a.log", text))
        self.assertEqual(len(entries), 1)
        self.assertEqual(stats[0].bad["line too long"], 1)

    def test_binary_empty_and_own_output_are_skipped(self):
        paths = [self.write("a.bin", b"\x00\x01\x02" * 100), self.write("empty.log", ""),
                 self.write("r.html", reader_module.OUTPUT_MARKER + "\n2026-03-10 09:15:30 x")]
        entries, stats = self.read(*paths)
        self.assertEqual(entries, [])
        self.assertIn("binary", stats[0].problem)
        self.assertIn("output", stats[2].problem)

    def test_utf16_and_invalid_utf8(self):
        a = self.write("a.log", "2026-03-10 09:15:30 ERROR caf\u00e9\r\n".encode("utf-16"))
        b = self.write("b.log", b"2026-03-10 09:15:30 ERROR caf\xe9 \xff\n")
        entries, _ = self.read(a, b)
        self.assertEqual(entries[0].message, "caf\u00e9")
        self.assertEqual(entries[1].level, "ERROR")


class Files(TempDirTest):
    LINE = "2026-03-10 09:15:30 INFO ok\n"

    def test_gzip_with_and_without_extension(self):
        a = self.write("a.log.gz", self.LINE * 3, gz=True)
        b = self.write("b.log", self.LINE * 2, gz=True)
        c = self.write("c.log.gz", self.LINE)  # named .gz but plain text
        entries, stats = self.read(a, b, c)
        self.assertEqual([s.entries for s in stats], [3, 2, 1])
        self.assertEqual(entries[0].service, "a")

    def test_truncated_gzip_keeps_what_was_readable(self):
        text = "".join(f"2026-03-10 09:15:30 INFO item {i * 7919}\n" for i in range(20_000))
        path = self.write("a.log.gz", text, gz=True)
        path.write_bytes(path.read_bytes()[:-20_000])
        good = self.write("b.log", self.LINE)
        entries, stats = self.read(path, good)
        self.assertGreater(stats[0].entries, 1000)
        self.assertIn("incomplete .gz", stats[0].problem)
        self.assertEqual(stats[1].entries, 1)
        self.assertEqual(len(entries), stats[0].entries + 1)

    def test_mixed_formats_in_one_file(self):
        text = self.LINE + '{"ts": "2026-03-10T09:15:31Z", "msg": "j"}\n' + self.LINE
        entries, stats = self.read(self.write("a.log", text))
        self.assertEqual(len(entries), 3)
        self.assertEqual(stats[0].skipped, 0)

    def test_find_files_expands_and_removes_duplicates(self):
        self.write("logs/a.log", self.LINE)
        self.write("logs/sub/b.log", self.LINE)
        if os.name != "nt":  # Windows wants administrator rights for links
            os.symlink(self.dir / "logs/a.log", self.dir / "logs/link.log")
        files, warnings = find_files([str(self.dir / "logs"), str(self.dir / "logs/*.log"),
                                      str(self.dir / "**/b.log"), str(self.dir / "missing*")])
        self.assertEqual(sorted(p.name for p in files), ["a.log", "b.log"])
        self.assertEqual(len(warnings), 1)

    def test_unreadable_and_special_files_are_reported(self):
        (os.mkfifo if hasattr(os, "mkfifo") else os.mkdir)(self.dir / "pipe")
        _, stats = self.read(self.dir / "pipe", self.dir / "gone.log")
        self.assertIn("not a regular file", stats[0].problem)
        self.assertIn("cannot read", stats[1].problem)

    def test_logs_are_never_modified(self):
        path = self.write("a.log", self.LINE * 10)
        os.chmod(path, 0o444)
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        self.read(path)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_memory_does_not_grow_with_file_size(self):
        def peak(lines):
            path = self.dir / "big.log"
            with open(path, "w") as f:
                f.writelines(f"2026-03-10 09:15:30 INFO request {i} done\n" for i in range(lines))
            tracemalloc.start()
            for _ in LogReader().read([path]):
                pass
            result = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            return result
        peak(100)  # warm up caches
        self.assertLess(peak(60_000), peak(3_000) + 500_000)
