#!/usr/bin/env bash
# Run on a dedicated SSH channel. The OS releases the locks on EOF or exit.
set -euo pipefail
umask 077
directory="$HOME/.portillo-remote-locks"
mkdir -p "$directory"
[[ -d "$directory" && -O "$directory" && ! -L "$directory" ]] || exit 1
mode=$(stat -c '%a' "$directory" 2>/dev/null || stat -f '%Lp' "$directory")
[[ "$mode" == 700 ]] || { echo 'Unsafe remote runtime lock directory' >&2; exit 1; }
mkdir -p "$directory/sessions"
[[ -d "$directory/sessions" && ! -L "$directory/sessions" ]] || exit 1
exec 6<"$directory" 7<"$directory/sessions"

# Linux normally supplies flock; macOS can lock the same inherited file
# descriptions via Python. Neither backend creates a stale PID file.
if ! command -v flock >/dev/null; then
  command -v python3 >/dev/null || { echo 'Runtime locking needs flock or python3' >&2; exit 1; }
  flock() {
    python3 -c '
import fcntl, sys
operations = {"-x": fcntl.LOCK_EX, "-xn": fcntl.LOCK_EX | fcntl.LOCK_NB,
              "-s": fcntl.LOCK_SH, "-u": fcntl.LOCK_UN}
try:
    fcntl.flock(int(sys.argv[2]), operations[sys.argv[1]])
except BlockingIOError:
    sys.exit(1)
except OSError as error:
    print(error, file=sys.stderr)
    sys.exit(2)' "$@"
  }
fi

report_sessions() {
  local status
  if flock -xn 7; then
    echo idle
  else
    status=$?
    [[ "$status" == 1 ]] || return "$status"
    echo active
  fi
}

# All transitions take the writer lock. Never wait for sessions to finish
# while holding it: an exiting client needs that same lock to clean up.
flock -x 6
report_sessions
while IFS= read -r operation; do
  case "$operation" in
    join)
      flock -s 7
      flock -u 6
      echo joined ;;
    leave)
      flock -x 6
      flock -u 7
      report_sessions ;;
    *) exit 1 ;;
  esac
done
