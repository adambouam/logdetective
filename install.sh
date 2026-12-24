#!/bin/sh
# Installs logdetective for the current user on Linux and WSL. No root needed.
#   ./install.sh              install or update
#   ./install.sh --uninstall  remove everything it installed
#   ./install.sh --to USER@VM...              install on other Linux machines over SSH
#   ./install.sh --uninstall --to USER@VM...  remove it there
#
# A VM needs no internet: if it lacks Python 3.11+, this computer downloads one and sends it.
# Uses Python 3.11+ if the machine has it. If not, it downloads a private copy with uv
# (https://docs.astral.sh/uv) into its own folder; the system's Python is never touched.
# LOGDETECTIVE_NO_PATH=1 leaves the shell start-up file alone.
# LOGDETECTIVE_PRIVATE_PYTHON=1 always uses the private copy.
# LOGDETECTIVE_SSH="ssh -p 2222 -i key" sets the SSH command for --to.
set -eu

SOURCE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
APP="${XDG_DATA_HOME:-$HOME/.local/share}/logdetective"
BIN="$HOME/.local/bin"
LAUNCHER="$BIN/logdetective"
MARK="# added by logdetective"
OURS=".installed-by-logdetective"  # lets --uninstall clean up after a failed install too
TEMP=""

say() { printf '%s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
cleanup() {
    [ -z "$TEMP" ] || {
        if [ -n "${CONNECTED:-}" ]; then
            for vm in $CONNECTED; do ssh_to "$vm" -O exit >/dev/null 2>&1 || true; done
        fi
        rm -rf "$TEMP"
    }
}
trap cleanup EXIT
trap 'exit 130' INT TERM
is_ours() { [ -f "$1" ] && grep -q "$MARK" "$1"; }

rc_file() {
    case "$(basename -- "${SHELL:-sh}")" in
        zsh) say "${ZDOTDIR:-$HOME}/.zshrc" ;;
        bash) say "$HOME/.bashrc" ;;
        fish) say "${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d/logdetective.fish" ;;
        *) say "$HOME/.profile" ;;
    esac
}

uninstall() {
    if is_ours "$LAUNCHER"; then rm -f "$LAUNCHER"; fi
    if [ -f "$APP/logdetective.pyz" ] || [ -f "$APP/$OURS" ]; then rm -rf "$APP"; fi
    TEMP=$(mktemp -d)
    fish="${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d/logdetective.fish"
    # Every shell's file, not only the current one: it may have been installed from another.
    for rc in "$HOME/.bashrc" "$HOME/.profile" "$HOME/.zshrc" "${ZDOTDIR:-$HOME}/.zshrc" "$fish"; do
        if is_ours "$rc"; then
            grep -v "$MARK" "$rc" > "$TEMP/rc" || true
            cat "$TEMP/rc" > "$rc"  # keeps the file's permissions and links
        fi
    done
    if [ -f "$fish" ] && [ ! -s "$fish" ]; then rm -f "$fish"; fi  # only this script writes it
    say "logdetective was removed."
}

real_python() {  # the Python behind a virtual environment, which may be deleted one day
    "$1" -I -c 'import sys; print(getattr(sys, "_base_executable", "") or sys.executable)' 2>/dev/null
}

good_python() {
    "$1" -I -c 'import sys, json, ssl, zipapp, zlib; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1
}

find_python() {
    names="python3 python3.14 python3.13 python3.12 python3.11 python"
    if [ "${LOGDETECTIVE_PRIVATE_PYTHON:-}" = 1 ]; then names=""; fi
    for name in $names; do
        path=$(command -v "$name" 2>/dev/null) || continue
        real=$(real_python "$path") || continue
        if [ -x "$real" ]; then path=$real; fi
        if good_python "$path"; then say "$path"; return 0; fi
    done
    for path in "$APP"/python/*/bin/python3; do  # from an earlier install
        if [ -x "$path" ] && good_python "$path"; then say "$path"; return 0; fi
    done
    return 1
}

get_uv() {  # the tool that downloads Python; it stays in the temporary folder
    [ ! -x "$TEMP/uv/uv" ] || return 0
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --proto '=https' https://astral.sh/uv/install.sh -o "$TEMP/uv.sh" >&2 || return 1
    elif command -v wget >/dev/null 2>&1; then
        wget -q https://astral.sh/uv/install.sh -O "$TEMP/uv.sh" >&2 || return 1
    else
        say "Neither curl nor wget is available to download it." >&2
        return 1
    fi
    UV_UNMANAGED_INSTALL="$TEMP/uv" sh "$TEMP/uv.sh" >/dev/null 2>"$TEMP/uv.log" || { cat "$TEMP/uv.log" >&2; return 1; }
}

download_python() {
    say "Downloading a private copy of Python (about 35 MB)..." >&2
    get_uv || return 1
    UV_PYTHON_INSTALL_DIR="$APP/python" UV_CACHE_DIR="$TEMP/cache" UV_PYTHON_INSTALL_BIN=0 \
        "$TEMP/uv/uv" python install --no-config 3.13 >&2 || return 1
    for path in "$APP"/python/*/bin/python3; do
        if [ -x "$path" ] && good_python "$path"; then say "$path"; return 0; fi
    done
    return 1
}

ssh_to() {  # HOST [OPTIONS]: one shared connection per machine, so a password is asked for once
    vm=$1; shift
    # shellcheck disable=SC2086  # LOGDETECTIVE_SSH may hold options
    ${LOGDETECTIVE_SSH:-ssh} -o ControlMaster=auto -o "ControlPath=$TEMP/%C" -o ControlPersist=60 "$@" "$vm"
}
run_on() {  # HOST COMMAND, with the standard input passed on
    vm=$1; shift
    # shellcheck disable=SC2086
    ${LOGDETECTIVE_SSH:-ssh} -o ControlMaster=auto -o "ControlPath=$TEMP/%C" -o ControlPersist=60 "$vm" "$@"
}

# Runs on the VM. Its login may print other text, so the answer is marked.
PROBE='
libc=gnu
if ldd --version 2>&1 | grep -qi musl || ls /lib/ld-musl-* >/dev/null 2>&1; then libc=musl; fi
python=no
for p in python3 python3.14 python3.13 python3.12 python3.11 python \
        "${XDG_DATA_HOME:-$HOME/.local/share}"/logdetective/python/*/bin/python3; do
    if "$p" -I -c "import sys, json, ssl, zipapp, zlib; sys.exit(sys.version_info < (3, 11))" >/dev/null 2>&1; then
        python=yes; break
    fi
done
echo "logdetective-probe $(uname -s) $(uname -m) $libc $python"'
# Runs on the VM with the archive as its input. Everything stays inside the app folder.
RECEIVE='set -e
app="${XDG_DATA_HOME:-$HOME/.local/share}/logdetective"
mkdir -p "$app"; : > "$app/.installed-by-logdetective"
new="$app/incoming.$$"; trap "rm -rf \"$new\"" EXIT; mkdir "$new"
tar xzf - -C "$new"
if [ -d "$new/python" ]; then rm -rf "$app/python"; mv "$new/python" "$app/python"; fi
sh "$new/logdetective/install.sh"'

python_for() {  # ARCHITECTURE LIBC: prints the folder with a Python for that kind of machine
    folder="$TEMP/python-$1-$2"
    if [ ! -d "$folder" ]; then
        say "Downloading Python for it on this computer (about 35 MB)..." >&2
        get_uv || return 1
        UV_PYTHON_INSTALL_DIR="$folder" UV_CACHE_DIR="$TEMP/cache" UV_PYTHON_INSTALL_BIN=0 \
            "$TEMP/uv/uv" python install --no-config "cpython-3.13-linux-$1-$2" >&2 || { rm -rf "$folder"; return 1; }
        rm -rf "$folder/.temp" "$folder/.lock" "$folder/.gitignore"
        for link in "$folder"/*; do  # uv adds a link with this computer's own path
            if [ -L "$link" ]; then rm "$link"; fi
        done
    fi
    say "$folder"
}

install_on() {
    host=$1
    say "== $host"
    answer=$(say "$PROBE" | run_on "$host" sh) || fail "cannot connect to $host"
    # shellcheck disable=SC2046  # four words
    set -- $(say "$answer" | sed -n 's/^logdetective-probe //p')
    [ $# -eq 4 ] || fail "$host gave no usable answer; it needs a normal shell"
    [ "$1" = Linux ] || fail "$host runs $1; only Linux machines are supported"
    send="$TEMP/send"
    rm -rf "$send"; mkdir -p "$send/logdetective"
    for part in install.sh logdetective scripts vendor; do cp -R "$SOURCE/$part" "$send/logdetective/"; done
    if [ "$4" = no ]; then
        say "It has no Python 3.11 or newer."
        case "$2" in
            x86_64|amd64) kind=x86_64 ;;
            aarch64|arm64) kind=aarch64 ;;
            *) fail "there is no ready-made Python for its processor ($2); install Python 3.11+ there first" ;;
        esac
        folder=$(python_for "$kind" "$3") || fail "could not download Python for $host"
        cp -R "$folder" "$send/python"
    fi
    say "Sending..."
    tar czf - -C "$send" . | run_on "$host" "sh -c '$RECEIVE'" || fail "the installation on $host did not finish"
    say "Open it from here with:  ${LOGDETECTIVE_SSH:-ssh} -t $host '~/.local/bin/logdetective'"
    say ""
}

ACTION=install
if [ "${1:-}" = --uninstall ]; then ACTION=uninstall; shift; fi
case "${1:-}" in
    --to)
        shift
        [ $# -gt 0 ] || fail "write where to install, such as: --to me@my-vm"
        TEMP=$(mktemp -d)
        CONNECTED="" FAILED=""
        for target in "$@"; do
            case "$target" in -*|*[!A-Za-z0-9@._:%/-]*) fail "not a machine name: $target" ;; esac
        done
        for target in "$@"; do
            CONNECTED="$CONNECTED $target"
            if [ $ACTION = uninstall ]; then
                say "== $target"
                run_on "$target" "sh -s -- --uninstall" < "$SOURCE/install.sh" || FAILED="$FAILED $target"
            else
                (install_on "$target") || FAILED="$FAILED $target"
            fi
        done
        [ -z "$FAILED" ] || fail "not done on:$FAILED"
        exit 0 ;;
    "") if [ $ACTION = uninstall ]; then uninstall; exit 0; fi ;;
    *) fail "unknown option: $1 (use --uninstall or --to USER@VM)" ;;
esac

[ -f "$SOURCE/logdetective/cli.py" ] || fail "run this from the logdetective project folder"
if [ -e "$LAUNCHER" ] && ! is_ours "$LAUNCHER"; then
    fail "$LAUNCHER already exists and is another program"
fi
mkdir -p "$APP" "$BIN"
: > "$APP/$OURS"
TEMP=$(mktemp -d)

PYTHON=$(find_python) || PYTHON=$(download_python) ||
    fail "could not get Python. Check the internet connection, or install Python 3.11+ and run this again."
say "Using $("$PYTHON" --version) at $PYTHON"

"$PYTHON" -I "$SOURCE/scripts/build_pyz.py" "$APP/logdetective.pyz"
quote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
{
    say "#!/bin/sh"
    say "$MARK"
    say "exec $(quote "$PYTHON") -I $(quote "$APP/logdetective.pyz") \"\$@\""
} > "$TEMP/launcher"
chmod 755 "$TEMP/launcher"
mv -f "$TEMP/launcher" "$LAUNCHER"

say "Checking the installation with the built-in demo..."
"$LAUNCHER" demo --out "$TEMP/demo" > "$TEMP/check.log" 2>&1 || { cat "$TEMP/check.log" >&2; fail "the self-check failed"; }

NEXT="logdetective"
case ":$PATH:" in
    *":$BIN:"*) ;;
    *)
        if [ "${LOGDETECTIVE_NO_PATH:-}" = 1 ]; then
            NEXT="$LAUNCHER"
        else
            rc=$(rc_file)
            mkdir -p "$(dirname -- "$rc")"
            if ! is_ours "$rc"; then
                case "$rc" in
                    *.fish) printf 'fish_add_path "$HOME/.local/bin" %s\n' "$MARK" >> "$rc" ;;
                    *) printf '\nexport PATH="$HOME/.local/bin:$PATH" %s\n' "$MARK" >> "$rc" ;;
                esac
            fi
            say "Added $BIN to your PATH in $rc. Open a new terminal to use it."
        fi ;;
esac
say ""
say "logdetective is installed and working. Start it with: $NEXT"
