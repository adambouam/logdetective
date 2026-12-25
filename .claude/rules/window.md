---
paths:
  - "logdetective/window/**"
---

# The window

Read "The window" in `docs/decisions.md` first. The owner has decided most of what it looks like.

- Two threads: the main one draws, the worker runs commands. See `docs/architecture.md`. The worker never touches
  prompt_toolkit objects directly, and the main thread never waits for the worker.
- `sys.setswitchinterval` stays at 1 ms or more. Windows rounds less down to 0, and the threads block each other.
- Drawing must stay fast with 20,000 lines of history. `wrap()` runs again for all of them on every resize.
- The input box stays on its row in every state and window size, down to 30x10.
- Everything must also work without color, without Unicode (`ASCII` in `screen.py`), and without a mouse.
- Only what the user typed may run. Pastes, file names and log content are data; see `pasted()` and `quoted()`.
- Whatever starts a process must end it: on Ctrl+C, on leaving, and when the terminal is closed.
- Texts tell the user what they can do next, in a few plain words.
- Look at the result with `/try-window`, in a wide window and at 80x24, before saying it is done.
