#!/bin/bash
# Repository hygiene for CI and for the pre-publish audit.
# Scans every tracked file, binary files included, and checks licence, notices and commit identity.
# GitHub commits a merge made on its site as noreply@github.com. That address may commit, but not be an author.
# Each pattern uses a bracket expression so that this script does not match itself.
set -uo pipefail
history=0
allow_shallow=0
for arg in "$@"; do
  case "$arg" in
    --history) history=1 ;;
    --allow-shallow) allow_shallow=1 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done
if [ "$allow_shallow" = 1 ] && [ "$history" = 0 ]; then echo "--allow-shallow is only valid with --history" >&2; exit 2; fi
cd "$(git rev-parse --show-toplevel)" || exit 2
fail=0

labels=()
patterns=()
in_paths=()
rule() { labels+=("$1"); patterns+=("$2"); in_paths+=("$3"); }
rule "no personal email addresses" '@gmai[l]\.com' no
rule "no personal paths" '/User[s]/[A-Za-z]|/hom[e]/[a-z]|[A-Za-z]:\\User[s]|[A-Za-z]:\\wor[k]' yes
rule "no LAN or tailnet addresses" '(^|[^0-9.])(100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+|192\.16[8]\.[0-9]+\.[0-9]+|10\.[0-9]+\.[0-9]+\.[0-9]+|17[2]\.(1[6-9]|2[0-9]|3[01])\.[0-9]+\.[0-9]+)|fd7a:115c:a1e[0]:' no
rule "no confidential organisation names" '***REMOVED***|***REMOVED***|***REMOVED***' yes
rule "no machine names" '***REMOVED***|***REMOVED***|***REMOVED***|***REMOVED***' yes
rule "no keys or tokens" 'gh[pousr]_[A-Za-z0-9]{20,}|github_pa[t]_[A-Za-z0-9_]{20,}|s[k]-[A-Za-z0-9]{20,}|s[k]-(ant|proj)-[A-Za-z0-9_-]{20,}|xo[x][a-z]-[A-Za-z0-9-]{10,}|AIz[a][0-9A-Za-z_-]{35}|AKI[A][0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KE[Y]' no

raw_data='\.(csv|tsv|jsonl|ndjson|parquet)$'
email='[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
noreply='22056888+PatrickBamber@users.noreply.github.com'
merger='noreply@github.com'

die() { echo "FAIL history not scanned: $*" >&2; exit 2; }

found() { echo "FAIL $1: $2"; fail=1; }

matches() {
  local rc=0
  grep -a -n -i -E -e "$1" "$2" > "$tmp/matched" || rc=$?
  [ "$rc" -le 1 ] || die "grep failed"
  cut -d: -f1 "$tmp/matched" > "$tmp/numbers" || die "cut failed"
  awk 'FILENAME == ARGV[1] { want[$1]; next } FNR in want' "$tmp/numbers" "$3" > "$tmp/where" || die "awk failed"
}

blob_grep() {
  local i rc
  : > "$tmp/raw"
  for ((i = 0; i < ${#blobs[@]}; i += 400)); do
    rc=0
    git grep --no-color -a -n -i -E "$@" "${blobs[@]:i:400}" -- >> "$tmp/raw" || rc=$?
    [ "$rc" -le 1 ] || die "git grep failed"
  done
}

other_emails() {
  awk '
    {
      address = $NF
      sub(/^.*:/, "", address)
      a = tolower(address)
      domain = a
      sub(/^.*@/, "", domain)
      if (domain == "gmail.com" || domain == "users.noreply.github.com") next
      if (a == "noreply@github.com" || a == "git@github.com" || a == "noreply@anthropic.com") next
      if (domain ~ /(^|\.)example\.(com|org|net)$/ || domain ~ /\.(example|invalid|test)$/) next
      if (a ~ /^user@[0-9]+\.service$/) next
      print
    }' "$1"
}

blob_findings() {
  local label="$1" oid line path
  while IFS=: read -r oid line; do
    path=$(awk -v oid="$oid" '$1 == oid { print substr($0, length(oid) + 2); exit }' "$tmp/blobmap") || die "awk failed"
    found "$label" "blob ${oid:0:12} $(shown "$path") line $line"
  done < <(cut -d: -f1,2 "$2" | sort -u)
}

shown() {
  local i rc
  for i in "${!patterns[@]}"; do
    rc=0
    printf '/%s\n' "$1" | grep -q -a -i -E -e "${patterns[i]}" || rc=$?
    if [ "$rc" != 1 ]; then echo "(path withheld)"; return; fi
  done
  printf '%s\n' "$1" | grep -q -a -E -e "$email" && { echo "(path withheld)"; return; }
  printf '%s\n' "$1"
}

text_findings() {
  local label="$1" kind id line
  while read -r kind id line; do
    found "$label" "$kind ${id:0:12} message line $line"
  done < "$tmp/where"
}

scan_history() {
  local shallow refs commits i oid type path id author committer tagger label rc
  local revs=(--remotes=origin --tags HEAD)

  shallow=$(git rev-parse --is-shallow-repository) || die "git rev-parse failed"
  if [ "$shallow" != false ]; then
    [ "$allow_shallow" = 1 ] || die "this clone is shallow. Run 'git fetch --unshallow --tags origin', or set fetch-depth: 0 on actions/checkout"
    echo "WARNING: SHALLOW CLONE. Only part of the history is scanned. This result does not show that the history is clean."
    if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::warning::Shallow clone: only part of the history was scanned"; fi
  fi
  refs=$(git for-each-ref --format='%(refname)' refs/remotes/origin/) || die "git for-each-ref failed"
  [ -n "$refs" ] || die "no refs under refs/remotes/origin/. Run 'git fetch --tags origin'"

  tmp=$(mktemp -d) || die "mktemp failed"
  trap 'rm -rf "$tmp"' EXIT

  git rev-list "${revs[@]}" > "$tmp/commits" || die "git rev-list failed"
  commits=$(awk 'END { print NR }' "$tmp/commits") || die "awk failed"
  [ "$commits" -gt 0 ] || die "no commits found"

  git rev-list --objects "${revs[@]}" > "$tmp/objects" || die "git rev-list failed"
  git cat-file --batch-check='%(objectname) %(objecttype) %(rest)' < "$tmp/objects" > "$tmp/typed" || die "git cat-file failed"
  awk '$2 == "missing" { exit 1 }' "$tmp/typed" || die "git cat-file reports missing objects"
  awk '$2 == "blob" { print $1 " " substr($0, length($1) + length($2) + 3) }' "$tmp/typed" > "$tmp/blobmap" || die "awk failed"
  awk '$2 == "tag" { print $1 }' "$tmp/typed" > "$tmp/tags" || die "awk failed"
  awk '{ print $1 }' "$tmp/blobmap" > "$tmp/blobs" || die "awk failed"
  mapfile -t blobs < "$tmp/blobs"
  [ "${#blobs[@]}" -gt 0 ] || die "no blobs found"

  : > "$tmp/messages"
  : > "$tmp/message_index"
  git log --no-show-signature --format='%x01%H%n%B%n%an%n%cn' "${revs[@]}" > "$tmp/log" || die "git log failed"
  awk -v text="$tmp/messages" -v idx="$tmp/message_index" '
    /^\001/ && length($0) == 41 { id = substr($0, 2); n = 0; next }
    { n++; print $0 > text; print "commit " id " " n > idx }' "$tmp/log" || die "awk failed"

  git log --no-show-signature --format='%H %ae %ce' "${revs[@]}" > "$tmp/idents" || die "git log failed"
  while read -r id author committer; do
    [ "$author" = "$noreply" ] || found "commit identity" "commit ${id:0:12} author"
    [ "$committer" = "$noreply" ] || [ "$committer" = "$merger" ] || found "commit identity" "commit ${id:0:12} committer"
  done < "$tmp/idents"

  while read -r oid; do
    git cat-file tag "$oid" > "$tmp/tag" || die "git cat-file failed"
    tagger=$(awk '/^$/ { exit } /^tagger / { if (match($0, /<[^>]*>/)) print substr($0, RSTART + 1, RLENGTH - 2) }' "$tmp/tag") || die "awk failed"
    [ "$tagger" = "$noreply" ] || found "commit identity" "tag ${oid:0:12} tagger"
    awk -v id="$oid" -v text="$tmp/messages" -v idx="$tmp/message_index" '
      body { n++; print $0 >> text; print "tag " id " " n >> idx }
      /^$/ { body = 1 }' "$tmp/tag" || die "awk failed"
  done < "$tmp/tags"

  git -c core.quotePath=false log --no-show-signature --name-only -m --root --no-renames --format='%x01%H' "${revs[@]}" > "$tmp/names" || die "git log failed"
  : > "$tmp/paths"
  : > "$tmp/path_index"
  awk -v text="$tmp/paths" -v idx="$tmp/path_index" '
    /^\001/ { id = substr($0, 2, 12); next }
    $0 != "" && !($0 in seen) { seen[$0]; print "/" $0 > text; print id " " $0 > idx }' "$tmp/names" || die "awk failed"
  [ -s "$tmp/paths" ] || die "no path names found"

  for i in "${!patterns[@]}"; do
    label="${labels[i]}"
    blob_grep -e "${patterns[i]}"
    blob_findings "$label" "$tmp/raw"
    matches "${patterns[i]}" "$tmp/messages" "$tmp/message_index"
    text_findings "$label"
    if [ "${in_paths[i]}" = yes ]; then
      matches "${patterns[i]}" "$tmp/paths" "$tmp/path_index"
      while read -r id path; do found "$label" "path name in commit $id $(shown "$path")"; done < "$tmp/where"
    fi
  done
  matches "$raw_data" "$tmp/paths" "$tmp/path_index"
  while read -r id path; do found "raw benchmark data" "path name in commit $id $(shown "$path")"; done < "$tmp/where"

  label="no other email addresses"
  blob_grep -o -e "$email"
  other_emails "$tmp/raw" > "$tmp/emails" || die "awk failed"
  blob_findings "$label" "$tmp/emails"
  rc=0
  grep -a -n -o -E -e "$email" "$tmp/messages" > "$tmp/raw" || rc=$?
  [ "$rc" -le 1 ] || die "grep failed"
  other_emails "$tmp/raw" > "$tmp/emails" || die "awk failed"
  cut -d: -f1 "$tmp/emails" | sort -u > "$tmp/numbers" || die "cut failed"
  awk 'FILENAME == ARGV[1] { want[$1]; next } FNR in want' "$tmp/numbers" "$tmp/message_index" > "$tmp/where" || die "awk failed"
  text_findings "$label"

  echo "History scanned: $commits commits, ${#blobs[@]} blobs"
  if [ "$fail" = 0 ]; then echo "PASS history is clean"; fi
  exit "$fail"
}

if [ "$history" = 1 ]; then scan_history; fi

for i in "${!patterns[@]}"; do
  label="${labels[i]}"
  pattern="${patterns[i]}"
  out=$( { git grep -I -n -i -E "$pattern" -- . ; git grep -a -l -i -E "$pattern" -- . | while read -r f; do
           git grep -I -q -e "" -- "$f" 2>/dev/null || echo "binary file: $f"; done; } )
  if [ -n "$out" ]; then echo "FAIL $label"; echo "$out"; fail=1; else echo "PASS $label"; fi
done

raw=$(git ls-files | grep -i -E "$raw_data" || true)
if [ -n "$raw" ]; then echo "FAIL raw benchmark data tracked"; echo "$raw"; fail=1; else echo "PASS no raw benchmark data"; fi

for f in LICENSE NOTICE CONTRIBUTING.md; do
  if [ -f "$f" ]; then echo "PASS present $f"; else echo "FAIL missing $f"; fail=1; fi
done
if grep -q "Apache License" LICENSE && grep -q "Version 2.0, January 2004" LICENSE; then echo "PASS Apache-2.0 LICENSE"; else echo "FAIL LICENSE is not Apache-2.0"; fail=1; fi
if grep -qi "was MI[T]\|previously MI[T]" LICENSE NOTICE; then echo "FAIL licence history note"; fail=1; else echo "PASS no licence history note"; fi
if grep -qi "by invitation" CONTRIBUTING.md 2>/dev/null; then echo "PASS CONTRIBUTING: pull requests by invitation"; else echo "FAIL CONTRIBUTING lacks the invitation rule"; fail=1; fi

bad=$( { git log --all --format='%ae' | grep -v -x -F "$noreply"; git log --all --format='%ce' | grep -v -x -F -e "$noreply" -e "$merger"; } | sort -u)
if [ -n "$bad" ]; then echo "FAIL commit identity"; echo "$bad"; fail=1; else echo "PASS commit author and committer use the GitHub noreply address"; fi
exit $fail
