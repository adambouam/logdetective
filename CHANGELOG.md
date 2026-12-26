# Changes

What users notice, newest first. Work that is not released yet stands under "Next".

## 1.12.1 (2026-12-26)

- **A crash right after a harmless message is an error again.** Version 1.12.0 took a Go panic, an uncaught error of
  Node or a Python traceback in the logs of a container for a part of the `INFO` line above it, so a whole outage could
  go unnoticed. In ordinary files, and in Kubernetes files, that was so in every version. Now such a crash is an entry
  of its own, also in syslog and the journal, and many crashes in a row count one by one. A Java exception or Python
  traceback below a warning or an error still belongs to that message. What is still missed stands under "Limits" in
  the README.
- In containers and the journal, an error message such as `PaymentError for order 7 failed` no longer disappears in the
  line above it.
- In containers, an indented line such as `  error: disk full` is an error of its own again.
- Lines of ten characters or fewer that start with a time are read again. 1.12.0 skipped them as "unreadable".
- JSON with a local time that names no zone no longer beats the exact time of Docker or Kubernetes.
- A second time is also understood in syslog with an ISO time in its header, as newer systems write it, and in
  `docker compose logs -t` and `kubectl logs --prefix --timestamps`. The priority of syslog counts again if the program
  names no level.
- `ERROR shop[7]: No disk` is an error. The level was taken for the name of a host.
- A line with thousands of spaces no longer holds up the scan for seconds.

## 1.12.0 (2026-12-26)

- **Lines with two timestamps are understood,** as `docker logs -t`, `/docker` and `kubectl logs --timestamps` print
  them. The second time, thread and logger used to stay in the message, so one message of Spring, Kafka, Redis or nginx
  counted as many different ones, and levels were lost. Now they read the same as without the time of Docker.
- The same for syslog, when a program writes its own time or JSON behind the header.
- A printed configuration or stack trace in the logs of a container belongs to the message above it. Settings such as
  `log.dir.failure.timeout.ms` no longer count as errors.
- In containers, a program that writes local time without its zone no longer ends up hours off: the time of Docker or
  Kubernetes counts.
- A line of Redis that says `WARNING` is a warning, also when the word "fail" is in it.

## 1.11.0 (2026-12-26)

- **Security, on Windows:** a program named like `docker.exe` or `ssh.exe` in the folder of the logs was started by
  `/docker`, `/remote` and `/copy` instead of the real one. Now only installed programs are.
- **`/remote` on Windows needs no preparation any more.** For a new machine there is a button **Connect for the first
  time**, and for one that wants a password a button **Set up a key**: you type the password once, and from then on
  you need none. It uses your key, or makes one if you have none, and never replaces one.
- `/remote me@localhost:2222` on Windows also finds containers. It used to say that the machine did not answer.
- `/events` loads the Windows event log, for example `/events 2h`, with the same choices as `/journal`. There is also a
  button for it. It reads the logs System and Application, with the messages the Event Viewer shows.
- Files of the Windows event log (`.evtx`) can be opened on Windows.
- Windows events exported as XML are read completely. Windows writes all of them into one line, and only the first one
  was read.
- On Windows, Ctrl+C now also stops `/docker` while Docker is silent, for example while it searches a large log.

## 1.10.0 (2026-12-26)

- `/docker` loads the logs of Docker containers: choose one from a list, or all of a Compose project at once, and how
  far back. `/docker shop 2h` does it in one line. After `/remote` it reads the containers of that machine.

## 1.9.0 (2026-12-26)

- `/remote` alone lists the machines of your `~/.ssh/config` and those you were on since you opened the window, to
  choose from. Tab completes their names.

## 1.8.0 (2026-12-26)

- `/remote` needs no preparation on Linux and WSL any more. If the machine is new or wants a password, the window steps
  aside, `ssh` asks in the normal terminal, and the window comes back. logdetective never sees the password.
- When a login fails, the message fits the reason: a machine that takes only keys, one whose identity has changed, or
  a missing key. On Windows it no longer suggests `ssh-copy-id`, which does not exist there.
- `/remote me@my-vm:2222` uses another port. For a name that your computer does not know, the message says so, and how
  to reach a Docker container.

## 1.7.1 (2026-12-26)

- In the input box, the `!` of a shell command now takes the place of the `❯` instead of standing behind it.
- The note after **Copy for AI** is shorter.

## 1.7.0 (2026-12-26)

- **Copy for AI** takes the place of the case file. The button, or `/copy ai`, copies the evidence to paste into a
  chat with an AI assistant: counts per minute, raw log lines before and during each spike, one failed request
  through all files, and the new messages, with logdetective's ranking last as a hint. logdetective itself still
  sends nothing anywhere.
- `/copy ai FILE.md` saves it as a file, `--for-ai` writes it from the command line, and `--for-ai -` prints only
  that. `--case-file` still works and does the same; `/case` is gone.
- The text shows how each spike ended, with counts and lines after it, every occurrence of rare new messages, and
  the order of failure to the millisecond. Repeated lines and stack traces are shown once, with a count.
- `--trace` masks a password whose value stands on the next line, such as `password:` and then the value.

## 1.6.0 (2026-12-26)

- `/remote me@my-vm` works on another machine over SSH, with nothing installed there: `!` commands, `!cd`, paths and
  the journal are those of that machine until `/remote off`. A small satellite on the input box shows where you are.
- Logs of several machines and of your own computer can share one timeline.

## 1.5.4 (2026-12-25)

- On Windows computers with one or very busy processor cores, reading logs in the window could take minutes.
- The project is organised for development by Claude agents: the code is split into
  `reading`, `finding`, `output` and `window`, with rules, agents, skills and tests on GitHub.

## 1.5.3 (2026-12-25)

- A spike's end is exact. In logs of a whole day it could be shown up to 10 minutes too late.

## 1.5.2 (2026-12-25)

- One empty row instead of a line between results and choices, and one color for the chosen row.

## 1.5.1 (2026-12-25)

- Nothing is marked in the menu while you type, since Enter is about the text then.
- Some space around the choices.

## 1.5.0 (2026-12-25)

- Run shell commands with `!`, and change the folder with `!cd`.
- "Add as logs" puts the output of a command on the timeline, also that of `grep`.
- Passwords in command arguments such as `-u name:password` are masked.

## 1.4.1 (2026-12-25)

- Commands stand on a grey band, and the list of suspects folds after `/files` and `/help`.
- Click the "more lines" line to jump to the end.

## 1.4.0 (2026-12-24)

- The Log greets you, and words shine during a scan. `/fun` turns both off.
- Many more log formats: about 40, also damaged and hardly structured ones.

## 1.3.0 (2026-12-24)

- First version on GitHub: timeline, spikes, suspects, tracing, HTML report, case file, demo, interactive
  mode, the systemd journal, and installers for Linux, Windows and servers over SSH.
