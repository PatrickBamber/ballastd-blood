#!/usr/bin/env bash
set -uo pipefail

usage() {
  echo "usage: bash scripts/install-smoke.sh <binary> [<upgrade-binary>]" >&2
  exit 2
}

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

pass() {
  echo "PASS: $*"
}

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  usage
fi
for arg in "$@"; do
  case "$arg" in
    ''|-*) usage ;;
  esac
done

source_binary=$1
upgrade_binary=${2-}

[ -f "$source_binary" ] || fail "binary not found: $source_binary"
if [ -n "$upgrade_binary" ]; then
  [ -f "$upgrade_binary" ] || fail "upgrade binary not found: $upgrade_binary"
fi

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) windows=1; name=ballastd-blood.exe ;;
  *) windows=0; name=ballastd-blood ;;
esac

hash_of() {
  local line
  if command -v sha256sum >/dev/null 2>&1; then
    line=$(sha256sum < "$1") || return 1
  else
    line=$(shasum -a 256 < "$1") || return 1
  fi
  printf '%s\n' "${line%% *}"
}

inode_of() {
  local line
  line=$(ls -di -- "$1") || return 1
  printf '%s\n' "$line" | awk '{print $1}'
}

entry_count() {
  local listing
  listing=$(ls -A -- "$1") || return 1
  if [ -z "$listing" ]; then
    echo 0
  else
    printf '%s\n' "$listing" | wc -l | tr -d ' '
  fi
}

windows_path() {
  powershell.exe -NoProfile -NonInteractive -Command "[Environment]::GetEnvironmentVariable('Path','User'); '--machine--'; [Environment]::GetEnvironmentVariable('Path','Machine')"
}

work=
cleanup() {
  [ -n "$work" ] || return 0
  [ -d "$work" ] || return 0
  case "$work" in
    */ballastd-smoke.*) rm -rf -- "$work" ;;
  esac
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

temp_root=${TMPDIR:-/tmp}
work=$(mktemp -d "${temp_root%/}/ballastd-smoke.XXXXXXXX") || fail "cannot create a temporary directory"
[ -n "$work" ] && [ -d "$work" ] || fail "cannot create a temporary directory"

prefix="$work/prefix with space"
bin="$prefix/bin"
outside="$work/outside"
home="$work/home"
target="$bin/$name"
mkdir -p -- "$bin" "$outside" "$home" || fail "cannot create the sandbox layout"
printf 'sentinel\n' > "$outside/sentinel" || fail "cannot write the sentinel"

outside_listing=$(ls -A -- "$outside") || fail "cannot list the outside directory"
outside_hash=$(hash_of "$outside/sentinel") || fail "cannot hash the sentinel"
source_hash=$(hash_of "$source_binary") || fail "cannot hash the binary"
if [ -n "$upgrade_binary" ]; then
  upgrade_hash=$(hash_of "$upgrade_binary") || fail "cannot hash the upgrade binary"
fi
if [ "$windows" -eq 1 ]; then
  path_before=$(windows_path) || fail "cannot read the User and Machine PATH"
fi

place() {
  local staged="$bin/.$name.staged.$$"
  cp -- "$1" "$staged" || fail "cannot copy $1 into the prefix"
  chmod 755 "$staged" || fail "cannot make the staged binary executable"
  mv -f -- "$staged" "$target" || fail "cannot rename the staged binary to $target"
}

check_version() {
  local out status
  out=$(
    if [ "$windows" -eq 1 ]; then
      child_home=$(cygpath -w "$home") || exit 125
    else
      child_home=$home
    fi
    export HOME="$child_home" USERPROFILE="$child_home" APPDATA="$child_home" LOCALAPPDATA="$child_home"
    export XDG_CONFIG_HOME="$child_home" XDG_DATA_HOME="$child_home" XDG_CACHE_HOME="$child_home"
    export XDG_STATE_HOME="$child_home" XDG_RUNTIME_DIR="$child_home"
    "$target" --version
  )
  status=$?
  [ "$status" -eq 0 ] || fail "$1: --version exited $status"
  out=${out%$'\r'}
  local pattern='^ballastd-blood [0-9]+\.[0-9]+\.[0-9]+$'
  [[ $out =~ $pattern ]] || fail "$1: unexpected --version output: $out"
  version=$out
}

[ ! -e "$target" ] || fail "install: target already exists"
place "$source_binary"
check_version install
installed_hash=$(hash_of "$target") || fail "install: cannot hash the installed file"
[ "$installed_hash" = "$source_hash" ] || fail "install: installed hash differs from the source"
pass "install ($version)"

new_binary=$upgrade_binary
if [ -z "$new_binary" ]; then
  new_binary="$work/upgrade-$name"
  cp -- "$source_binary" "$new_binary" || fail "upgrade: cannot make the second copy"
  if [ "$windows" -eq 1 ]; then
    printf 'smoke-upgrade' >> "$new_binary" || fail "upgrade: cannot alter the second copy"
  fi
  upgrade_hash=$(hash_of "$new_binary") || fail "upgrade: cannot hash the second copy"
fi

if [ "$windows" -eq 1 ]; then
  [ "$upgrade_hash" != "$installed_hash" ] || fail "upgrade: upgrade binary is identical to the installed one, replacement cannot be proven"
else
  ln "$target" "$work/old-inode" || fail "upgrade: cannot hard link the old file"
  old_inode=$(inode_of "$work/old-inode") || fail "upgrade: cannot read the old inode"
fi

place "$new_binary"
new_hash=$(hash_of "$target") || fail "upgrade: cannot hash the installed file"
[ "$new_hash" = "$upgrade_hash" ] || fail "upgrade: installed hash differs from the upgrade binary"
if [ "$windows" -eq 1 ]; then
  for entry in "$bin"/* "$bin"/.[!.]* "$bin"/..?*; do
    [ -f "$entry" ] || continue
    entry_hash=$(hash_of "$entry") || fail "upgrade: cannot hash $entry"
    [ "$entry_hash" != "$installed_hash" ] || fail "upgrade: the old binary is still in the prefix: $entry"
  done
  proof="hash changed"
else
  new_inode=$(inode_of "$target") || fail "upgrade: cannot read the new inode"
  [ "$new_inode" != "$old_inode" ] || fail "upgrade: inode did not change"
  proof="inode changed"
fi
check_version upgrade
count=$(entry_count "$bin") || fail "upgrade: cannot list the prefix"
[ "$count" = 1 ] || fail "upgrade: expected exactly one file in the prefix, found $count"
pass "upgrade ($version, $proof, one file in the prefix)"

rm -f -- "$target" || fail "uninstall: cannot remove the binary"
[ ! -e "$target" ] || fail "uninstall: the binary is still there"
count=$(entry_count "$bin") || fail "uninstall: cannot list the prefix"
[ "$count" = 0 ] || fail "uninstall: the prefix is not empty"
rmdir -- "$bin" "$prefix" || fail "uninstall: cannot remove the prefix"
[ ! -e "$prefix" ] || fail "uninstall: the prefix is still there"
pass "uninstall"

now=$(ls -A -- "$outside") || fail "cannot list the outside directory"
[ "$now" = "$outside_listing" ] || fail "the outside directory listing changed"
now=$(hash_of "$outside/sentinel") || fail "cannot hash the sentinel"
[ "$now" = "$outside_hash" ] || fail "the outside sentinel changed"
count=$(entry_count "$home") || fail "cannot list the home directory"
[ "$count" = 0 ] || fail "the binary wrote into the home directory"
now=$(hash_of "$source_binary") || fail "cannot hash the binary"
[ "$now" = "$source_hash" ] || fail "the source binary changed"
if [ -n "$upgrade_binary" ]; then
  now=$(hash_of "$upgrade_binary") || fail "cannot hash the upgrade binary"
  [ "$now" = "$upgrade_hash" ] || fail "the upgrade binary changed"
fi
checked="outside, home and source unchanged"
if [ "$windows" -eq 1 ]; then
  path_after=$(windows_path) || fail "cannot read the User and Machine PATH"
  [ "$path_after" = "$path_before" ] || fail "the User or Machine PATH changed"
  checked="$checked, User and Machine PATH unchanged"
fi
pass "nothing outside touched ($checked)"

cleanup || fail "cannot remove the temporary directory $work"
[ ! -e "$work" ] || fail "the temporary directory is still there: $work"
pass "temporary directory removed"
echo "install smoke passed"
