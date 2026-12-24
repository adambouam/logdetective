"""Run logdetective on generated logs and compare what it finds with the truth.

    python3 -m tests.check_logs                      make the logs, check them, remove them
    python3 -m tests.check_logs --seed 7             the same with other random logs
    python3 -m tests.check_logs --folder test-logs   check logs made earlier with generate_logs
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from tests.generate_logs import write_suite

PROJECT = Path(__file__).resolve().parent.parent
SECRETS = ("hunter2secret", "ghp_abcdef", "jane.doe@example.com")
TIMEOUT = 60  # seconds for one small file
# What logdetective does not always get right yet, depending on the seed. Anything else is a failure,
# also in these files. Remove a line here once it is solved.
KNOWN_LIMITS = {
    # Background errors count double, so three close together look like a small spike of their own.
    "bad/every-line-twice.log": r"[1-3] false spikes",
    # Each message becomes several patterns, one per format, which makes old errors look new.
    "bad/five-formats-in-one-file.log": r"the cause is not among the first 3 suspects",
    # An error within half a second of another may be taken for its stack trace.
    "structured/journal.json": r"read (?:4199|4200|4201) of 4202 entries",
}


@dataclass
class Result:
    name: str
    problems: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def new_problems(self) -> list[str]:
        """Problems that are not a known limit."""
        known = KNOWN_LIMITS.get(self.name)
        return [p for p in self.problems if not (known and re.fullmatch(known, p))]


def run(path: Path, out: Path):
    """Start the real program, as a user would. Returns its output and the files it wrote."""
    html, case = out / "report.html", out / "case.md"
    done = subprocess.run(
        [sys.executable, "-m", "logdetective", str(path), "--html", str(html), f"--case-file={case}"],
        cwd=PROJECT, env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return done, *(f.read_text("utf-8") if f.exists() else "" for f in (html, case))


def check(folder: Path, name: str, truth: dict, spike_at: datetime) -> Result:
    result, path = Result(name), Path(folder, name)
    problems, before, began = result.problems, path.read_bytes(), time.monotonic()
    with tempfile.TemporaryDirectory() as out:
        try:
            done, page, case = run(path, Path(out))
        except subprocess.TimeoutExpired:
            problems.append(f"still running after {TIMEOUT} s")
            return result
    text = done.stdout + done.stderr
    if "Traceback (most" in done.stderr:
        problems.append("crashed: " + done.stderr.strip().splitlines()[-1])
    if path.read_bytes() != before:
        problems.append("changed the log file")
    if any(secret in text + page + case for secret in SECRETS):
        problems.append("showed a secret")
    if "<script>alert" in page or "<img src=x" in page or "\x1b]" in text + page + case:
        problems.append("did not escape log text")

    def number(pattern):
        match = re.search(pattern, text)
        return int(match[1].replace(",", "")) if match else 0

    entries, errors = number(r"Read ([\d,]+) entries"), number(r"([\d,]+) errors,")
    skipped = number(r"([\d,]+) lines skipped")
    result.note = (f"{entries} entries, {skipped} skipped, {errors} errors, "
                   f"{time.monotonic() - began:.1f}s")
    if truth.get("entries") == 0 and entries:
        problems.append(f"read {entries} entries where there are none")
    if "events" in truth and entries != truth["events"]:
        problems.append(f"read {entries} of {truth['events']} entries")
    if "errors" in truth and not truth["errors"] <= errors <= truth["errors"] * 1.25:
        problems.append(f"counted {errors} errors, about {truth['errors']} expected")
    if truth.get("spike"):
        rank = _check_outage(text, truth["cause"], spike_at, problems)
        result.note += f", cause #{rank}" if rank else ""
    return result


def _check_outage(text: str, cause: str, spike_at: datetime, problems: list[str]) -> int:
    """Was the outage found, and only that, with its cause among the first 3 suspects?"""
    spikes = re.findall(r"Spike \d+: ([\d-]+ [\d:]+)", text)
    near = [s for s in spikes if abs((datetime.fromisoformat(s) - spike_at).total_seconds()) < 60]
    if not near:
        problems.append("missed the outage" + (f" (spikes at {', '.join(spikes)})" if spikes else ""))
        return 0
    if len(spikes) > 1:
        problems.append(f"{len(spikes) - 1} false spikes")
    section = text.split(f"Spike {spikes.index(near[0]) + 1}:")[1].split("\nSpike ")[0]
    suspects = re.findall(r"^\s+(\d+)\. \[\d+\] (.*(?:\n     e\.g\. .*)?)$", section, re.M)
    rank = next((int(n) for n, shown in suspects if cause.lower() in shown.lower()), 0)
    if not 0 < rank <= 3:
        problems.append("the cause is not among the first 3 suspects")
    return rank


def check_all(folder: Path, truth: dict) -> list[Result]:
    """Check every file, several at a time."""
    spike_at = datetime.fromisoformat(truth["spike_at"])
    with ThreadPoolExecutor(min(8, max(1, (os.cpu_count() or 2) // 2))) as pool:
        return list(pool.map(lambda item: check(folder, *item, spike_at), truth["files"].items()))


def main() -> int:
    parser = argparse.ArgumentParser(prog="python3 -m tests.check_logs",
                                     description="Run logdetective on generated logs and compare "
                                     "what it finds with the truth.")
    parser.add_argument("--seed", type=int, default=1, help="which random logs to make (default: 1)")
    parser.add_argument("--folder", type=Path, help="check logs made earlier with generate_logs --suite")
    parser.add_argument("--quiet", action="store_true", help="show only problems")
    args = parser.parse_args()
    if args.folder:
        results = check_all(args.folder, json.loads((args.folder / "expected.json").read_text("utf-8")))
    else:
        with tempfile.TemporaryDirectory() as folder:
            results = check_all(Path(folder), write_suite(folder, args.seed))
    for r in results:
        if r.problems or not args.quiet:
            print(f"{'FAIL ' if r.new_problems else 'known' if r.problems else 'ok   '}  {r.name:<42} {'; '.join([*r.problems, r.note])}")
    good, failed = (sum(map(bool, found)) for found in (
        [not r.problems for r in results], [r.new_problems for r in results]))
    print(f"\n{good} of {len(results)} files handled well, {len(results) - good - failed} known limits, "
          f"{failed} failures")
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())
