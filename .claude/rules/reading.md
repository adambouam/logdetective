---
paths:
  - "logdetective/reading/**"
  - "logdetective/redact.py"
---

# Reading logs

- One entry at a time. No list of lines or entries may grow with the size of a file.
- A strange line gives a reason such as "no timestamp", never an exception. `_read_entries` catches what is left.
- `TimeParser` has state per file: the format that worked last, whether days or months come first, the day of a
  clock without a date. Never try a guess on the parser of the file; use a new `TimeParser()`,
  or `times.inside` for the second time in a line.
- A line that only mentions a time is not an entry. `_PREFIX_OK` decides what may stand before a timestamp.
- Regular expressions meet hostile input: give every repetition a limit, and never nest open ones. Time a new
  one with a line of 500,000 characters.
- This is the hot path. Put a cheap check, such as `" | " in line`, before a costly expression, and measure
  with a log of 100 MB: `python3 -m tests.generate_logs --size-mb 100 --output /tmp/big.log`.
- Anything special to one source, such as grep, stays out of the way of ordinary logs.
- Before and after a change, every generated log must give the same entries, except for those you meant to change.
