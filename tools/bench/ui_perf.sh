#!/bin/bash
# Launch the local Linux desktop benchmark with the project's Python.
set -euo pipefail
bench_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$bench_dir/../lib/python_env.sh"
if [[ "$PYTHON_BIN" != /* || ! -x "$PYTHON_BIN" ]]; then
    printf 'Set PYTHON_BIN to the absolute path of the project venv Python. Received %s\n' "$PYTHON_BIN" >&2
    exit 1
fi

# The single-instance app uses the session bus. Keep its benchmark instance
# separate from any copy the user has open on the same display.
exec dbus-run-session -- "$PYTHON_BIN" -B "$bench_dir/ui_perf.py" "$@"
