"""Advice for working on a remote machine: how to read protected logs and fetch a report."""

from __future__ import annotations

import getpass
import os
import shlex
import shutil
from pathlib import Path

from logdetective.reading.reader import FileStats

JOURNAL_GROUP = "systemd-journal"


def _user() -> str:
    try:
        return os.environ.get("SUDO_USER") or getpass.getuser()
    except (KeyError, OSError):  # a container may run under a number without a name
        return "USER"


def access(stats: list[FileStats], warnings: list[str], arguments: list[str]) -> str:
    """How to read the logs that this user may not read, or ''. `arguments` repeat the scan."""
    denied = [s for s in stats if s.denied and not s.machine]
    if os.name == "nt" or os.geteuid() == 0 or not (
            denied or any("Permission denied" in w for w in warnings)):
        return ""
    # sudo has its own search path, which rarely includes ~/.local/bin.
    program = shutil.which("logdetective") or "logdetective"
    text = f"Some logs need more rights. Run: sudo {shlex.join([program, *arguments])}"
    groups = {name for s in denied if (name := _reading_group(s))}
    if groups:
        text += (f"  Or join the group that may read them: sudo usermod -aG {','.join(sorted(groups))} "
                 f"{_user()}, then log in again.")
    return text


def access_there(stats: list[FileStats]) -> str:
    """The same for logs of other machines."""
    names = sorted({s.machine for s in stats if s.denied and s.machine})
    return (f"Your user may not read some logs on {', '.join(names)}. Connect as a user who may, or install "
            "logdetective there and start it with sudo.") if names else ""


def _reading_group(stats: FileStats) -> str:
    import grp

    if stats.journal:
        return JOURNAL_GROUP
    try:
        info = os.stat(stats.path)
        if info.st_mode & 0o040 and info.st_gid and info.st_gid not in os.getgroups():
            return grp.getgrgid(info.st_gid).gr_name
    except (OSError, KeyError):
        pass
    return ""


def over_ssh() -> bool:
    return bool(os.environ.get("SSH_CONNECTION"))


def fetch(paths: list[Path]) -> str:
    """The command that copies files from this machine to the user's own, or '' when local."""
    parts = os.environ.get("SSH_CONNECTION", "").split()
    if len(parts) != 4 or not paths:
        return ""
    address, port = parts[2], parts[3]
    host = f"{_user()}@" + (f"[{address}]" if ":" in address else address)
    files = " ".join(shlex.quote(f"{host}:{path.absolute().as_posix()}") for path in paths)
    return f"scp {'' if port == '22' else f'-P {port} '}{files} ."
