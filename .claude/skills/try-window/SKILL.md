---
name: try-window
description: Use logdetective's real interactive window in a hidden terminal and read the screen. Use after changing anything in logdetective/window, or to see what the user sees.
---

# Try the real window

```sh
scripts/try_window.sh 100x30 LOG... -- KEY...
```

A key is a name such as `Enter`, `Escape`, `Tab`, `Up`, `PageUp` or `C-c`, or text to type. `screen` prints the
screen at that moment, and `sleep:2` waits. The last screen is always printed.

```sh
python3 -m tests.generate_logs --suite /tmp/ld-logs        # logs to try it with, if there are none
scripts/try_window.sh 100x30 /tmp/ld-logs/structured/jboss.log -- /files Enter screen Escape
scripts/try_window.sh 80x24 -- '!ls -l' Enter              # without logs
```

- `COLORS=1` in front keeps the color codes, to check which style a row has.
- `LOGDETECTIVE=logdetective` in front tries the installed copy instead of the project.

Check at 100x30, 80x24 and 40x12: the input box is at the bottom, nothing is cut off without a sign, the bottom line
names keys that work now, and only one thing is marked.

It uses a tmux server of its own and ends only that one. Never close other logdetective windows: they are the owner's.
Text cannot show whether colors look good. Ask the owner to look, and give the command to start it.
