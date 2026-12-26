# How logdetective works

```
files, pipes, journal, event log, !commands
   │  reading/    one entry at a time: time, level, service, message, stack trace
   ▼
 Entry
   │  finding/    grouping: message → pattern;  timeline: counts per pattern and time slot
   ▼
 Timeline ──► analysis: spikes, then suspects with a score
   │
   ├─ output/     terminal summary, HTML report, Markdown for an AI chat
   └─ window/     the interactive mode, which asks the same questions again and again
```

Everything streams. After an entry is counted it is gone; only counts, first and last times, and a few
sample lines per pattern stay. That is why tracing a request reads the files again.

## The parts

| File | Job |
|---|---|
| `redact.py` | masks secrets, e-mail and IP addresses; `cut()` shortens text without leaving half a secret |
| `reading/timestamps.py` | `TimeParser`, one per file, remembers which format worked last |
| `reading/reader.py` | `LogReader`: opens files, joins stack traces, understands all formats, counts bad lines |
| `reading/journal.py` | the systemd journal |
| `reading/events.py` | the Windows event log, and its `.evtx` files |
| `reading/pipe.py` | `Output`: what a program prints, and still notices Ctrl+C while it is silent |
| `reading/docker.py` | the list of containers, and `Logs`: what they print as a source |
| `reading/remote.py` | `Machine`: a connection through the user's `ssh`; `Files`: logs there as a source |
| `reading/grep.py` | takes off the file names and line numbers that `grep` adds |
| `finding/grouping.py` | masking and grouping, after the Drain algorithm |
| `finding/timeline.py` | counts per pattern in slots that widen as the logs get longer |
| `finding/analysis.py` | finds spikes, their exact start and end, and ranks suspects |
| `finding/trace.py` | all entries that mention one ID, and request IDs in a text |
| `finding/evidence.py` | reads the logs again for raw lines and counts per minute around each spike |
| `output/report.py`, `output/template.html` | terminal summary and HTML report |
| `output/for_ai.py` | Markdown to paste into an AI chat: evidence first, our ranking last |
| `output/hints.py` | advice for protected logs and remote machines |
| `window/session.py` | `Investigation`: what is loaded, filters, texts to show. Knows nothing about the screen |
| `window/interactive.py` | `Shell`: commands and menus; decides what typed text means |
| `window/screen.py` | `Screen`: drawing, keys, scrolling |
| `window/shell.py` | runs `!` commands and keeps their output |
| `window/fun.py` | the mascot and the shining words |
| `cli.py`, `demo.py` | options and exit codes; sample logs with a known cause |

## How a spike is found

1. Errors are counted in slots. The slots grow with the time covered (`WIDTHS` in `timeline.py`), so a
   month of logs needs as little memory as a day.
2. A slot stands out when it has clearly more errors than the median **and** a larger share of errors.
   Long logs are also searched in slots of 5 and 10 minutes, so that a short outage still shows.
3. Start and end are then looked for again in the finest counts there are (`_onset`, `_settled`).
4. Every pattern, or new wording of one, first seen shortly before the start gets points for the reasons
   listed in the README.

## The window and its two threads

- The **main thread** draws and handles keys (prompt_toolkit).
- A **worker thread** (`Shell._work`) runs one command after the other, taken from `Screen.events`.
- `Screen.busy` is True while a command runs, so decisions wait. `Screen.stop` is the user's Ctrl+C;
  `Screen.closing` is set once, when the window ends, and never goes back.
- The worker prints with `Screen.append` and may touch the window only through `in_window_thread`.
- A `!` command runs in a process group of its own (a job object on Windows), without keyboard or terminal.
  `shell.stop_all()` ends whatever is left when logdetective ends.

## Another machine

`/remote` sets `Shell.machine`. While it is set, `!` commands, paths and the journal go there. Loaded files keep their
own reference to the machine, so they can be read again after leaving.

- Each script is sent to a plain `sh` through its input. So no login shell and no Windows command line can change
  its quoting. It starts with a random mark, because a login may print a greeting first.
- The input stays open while the script runs. When it closes, also because logdetective was killed, the script ends
  the command and all it started. Ending `ssh` alone leaves commands running over there.
- Files arrive as one stream of `tar`, which is read and never unpacked. A cut-off stream can look complete, so only
  the mark at the end of the error output proves that all of it came.
- `Machine.connect()` first logs in with `BatchMode`, so `ssh` cannot ask. If a person is needed, `Screen.step_aside`
  gives the terminal to a second attempt. `ssh` opens `/dev/tty` itself; its input is still our pipe.
- On Linux one connection is shared by all commands. The `ssh` of Windows cannot do that and logs in each time, so the
  window offers to set up a key: `Machine.confirm`, `own_key` and `add_key`, called by `Shell._first_login`.
- A hanging connection must not hang the window: `Running` looks for Ctrl+C itself while it waits.

## Installing

`scripts/build_pyz.py` packs the program and the wheels in `vendor/` into one file. `install.sh` and
`install.ps1` put it into the user's data folder with a small launcher, and check it with the demo.
`install.sh --to HOST` does the same over SSH, for machines without internet or root.
