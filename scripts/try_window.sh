#!/bin/sh
# Use the real window in a hidden terminal (tmux) and print what is on the screen.
#   scripts/try_window.sh 100x30 [LOG...] -- KEY...
# A KEY is a name tmux knows (Enter, Escape, Tab, Up, C-c, PageUp), or text to type.
# "sleep:2" waits, "screen" prints the screen at that moment. It is always printed at the end.
#   scripts/try_window.sh 100x30 logs/ -- /files Enter screen Escape '!ls' Enter
# LOGDETECTIVE="logdetective" tries the installed copy. COLORS=1 keeps the color codes.
set -eu
project=$(cd "$(dirname "$0")/.." && pwd)
command -v tmux >/dev/null 2>&1 || { echo "This needs tmux." >&2; exit 2; }
size=${1:?"a size such as 100x30 is needed"}; shift
command=${LOGDETECTIVE:-"env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH='$project' python3 -m logdetective"}
command="$command -i"
while [ $# -gt 0 ] && [ "$1" != -- ]; do
    command="$command '$(printf %s "$1" | sed "s/'/'\\\\''/g")'"; shift
done
[ $# -eq 0 ] || shift
name="logdetective-try-$$"  # a server of its own, so nobody's sessions are touched
t() { tmux -L "$name" -f /dev/null "$@"; }
trap 't kill-server 2>/dev/null || true' EXIT INT TERM
show() { if [ -n "${COLORS:-}" ]; then t capture-pane -p -e -N; else t capture-pane -p; fi; }
settled() {  # wait until nothing moves on the screen, at most 60 seconds
    tries=0; before=
    while [ $tries -lt 120 ]; do
        sleep 0.5; now=$(t capture-pane -p) || { echo "The window closed."; exit 1; }
        [ "$now" != "$before" ] || return 0
        before=$now; tries=$((tries + 1))
    done
}
t new-session -d -x "${size%x*}" -y "${size#*x}" "$command"
sleep 1; settled
for key in "$@"; do
    case $key in
        sleep:*) sleep "${key#sleep:}"; continue ;;
        screen) show; printf '\n%s\n\n' "=================="; continue ;;
        Enter|Escape|Tab|BTab|Up|Down|Left|Right|Home|End|PageUp|PageDown|BSpace|DC|C-?|S-Up|S-Down) t send-keys "$key" ;;
        *) t send-keys -l -- "$key" ;;
    esac
    settled
done
show
