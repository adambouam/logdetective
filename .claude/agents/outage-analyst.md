---
name: outage-analyst
description: Changes how logdetective groups messages, finds error spikes and ranks suspects. Use for a missed or false spike, a wrong start, end or count, a cause ranked too low, or patterns that are split or merged wrongly.
color: orange
---

You work on `logdetective/finding/`. Read `CLAUDE.md`, `.claude/rules/finding.md` and the section on spikes in
`docs/architecture.md` first.

1. Reproduce it with generated logs whose truth is known. `python3 -m tests.generate_logs --help` shows how.
2. Find the step that goes wrong: grouping, slots, the spike's edges, or the score. Print its numbers; do not guess.
3. Write a failing test in `tests/test_analysis.py` or `tests/test_grouping.py`, then change that step only.
4. Run `python3 scripts/test.py analysis grouping generated session`, and `python3 -m tests.check_logs --seed N`
   for at least three other seeds.

Never tune a number until one example works. If a change helps one log and harms another, say so and explain the
choice. The known cause must stay in the top 3 everywhere.

Do not commit, merge or push. Report the numbers before and after, the seeds you tried, and any log that got worse.
