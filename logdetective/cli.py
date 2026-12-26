"""Command line."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from logdetective import __version__
from logdetective.finding.analysis import analyse
from logdetective.finding.evidence import gather
from logdetective.finding.timeline import Timeline
from logdetective.finding.trace import find_trace, masked_lines
from logdetective.output import hints
from logdetective.output.for_ai import MAX_SPIKES, for_ai, second_read_note
from logdetective.output.report import (OutputError, check_output, clean, html_report, terminal_summary,
                                        write_output)
from logdetective.reading import journal
from logdetective.reading.reader import OUTPUT_MARKER, LogReader, find_files
from logdetective.reading.timestamps import format_utc, parse_tz
from logdetective.redact import redact

DEFAULT_HTML = "logdetective-report.html"
DEFAULT_AI = "logdetective-for-ai.md"
DEMO_FOLDER = "logdetective-demo"
STDIN, STDIN_NAME = "-", "piped logs"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):  # log text may not fit the console's encoding
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        if argv[:1] == ["demo"]:
            code = run_demo(argv[1:])
        else:
            parser = _parser()
            args = parser.parse_args(_fill_in_defaults(argv))
            args.command = argv
            code = run_interactive(parser, args) if _wants_session(parser, args) else run(args)
        sys.stdout.flush()
        return code
    except OutputError as exc:
        print(f"logdetective: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        if isinstance(exc, BrokenPipeError):  # e.g. piped into head
            os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
            return 0
        print(f"logdetective: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nlogdetective: stopped", file=sys.stderr)
        return 130


def _fill_in_defaults(argv: list[str]) -> list[str]:
    """Let --for-ai and --journal stand alone: "--for-ai app.log" must not take app.log as
    output, nor "--journal app.log" as a period. --case-file is the old name of --for-ai."""
    result = []
    for i, arg in enumerate(argv):
        following = argv[i + 1] if i + 1 < len(argv) else ""
        to_terminal = arg == "--for-ai" and following == "-"  # with --case-file, - still means piped logs
        if arg in ("--for-ai", "--case-file") and not (following.lower().endswith(".md") or to_terminal):
            arg = f"--for-ai={DEFAULT_AI}"
        if arg == "--journal" and not journal.PERIOD.fullmatch(following):
            arg = f"--journal={journal.DEFAULT_PERIOD}"
        result.append(arg)
    return result


def _wants_session(parser, args) -> bool:
    """Interactive when asked for, or when called without paths in a terminal."""
    one_shot = args.trace or args.for_ai or args.no_html or args.html != DEFAULT_HTML
    if args.trace and (args.for_ai or args.html != DEFAULT_HTML):
        parser.error("--trace only prints to the terminal; it cannot be combined with "
                     "--for-ai or --html")
    if args.for_ai == "-" and args.html != DEFAULT_HTML:
        parser.error("--for-ai - prints only the text for the AI; it cannot be combined with --html")
    if args.interactive:
        if one_shot:
            parser.error("--interactive cannot be combined with --trace, --for-ai, --html "
                         "or --no-html")
        return True
    if args.paths or args.journal:
        return False
    if _stdin_has_data():  # journalctl | logdetective
        args.paths = [STDIN]
        # Said aloud, or a script that forgot the path would seem to hang.
        print("logdetective: no path given, reading piped logs...", file=sys.stderr, flush=True)
        return False
    if one_shot or not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("the following arguments are required: PATH")
    return True


def _stdin_has_data() -> bool:
    """True when something is piped or redirected in, and not just /dev/null."""
    try:
        mode = os.fstat(sys.stdin.fileno()).st_mode
    except (AttributeError, OSError, ValueError):
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISREG(mode) or stat.S_ISSOCK(mode)


def load_toolkit() -> None:
    """Make prompt_toolkit importable. Installed copies include it; the project folder has it
    as wheels in vendor/."""
    try:
        import prompt_toolkit  # noqa: F401
    except ImportError:
        wheels = Path(__file__).resolve().parent.parent / "vendor"
        sys.path += [str(wheel) for wheel in sorted(wheels.glob("*.whl"))]


def run_interactive(parser, args) -> int:
    piped = STDIN in args.paths
    if (not sys.stdout.isatty() or not (piped or sys.stdin.isatty())
            or os.environ.get("TERM") == "dumb"):
        parser.error("the interactive mode needs a full terminal; give a PATH instead")
    load_toolkit()
    from logdetective.window.interactive import Shell
    from logdetective.window.session import Investigation

    sources, titles = [], []
    if args.journal:
        sources.append(lambda reader: reader.read_journal(args.journal))
        titles.append(args.journal.name)
    with tempfile.TemporaryFile() as copy:
        if piped:  # keep a copy, because tracing and /reload read the logs again
            print("Reading the piped logs...", file=sys.stderr)
            shutil.copyfileobj(sys.stdin.buffer, copy)
            def read_copy(reader):
                copy.seek(0)
                with open(os.dup(copy.fileno()), "rb") as again:
                    yield from reader.read_stream(again, STDIN_NAME)
            sources.append(read_copy)
            titles.append(STDIN_NAME)
        case = Investigation(args.tz, args.lookback * 60, not args.no_mask)
        return Shell(case).run([p for p in args.paths if p != STDIN], sources, " ".join(titles))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="logdetective",
        description="Scan log files and find what caused an outage. Logs are only read, never "
                    "changed, and nothing leaves this computer.",
        epilog="Without a PATH, an interactive session opens. 'logdetective demo' creates sample "
               "logs with a known outage and analyses them.")
    parser.add_argument("paths", nargs="*", metavar="PATH",
                        help="log files, folders or globs; .gz works too; - reads piped logs")
    parser.add_argument("-i", "--interactive", action="store_true",
                        help="open an interactive session with these files loaded")
    parser.add_argument("--journal", metavar="PERIOD", type=_period,
                        help="also read the systemd journal, such as 30m, 2h, 7d or boot (default: "
                             f"{journal.DEFAULT_PERIOD})")
    parser.add_argument("--trace", metavar="ID", help="only show the entries of one request")
    parser.add_argument("--html", metavar="FILE", default=DEFAULT_HTML,
                        help="where to write the HTML report (default: %(default)s)")
    parser.add_argument("--no-html", action="store_true", help="do not write the HTML report")
    parser.add_argument("--for-ai", metavar="FILE.md",
                        help="also write the evidence as Markdown to paste into an AI chat, always masked "
                             f"(default name: {DEFAULT_AI}); - prints only that")
    parser.add_argument("--case-file", dest="for_ai", help=argparse.SUPPRESS)  # the old name of --for-ai
    parser.add_argument("--tz", default="UTC", type=_tz, metavar="ZONE",
                        help="zone of timestamps that name none, e.g. +02:00 or Europe/Paris "
                             "(default: UTC)")
    parser.add_argument("--lookback", type=_minutes, default=15.0, metavar="MINUTES",
                        help="how long before a spike to look for causes (default: 15)")
    parser.add_argument("--no-mask", action="store_true",
                        help="show secrets, e-mails and IPs on screen and in the HTML report; "
                             "the text for an AI always masks them")
    parser.add_argument("--version", action="version", version=f"logdetective {__version__}")
    return parser


def _tz(value: str):
    try:
        return parse_tz(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _period(value: str):
    try:
        return journal.period(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _minutes(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = 0
    if not 0 < number <= 100_000:
        raise argparse.ArgumentTypeError("must be a number of minutes above 0")
    return number


def run(args) -> int:
    ai = None if args.trace else args.for_ai  # a path, "-" for the terminal, or None
    html = None if args.no_html or args.trace or ai == "-" else Path(args.html)
    for path in filter(None, (html, ai and ai != "-" and Path(ai))):  # find out before a long scan, not after it
        check_output(path)
    files, warnings = find_files([p for p in args.paths if p != STDIN])
    for warning in warnings:
        print(f"logdetective: {clean(warning)}", file=sys.stderr)
    if not (files or args.journal or STDIN in args.paths):
        print("logdetective: no files to read", file=sys.stderr)
        return 2
    with tempfile.TemporaryFile() as copy:
        keep_copy = STDIN in args.paths and ai  # the text for an AI reads the logs twice
        if keep_copy:
            shutil.copyfileobj(sys.stdin.buffer, copy)

        def entries(reader):
            yield from reader.read(files)
            if args.journal:
                yield from reader.read_journal(args.journal)
            if keep_copy:
                copy.seek(0)
                with open(os.dup(copy.fileno()), "rb") as stream:
                    yield from reader.read_stream(stream, STDIN_NAME)
            elif STDIN in args.paths:
                yield from reader.read_stream(sys.stdin.buffer, STDIN_NAME)

        progress = _progress if sys.stderr.isatty() else None
        reader = LogReader(args.tz, progress)
        if args.trace:
            code = _trace(reader, entries(reader), args.trace, not args.no_mask)
        else:
            again = (lambda: _read_again(LogReader(args.tz, progress), entries)) if ai else None
            _, _, code = _investigate(reader, entries(reader), args.lookback * 60, not args.no_mask, html, ai,
                                      again)
    hint = hints.access(reader.stats, warnings, args.command)
    if hint:
        print(f"\n{clean(hint)}", file=sys.stderr)
    # The results above are complete for what could be read, but scripts must see the gap.
    return code or int(bool(warnings) or any(s.failed for s in reader.stats))


def _progress(stats) -> None:
    print(f"\r\x1b[K{clean(redact(stats.path), 60)}: {stats.lines:,} lines", end="", file=sys.stderr, flush=True)


def _end_progress(reader: LogReader) -> None:
    if reader._on_progress:
        print("\r\x1b[K", end="", file=sys.stderr, flush=True)


def _investigate(reader, entries, lookback, hide_secrets, html, ai, again=None):
    """`ai` is where the text for an AI goes: a path, "-" for the terminal only, or None. `again` returns a
    new reader and its entries, to read the logs a second time for it."""
    timeline = Timeline(hide_secrets)
    for entry in entries:
        timeline.add(entry)
    _end_progress(reader)
    analysis = analyse(timeline, lookback)
    if analysis is None:
        out = sys.stderr if ai == "-" else sys.stdout  # standard output is only for the text then
        print("No log entries with a timestamp were found.", file=out)
        for s in reader.stats[:20]:
            print(f"  {clean(timeline.hide(s.path))}: {s.problem or f'{s.lines} lines, {s.skipped} skipped'}",
                  file=out)
        return timeline, None, 2
    text = ai and _for_ai(timeline, analysis, reader.stats, lookback, again)
    if ai == "-":
        if not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # a file or clip.exe, not an old code page
        print(text, end="")
        return timeline, analysis, 0
    width = shutil.get_terminal_size((100, 24)).columns
    print(terminal_summary(timeline, analysis, reader.stats, width))
    print()
    if html:
        write_output(html, html_report(timeline, analysis, reader.stats, lookback))
        print(f"HTML report: {html}")
    ai = ai and Path(ai)
    if ai:
        write_output(ai, text)
        print(f"For an AI:   {ai}  (paste it into a chat; masking is best effort, so read it first)")
    command = hints.fetch([path for path in (html, ai) if path])
    if command:
        print(f"To copy to your computer, run there: {command}")
    return timeline, analysis, 0


def _trace(reader: LogReader, entries, trace_id: str, hide_secrets: bool) -> int:
    found, dropped = find_trace(entries, trace_id)
    _end_progress(reader)
    skipped = sum(s.skipped for s in reader.stats)
    if not found:
        print(f"No entry mentions {clean(trace_id)}. {skipped:,} lines were skipped.")
        return 1
    hide = redact if hide_secrets else (lambda text: text)
    services = list(dict.fromkeys(e.service for e in found))
    print(f"{len(found)} entries for {clean(trace_id)} over {found[-1].ts - found[0].ts:.3f}s, "
          f"services: {clean(hide(', '.join(services)))}")
    print("Times are UTC. The second column is the time since the first entry.\n")
    for e in found:
        message, extra = masked_lines(e, hide)
        print(f"{format_utc(e.ts, True)}  +{e.ts - found[0].ts:.3f}s  {e.level:<7} "
              f"{clean(hide(e.service))}: {clean(message, 400)}")
        for line in extra[:12]:
            print(f"      | {clean(line, 200)}")
        if len(extra) + e.extra_dropped > 12:
            print(f"      | ... {len(extra) + e.extra_dropped - 12} more lines")
        print(f"      {clean(hide(e.path))}:{e.line}")
    if dropped:
        print(f"\n{dropped:,} more entries mention this ID; only the first "
              f"{len(found):,} read are shown.")
    if skipped:
        print(f"\n{skipped:,} lines were skipped as unreadable.")
    return 0


def _read_again(reader: LogReader, entries):
    return reader, entries(reader)


def _for_ai(timeline, analysis, stats, lookback, again) -> str:
    reader, entries = again()
    evidence = gather(entries, analysis.spikes[:MAX_SPIKES], lookback, service_name=timeline.service_name)
    _end_progress(reader)
    return for_ai(timeline, analysis, stats, evidence, second_read_note(stats, reader.stats))


def create_demo(folder: Path, seed: int = 7):
    from logdetective import demo

    answer = folder / "ANSWER.md"
    if folder.exists():  # only ever reuse a folder that an earlier demo made
        if not folder.is_dir() or (any(folder.iterdir()) and not answer.exists()):
            raise OutputError(f"{folder} already exists and is not a demo folder; choose another folder")
    folder.mkdir(parents=True, exist_ok=True)
    # Mark the folder as ours first, so an interrupted demo can be run again.
    write_output(answer, f"{OUTPUT_MARKER}\n")
    made = demo.generate(folder / "logs", seed)
    write_output(answer, f"{OUTPUT_MARKER}\n# What really happened\n\nAt "
                 f"{format_utc(made.cause_time.timestamp())} UTC {demo.CAUSE_TEXT}.\n")
    return made


def run_demo(argv: list[str]) -> int:
    from logdetective import demo

    parser = argparse.ArgumentParser(
        prog="logdetective demo", description="Create sample logs with a known outage and analyse "
        "them. To scan your own folder named 'demo', write ./demo.")
    parser.add_argument("--out", default=DEMO_FOLDER, metavar="FOLDER",
                        help="where to put the demo (default: %(default)s)")
    parser.add_argument("--seed", type=int, default=7, help="vary the generated logs")
    args = parser.parse_args(argv)
    folder = Path(args.out)
    made = create_demo(folder, args.seed)
    print(f"Created logs of 3 made-up services in {folder / 'logs'}\n")
    reader = LogReader(on_progress=_progress if sys.stderr.isatty() else None)
    files, _ = find_files([str(folder / "logs")])
    _, analysis, code = _investigate(reader, reader.read(files), 15 * 60, True, folder / "report.html",
                                     folder / "for-ai.md", lambda: _read_again(LogReader(), lambda r: r.read(files)))
    if code:
        return code
    rank = demo.rank_of_cause(analysis.spikes)
    print(f"\nActual cause: at {format_utc(made.cause_time.timestamp())} UTC {demo.CAUSE_TEXT}.")
    print(f"logdetective ranked it number {rank}." if rank else "logdetective did not find it.")
    print(f"Follow one failed request: logdetective {folder / 'logs'} --trace {made.sample_request}")
    return 0 if rank and rank <= 3 else 1
