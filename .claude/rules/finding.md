---
paths:
  - "logdetective/finding/**"
  - "logdetective/demo.py"
---

# Finding spikes and suspects

- The cause must stay in the top 3 for every demo seed and every generated log. Do not tune a score to one
  example: run `DemoRanking`, `OtherCauses` and `GeneratedLogs`, then other seeds with
  `python3 -m tests.check_logs --seed N`.
- Memory is bounded by `MAX_BUCKETS`, `MAX_CELLS` and the number of patterns and wordings. Keep it so.
- `WIDTHS`: each width divides the next, or counts cannot be merged exactly.
- Slots are for searching. Whatever is shown to the user comes from the finest counts, or from exact times.
- Compare rates, not only counts: more traffic brings more errors without an outage.
- Every point of a score has a reason the user can read. Change the table in `README.md` with it.
- Think of logs of 10 seconds, one hour, one day and one month, with gaps, and with errors all the time.
