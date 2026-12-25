"""The project's own rules: how its parts depend on each other, and that the guides for agents are true."""

import ast
import re
import unittest
from pathlib import Path

from logdetective import __version__

ROOT = Path(__file__).resolve().parent.parent
CODE = ROOT / "logdetective"
PARTS = ["redact", "reading", "finding", "output", "window"]  # each may use itself and those before it
TOP = ("cli", "demo", "__main__")
NETWORK = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "imaplib", "poplib", "telnetlib", "xmlrpc",
           "socketserver", "requests", "httpx", "aiohttp"}
HARMLESS = {"urllib.parse"}  # takes addresses apart, but opens none
ALLOWED = {("window/interactive.py", "logdetective.cli")}  # /demo creates the same logs as the command


def imports(path):
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            yield from (name.name for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield "." * node.level + (node.module or "")
            elif node.module == "logdetective":
                yield from (f"logdetective.{name.name}" for name in node.names)
            else:
                yield node.module


def part_of(path):
    return path.relative_to(CODE).parts[0].removesuffix(".py")


def frontmatter(path):
    match = re.match(r"---\n(.*?)\n---\n(.+)", path.read_text("utf-8"), re.S)
    return (dict(re.findall(r"^([\w-]+): *(.*)$", match[1], re.M)), match[2]) if match else ({}, "")


class Code(unittest.TestCase):
    files = sorted(CODE.rglob("*.py"))

    def test_a_part_only_uses_the_parts_before_it(self):
        for path in self.files:
            part = part_of(path)
            if part in TOP or part == "__init__":
                continue
            later = [*PARTS[PARTS.index(part) + 1:], *TOP]
            for name in imports(path):
                with self.subTest(path.relative_to(CODE).as_posix(), uses=name):
                    self.assertFalse(name.startswith("."), "imports name the whole path here")
                    if (path.relative_to(CODE).as_posix(), name) not in ALLOWED and name.startswith("logdetective."):
                        self.assertNotIn(name.split(".")[1], later)

    def test_no_module_can_open_a_network_connection(self):
        for path in self.files:
            used = {n for n in imports(path) if n.split(".")[0] in NETWORK} - HARMLESS
            self.assertEqual(used, set(), path.name)

    def test_other_machines_are_only_reached_when_the_user_names_one(self):
        places = [(path.name, line.strip()) for path in self.files for line in path.read_text("utf-8").splitlines()
                  if re.search(r"\bMachine\(|\bMachine\b.*\bimport\b.* as ", line)]
        self.assertEqual(places, [("interactive.py", "machine = Machine(target)")])

    def test_the_report_never_writes_text_as_html_and_loads_nothing(self):
        page = (CODE / "output/template.html").read_text("utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "<link", " src=", "@import"):
            self.assertNotIn(bad, page)

    def test_every_folder_is_installed(self):
        folders = {".".join(p.parent.relative_to(ROOT).parts) for p in CODE.rglob("*.py")}
        listed = re.search(r"^packages = \[(.*?)\]", (ROOT / "pyproject.toml").read_text("utf-8"), re.M | re.S)
        self.assertEqual(folders, set(re.findall(r'"([\w.]+)"', listed[1])))


@unittest.skipUnless((ROOT / ".claude").is_dir(), "a copy without the guides")
class Guides(unittest.TestCase):
    def test_agents_and_skills_have_a_name_and_a_description(self):
        agents = list(ROOT.glob(".claude/agents/*.md"))
        skills = list(ROOT.glob(".claude/skills/*/SKILL.md"))
        self.assertTrue(agents and skills)
        for path in agents + skills:
            with self.subTest(path.relative_to(ROOT).as_posix()):
                fields, text = frontmatter(path)
                self.assertEqual(fields.get("name"), path.stem if path in agents else path.parent.name)
                self.assertGreater(len(fields.get("description", "")), 40)
                self.assertNotIn(": ", fields["description"], "YAML would not read this as text")
                self.assertTrue(text.strip())

    def test_every_agent_and_skill_that_is_mentioned_exists(self):
        guide = (ROOT / "CLAUDE.md").read_text("utf-8")
        for name in re.findall(r"agent `([\w-]+)`", guide):
            self.assertTrue((ROOT / f".claude/agents/{name}.md").is_file(), name)
        table = guide.split("## Agents and skills")[1]
        for name in re.findall(r"`/([\w-]+)`", table):
            self.assertTrue((ROOT / f".claude/skills/{name}/SKILL.md").is_file(), name)

    def test_rules_apply_to_files_that_exist(self):
        for path in ROOT.glob(".claude/rules/*.md"):
            patterns = re.findall(r'^  - "(.+)"$', path.read_text("utf-8").split("---")[1], re.M)
            self.assertTrue(patterns, path.name)
            for pattern in patterns:
                self.assertTrue(any(ROOT.glob(pattern)), f"{path.name}: {pattern}")

    def test_files_that_are_mentioned_exist(self):
        guides = [ROOT / "CLAUDE.md", ROOT / "README.md", *ROOT.glob("docs/*.md"), *ROOT.glob(".claude/**/*.md")]
        start = r"(?:logdetective|tests|scripts|docs|vendor|\.claude|\.github|reading|finding|output|window)"
        for guide in guides:
            for name in re.findall(rf"`({start}/[\w./-]+)`", guide.read_text("utf-8")):
                if name.startswith(".github") and not (ROOT / ".github").is_dir():
                    continue  # the copy made for Windows
                with self.subTest(guide.name, mentions=name):
                    self.assertTrue((ROOT / name).exists() or (CODE / name).exists())

    def test_the_main_guide_stays_short(self):
        self.assertLess(len((ROOT / "CLAUDE.md").read_text("utf-8").splitlines()), 200)

    def test_this_version_is_in_the_changelog(self):
        self.assertIn(f"\n## {__version__} (", (ROOT / "CHANGELOG.md").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
