#!/bin/sh
# From WSL: run the tests with a Python installed on Windows, on a temporary copy of the project.
#   scripts/test_windows.sh [the same words as scripts/test.py]
# WINDOWS_PYTHON=/mnt/c/.../python.exe chooses the Python.
set -eu
cd "$(dirname "$0")/.."
command -v wslpath >/dev/null 2>&1 || { echo "This needs WSL." >&2; exit 2; }
python=${WINDOWS_PYTHON:-}
# Not the "py" launcher: it may install a Python by itself.
for path in /mnt/c/Users/*/AppData/Local/Python/pythoncore-3.*/python.exe \
        /mnt/c/Users/*/AppData/Local/Programs/Python/Python3*/python.exe "/mnt/c/Program Files"/Python3*/python.exe; do
    [ -n "$python" ] || [ ! -f "$path" ] || python=$path
done
[ -n "$python" ] || { echo "No Python found on Windows. Set WINDOWS_PYTHON." >&2; exit 2; }
temp=$(wslpath "$(cd /mnt/c && cmd.exe /c 'echo %TEMP%' 2>/dev/null | tr -d '\r')")
copy=$(mktemp -d "$temp/logdetective-test.XXXXXX")
trap 'rm -rf "$copy"' EXIT INT TERM
cp -R logdetective tests vendor scripts pyproject.toml install.sh install.ps1 install.bat README.md "$copy/"
[ ! -d docs ] || cp -R docs CLAUDE.md CHANGELOG.md .claude "$copy/"
echo "Testing with $("$python" --version | tr -d '\r') on Windows"
cd "$copy"
# The drives of Windows are slow from here, and fewer jobs keep the timing tests reliable.
"$python" scripts/test.py --jobs 6 "$@" </dev/null | tr -d '\r' > result.txt || true
cat result.txt
tail -n 1 result.txt | grep -q "all OK$"
