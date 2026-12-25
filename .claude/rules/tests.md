---
paths:
  - "tests/**"
  - "scripts/**"
---

# Tests and tools

- `SessionTest.play(*keys, paths=...)` in `tests/test_interactive.py` drives the real window without a terminal.
  `self.screens[n]` is the screen after the n-th key; screen 0 is the start. A callable key gives no screen.
- Tests get a folder of their own and never touch the user's home, clipboard, settings or open sessions.
- Installer tests must never run Windows' `py` launcher: it may install a Python by itself.
- Tests run in parallel, also on slow machines. Measure speed with `time.process_time()`, which other programs do not
  disturb, and give everything that has to wait plenty of time.
- Skip a test on a system where it makes no sense, and say why in the skip message.
- Do not weaken a test to make it pass. If it expects behaviour the owner changed, say so in the commit.
- New log formats go into `FORMATS` in `tests/generate_logs.py`, so the known outage is tested in them.
- Large logs do not belong in the repository. `tests/generate_logs.py` can write them anywhere.
