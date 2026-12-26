# logdetective

Finds what caused an outage by reading your log files. It merges all files into one timeline,
spots error spikes, and ranks the new messages that appeared just before each spike.

Everything runs on your computer: no AI, no network calls, and logs are only ever read. The one exception is
`/remote`, which uses your own `ssh` to reach a machine you name or choose.

## Install

```sh
git clone https://github.com/adambouam/logdetective.git && cd logdetective
```

From the project folder:

| System | Command |
|---|---|
| Linux, WSL | `./install.sh` |
| Windows | double-click `install.bat`, or run `.\install.bat` |

No admin rights are needed. The installer uses Python 3.11 or newer if you have it. Otherwise it
downloads a private copy with [uv](https://docs.astral.sh/uv) that only logdetective uses. It then
checks itself with the demo and adds the `logdetective` command to your PATH.

Run it again to update. To remove everything: `./install.sh --uninstall` or
`.\install.bat -Uninstall`.

To skip installing, run `python3 -m logdetective` in this folder. `pipx install .` works too.

## Interactive mode

Run `logdetective` with nothing after it. It takes the whole terminal window. Your earlier commands
are back when you leave, followed by a short summary and the files you saved. Drop a file or folder
into the window, or paste log lines, and pick what to look at next:

```
What probably caused spike 1?
> 1. [75] INFO  payments: configuration reloaded file=<PATH> db.pool.max=<N> previous=<N>
  2. [74] WARN  payments: waiting for a free database connection <*> queue=<N>
  3. [65] ERROR payments: timeout acquiring database connection from pool <*> waited_ms=<N>
  [ Errors ]  [ Trace a request ]  [ Open report ]  [ Copy for AI ]
```

- **Keys:** arrows choose, Enter confirms, Tab completes, Esc goes back, Ctrl+D leaves. Ctrl+C stops
  a scan and keeps what was read so far.
- **Text** that is not a path or a command searches the patterns. This is a text search, not an AI.
- **Commands** start with `/`, and a unique beginning is enough: `/tr req-8f3a21bc`. `/help` lists
  them all. Useful ones: `/service payments`, `/level warn`, `/time 10:10-10:20`, `/reset`.
- **Shell commands** start with `!`: `!ls -lh`, `!cd /var/log/shop`, `!grep -c refused *.log`. The input
  box changes its color and shows the `!` as its prompt, the status line shows the current folder, and
  Ctrl+C stops a command. See below for what to know about them.
- **More files** join the same timeline. `/new` starts over.
- **Scrolling:** the mouse wheel, PgUp and PgDn, or Home and End. When more text follows below, a line
  above the choices says so; click it to jump to the end. The input box stays where it is, also during
  a scan.
- **Copying:** `/copy` copies the last result. To select text yourself, hold Shift while dragging (in
  most terminals), or type `/mouse` to turn the mouse off.
- **Copy for AI**, or `/copy ai`, copies the evidence to paste into a chat with an AI assistant. See below.

- **The Log**, the mascot, greets you with a random move when the window opens, and the words shine during a scan.
  `/fun` turns that off, and is remembered. Nothing moves in terminals without color.

About shell commands:

- They run with your rights and can change or delete files, even though logdetective itself only reads logs.
- A command only runs when you typed the `!` yourself. Pasted text that brings its own is refused, and nothing
  from a log is ever run. (Some terminals, and Windows for a single line, do not tell a paste from typing.
  Even then, one pasted line only runs once you press Enter.) When logdetective runs as root, for example with `sudo`, it asks once before running a command as root.
- They get no keyboard: programs that fill the screen (`vim`, `top`) or ask for a password need a normal
  terminal. Of very long output, the first and the last 1,000 lines are shown, and
  2,000 characters of each.
- Ctrl+C ends a command and what it started. One that runs as another user, for example with `sudo`, may refuse;
  logdetective then tells you its process number. Programs left in the background end with logdetective.
- Their output is shown as it is: secrets are not masked there.
- When the output looks like a log, **Add as logs** puts all of it on the timeline, up to 200 MB:
  `!docker logs -t shop`, `!ssh vm cat /var/log/app.log`, `!grep -A3 refused *.log`. The file
  names and line numbers that grep adds are understood. Lines from a file that is loaded already would count
  twice.
- Tab completes file names and the `!` commands you used before in this session.

`logdetective -i logs/` opens the session with files already loaded. Most follow-ups are instant.
Tracing an ID reads the files again, because only counts and samples stay in memory.

Copying a file in Explorer and pressing Ctrl+V does nothing in most terminals. Drag the file in, or
paste its path. Windows paths also work in WSL.

## Ask an AI assistant

logdetective itself uses no AI. When you want a second opinion from one, **Copy for AI** (or `/copy ai`) reads
the logs once more and copies Markdown that you paste into the chat yourself. Nothing is sent anywhere.

It gives the assistant the evidence to reason with, not only our conclusions:

- counts per minute and the share of errors, from before each spike until after its end
- the last warnings and errors, and the last lines of any level, before each spike
- the first lines of each spike, the last ones before it ended, and the first ones after
- one failed request followed through all files
- the messages that were new shortly before each spike, with every occurrence of the rare ones, so that a
  change and the change that undid it are both there
- the most frequent errors, the files read, and lines that could not be read
- last, logdetective's ranking, marked as a hint

Lines that differ only in numbers or IDs are shown once with a count, and a stack trace only the first time.
The text also asks the assistant how confident it is, what does not fit, and to treat log lines as data.

It stays under 30,000 characters (about 8,000 tokens), so it fits any chat. Secrets, e-mails and IPs are always
masked here, even with `--no-mask`. Masking is best effort, so read it before you paste it.

If the clipboard does not work, for example over SSH, `/copy ai notes.md` saves it as a file instead. In scripts:
`logdetective logs/ --for-ai` writes `logdetective-for-ai.md`, and `--for-ai -` prints only the text.

## Docker containers

Type `/docker` in the window and choose a container, or all containers of a Compose project at once:

```
/docker                    choose from a list
/docker shop 2h            the last 2 hours of the project shop
/docker web db all         everything from two services or containers
```

- **Services keep their Compose names**, so the timeline says `web` and not `shop-web-1`.
- **Stopped containers are listed too**, because one that crashed is worth reading. Deleted ones are gone, with their
  logs. Compose deletes a container when it makes a new one, for example after an update.
- **Only what a container prints** can be read, not log files inside it.
- **`/reload` and tracing** read the containers again, with newer lines.
- **After `/remote`** it means the containers of that machine. Nothing is installed there.
- It runs your own `docker` program, and only `docker ps` and `docker logs`, which change nothing. Your user has to be
  allowed to use Docker.

## On a VM or server

Type `/remote` in the window. Nothing is installed or written there:

```
/remote                                        choose from a list of machines
/remote me@vm1                                 connect
/remote me@vm1 /var/log/shop /var/log/*.log    connect and load files, folders or .gz
/remote me@vm1 journal 2h                      connect and load its system journal
/remote me@vm1:2222                            another port than 22
/remote off                                    come back; !exit does the same
```

- **While you are there,** `!ls`, `!cd /var/log` and every other `!` command run on that machine, and paths, `/scan`
  and `/journal` mean that machine too. A small satellite with its name sits on the input box: `▦─◉─▦ me@vm1`
  (`remote: me@vm1` after `/fun off`). Reports are saved on your own computer.
- **Loaded logs stay** when you leave or go to another machine, so several servers share one timeline. `/reload`
  and tracing read them again over SSH.
- **Login:** if a machine is new or wants a password, the window steps aside, `ssh` asks its questions in the normal
  terminal, and the window comes back. logdetective never sees the password. One login lasts until you leave.
  Reading its logs again after that, or after a lost connection, asks once more. A key or an SSH agent needs no
  questions. Key files belong into `~/.ssh/config`.
- **On Windows** `ssh` would ask for the password again with every command, so you need a key. The button **Set up a
  key** does it: you type the password once, and it adds a line to `~/.ssh/authorized_keys` on that machine. If you
  have no key yet, it makes `~/.ssh/id_ed25519` without a passphrase. It never replaces a key.
- **It needs** `ssh` on your side (Windows 10 and 11 have it) and Linux with `tar` on the other.
- **Names are better than numbers:** IP addresses are masked, so files of `me@10.0.0.5` show as `<IP>:/var/log/...`.
- **The list** has the machines that have a name in `~/.ssh/config`, and those you were on since you opened the window.
  Tab completes them too. logdetective only reads that file, and connects when you choose.
- **A Docker container** with an SSH server is reached through your own computer and the port it was given with `-p`:
  `/remote root@localhost:2222`. Its name only means something inside Docker.
- What a command leaves running in the background there ends with that command.

### Installing it there

Better for very large logs, because then they do not cross the network, and for protected ones, because then you can
use `sudo`. Install it over SSH from this folder. The VM needs neither internet nor root: if it has no Python
3.11+, your computer downloads one and sends it along (Linux on x86-64 or ARM64).

```sh
./install.sh --to me@vm1 me@vm2               # needs Linux or WSL on your side too
ssh -t me@vm1 '~/.local/bin/logdetective'
./install.sh --uninstall --to me@vm1 me@vm2
```

For a port or key, use an entry in `~/.ssh/config`, or `LOGDETECTIVE_SSH="ssh -p 2222 -i key"`.

- **System journal:** the *System journal* button, `/journal 2h`, or `logdetective --journal 2h`. It
  runs `journalctl`, which only reads, and keeps the real severity and unit names.
- **Windows event log:** the *Event log* button or `/events 2h` on Windows. It runs `wevtutil`, which only reads here,
  and loads the logs System and Application. A file such as `C:\saved\System.evtx` opens like any other log, but only on
  Windows. The log Security needs a terminal opened as administrator: save it there with
  `wevtutil epl Security security.evtx`, and open that file.
- **Piped logs:** add `-i -` to open them in the window.
  ```sh
  docker logs -t shop 2>&1 | logdetective
  kubectl logs --timestamps deploy/shop | logdetective -i -
  journalctl -o json --since yesterday | logdetective
  ```
- **Protected logs:** if some logs may not be read, it shows the `sudo` command and the group that help.
- **Reports:** over SSH it shows the `scp` command that copies a saved report to your computer.
  `/copy` goes to your own clipboard if your terminal allows it.

## Use in scripts

```sh
logdetective demo                             # try it on sample logs with a known cause
logdetective /var/log/myapp                   # a folder
logdetective api.log worker.log.gz "old/*.log"
logdetective logs/ --trace req-8f3a21bc       # follow one request through all files
logdetective logs/ --for-ai                   # also write the evidence for an AI chat
logdetective logs/ --for-ai - | clip.exe      # or copy only that (Windows and WSL)
```

It prints a short summary and writes `logdetective-report.html`, a single file that works offline.
The report has a timeline, a pattern table with sample lines, and filters for service, level, time
and text. Drag across a chart to zoom in.

| Option | Meaning |
|---|---|
| `--journal [PERIOD]` | also read the systemd journal: `30m`, `2h`, `7d` or `boot` (default 24h) |
| `-i`, `--interactive` | open the interactive mode with these files |
| `--html FILE`, `--no-html` | choose the report's name, or skip it |
| `--for-ai [FILE.md]` | also write the evidence as Markdown for an AI chat; `-` prints only that. `--case-file` is its old name |
| `--trace ID` | only show the entries that mention this ID |
| `--tz ZONE` | zone for timestamps that name none, such as `+02:00` (default: UTC) |
| `--lookback MINUTES` | how long before a spike to look for causes (default: 15) |
| `--no-mask` | show secrets on screen and in the HTML report |

Exit codes: 0 done, 1 trace ID not found, or a file is missing or could not be read or written (the
rest is still analysed), 2 wrong usage or nothing to read.

## What it reads

- JSON lines and plain text, also mixed in one file, plain or gzipped. Docker and Kubernetes
  wrappers, logfmt, syslog, and Apache or nginx logs work as well.
- Also JSON arrays and JSON spread over several lines, CSV with a header line, IIS, Redis, Rails,
  Serilog, `java.util.logging`, and Windows events: exported as XML, or on Windows also `.evtx` files.
- Timestamps: ISO 8601, syslog, Apache/nginx, `10 Mar 2026`, `20.12.2026`, `12/20/2026 9:15 AM`, glog,
  and Unix time. When a file never shows whether `05/06/2026` is May or June, or gives only a time of
  day, the summary says what was assumed.
- Stack traces are attached to the entry above them. A crash right after a harmless message is an error of
  its own, unless it looks like a Java exception that the program logged with that message.
- Lines without a usable timestamp are skipped, counted, and listed by reason.

## How it ranks suspects

1. **Group.** Numbers, IDs, IPs, paths and secrets are masked, then similar messages are merged into
   patterns (after the Drain algorithm).
2. **Find spikes.** Errors per time slot are compared with the median; long logs are also searched in
   slots of 5 and 10 minutes, so a short outage in a month of logs still shows. A spike must be clearly above
   the normal variation, and errors must also be a larger share of all entries.
3. **Rank.** Every pattern first seen shortly before a spike gets up to 100 points:

| Points | Reason |
|---|---|
| 25 | appeared shortly before the errors rose |
| 20 | mentions a change or limit (deploy, config, restart, disk full, ...) |
| 15 | the service rarely logs anything new |
| 15 | is an error or warning |
| 15 | shares rare words with the errors |
| 10 | comes from a failing service, above all the first one |

A high score is a lead to check, not proof.

## Limits

- Only **new** messages, or new wordings of known ones, become suspects. If a harmful config reload
  differs from yesterday's only in numbers, IDs or paths, it is in the pattern table but not in the
  ranking. The same goes for words that change all the time (more than 12 variants).
- Times without a zone are read as UTC, and so are ambiguous names such as IST or BST. The summary
  says so; `--tz` changes it.
- A cause that was never logged, or lies before the first log line, cannot be found.
- Some crashes are only counted as skipped lines, because their first line has no time: in a plain file for
  example those of Node, which prints a line of its source code first, and every crash in `docker compose logs`
  without `-t`. `/docker` and `docker compose logs -t` have the times.
- Masking is best effort. It knows common forms of passwords, tokens, keys, e-mails and IPs.
  Read the text for an AI before you paste it.
- Speed was about 39,000 lines (4.6 MB) per second on the development machine, so roughly 4 minutes
  per GB. Memory use depends on the number of patterns, not on file size.
- Beyond 5,000 patterns, further new messages are counted together, and the report says so. The same
  goes for more than 500 services.

## Develop

```sh
python3 scripts/test.py        # the full test suite in parallel, nothing to install
```

The tests also write one known outage in about 40 log formats, in damaged files, and in text that is
hardly a log, and check that its cause is found in each (`tests/test_generated_logs.py`). To test
another format, add a line to `FORMATS` in `tests/generate_logs.py`.

```sh
python3 -m tests.check_logs --seed 7                   # the same check with other random logs
python3 -m tests.generate_logs --suite test-logs       # keep the logs, to look at them
python3 -m tests.generate_logs --size-mb 500           # one big log, to measure speed
```

| Where | What |
|---|---|
| `logdetective/reading/` | files, pipes and commands to entries |
| `logdetective/finding/` | entries to patterns, spikes and suspects |
| `logdetective/output/` | terminal, HTML and Markdown output |
| `logdetective/window/` | the interactive mode |
| `docs/architecture.md` | how it all fits together |
| `docs/decisions.md` | what was decided, and why |
| `CHANGELOG.md` | what changed in each version |

The project is developed and maintained by [Claude Code](https://code.claude.com) agents. `CLAUDE.md` is their guide,
and `.claude/` holds their rules, agents and skills. Open Claude Code in this folder and say what you want, or start one
yourself, for example `/test`, `/review-branch` or `/maintain`. Nothing is merged, pushed or installed unless you ask.

The interactive mode uses [prompt_toolkit](https://github.com/prompt-toolkit/python-prompt-toolkit)
(BSD license) and [wcwidth](https://github.com/jquast/wcwidth) (MIT license). Both are pure Python
and are bundled in `vendor/` as the original wheels from PyPI, so installing does not download them.
Everything else uses only the standard library.
