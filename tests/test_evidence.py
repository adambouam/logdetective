from logdetective.finding import evidence
from logdetective.reading.reader import Entry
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
