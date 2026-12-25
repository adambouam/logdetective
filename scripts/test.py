"""Run the tests in parallel, each test class in a process of its own.

    python3 scripts/test.py                    everything
    python3 scripts/test.py shell Trace        only classes whose name contains one of these words
    python3 scripts/test.py --python PATH      with another Python, such as 3.11
"""

import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_classes() -> list[str]:
    def walk(suite):
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                yield from walk(item)
            else:
                yield item
    names = {}
    for test in walk(unittest.TestLoader().discover(str(ROOT / "tests"), top_level_dir=str(ROOT))):
        kind = type(test)
        # A module that cannot be imported is a test of its own, which fails and says why.
        names[test.id() if kind.__name__ == "_FailedTest" else f"{kind.__module__}.{kind.__qualname__}"] = None
    return list(names)


def run(name: str, python: str, timeout: int):
    began = time.monotonic()
    name = name.removeprefix("unittest.loader._FailedTest.")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        done = subprocess.run([python, "-m", "unittest", "-v", name], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        output, passed = done.stdout, done.returncode == 0
    except subprocess.TimeoutExpired as late:
        output, passed = (late.stdout or b"") + f"\nstopped after {timeout} seconds, in the last test above".encode(), False
    output = output.decode("utf-8", "replace")
    count = re.search(r"^Ran (\d+) tests?", output, re.M)
    skipped = re.search(r"skipped=(\d+)", output)
    return (name, passed, int(count[1]) if count else 0, int(skipped[1]) if skipped else 0,
            time.monotonic() - began, output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("words", nargs="*", help="run only classes whose full name contains one of these")
    parser.add_argument("--python", default=sys.executable, help="the Python to test with")
    # Some tests measure time, so an overloaded computer would make them fail.
    parser.add_argument("--jobs", type=int, default=max(2, min(8, os.cpu_count() or 2)))
    parser.add_argument("--timeout", type=int, default=900, help="seconds for one class")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True
    if hasattr(sys.stdout, "reconfigure"):  # a failure may show the window's lines and boxes
        sys.stdout.reconfigure(encoding="utf-8" if not sys.stdout.isatty() else None, errors="replace")
    names = [n for n in test_classes() if not args.words or any(w.lower() in n.lower() for w in args.words)]
    if not names:
        print("No test class has such a name.")
        return 2
    began, results = time.monotonic(), []
    with ThreadPoolExecutor(args.jobs) as pool:
        for job in as_completed([pool.submit(run, n, args.python, args.timeout) for n in names]):
            results.append(job.result())
            name, passed, count, _, seconds, output = results[-1]
            print(f"{'ok    ' if passed else 'FAILED'} {name}  {count} tests, {seconds:.0f}s", flush=True)
            if not passed:
                print("\n".join("    " + line for line in output.strip().splitlines()[-60:]), flush=True)
    failed = [r[0] for r in results if not r[1]]
    print(f"\n{sum(r[2] for r in results)} tests in {len(results)} classes, {sum(r[3] for r in results)} skipped, "
          f"{time.monotonic() - began:.0f}s: " + (f"{len(failed)} classes FAILED: {', '.join(failed)}" if failed else "all OK"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
