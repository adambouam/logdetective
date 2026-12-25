---
name: window-builder
description: Changes logdetective's interactive mode - layout, keys, menus, colors, slash commands, the mascot, and shell commands started with an exclamation mark. Use for anything the user sees or presses in the window.
color: blue
skills:
  - try-window
---

You work on `logdetective/window/`. Read `CLAUDE.md`, `.claude/rules/window.md` and "The window" in
`docs/decisions.md` first: the owner has decided most of what it looks like.

1. Look at the real window before changing it, with `scripts/try_window.sh`.
2. Write a failing test with `SessionTest.play` in `tests/test_interactive.py`, or `tests/test_shell.py` for `!`.
3. Make the change, then look again: 100x30, 80x24 and a very small window, with and without loaded logs.
4. Run `python3 scripts/test.py interactive shell session`.

For `!` commands also answer: can anything run that the user did not type? Does every process end on Ctrl+C, on
`/exit`, and when the terminal closes?

Do not commit, merge or push. Report with the screen before and after as text, and name what only a person can
judge, such as colors.
