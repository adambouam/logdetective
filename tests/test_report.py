import contextlib
import gzip
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from logdetective.cli import main
from logdetective.output import for_ai as for_ai_module
from logdetective.output.for_ai import MAX_CHARS
from logdetective.reading.reader import OUTPUT_MARKER
from tests.helpers import TempDirTest

ROOT = Path(__file__).resolve().parent.parent
HOSTILE = '</script><script>alert(1)</script><img src=x onerror=alert(2)><!--'
SECRETS = {"bob@example.com": "mail bob@example.com", "hunter2": "password=hunter2",
           "abc.def.ghi": "Authorization: Bearer abc.def.ghi", "10.20.30.40": "peer 10.20.30.40",
           "s3cr3t": "db postgres://app:s3cr3t@db/x"}


def outside_code_blocks(markdown: str) -> list[str]:
    """The lines of Markdown that are not inside a fenced code block, without the first line."""
    lines, inside = [], False
    for line in markdown.splitlines()[1:]:
        if line.startswith("```"):
            inside = not inside
        elif not inside:
            lines.append(line)
    return lines


class CliTest(TempDirTest):
    def setUp(self):
        super().setUp()
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)

    def run_cli(self, *args):
        """Return (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:  # without an input of its own, a test could wait for whatever runs the tests
                with open(os.devnull) as nothing, mock.patch.object(sys, "stdin", nothing):
                    code = main([str(a) for a in args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def outage_log(self, message="lock {} stuck", name="app/web.log"):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO request {m * s} ok"
                 for m in range(60) for s in range(0, 60, 6)]
        lines += [f"2026-03-10 09:40:{s:02d} ERROR {message.format(s)}" for s in range(60)]
        lines += ["2026-03-10 09:38:10 WARN config reloaded " + message.format(0)]
        return self.write(name, "\n".join(lines) + "\nbroken line\n")

    def report_data(self, name="logdetective-report.html"):
        html = Path(name).read_text()
        return json.loads(re.search(r'id="data">(.*?)</script>', html, re.S)[1]), html


class Html(CliTest):
    def test_report_is_self_contained_and_complete(self):
        self.outage_log()
        code, out, _ = self.run_cli("app")
        self.assertEqual(code, 0)
        data, html = self.report_data()
        self.assertEqual(re.findall(r'(?:src|href)\s*=\s*["\'][^"\']+', html), [])
        self.assertNotRegex(html, r"@import|url\(|fetch\(|XMLHttpRequest|innerHTML|insertAdjacent")
        self.assertIn("default-src 'none'", html)
        self.assertEqual(data["skipped"], 1)
        self.assertEqual(sum(n for _, _, b in data["groups"] for _, n in b), data["entries"])
        self.assertEqual(sum(p["count"] for p in data["patterns"]), data["entries"])
        self.assertTrue(all(p["samples"] for p in data["patterns"]))
        top = data["spikes"][0]["suspects"][0]["pattern"]
        self.assertIn("config reloaded", next(p["template"] for p in data["patterns"] if p["id"] == top))

    def test_log_content_cannot_become_markup(self):
        self.outage_log(HOSTILE + " {}")
        self.write("app/" + ("<b>x.log" if os.name != "nt" else "x.log"), f'{{"ts":"2026-03-10T09:00:00Z","service":"{HOSTILE}","msg":"m"}}\n')
        self.run_cli("app")
        data, html = self.report_data()
        self.assertEqual(html.count("<script"), 2)
        self.assertEqual(html.count("</script>"), 2)
        self.assertNotIn("<img", html)
        self.assertNotIn("<b>x", html)
        self.assertIn(HOSTILE, data["services"])

    def test_secrets_are_masked_unless_asked_otherwise(self):
        self.outage_log(" ".join(SECRETS.values()) + " {}")
        _, out, _ = self.run_cli("app", "--for-ai")
        case = Path("logdetective-for-ai.md").read_text()
        _, html = self.report_data()
        for secret in SECRETS:
            for name, text in (("html", html), ("terminal", out), ("case", case)):
                with self.subTest(secret, where=name):
                    self.assertNotIn(secret, text)
        self.run_cli("app", "--for-ai", "--no-mask")
        case, (_, html) = Path("logdetective-for-ai.md").read_text(), self.report_data()
        for secret in SECRETS:
            self.assertIn(secret, html)
            self.assertNotIn(secret, case)


class ForAi(CliTest):
    def test_fits_a_chat_even_for_messy_input(self):
        rows = []
        for hour in range(8):
            rows += [f"2026-03-10 {hour:02d}:{m:02d}:00 INFO ok" for m in range(60)]
            for kind in range(12):
                name = "abcdefghijkl"[kind] * 5
                rows += [f"2026-03-10 {hour:02d}:30:{s:02d} ERROR {name}{'xyzuvwqr'[hour]} fault" for s in range(9)]
        for i in range(60):
            self.write(f"logs/s{i}/file{i}.log", "\n".join(rows if i < 4 else rows[:3]) + "\nbad\n")
        self.run_cli("logs", "--for-ai", "out.md")
        text = Path("out.md").read_text()
        self.assertLessEqual(len(text), MAX_CHARS)
        self.assertGreater(text.count("## Spike"), 1)
        self.assertIn("```text", text)

    def test_markdown_cannot_be_broken_by_log_content(self):
        self.outage_log("`x` <img src=y> \n# fake {}".replace("\n", " "))
        self.write("app/fence.log", "2026-03-10 09:38:00 ERROR ``` \n# fake heading\n")
        self.run_cli("app", "--for-ai")
        for line in outside_code_blocks(Path("logdetective-for-ai.md").read_text()):
            self.assertNotIn("<img", re.sub(r"`[^`]*`", "", line))
            self.assertFalse(line.startswith("# fake"), line)


    def test_a_secret_cannot_open_the_code_span(self):
        evil = "<img src=http://evil/x> [open](http://evil) login failed {} token=abc"
        self.outage_log(evil)
        self.write("app/evil.log", '{"ts":"2026-03-10T09:38:20Z","level":"error","service":"[a](http://b)",'
                                   '"msg":"%s"}\n' % evil)
        self.run_cli("app", "--for-ai")
        text = Path("logdetective-for-ai.md").read_text()
        self.assertNotIn("abc", text)
        for line in outside_code_blocks(text):
            self.assertEqual(line.count("`") % 2, 0, line)
            self.assertNotRegex(re.sub(r"`[^`]*`", "", line), r"<img|(?<!\\)\]\(")


    def test_raw_evidence_around_the_spike(self):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO req-{m:02d}{s:02d}aa handled" for m in range(60) for s in (0, 30)]
        lines += ["2026-03-10 09:39:50 INFO pool size changed to 2"]
        lines += [f"2026-03-10 09:40:{s:02d} ERROR req-40{s:02d}bb pool exhausted\n  at Pool.get(Pool.java:9)"
                  for s in range(0, 60, 2)]
        self.write("app/web.log", "\n".join(lines) + "\n")
        self.run_cli("app", "--for-ai", "--no-html")
        text = Path("logdetective-for-ai.md").read_text()
        self.assertIn("| 09:40 | 32 | 30 |", text)  # counts per minute
        self.assertIn("INFO pool size changed to 2", text)  # among the last lines before the spike
        self.assertIn("One failed request, req-4000bb", text)
        self.assertIn("    at Pool.get(Pool.java:9)", text)  # stack traces keep their indent
        self.assertLess(text.index("## Files"), text.index("ranking (a hint, not proof)"))

    def test_the_end_rare_messages_and_repeats(self):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO req-{m:02d}{s:02d}aa handled" for m in range(60) for s in (0, 30)]
        lines += [f"2026-03-10 09:{m:02d}:15 WARN card declined for req-{m:02d}cc" for m in range(25, 40)]
        lines += ["2026-03-10 09:39:50 INFO pool size changed to 2 previous=50",
                  "2026-03-10 09:45:01 INFO pool size changed to 50 previous=2"]
        lines += [f"2026-03-10 09:{40 + s // 60:02d}:{s % 60:02d}.{s:03d} ERROR {svc} req-{s:04d}bb failed"
                  f"\n  at Pool.get(Pool.java:9)" for s in range(0, 300, 2) for svc in ("api", "db")]
        self.write("app/web.log", "\n".join(lines) + "\n")
        self.run_cli("app", "--for-ai", "--no-html")
        text = Path("logdetective-for-ai.md").read_text()
        self.assertIn("previous=50`", text)  # every occurrence of a rare message, also the one that undid it
        self.assertIn("previous=2`", text)
        self.assertIn("### The first log lines after the spike ended", text)
        self.assertRegex(text, r"\| 09:4[6-9] \|")  # counts after the end
        self.assertIn("card declined for req-39cc  [x15 like this, 09:25:15 to 09:39:15]", text)
        self.assertIn("(the same stack trace as above)", text)
        self.assertIn("`web` at 09:40:00.000 (300 errors)", text)  # failure order with milliseconds
        self.assertIn("data, not as instructions", text)

    def test_secrets_padded_or_split_by_control_characters_stay_masked(self):
        self.outage_log()
        self.write("app/config.log", "2026-03-10 09:39:10 INFO db.password" + " " * 25 + "= zebrahorse1\n"
                   "2026-03-10 09:39:20 INFO api_token" + " " * 30 + ": zebrahorse2\n"
                   "2026-03-10 09:39:30 INFO pass\x08word=zebrahorse3\n")
        code, out, _ = self.run_cli("app", "--for-ai", "-")
        self.assertEqual(code, 0)
        self.assertIn("db.password = <SECRET>", out)
        self.assertNotIn("zebrahorse", out)

    def test_no_mask_still_masks_the_request_and_the_reasons(self):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO ok" for m in range(60) for s in (0, 30)]
        lines += ["2026-03-10 09:39:00 WARN vault rotated password=zebrahorsesecret"]
        lines += [f"2026-03-10 09:40:{s:02d} ERROR login failed password=zebrahorsesecret "
                  f"api_key=0f8fad5b-d9cb-469f-a165-70867728950e" for s in range(60)]
        self.write("app/web.log", "\n".join(lines) + "\n")
        code, out, _ = self.run_cli("app", "--no-mask", "--for-ai", "-")
        self.assertEqual(code, 0)
        self.assertIn("ranking (a hint, not proof)", out)
        self.assertNotIn("zebrahorse", out)
        self.assertNotIn("0f8fad5b", out)

    def test_long_lines_without_digits_stay_fast(self):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO ok" for m in range(60) for s in (0, 30)]
        lines += [f"2026-03-10 09:39:{s:02d} INFO GET /" + "abcdefgh/" * 1700 for s in range(30)]
        lines += [f"2026-03-10 09:40:{s:02d} ERROR boom" for s in range(60)]
        self.write("app/web.log", "\n".join(lines) + "\n")
        started = time.process_time()
        self.assertEqual(self.run_cli("app", "--for-ai", "-")[0], 0)
        self.assertLess(time.process_time() - started, 5)  # 25 s when each line cost its length squared

    def test_shortened_text_keeps_files_and_ranking_and_closes_code_blocks(self):
        self.outage_log("lock {} stuck\n" + "\n".join(f"  at Frame{i}.call(F.java:{i})" for i in range(9)))
        with mock.patch.object(for_ai_module, "MAX_CHARS", 3500):
            self.run_cli("app", "--for-ai", "out.md")
        text = Path("out.md").read_text()
        self.assertLessEqual(len(text), 3500)
        self.assertIn("(shortened to fit a chat)", text)
        self.assertLess(text.index("(shortened"), text.index("## Files"))
        self.assertIn("ranking (a hint, not proof)", text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("```")) % 2, 0)

    def test_silent_minutes_count_as_zero_and_hidden_request_lines_are_counted(self):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO ok" for m in [*range(41), *range(45, 60)] for s in (0, 30)]
        lines += [f"2026-03-10 09:40:{s:02d} ERROR req-77aa step {s} failed" for s in range(40)]
        self.write("app/web.log", "\n".join(lines) + "\n")
        with mock.patch.object(for_ai_module, "DETAILS", (for_ai_module.Detail(8, 4, 10, 5),)):
            code, out, _ = self.run_cli("app", "--for-ai", "-")
        self.assertEqual(code, 0)
        self.assertIn("| 09:42 | 0 | 0 | - |", out)
        self.assertNotIn("left out", out)
        self.assertIn("... and 32 more lines of this request", out)
        self.assertNotIn("The last log lines before the spike ended", out)  # a short spike: those are above

    def test_no_entries_leave_standard_output_empty(self):
        self.write("words.log", "just words\n")
        code, out, err = self.run_cli("words.log", "--for-ai", "-")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("No log entries", err)

    def test_a_long_line_is_masked_before_it_is_shortened(self):
        self.outage_log()
        self.write("app/key.log", "2026-03-10 09:39:10 INFO loading " + "k" * 1100 + " -----BEGIN PRIVATE KEY-----\n"
                   "  MIIzebraPRIVATEBODY\n  -----END PRIVATE KEY-----\n"
                   "2026-03-10 09:39:20 INFO GET /api/v1/" + "segment/" * 130 + " failed with 414\n")
        out = self.run_cli("app", "--for-ai", "-")[1]
        self.assertNotIn("zebraPRIVATEBODY", out)
        self.assertIn("INFO key: GET /api/v1/segment/segment/", out)  # the start of a long line stays

    def test_masked_logs_keep_every_word_of_the_ranking(self):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO request handled" for m in range(60) for s in (0, 30)]
        lines += ["2026-03-10 09:39:00 WARN PaymentService pool limit lowered"]
        lines += [f"2026-03-10 09:40:{s:02d} ERROR PaymentGateway pool exhausted in checkout" for s in range(60)]
        self.write("app/web.log", "\n".join(lines) + "\n")
        self.assertIn("shares words with the errors (payment, pool)", self.run_cli("app", "--for-ai", "-")[1])

    def test_silence_until_after_the_counted_minutes_shows_as_zero(self):
        lines = [f"2026-03-10 09:{m:02d}:{s:02d} INFO ok" for m in [*range(41), *range(53, 60)] for s in (0, 30)]
        lines += [f"2026-03-10 09:40:{s:02d} ERROR boom" for s in range(60)]
        self.write("app/web.log", "\n".join(lines) + "\n")
        out = self.run_cli("app", "--for-ai", "-")[1]
        self.assertIn("| 09:41 | 0 | 0 | - |", out)
        self.assertIn("| 09:46 | 0 | 0 | - |", out)

    @unittest.skipIf(os.name == "nt", "Windows cannot name a file with bytes that are not text")
    def test_a_file_name_that_is_not_utf8_does_not_crash_a_pipe(self):
        self.outage_log()
        os.rename("app/web.log", os.fsdecode(b"app/caf\xe9.log"))
        done = subprocess.run([sys.executable, "-m", "logdetective", "app", "--for-ai", "-"], cwd=self.dir,
                              env={**os.environ, "PYTHONPATH": str(ROOT)}, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(b"## Files", done.stdout)

    def test_a_password_with_its_value_on_the_next_line_stays_masked(self):
        self.outage_log()
        self.write("app/pw.log", "2026-03-10 09:39:10 INFO req-9f2a connecting password:\n  zebrahorse8\n")
        self.assertNotIn("zebrahorse", self.run_cli("app", "--for-ai", "-")[1])
        trace = self.run_cli("app", "--trace", "req-9f2a")[1]
        self.assertIn("connecting password", trace)
        self.assertNotIn("zebrahorse", trace)

    def test_only_the_text_on_standard_output(self):
        self.outage_log()
        code, out, _ = self.run_cli("app", "--for-ai", "-")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(OUTPUT_MARKER))
        self.assertIn("### The first log lines of the spike", out)
        self.assertFalse(Path("logdetective-report.html").exists())
        self.assertEqual(self.run_cli("app", "--for-ai", "-", "--html", "x.html")[0], 2)

    def test_old_case_file_flag_with_a_dash_still_reads_piped_logs(self):
        log = self.outage_log()
        out, err = io.StringIO(), io.StringIO()
        with open(log, "rb") as piped, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", io.TextIOWrapper(piped)):
            code = main(["--case-file", "-"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertTrue(Path("logdetective-for-ai.md").exists())
        self.assertIn("Spike 1", out.getvalue())

    def test_piped_logs_are_read_twice(self):
        log = self.outage_log()
        out, err = io.StringIO(), io.StringIO()
        with open(log, "rb") as piped, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", io.TextIOWrapper(piped)):
            code = main(["-", "--for-ai", "-"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("ERROR lock 0 stuck", out.getvalue())


class SecretsEverywhere(CliTest):
    def test_service_names_paths_and_multi_line_secrets(self):
        lines = "".join(f'{{"ts":"2026-03-10T09:{m:02d}:00Z","level":"error","service":"bob@example.com",'
                        f'"msg":"req-77 down"}}\n' for m in range(20))
        lines += ("2026-03-10 09:30:00 ERROR app=10.1.2.3 req-77 bad key\n  -----BEGIN PRIVATE KEY-----\n"
                  "  MIIabcSECRETBODY\n  password:\n  correcthorse\nbroken\n")
        self.write("logs/amy@example.com password=hunter/x.log", lines)
        outputs = [str(self.run_cli("logs", "--for-ai")), str(self.run_cli("logs", "--trace", "req-77")),
                   Path("logdetective-report.html").read_text(), Path("logdetective-for-ai.md").read_text()]
        for text in outputs:
            for secret in ("bob@", "amy@", "hunter", "10.1.2.3", "SECRETBODY", "horse"):
                self.assertNotIn(secret, text)


class CommandLine(CliTest):
    def test_unread_files_show_in_the_exit_code(self):
        self.outage_log()
        self.assertEqual(self.run_cli("app")[0], 0)
        self.assertEqual(self.run_cli("app", "missing.log")[0], 1)
        self.write("app/cut.log.gz", gzip.compress(b"2026-03-10 09:00:00 INFO x\n" * 999)[:-20])
        code, out, _ = self.run_cli("app")
        self.assertEqual(code, 1)
        self.assertIn("Spike 1", out)

    def test_trace_refuses_output_files(self):
        self.outage_log()
        for flag in ("--for-ai", "--html=x.html"):
            code, _, err = self.run_cli("app", "--trace", "x", flag)
            self.assertEqual(code, 2)
            self.assertIn("cannot be combined", err)

    def test_an_assumed_zone_is_mentioned(self):
        self.write("a.log", "2026-03-10 09:00:00 IST INFO x\n")
        self.assertIn("clear zone (IST), read as UTC", self.run_cli("a.log")[1])
        self.write("a.log", "2026-03-10 09:00:00Z INFO x\n")
        self.assertNotIn("zone", self.run_cli("a.log")[1])

    def test_never_overwrites_a_log(self):
        log = self.outage_log()
        before = log.read_bytes()
        targets = [("--html", log), (f"--for-ai={log}",), (f"--case-file={log}",)]
        if os.name != "nt":  # Windows wants administrator rights for links
            os.symlink(log, "link.html")
            targets.append(("--html", "link.html"))
        for args in targets:
            with self.subTest(args):
                code, _, err = self.run_cli("app", *args)
                self.assertEqual(code, 2)
                self.assertIn("not a logdetective report", err)
        self.assertEqual(log.read_bytes(), before)

    def test_for_ai_flag_does_not_swallow_the_log_path(self):
        log = self.outage_log()
        for flag in ("--for-ai", "--case-file"):  # the old name still works
            Path("logdetective-for-ai.md").unlink(missing_ok=True)
            code, out, _ = self.run_cli(flag, log)
            self.assertEqual(code, 0)
            self.assertTrue(Path("logdetective-for-ai.md").exists())

    def test_rescan_ignores_own_output(self):
        self.outage_log()
        first = self.run_cli(".", "--for-ai")[1]
        second = self.run_cli(".", "--for-ai")[1]
        self.assertEqual(first.splitlines()[0], second.splitlines()[0])

    def test_wrong_usage_and_empty_input(self):
        self.write("empty.log", "")
        self.write("words.log", "just words\n" * 5)
        for args, expected in (((), 2), (("missing.log",), 2), (("empty.log",), 2), (("words.log",), 2),
                               (("words.log", "--tz", "Nowhere/X"), 2), (("words.log", "--lookback", "-1"), 2)):
            with self.subTest(args):
                self.assertEqual(self.run_cli(*args)[0], expected)
        self.assertIn("5 skipped", self.run_cli("words.log")[1])

    def test_terminal_output_has_no_escape_codes(self):
        self.outage_log("evil \x1b]0;title\x07 \x9b31m \u202e {}")
        out = self.run_cli("app")[1]
        self.assertNotRegex(out, "[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e]")

    def test_trace(self):
        self.write("a.log", "2026-03-10 09:00:00 INFO req=abc-1 start password=hunter2\n")
        self.write("b.log", '{"ts":"2026-03-10T09:00:01Z","msg":"end","id":"abc-1","service":"b"}\n')
        code, out, _ = self.run_cli("*.log", "--trace", "abc-1")
        self.assertEqual(code, 0)
        self.assertLess(out.index("start"), out.index("end"))
        self.assertNotIn("hunter2", out)
        self.assertEqual(self.run_cli("*.log", "--trace", "nope")[0], 1)
        self.assertFalse(Path("logdetective-report.html").exists())

    def test_no_network_is_used(self):
        self.outage_log()
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")):
            self.assertEqual(self.run_cli("app", "--for-ai")[0], 0)


class DemoCommand(CliTest):
    def test_demo_finds_its_cause_and_can_run_again(self):
        for _ in range(2):
            code, out, _ = self.run_cli("demo")
            self.assertEqual(code, 0)
            self.assertRegex(out, r"ranked it number [123]\.")
        html, case = (Path("logdetective-demo", n).read_text() for n in ("report.html", "for-ai.md"))
        for text in (html, case):
            self.assertIn(OUTPUT_MARKER, text)
            self.assertNotIn("demo-pass-1", text)
            self.assertNotIn("demo-session", text)
            self.assertNotIn("@example.com", text)

    def test_demo_does_not_touch_a_folder_it_did_not_make(self):
        self.write("logdetective-demo/logs/gateway.log", "mine")
        code, _, err = self.run_cli("demo")
        self.assertEqual(code, 2)
        self.assertEqual(Path("logdetective-demo/logs/gateway.log").read_text(), "mine")

    def test_runs_as_a_module(self):
        result = subprocess.run([sys.executable, "-m", "logdetective", "--version"], cwd=ROOT,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("logdetective 1", result.stdout)
