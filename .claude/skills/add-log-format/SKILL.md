---
name: add-log-format
description: Teach logdetective a log format it does not read well. Use when lines are skipped, times, levels or services are wrong, or the user names a program whose logs should work.
argument-hint: "[program or sample file]"
---

# Add a log format

1. **Get a sample.** From the user, or from the program's documentation. Write five to ten lines of your own in that
   format, with invented names and addresses. Never commit lines from a real log.
2. **See what happens now:** `python3 -m logdetective SAMPLE --no-html`. Often it works already, or only the level
   or the service is missing.
3. **Add it to `FORMATS`** in `tests/generate_logs.py`. The known outage is then written in that format and must be
   found, with the right number of entries. See it fail.
4. **Teach the reader:** a timestamp in `reading/timestamps.py`, anything else in `reading/reader.py`. Prefer making an
   existing rule a little wider to adding a special case. Follow `.claude/rules/reading.md`.
5. **Test what must not change:** add lines that look almost the same to `tests/test_reader.py`.
6. **Check it:** `python3 scripts/test.py reader formats generated`, and `python3 -m tests.check_logs --seed 7`.
7. **Tell users:** the list under "What it reads" in `README.md`, and `CHANGELOG.md`.

If the format cannot be read safely, for example because its times are ambiguous, say so instead of guessing.
