"""One known outage in every log format, in damaged files, and in text that is hardly a log.

The program must find the outage and rank its cause in the first 3 suspects, count correctly, keep
secrets hidden, and never crash or change a log. KNOWN_LIMITS in check_logs.py lists the few things
it does not always get right. The logs are the same in every run; set LOGDETECTIVE_SEED to try others,
which may turn up new rare misses.
"""

import os
import tempfile
import unittest
from pathlib import Path

from tests.check_logs import check_all
from tests.generate_logs import write_suite

SEED = int(os.environ.get("LOGDETECTIVE_SEED", 1))


class GeneratedLogs(unittest.TestCase):
    def check_group(self, group):
        with tempfile.TemporaryDirectory() as folder:
            results = check_all(Path(folder), write_suite(folder, SEED, [group]))
        self.assertGreater(len(results), 10)
        for result in results:
            with self.subTest(result.name, seed=SEED):
                self.assertEqual(result.new_problems, [], result.note)

    def test_every_format(self):
        self.check_group("structured")

    def test_damaged_files(self):
        self.check_group("bad")

    def test_text_that_is_hardly_a_log(self):
        self.check_group("unstructured")


if __name__ == "__main__":
    unittest.main()
