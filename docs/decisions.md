# Decisions, and why

What the owner decided or what experience taught, so that nobody has to find it out twice. Add to this
file when something is decided; change an entry only when the owner changes their mind.

## What it is

- **Algorithms only.** No AI and no network calls, so that logs never leave the computer. The window says so,
  because the input box looks like a chat with an AI.
- **`/remote` is the one exception to "no network".** The owner wanted to look at a VM without installing anything.
  It only starts the user's own `ssh`, and only to a machine they typed or chose from the list. `Machine(` is created
  in one place.
- **Linux and Windows, no macOS.** The owner's decision.
- **It must install itself** with one command or a double click, also on servers without internet, Python or root.
- **It must be useful on VMs over SSH:** no desktop needed, reports can be fetched, the journal can be read.

- **Copy for AI instead of a case file.** The owner doubted the case file would be used, and wanted something to
  paste into an AI chat. It gives raw evidence first and our ranking last, so the assistant can come to its own
  view. logdetective still makes no network calls: the user pastes it. Always masked, at most 30,000 characters.
- **What goes into it** followed a review by another AI, which missed the end of the spike (where the change was
  undone), every occurrence of rare messages, and less noise. Requests per minute and durations were left out:
  logdetective cannot tell which lines are requests.
- **`/copy` stays** for the last result. `/copy ai` is the same command with an argument, so there is one to remember.

## Reading

- **Lines are never dropped silently.** Skipped lines are counted and listed by reason.
- **grep's prefixes are only understood in the output of a `!grep` command.** Reading them in every log made
  ordinary text such as `user.id:1234567890` an entry of the year 2009, and lost the errors after it.
- **Of two times in a line the outer one counts,** the one of Docker or syslog, because it is exact or at least the same
  clock for the whole file. Only in Kubernetes files, Docker's own JSON files and JSON behind `docker logs -t` does the
  inner one win, if it names its zone. What stands behind the second time is read like a line without the first: a test
  compares all formats.
- **Nine digits after the second** are how a line of `docker logs -t` is recognised. There, an indented line within a
  second belongs to the entry above, unless it starts with a level.
- **A crash after a harmless message is an entry of its own** (`_is_crash`): after `INFO` or `DEBUG`, and except for
  Python's traceback also after `WARN` or no level. Attached to it, the crash would have no level and an outage could
  vanish, as in 1.12.0. Java exceptions with their package, and tracebacks below `WARN`, stay attached, because loggers
  print them there. Only in syslog without fractions of a second is a Java exception after `INFO` an error. A crash
  after a crash is a new one, or a burst of them would be too few errors for a spike. In doubt a false error is better
  than a lost one.
- **Not solved:** a crash in a plain file whose first line does not look like one, as Node prints it with the line of
  its source on top, and every crash in `docker compose logs` without `-t`, is counted as skipped lines.
- **Times without a zone are UTC**, and the summary says how many lines that concerned.

## Finding

- **Suspects are always new messages or new wordings.** Messages that were there all along are not the cause.
- **A score is a reason to look, not a probability.** The texts must not claim more.
- **Coarse slots are only for finding a spike.** Showing their edges made a spike of 11 minutes look like 17.

## The window

The model is Claude Code: full window, input box always at the bottom, buttons to choose from.

- **The box never moves.** Suggestions take the place of the menu.
- **What is typed always wins on Enter.** While there is text in the box nothing is marked in the menu, the
  choices are dim, and the bottom line names the keys that work now.
- **Results open at their first line**, so a line says how many more follow below. Nothing is said about older
  text above, and keys such as PgUp are only named in `/help`.
- **One empty row, not a line,** separates results and choices. Three rows were too much, none too cramped.
- **`/files` and `/help` fold the list of suspects**, because the list hid the text. Small commands such as
  `/copy` leave it alone.
- **Each command stands on a grey band.** Without color, a thin line does the job.
- **The chosen row has one color.** Inverting each word's own color made a patchwork.

### The Log, the mascot

- A log with a leaf and a magnifying glass, in dark blue. Turned down: brown, purple, and a hat, which made it
  look like a sorcerer.
- It greets once, with a random move, when the window opens. Then it keeps still: moving during a search looked
  scary. During a scan only a word shines, slowly.
- `/fun` turns it all off and is remembered. Nothing moves without color.

### Another machine

- **A mode, not a single command.** The owner wanted `!ls` and `!cd` to run there until one leaves.
- **The sign sits in the edge of the input box:** always visible, also during a scan, and nothing moves for it. A
  satellite with fun, plain `remote:` without. The history names the machine for each `!` command.
- **The installation on servers stays,** for logs too large for the network and for `sudo`.
- **`ssh` asks its own questions.** It used to be keys only, but setting one up took up to three failed attempts, and
  the owner found that too long. Now the window steps aside, and logdetective never sees a password. It first tries
  without questions, so the window does not flicker for those who have a key.
- **On Windows it stays keys only,** since `ssh` there cannot share a connection and would ask for every command. The
  button "Set up a key" makes that easy. It is the only thing that writes on a server, so it only runs when clicked, and
  the text above it says what it does. "Connect for the first time" comes before it, so that nobody types a password
  before the machine is confirmed.
- **A new key has no passphrase,** because the `ssh-agent` of Windows is off and an administrator has to turn it on. An
  existing key is used as it is and never replaced.
- **No `ConnectTimeout` on Windows:** with it, its `ssh` never tried the second address of `localhost`.
- **`/remote` alone lists machines** from `~/.ssh/config` and from this session. Left out are patterns such as `*`, and
  entries with `User git`, where nobody can log in. Machines are not remembered after leaving logdetective.
- **After a lost connection nothing runs on this computer instead.** The next command connects again.
- **Text is only taken for paths there when all of its words are.** Otherwise a search such as `disk * full` would
  load files. `/scan` takes whatever exists.
- **Tab does not complete names of files there**, because each press would ask the network.

### Docker

- **Only `docker ps` and `docker logs` are ever run.** Both only read. Nothing in logdetective may start, stop or change
  a container.
- **A whole Compose project comes first in the list,** because an outage usually crosses services.
- **Stopped containers are listed,** since one that crashed may hold the cause.
- **No end is given to `docker logs`,** unlike the journal: reading again gets newer lines, as with files.
- Not built yet: Podman, Kubernetes, and an option for scripts. `docker logs -t shop | logdetective` works there.

### Windows event log

- **Only `wevtutil qe` is ever run,** with its full path, because Windows looks for programs in the current folder first,
  and that may be a folder of somebody's logs. It was checked that reading a `.evtx` file does not change it.
- **System and Application, not Security.** That one needs an administrator, and is about logins, not outages.
- **The message of the Event Viewer is used,** although it takes 15 times longer than the bare data (about 1,000 events
  a second). Without it an event is only a number and a few values.
- **Each event counts as one line,** since Windows writes all of them into a single one.
- **On Windows a thread reads the pipe.** Windows cannot wait for a pipe with a time limit, and asking again and again
  whether something has arrived was 80 times slower.
- Not built yet: an option for scripts, and the event log of another machine.

### Shell commands

- **A `!` must be typed.** A pasted one is refused, although Claude Code allows it, because people paste text
  from logs here all the time. Completed file names are quoted for the same reason.
- **The `!` takes the place of the `❯` in the input box**, as in Claude Code. It stays in the text, so history and Tab
  work as before, and the cursor cannot go in front of it. Backspace right behind it leaves the shell mode.
- **A completed earlier command needs a second Enter**, so the whole of it is seen before it runs.
- **As root it asks once**, and a question belongs to one command only.
- **No keyboard for commands.** Full-screen programs and password prompts need a normal terminal.
- **No commands in the background.** They would need a list, a way to stop them, and rules for leaving.
  Whatever a command leaves running ends with logdetective.
- **"Add as logs"** only appears when the output looks like a log, and adds all of it, not only what is shown.

## Safety

- **On Windows our own programs are searched only in `PATH`** (`program()` in `reading/pipe.py`), because Windows looks in
  the current folder first. A `!` command still starts what lies there: the user typed it. When you test this, remove
  the variable `NoDefaultCurrentDirectoryInExePath`, which Claude Code sets and which hides the problem.

## Working on it

- **Try the real window.** Two serious bugs in "Add as logs" passed all unit tests and were obvious on screen.
- **Another agent reviews every release, again and again until it finds nothing that has to be corrected.** The owner
  wants releases to be clean, but no review after each feature, because it takes too long. The first review of the
  shell commands found 19 problems. 1.12.0 went out without one and could miss a whole outage, and the first
  correction of that hid one again.
- **Test the oldest Python (3.11) and Windows.** Both found hangs that the newest Python on Linux did not.
- **A test that is only slow somewhere may show a real bug.** GitHub's slow Windows tests led to one: threads that
  interrupted each other without end on a busy processor. First find out why, then give a test more time.
- **Compare all generated logs before and after** a change to the reader. They must be read the same.

## Known limits

- `KNOWN_LIMITS` in `tests/check_logs.py` lists formats that are not always analysed correctly.
- With a rare random seed, a small false spike can appear, and the cause can drop out of the top 3: issue #2.
- Masking misses a key with more than 20 spaces before its value, outside the text for an AI: issue #1.
- Known problems that are not fixed are GitHub issues with the label `bug`. Add one when you find such a problem,
  and name it here if agents should know it before they start.
- Not built yet: installing on a server from Windows without WSL.
- Never tried for real: `!sudo ...`. `/remote` was tried with a real SSH server on the same computer, from Linux and
  Windows, and from Linux with Alpine and its busybox in a sandbox and as root in a Docker container with Ubuntu.
  The login with a password was tried from Linux with such a container, and the two buttons for the first login and
  the key from the real window on Windows. Not yet tried: a VM elsewhere, a slow line, a key with a passphrase, or a
  second factor.

## Ideas, not decided

Ask the owner before building one of these.

- "Showing 3 of 1,768" above samples, and a button that pages through every occurrence.
- Compare two periods, or a good day with a bad one.
- Watch a log live and report a spike as it happens.
- Load logs from several servers with one command. `/remote` does one after the other.
- Remember earlier cases and point out a cause that was seen before.
