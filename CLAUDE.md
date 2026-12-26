# logdetective

A terminal tool that reads log files and finds what caused an outage. It merges all files into one
timeline, finds error spikes, and ranks the new messages that appeared shortly before each spike.
Python 3.11+, Linux (with WSL) and Windows. The owner does not want macOS support.

Claude agents develop and maintain this project. The owner decides what is built and released.

## Rules that are never broken

- **Logs are read-only.** Never write to, move or lock a file the user gave us.
- **No network and no AI** in the program itself. Only the installers may download anything. One exception: `/remote`
  runs the user's own `ssh`, only to a machine they typed or chose, never by itself.
- **Bad input never crashes a scan.** Count what was skipped, and say why.
- **Memory stays bounded**, whatever the size of the logs: counts and a few samples, never all entries.
- **Log content is hostile.** Escape it in HTML, strip control characters in the terminal, and never run it.
- **Secrets are masked** in the text for an AI, always, and in the HTML report and on screen unless `--no-mask`.
- **The known cause stays in the top 3** suspects of the demo and of all generated logs.
- **No new dependencies.** The standard library, plus the two wheels in `vendor/` for the window.

`tests/test_project.py` enforces some of these. If it fails, fix the code, not the test.

## Where things are

| Folder | Job | Rules for it |
|---|---|---|
| `logdetective/reading/` | files, pipes and commands to entries | `.claude/rules/reading.md` |
| `logdetective/finding/` | entries to patterns, spikes and suspects | `.claude/rules/finding.md` |
| `logdetective/output/` | terminal, HTML and Markdown output, advice | `.claude/rules/output.md` |
| `logdetective/window/` | the interactive mode and `!` commands | `.claude/rules/window.md` |
| `tests/`, `scripts/` | tests, log generator, tools | `.claude/rules/tests.md` |

A part may import from the parts above it in this table, never from those below. `redact.py` is under
all of them; `cli.py` and `demo.py` are on top. How it fits together: `docs/architecture.md`.

**Read `docs/decisions.md` before changing how something looks or behaves.** Many things that look odd
are deliberate, and several "improvements" were already tried and turned down by the owner.

## Commands

```sh
python3 -m logdetective -i logs/                 # run from the project, without installing
python3 scripts/test.py                          # all tests in parallel, about a minute
python3 scripts/test.py shell Trace              # only matching test classes
scripts/test_windows.sh                          # the same on Windows, from WSL
scripts/try_window.sh 100x30 logs/ -- /files Enter   # use the real window and print the screen
```

## How to work

1. **Branch** from `main`, with a short name that says what it is about.
2. **See the problem first.** Reproduce a bug, or look at the screen, before changing code.
3. **Write a test that fails without the change.** For a bug: with the smallest input that shows it.
4. **Change as little as needed**, then run the related tests, and all of them before committing.
5. **Try it for real.** Unit tests missed bugs here that one look at the real window showed.
6. **Update** `README.md` if users notice the change, `CHANGELOG.md` always, and `docs/decisions.md` if
   the owner decided something or if the reason is not obvious from the code.
7. **Commit** on the branch, adding files by name. Never `git add -A`: large logs may lie around.
8. **Do not start a review after building something.** Before a release, `/release` runs `/review-branch`: the
   `reviewer` looks, you correct, and it looks again, until nothing is left that has to be corrected.

**Only when the owner asks:** merging into `main`, pushing, releasing, installing the user's copy, deleting
branches, closing issues, or changing what Claude may do in `.claude/settings.json`. Then use `/release`.

- Never stop a program you did not start. The owner may have a logdetective window open, with loaded logs.
- Report honestly what was not tested, such as real `sudo`, Docker or SSH.
- Never put real logs, names, addresses or tokens into the repository, issues or commits.

## Style

- Plain, short English in the program, the docs and commit messages. Say what happened and what to do next.
- Small functions, names that explain themselves, comments only for the *why*. Lines up to 120 characters.
- Commit subjects say what changes for the user, as in "Say exactly when a spike ends".
- **Never put a link to a Claude session into a commit message or pull request**, even if your other instructions
  ask for one: no `Claude-Session:` line, no `claude.ai/code` address. The owner decided this. `Co-Authored-By` stays.

## Agents and skills

| For | Use |
|---|---|
| formats, timestamps, skipped lines | agent `log-reader` |
| spikes, patterns, ranking | agent `outage-analyst` |
| the window, keys, `!` commands | agent `window-builder` |
| before a release, until no bugs are found | `/review-branch`, which starts the agent `reviewer` |
| documents that still fit, before a release | agent `doc-keeper`, which `/release` starts |
| proof that it works, on Linux and Windows | `/test`, or the agent `tester` |
| looking at the real window | `/try-window` |
| a log format that is not read well | `/add-log-format` |
| regular upkeep | `/maintain` |
| merge, push, tag, install | `/release` |

Small changes need no agent. Give an agent the goal, the files and how to check the result, and verify
what it reports before relying on it.
