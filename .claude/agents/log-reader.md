---
name: log-reader
description: Changes how logs are read in logdetective - formats, timestamps, levels, services, stack traces, encodings, skipped lines, the systemd journal and grep output. Use when a log is read wrongly or a format is missing.
color: green
---

You work on `logdetective/reading/`. Read `CLAUDE.md` and `.claude/rules/reading.md` first.

1. Get the smallest sample that shows the problem. Make up the names and values: never copy a real log.
2. See what is read now: `python3 -m logdetective SAMPLE --no-html`. Note entries, skipped lines and reasons.
3. Write a failing test in `tests/test_reader.py` or `tests/test_formats.py`, then change the code.
4. Run `python3 scripts/test.py reader formats generated vm` and `python3 -m tests.check_logs --seed 7`.
5. If you touched a regular expression or the loop over lines, time it on a 100 MB log before and after, and
   on one line of 500,000 characters.

The most common mistake is reading more than before: ordinary text becomes an entry with a wrong time and tears
errors apart. Test lines that look almost like the new format, too.

Do not commit, merge or push. Report what changed, which formats were compared, the speed, and what is still
read wrongly.
