#!/bin/bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
HOME_DIR=${BLOOD_SANDBOX_HOME:-$HOME/.cache/ballastd-blood-toolchain}
[ -x "$HOME_DIR/.blood/bin/blood" ] || { echo "no toolchain copy at $HOME_DIR" >&2; exit 2; }
mkdir -p "$ROOT/.tmp/t"
HIDE=()
if [ -d "$ROOT/.git" ]; then HIDE=(--tmpfs /work/.git:ro,size=1m)
elif [ -e "$ROOT/.git" ]; then HIDE=(-v /dev/null:/work/.git:ro); fi
exec docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --pids-limit 512 --memory 12g \
  --user "$(id -u):$(id -g)" --cpuset-cpus "${SANDBOX_CPUS:-0-9}" \
  --tmpfs /tmp:rw,nosuid,nodev,size=1g --tmpfs /usr/local:ro,size=1m \
  -v /usr:/usr:ro -v /etc/alternatives:/etc/alternatives:ro -v /etc/ld.so.cache:/etc/ld.so.cache:ro \
  -v "$ROOT:/work" -v "$HOME_DIR:/toolchain" "${HIDE[@]}" \
  -e HOME=/toolchain -e BLOOD_HOME=/toolchain/.blood -e TMPDIR=/work/.tmp/t \
  -e LANG=C.UTF-8 -e PYTHONDONTWRITEBYTECODE=1 \
  -e PATH=/toolchain/.blood/bin:/usr/bin:/bin \
  -w /work ubuntu:24.04 "$@"
