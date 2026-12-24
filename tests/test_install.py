import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(sys.platform.startswith("linux"), "install.sh is for Linux and WSL")
class LinuxInstaller(unittest.TestCase):
    """Runs install.sh with a throwaway home folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)

    def run_installer(self, *args, shell="/bin/bash", path="/usr/bin:/bin"):
        return subprocess.run(["sh", ROOT / "install.sh", *args], capture_output=True, text=True,
                              timeout=120, env={"HOME": str(self.home), "SHELL": shell, "PATH": path})

    def left_over(self):
        return [p for p in self.home.rglob("*") if p.is_file() and p.name not in (".bashrc", "python3")]

    @unittest.skipIf(sys.prefix != sys.base_prefix, "needs a normal Python")
    def test_virtual_environment_is_not_used_and_uninstall_works_from_another_shell(self):
        bashrc = self.home / ".bashrc"
        bashrc.write_text("alias ll='ls -l'\n")
        venv = self.home / "venv/bin"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", venv.parent], check=True)
        done = self.run_installer(path=f"{venv}:/usr/bin:/bin")
        self.assertEqual(done.returncode, 0, done.stderr)
        launcher = self.home / ".local/bin/logdetective"
        self.assertNotIn(str(venv), launcher.read_text())
        self.assertIn("added by logdetective", bashrc.read_text())
        shutil.rmtree(venv.parent)
        self.assertEqual(self.run_installer("--uninstall", shell="/bin/zsh").returncode, 0)
        self.assertNotIn("logdetective", bashrc.read_text())
        self.assertIn("alias ll", bashrc.read_text())
        self.assertEqual(self.left_over(), [])

    def test_uninstall_cleans_up_after_a_failed_install(self):
        tools = self.home / "bin"  # everything the script needs, except Python and a downloader
        tools.mkdir()
        for name in ("sh", "dirname", "basename", "mkdir", "mktemp", "rm", "grep", "cat", "sed"):
            os.symlink(shutil.which(name, path="/usr/bin:/bin"), tools / name)
        failed = self.run_installer(path=str(tools))
        self.assertEqual(failed.returncode, 1)
        self.assertIn("could not get Python", failed.stderr)
        app = self.home / ".local/share/logdetective"
        (app / "python").mkdir()
        self.run_installer("--uninstall")
        self.assertFalse(app.exists())
