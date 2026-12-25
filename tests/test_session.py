import os
import unittest
from pathlib import Path

from logdetective.demo import generate
from logdetective.window.session import (Investigation, Stopped, find_ids, looks_like_log, split_paths,
                                  to_local_path)
from tests.helpers import TempDirTest, epoch


def text_of(lines):
    return "\n".join("".join(text for _, text in line) for line in lines)


class DroppedPaths(TempDirTest):
    def test_forms_that_terminals_paste(self):
        path = str(self.write("my logs/a b.log", "x"))
        other = str(self.write("c.log", "x"))
        escaped = path.replace(" ", "\\ ")
        for text, expected in {
            path: [path], f"'{path}' ": [path], f'"{path}"': [path],
            Path(path).as_uri(): [Path(path).as_posix()],
            f"{path}\n{other}\n": [path, other], f"'{path}' {other}": [path, other],
            str(self.dir / "*.log"): [str(self.dir / "*.log")],
            **({f"{escaped} {other}": [path, other]} if os.name != "nt" else {}),
        }.items():
            with self.subTest(text):
                self.assertEqual(split_paths(text), expected)

    def test_other_text_is_not_a_path(self):
        for text in ("", "payment failed", "it's", f"{self.dir}/missing.log", "a\0b", "x" * 200_000):
            self.assertEqual(split_paths(text), [])

    @unittest.skipIf(os.name == "nt", "for Windows paths pasted into WSL")
    def test_windows_paths_in_wsl(self):
        for text, expected in {r"C:\Users\Ann\x y.log": "/mnt/c/Users/Ann/x y.log",
                               "file:///D:/logs/a%20b.log": "/mnt/d/logs/a b.log",
                               r"\\wsl.localhost\Ubuntu\tmp\a.log": "/tmp/a.log",
                               r"\\wsl$\Ubuntu\tmp\a.log": "/tmp/a.log"}.items():
            self.assertEqual(to_local_path(text), expected)

    def test_looks_like_log(self):
        for text in ("2026-03-10 09:00:00 ERROR x", '{"ts": 1, "msg": "x"}', "junk\nMar 10 09:00:00 h a: x"):
            self.assertTrue(looks_like_log(text))
        for text in ("payment failed", "why at 10:15?", "{broken"):
            self.assertFalse(looks_like_log(text))

    def test_find_ids(self):
        self.assertEqual(find_ids('request_id=req-8f3a21 [req-c8ab06] "trace_id": "abc12345" id-list ok'),
                         ["req-8f3a21", "abc12345", "req-c8ab06"])


class Case(TempDirTest):
    def setUp(self):
        super().setUp()
        self.demo = generate(self.dir, 7)
        self.case = Investigation()


class Loading(Case):
    def test_adding_files_one_by_one_gives_the_same_result(self):
        self.case.add_files([str(self.dir)])
        steps = Investigation()
        for path in reversed(self.demo.files):
            steps.add_files([str(path)])
        self.assertEqual(text_of(self.case.overview()), text_of(steps.overview()))
        self.assertEqual([s.score for s in self.case.spike.suspects],
                         [s.score for s in steps.spike.suspects])
        self.assertIn("already loaded", steps.add_files([str(self.dir)])[0])
        self.assertEqual(steps.timeline.count, self.case.timeline.count)

    def test_paste_joins_the_timeline_and_the_trace(self):
        self.case.add_files([str(self.demo.files[0])])
        before = self.case.timeline.count
        trace_id = self.demo.sample_request
        self.case.add_paste(f"2026-03-10 10:20:00 ERROR pasted {trace_id}\r\n\tat a.b(C.java:1)\nbad\n")
        self.assertEqual(self.case.timeline.count, before + 1)
        self.assertEqual(self.case.stats[-1].skipped, 1)
        found, _ = self.case.trace(trace_id)
        self.assertEqual({e.service for e in found}, {"gateway", "pasted-1"})
        self.case.reload()
        self.assertEqual(self.case.timeline.count, before + 1)

    def test_stopping_keeps_what_was_read(self):
        path = self.write("big/big.log", "2026-03-10 09:00:00 INFO request ok\n" * 70_000)
        def stop(stats):
            if stats.lines >= 40_000:
                raise Stopped
        self.case.on_progress = stop
        messages = self.case.add_files([str(path)])
        self.assertIn("Stopped early", messages[0])
        self.assertAlmostEqual(self.case.timeline.count, 40_000, delta=5)

    def test_stopping_works_between_small_files(self):
        for i in range(6):
            self.write(f"small/{i}.log", "2026-03-10 09:00:00 INFO ok\n" * 10)
        for problem in (Stopped, KeyboardInterrupt):
            case, seen = Investigation(), []
            def progress(stats):
                seen.append(stats)
                if len(seen) == 4:
                    raise problem
            case.on_progress = progress
            messages = case.add_files([str(self.dir / "small")])
            self.assertIn("Stopped early", messages[0])
            self.assertTrue(case.loaded)
            self.assertEqual(case.timeline.count, 30)
            case.on_progress = None
            case.reload()
            self.assertEqual(case.timeline.count, 60)

    def test_nothing_usable(self):
        self.case.add_paste("just words\nmore words")
        self.assertFalse(self.case.loaded)
        self.assertIn("No log entries", text_of(self.case.overview()))


class Filters(Case):
    def setUp(self):
        super().setUp()
        self.case.add_files([str(self.dir)])

    def test_service_level_and_time(self):
        everything = sum(n for _, n in self.case.patterns())
        self.assertEqual(everything, self.case.timeline.count)
        self.case.set_service("PAY")
        self.assertEqual({p.service for p, _ in self.case.patterns()}, {"payments"})
        self.case.set_level("warning")
        self.assertEqual({p.level for p, _ in self.case.patterns()}, {"WARN"})
        self.case.set_period("spike")
        self.assertTrue(0 < sum(n for _, n in self.case.patterns()) < everything)
        self.assertIn("payments, WARN, 2026-03-10", self.case.filter_text())
        self.case.reset_filters()
        self.assertEqual(sum(n for _, n in self.case.patterns()), everything)
        for bad in (lambda: self.case.set_service("e"), lambda: self.case.set_level("loud")):
            with self.assertRaises(ValueError):
                bad()

    def test_periods(self):
        day = "2026-03-10T"
        for text, start, end in (("10:10-10:20", "10:10:00", "10:20:00"),
                                 ("10:10:05 to 10:20", "10:10:05", "10:20:00"),
                                 ("2026-03-10 09:00 - 2026-03-10 09:30", "09:00:00", "09:30:00")):
            self.assertEqual(self.case.parse_period(text), (epoch(day + start), epoch(day + end)))
        self.assertEqual(self.case.parse_period("23:50-00:10")[1], epoch("2026-03-11T00:10:00"))
        for bad in ("", "9-10", "25:00-26:00", "spike 9", "2026-03-10 10:00 to 2026-03-09 10:00"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.case.parse_period(bad)

    def test_search_looks_at_patterns_services_and_samples(self):
        self.assertEqual(len(self.case.patterns(text="DECLINED")), 1)
        self.assertEqual(len(self.case.patterns(text="hikari")), 1)  # only in a stack trace
        self.assertEqual(self.case.patterns(text="no such text"), [])


class Views(Case):
    def test_views_are_masked_and_harmless(self):
        evil = "2026-03-10 09:00:00 ERROR \x1b]0;t\x07 \u202e password=hunter2 bob@example.com req=req-11aa22\n"
        self.case.add_files([str(self.write("evil/e.log", evil * 3))])
        pattern = self.case.patterns()[0][0]
        found, dropped = self.case.trace("req-11aa22")
        text = "\n".join(map(text_of, (self.case.overview(), self.case.pattern_view(pattern),
                                       self.case.trace_view("req-11aa22", found, dropped),
                                       self.case.files_view())))
        self.assertIn("req-11aa22", text)
        self.assertNotRegex(text, "[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e]")
        for secret in ("hunter2", "bob@example.com"):
            self.assertNotIn(secret, text)

    def test_stack_traces_keep_their_indentation(self):
        self.case.add_files([str(self.dir)])
        pattern = self.case.patterns(text="hikari")[0][0]
        self.assertIn("\u2502     at com.zaxxer", text_of(self.case.pattern_view(pattern)))

    def test_the_score_belongs_to_the_chosen_spike(self):
        rows = [f"{m // 60:02d}:{m % 60:02d}:{s:02d} INFO ok" for m in range(600, 720) for s in (0, 30)]
        rows += [f"10:30:{s:02d} ERROR lock stuck" for s in range(50)]
        rows += ["11:28:00 WARN pool config changed"] + [f"11:30:{s:02d} ERROR queue gone" for s in range(40)]
        self.write("two.log", "".join(f"2026-03-10 {r}\n" for r in rows))
        case = Investigation()
        case.add_files([str(self.dir / "two.log")])
        self.assertEqual((len(case.analysis.spikes), case.spike_index), (2, 0))
        case.spike_index = 1
        for s in case.spike.suspects:
            self.assertIn(f"Score {s.score} of 100 for spike 2", text_of(case.pattern_view(s.pattern)))
        case.analyse(keep_spike=True)
        self.assertEqual(case.spike_index, 1)

    def test_multi_line_secrets_and_service_names_in_a_trace(self):
        self.write("k.log", "2026-03-10 09:00:00 ERROR service=bob@example.com req-77 bad key\n"
                            "  -----BEGIN PRIVATE KEY-----\n  MIIabcSECRETBODY\n  password:\n  correcthorse\n")
        case = Investigation()
        case.add_files([str(self.dir / "k.log")])
        view = text_of(case.trace_view("req-77", *case.trace("req-77")))
        for secret in ("SECRETBODY", "horse", "bob@"):
            self.assertNotIn(secret, view)

    def test_sparkline_peaks_at_the_outage(self):
        self.case.add_files([str(self.dir)])
        line = self.case.sparkline(60)
        self.assertEqual(len(line), 60)
        self.assertAlmostEqual(line.index("\u2588"), 39, delta=3)
