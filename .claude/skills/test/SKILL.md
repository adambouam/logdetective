---
name: test
description: Run logdetective's tests in parallel on Linux and Windows. Use after changing code, before committing, and when asked whether everything works.
argument-hint: "[words from test class names]"
---

# Test logdetective

While working, run only what belongs to the change. The words match parts of names such as
`tests.test_shell.Folders`:

```sh
python3 scripts/test.py shell Trace
```

Before committing, run everything (about a minute):

```sh
python3 scripts/test.py
```

Before a release, or after changes to paths, processes, the window or the installers, also run:

```sh
scripts/test_windows.sh                          # from WSL, on a temporary copy
python3 scripts/test.py --python PATH/python3.11 # the oldest supported Python, if there is one
python3 -m tests.check_logs --seed 7             # all formats with other random logs
```

Do not run several of these full runs at the same time: some tests measure time. GitHub runs the suite too, on
Linux and Windows, but only when something is merged into `main` (`.github/workflows/tests.yml`). To start it by hand
for another branch that is pushed: `gh workflow run tests.yml --ref BRANCH`, or the button "Run workflow" on GitHub.

If a test fails, read its whole output, then run its class alone. Repair the code. Change a test only when the
owner changed what is expected. Say what was not run.
