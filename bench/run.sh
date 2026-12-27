#!/bin/sh
set -eu
OUT=$1
shift
ROOT=$(cd "$(dirname "$0")/.." && pwd)
exec systemd-run --quiet --user --scope --collect -p Delegate=yes --unit="bbtest-bench-$$" \
  python3 "$ROOT/bench/bench.py" --out "$OUT" --work "$ROOT/.tmp/bench" "$@"
