import random
import tempfile
import unittest
from pathlib import Path

from logdetective.finding.analysis import analyse
from logdetective.demo import generate, rank_of_cause
from logdetective.reading.reader import Entry, LogReader
from logdetective.finding.timeline import Timeline
from logdetective.finding.trace import find_trace
from tests.helpers import TempDirTest

T0 = 1_773_133_200.0
WORDS = "alpha bravo carbon delta ember falcon garnet harbor indigo jasper".split()


def build(events, seed=1, minutes=90):
    """events: (minute, service, level, message). Adds normal traffic and random errors."""
    rng = random.Random(seed)
    timeline = Timeline()
    rows = [(rng.uniform(0, minutes), s, "INFO", f"handled request {rng.randrange(9999)} ok")
            for s in ("web", "db", "auth") for _ in range(minutes * 20)]
    rows += [(rng.uniform(0, minutes), "web", "ERROR", f"bad input in field {rng.randrange(99)}")
             for _ in range(minutes // 2)]
    for minute, service, level, message in sorted(rows + list(events)):
        timeline.add(Entry(T0 + minute * 60, level, service, message, message, "x.log", 1))
    return timeline


def burst(start, length, per_minute, service, level, message):
    return [(start + i / per_minute, service, level, message.format(i))
            for i in range(int(length * per_minute))]


class DemoRanking(unittest.TestCase):
    def test_known_cause_is_in_the_top_three_seeds_1_to_4(self):
        self.check_seeds(1, 2, 3, 4)

    def test_known_cause_is_in_the_top_three_seeds_5_to_8(self):
        self.check_seeds(5, 6, 7, 8)

    def test_known_cause_is_in_the_top_three_seeds_9_to_12(self):
        self.check_seeds(9, 10, 11, 12)

    def check_seeds(self, *seeds):
        for seed in seeds:
            with self.subTest(seed=seed), tempfile.TemporaryDirectory() as folder:
                demo = generate(Path(folder), seed)
                reader, timeline = LogReader(), Timeline()
                for entry in reader.read(demo.files):
                    timeline.add(entry)
                analysis = analyse(timeline)
                self.assertEqual(len(analysis.spikes), 1)
                spike = analysis.spikes[0]
                self.assertIn(rank_of_cause(analysis.spikes), (1, 2, 3))
                self.assertGreater(spike.onset, demo.cause_time.timestamp())
                self.assertLess(spike.onset, demo.cause_time.timestamp() + 240)
                self.assertAlmostEqual(spike.end, demo.outage_end.timestamp(), delta=90)
                self.assertEqual(spike.services[0][0], "payments")
                self.assertEqual([s.skipped for s in reader.stats], [4, 4, 4])


class OtherCauses(TempDirTest):
    """The ranking must not depend on the demo's story."""

    def check(self, cause, events, seed):
        decoys = [(58, "auth", "INFO", "daily summary mail queued"),
                  (55.5, "web", "WARN", "slow image upload seen")]
        spikes = analyse(build([cause, *events, *decoys], seed)).spikes
        self.assertEqual(len(spikes), 1)
        top = [s.pattern.template for s in spikes[0].suspects[:3]]
        self.assertIn(cause[3], top)

    def test_causes(self):
        scenarios = {
            "deploy": ((57, "web", "INFO", "deployed release banana to production"),
                       burst(59, 12, 40, "web", "ERROR", "template render crashed on page {}")),
            "disk": ((58.5, "db", "ERROR", "write failed: no space left on device"),
                     burst(60, 10, 30, "db", "ERROR", "write failed for segment {}")
                     + burst(60.2, 10, 30, "web", "ERROR", "query {} rejected by db")),
            "certificate": ((59, "auth", "WARN", "signing certificate expired"),
                            burst(60, 15, 30, "web", "ERROR", "login {} rejected: bad certificate")),
        }
        for name, (cause, events) in scenarios.items():
            for seed in (1, 2, 3):
                with self.subTest(name, seed=seed):
                    self.check(cause, events, seed)


class Spikes(TempDirTest):
    def test_calm_logs_have_no_spike(self):
        for seed in range(6):
            self.assertEqual(analyse(build([], seed)).spikes, [])

    def test_more_traffic_with_the_same_error_share_is_no_spike(self):
        rows = burst(40, 10, 400, "web", "INFO", "handled request {} ok")
        rows += burst(40, 10, 8, "web", "ERROR", "bad input in field {}")
        base = burst(0, 90, 2, "web", "ERROR", "bad input in field {}")
        base += burst(0, 90, 40, "web", "INFO", "handled request {} ok")
        self.assertEqual(analyse(build(rows + base)).spikes, [])

    def test_two_outages_are_separate(self):
        events = (burst(30, 5, 40, "db", "ERROR", "lock {} stuck")
                  + burst(60, 5, 40, "auth", "ERROR", "token service {} gone"))
        spikes = analyse(build(events)).spikes
        self.assertEqual([s.services[0][0] for s in spikes], ["db", "auth"])

    def test_outage_covering_most_of_the_log(self):
        spikes = analyse(build(burst(30, 60, 60, "db", "ERROR", "lock {} stuck"))).spikes
        self.assertEqual(len(spikes), 1)
        self.assertAlmostEqual(spikes[0].onset, T0 + 1800, delta=60)

    def test_one_wrong_clock_does_not_hide_the_spike(self):
        events = burst(60, 5, 40, "db", "ERROR", "lock {} stuck") + [(-9e6, "db", "INFO", "boot")]
        analysis = analyse(build(events))
        self.assertEqual(len(analysis.spikes), 1)
        self.assertEqual(analysis.outside, 1)

    def test_empty_and_tiny_logs(self):
        self.assertIsNone(analyse(Timeline()))
        timeline = Timeline()
        timeline.add(Entry(T0, "ERROR", "a", "x", "x", "f", 1))
        self.assertEqual(analyse(timeline).spikes, [])

    def test_lookback_limits_the_suspects(self):
        events = burst(60, 5, 40, "db", "ERROR", "lock {} stuck") + [(40, "db", "INFO", "config changed")]
        def templates(minutes):
            return [s.pattern.template for s in analyse(build(events), minutes * 60).spikes[0].suspects]
        self.assertNotIn("config changed", templates(10))
        self.assertIn("config changed", templates(30))


class LongLogs(unittest.TestCase):
    """An outage must be found however much other time the logs cover."""

    def build(self, days, old_file_days=0, interval=60):
        timeline, start = Timeline(), T0 - days * 86400
        def add(ts, level, message):
            timeline.add(Entry(ts, level, "db", message, message, "x.log", 1))
        for i in range(int(days * 86400 / interval)):
            add(start + i * interval, "INFO", "handled request")
            if i % 5 == 0:
                add(start + i * interval + 1, "ERROR", "lock timeout")
        for i in range(60 if old_file_days else 0):
            add(start - old_file_days * 86400 + i * 60, "INFO", "handled request")
        self.onset = T0 - 0.3 * days * 86400 + 7
        add(self.onset - 30, "INFO", "configuration reloaded")
        for i in range(600):
            add(self.onset + i * 2, "ERROR", "lock timeout")
        return analyse(timeline)

    def check(self, analysis, tolerance):
        self.assertEqual(len(analysis.spikes), 1)
        spike = analysis.spikes[0]
        self.assertAlmostEqual(spike.onset, self.onset, delta=tolerance)
        self.assertAlmostEqual(spike.end, self.onset + 1200, delta=max(60, tolerance))
        top = spike.suspects[0]
        self.assertEqual(top.template, "configuration reloaded")
        self.assertNotIn("after", top.reasons[0])

    def test_a_second_wave_belongs_to_the_spike(self):
        timeline = Timeline()
        def add(ts, level, message):
            timeline.add(Entry(ts, level, "db", message, message, "x.log", 1))
        for i in range(1440):
            add(T0 + i * 60, "INFO", "handled request")
        waves = [(43207, 600), (43207 + 1200, 90)]  # the second one is much smaller, after a pause
        for begin, count in waves:
            for i in range(count):
                add(T0 + begin + i, "ERROR", "lock timeout")
        spike, = analyse(timeline).spikes
        self.assertAlmostEqual(spike.onset, T0 + 43207, delta=10)
        self.assertAlmostEqual(spike.end, T0 + 43207 + 1290, delta=10)
        self.assertEqual(spike.errors, 690)

    def test_short_outage_in_long_logs(self):
        for days in (1, 3, 11, 30):
            with self.subTest(days=days):
                self.check(self.build(days), 60 if days < 5 else 300)

    def test_an_old_file_does_not_hide_the_outage(self):
        for gap in (1, 5, 20):
            with self.subTest(gap=gap):
                analysis = self.build(0.1, old_file_days=gap)
                self.check(analysis, 30)
                self.assertEqual([n for n in analysis.notes if "Too little" in n], [])

    def test_calm_long_logs_have_no_spike(self):
        rng = random.Random(4)
        for days in (4, 20):
            timeline = Timeline()
            for _ in range(days * 800):
                bad = rng.random() < 0.1
                timeline.add(Entry(T0 + rng.uniform(0, days * 86400), "ERROR" if bad else "INFO",
                                   "a", "bad input" if bad else "ok", "x", "f", 1))
            self.assertEqual(analyse(timeline).spikes, [])


class Reasons(unittest.TestCase):
    def suspects(self, *events):
        return {s.template: s for s in analyse(build(events)).spikes[0].suspects}

    def test_new_wording_of_a_known_message_is_a_suspect(self):
        found = self.suspects((10, "db", "INFO", "deployed payments version blue to all production hosts"),
                              (59, "db", "INFO", "deployed gateway version green to all production hosts"),
                              *burst(60, 5, 40, "web", "ERROR", "upstream {} gone"))
        self.assertIn("deployed gateway version green to all production hosts", found)
        lost = self.suspects(*burst(5, 40, 0.1, "db", "ERROR", "connection to redis lost by worker {}"),
                             *burst(60, 5, 40, "db", "ERROR", "connection to postgres lost by worker {}"))
        self.assertIn("connection to postgres lost by worker <N>", lost)

    def test_a_word_that_always_varies_is_no_suspect(self):
        names = [(i * 1.4, "db", "INFO", f"user {a}{b} signed in from the office network today")
                 for i, (a, b) in enumerate((a, b) for a in WORDS[:8] for b in WORDS[:8])]
        found = self.suspects(*names, *burst(60, 5, 40, "web", "ERROR", "upstream {} gone"))
        self.assertEqual([t for t in found if "signed in" in t], [])

    def test_our_placeholders_are_not_shared_words(self):
        found = self.suspects((59, "auth", "INFO", "digest sent to bob@example.com"),
                              *burst(60, 5, 40, "web", "ERROR", "rejected amy@example.com attempt {}"))
        reasons = "; ".join(found["digest sent to <EMAIL>"].reasons)
        self.assertNotIn("email", reasons)

    def test_a_change_in_the_same_second_is_not_called_an_error(self):
        found = self.suspects((60, "web", "INFO", "configuration reloaded"),
                              *burst(60, 5, 40, "web", "ERROR", "upstream {} gone"))
        self.assertIn("same moment", found["configuration reloaded"].reasons[0])


class Trace(TempDirTest):
    def test_one_request_across_formats_and_zones(self):
        demo = generate(self.dir, 3)
        found, dropped = find_trace(LogReader().read(demo.files), demo.sample_request)
        self.assertEqual([e.service for e in found],
                         ["orders", "payments", "payments", "orders", "gateway"])
        self.assertEqual([e.ts for e in found], sorted(e.ts for e in found))
        self.assertLess(found[-1].ts - found[0].ts, 5)
        self.assertEqual(dropped, 0)

    def test_only_whole_ids_match(self):
        lines = "".join(f"2026-03-10 09:00:0{i} INFO {m}\n" for i, m in enumerate(
            ["[req-1] a", "[req-12] b", "id=req-1", "xreq-1 c"]))
        found, _ = find_trace(LogReader().read([self.write("a.log", lines)]), "req-1")
        self.assertEqual([e.line for e in found], [1, 3])


class Order(TempDirTest):
    def test_file_order_does_not_change_the_result(self):
        demo = generate(self.dir, 5)
        outcomes = []
        for files in (demo.files, demo.files[::-1]):
            timeline = Timeline()
            for entry in LogReader().read(files):
                timeline.add(entry)
            spike = analyse(timeline).spikes[0]
            outcomes.append([(s.pattern.service, s.pattern.template, s.score) for s in spike.suspects])
        self.assertEqual(*outcomes)
