from types import SimpleNamespace

from logdetective.finding import evidence
from logdetective.output.for_ai import _clock, second_read_note
from logdetective.reading.reader import Entry, FileStats
from tests.helpers import TempDirTest


def entry(ts: float, message: str) -> Entry:
    return Entry(ts, "INFO", "app", message, message, "a.log", int(ts))


class Distinct(TempDirTest):
    def test_memory_stays_bounded_and_the_latest_win(self):
        kinds = evidence._Distinct(latest=True)
        for i in range(10 * evidence.DISTINCT):
            kinds.add(f"kind {i}", entry(i, f"kind {i}"))
            self.assertLessEqual(len(kinds.kinds), 2 * evidence.DISTINCT)
        chosen = kinds.result(3)
        self.assertEqual([s.entry.message for s in chosen], [f"kind {10 * evidence.DISTINCT - n}" for n in (3, 2, 1)])

    def test_repeats_are_counted_in_any_order(self):
        kinds = evidence._Distinct(latest=False)
        for ts in (50, 10, 30):  # files arrive one after the other, not in time order
            kinds.add("same", entry(ts, f"same at {ts}"))
        (seen,) = kinds.result(5)
        self.assertEqual((seen.count, seen.first, seen.last, seen.entry.message), (3, 10, 50, "same at 10"))

    def test_a_line_forgotten_and_seen_again_says_its_count_is_a_lower_bound(self):
        kinds = evidence._Distinct(latest=True)
        kinds.add("same", entry(0, "same"))
        for i in range(1, 2 * evidence.DISTINCT + 2):  # newer lines push the old one out
            kinds.add(f"kind {i}", entry(i, f"kind {i}"))
        self.assertNotIn("same", kinds.kinds)
        kinds.add("same", entry(10_000, "same"))
        self.assertTrue(kinds.kinds["same"].partial)


class Collector(TempDirTest):
    def spike(self, services):
        return SimpleNamespace(onset=6000.0, end=6060.0, services=[(s, 6000.0, 1) for s in services],
                               top_errors=[], suspects=[])

    def test_counts_per_service_stay_bounded_and_lines_are_kept_short(self):
        spike = self.spike(["api"])
        entries = [Entry(6000 + i % 50, "ERROR", f"svc{i}", "x" * 16_000, "x" * 16_000, "a.log", i)
                   for i in range(5000)]
        (found,) = evidence.gather(iter(entries), [spike], 900)
        self.assertLessEqual(max(len(c) for c in found.minutes.values()), 3 + evidence.SERVICE_COLUMNS)
        for seen in found.during:
            self.assertLessEqual(len(seen.entry.message) + len(seen.entry.raw), 2 * evidence.MESSAGE_CHARS + 10)

    def test_a_short_spike_still_counts_the_minutes_after_it(self):
        spike = self.spike([])
        entries = [Entry(6000 + 60 * m, "INFO", "app", "ok", "ok", "a.log", m) for m in range(-12, 8)]
        (found,) = evidence.gather(iter(entries), [spike], 900)
        self.assertEqual((min(found.minutes), max(found.minutes)), (90, 106))


class Wording(TempDirTest):
    def test_the_date_shows_when_it_is_another_day(self):
        day = 86400 * 20000 + 3600 * 23
        self.assertEqual(_clock(day + 60, day), "23:01:00")
        self.assertEqual(_clock(day + 7200, day), "2024-10-05 01:00:00")

    def test_what_the_second_reading_missed_is_named(self):
        first = [FileStats("a.log"), FileStats("b.log")]
        second = [FileStats("a.log"), FileStats("b.log")]
        second[1].failed = True
        self.assertIn("b.log could not be read again", second_read_note(first, second))
        self.assertEqual(second_read_note(first, first), "")
