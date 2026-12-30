#!/bin/bash
# Repository hygiene for CI and for the pre-publish audit.
# Scans every tracked file, binary files included, and checks licence, notices and commit identity.
# GitHub commits a merge made on its site as noreply@github.com. That address may commit, but not be an author.
# Each built-in pattern uses a bracket expression so that this script does not match itself.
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
rule() { labels+=("$1"); patterns+=("$2"); }
rule "no personal email addresses" '@gmai[l]\.com'
rule "no personal paths" '/User[s]/[A-Za-z]|/hom[e]/[a-z]|[A-Za-z]:\\User[s]|[A-Za-z]:\\wor[k]'
rule "no LAN or tailnet addresses" '(^|[^0-9.])(100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+|192\.16[8]\.[0-9]+\.[0-9]+|10\.[0-9]+\.[0-9]+\.[0-9]+|17[2]\.(1[6-9]|2[0-9]|3[01])\.[0-9]+\.[0-9]+)|fd7a:115c:a1e[0]:'
rule "no keys or tokens" 'gh[pousr]_[A-Za-z0-9]{20,}|github_pa[t]_[A-Za-z0-9_]{20,}|s[k]-[A-Za-z0-9]{20,}|s[k]-(ant|proj)-[A-Za-z0-9_-]{20,}|xo[x][a-z]-[A-Za-z0-9-]{10,}|AIz[a][0-9A-Za-z_-]{35}|AKI[A][0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KE[Y]'

# Private names stay out of this public file. They come from a local file with one extended regular expression per line.
# Findings name only the entry number, never the pattern or the text that matched.
load_denylist() {
  local file="${BALLAST_HYGIENE_DENYLIST:-}" line number=0 rc
  if [ -z "$file" ]; then
    file="${HOME:-}/.config/ballast/hygiene-denylist.txt"
    if [ ! -e "$file" ]; then echo "private denylist not configured; skipping private-name check"; return; fi
  fi
  if [ ! -f "$file" ] || [ ! -r "$file" ]; then echo "FAIL the private denylist is not a readable file" >&2; exit 2; fi
  while IFS= read -r line || [ -n "$line" ]; do
    number=$((number + 1))
    line="${line%$'\r'}"
    case "$line" in ''|'#'*) continue ;; esac
    rc=0
    grep -q -E -e "$line" 2>/dev/null <<< '' || rc=$?
    if [ "$rc" != 1 ]; then echo "FAIL private denylist line $number is not valid or matches an empty line" >&2; exit 2; fi
    rule "private denylist entry $number" "$line"
  done < "$file"
}
load_denylist

raw_data='\.(csv|tsv|jsonl|ndjson|parquet)$'
email='[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
file_extension='\.(txt|md|json|jsonl|ndjson|csv|tsv|parquet|log|yml|yaml|toml|xml|html|pdf|png|svg|sh|py|rs|patch|diff|eml|bak)$'
noreply='22056888+PatrickBamber@users.noreply.github.com'
merger='noreply@github.com'

if [ "$history" = 1 ]; then subject=history; else subject=tree; fi
die() { echo "FAIL $subject not scanned: $*" >&2; exit 2; }

found() { echo "FAIL $1: $2"; fail=1; hit=1; }

identities() {
  local id author committer
  git log --no-show-signature --format='%H %ae %ce' "$@" > "$tmp/idents" || die "git log failed"
  while read -r id author committer; do
    [ "$author" = "$noreply" ] || found "commit identity" "commit ${id:0:12} author"
    [ "$committer" = "$noreply" ] || [ "$committer" = "$merger" ] || found "commit identity" "commit ${id:0:12} committer"
  done < "$tmp/idents"
}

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

path_email_numbers() {
  local rc=0
  grep -a -n -o -E -e "$email" "$1" > "$tmp/raw" || rc=$?
  [ "$rc" -le 1 ] || die "grep failed"
  sed -E "s/$file_extension//" "$tmp/raw" > "$tmp/addresses" || die "sed failed"
  other_emails "$tmp/addresses" > "$tmp/emails" || die "awk failed"
  cut -d: -f1 "$tmp/emails" | sort -u > "$tmp/numbers" || die "cut failed"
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
  rc=0
  printf '%s\n' "$1" | grep -q -a -E -e "$email" || rc=$?
  if [ "$rc" != 1 ]; then echo "(path withheld)"; return; fi
  printf '%s\n' "$1"
}

text_findings() {
  local label="$1" kind id line
  while read -r kind id line; do
    found "$label" "$kind ${id:0:12} message line $line"
  done < "$tmp/where"
}

scan_history() {
  local shallow refs commits i oid path id tagger label rc
  local revs=(--remotes=origin --tags HEAD)

  shallow=$(git rev-parse --is-shallow-repository) || die "git rev-parse failed"
  if [ "$shallow" != false ]; then
    [ "$allow_shallow" = 1 ] || die "this clone is shallow. Run 'git fetch --unshallow --tags origin', or set fetch-depth: 0 on actions/checkout"
    echo "WARNING: SHALLOW CLONE. Only part of the history is scanned. This result does not show that the history is clean."
    if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::warning::Shallow clone: only part of the history was scanned"; fi
  fi
  refs=$(git for-each-ref --format='%(refname)' refs/remotes/origin/) || die "git for-each-ref failed"
  [ -n "$refs" ] || die "no refs under refs/remotes/origin/. Run 'git fetch --tags origin'"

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

  identities "${revs[@]}"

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
    matches "${patterns[i]}" "$tmp/paths" "$tmp/path_index"
    while read -r id path; do found "$label" "path name in commit $id $(shown "$path")"; done < "$tmp/where"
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
  path_email_numbers "$tmp/paths"
  awk 'FILENAME == ARGV[1] { want[$1]; next } FNR in want' "$tmp/numbers" "$tmp/path_index" > "$tmp/where" || die "awk failed"
  while read -r id path; do found "$label" "path name in commit $id $(shown "$path")"; done < "$tmp/where"

  echo "History scanned: $commits commits, ${#blobs[@]} blobs"
  if [ "$fail" = 0 ]; then echo "PASS history is clean"; fi
  exit "$fail"
}

tmp=$(mktemp -d) || die "mktemp failed"
trap 'rm -rf "$tmp"' EXIT

if [ "$history" = 1 ]; then scan_history; fi

place() {
  local text oid
  text=$(shown "$1")
  if [ "$text" = "(path withheld)" ]; then
    oid=$(git --literal-pathspecs ls-files -s -- "$1" | awk 'NR == 1 { print $2 }') || die "git ls-files failed"
    text="$text index blob ${oid:0:12}"
  fi
  printf '%s\n' "$text"
}

for i in "${!patterns[@]}"; do
  label="${labels[i]}"
  pattern="${patterns[i]}"
  hit=0
  rc=0
  git grep --no-color -a -l -z -i -E -e "$pattern" -- . > "$tmp/files" || rc=$?
  [ "$rc" -le 1 ] || die "git grep failed"
  while IFS= read -r -d '' path; do
    git --literal-pathspecs grep --no-color -a -n -h -i -E -e "$pattern" -- "$path" > "$tmp/raw" || die "git grep failed"
    LC_ALL=C cut -d: -f1 "$tmp/raw" > "$tmp/numbers" || die "cut failed"
    where=$(place "$path") || die "cannot locate a finding"
    while read -r line; do found "$label" "$where line $line"; done < "$tmp/numbers"
  done < "$tmp/files"
  [ "$hit" = 1 ] || echo "PASS $label"
done

hit=0
tracked=()
git ls-files -z > "$tmp/files" || die "git ls-files failed"
while IFS= read -r -d '' path; do
  tracked+=("$path")
  rc=0
  printf '%s\n' "$path" | grep -q -a -i -E -e "$raw_data" || rc=$?
  [ "$rc" -le 1 ] || die "grep failed"
  [ "$rc" = 1 ] || found "raw benchmark data tracked" "$(place "$path")"
done < "$tmp/files"
[ "$hit" = 1 ] || echo "PASS no raw benchmark data"

hit=0
label="no email addresses in tracked path names"
git -c core.quotePath=false ls-files > "$tmp/paths" || die "git ls-files failed"
path_email_numbers "$tmp/paths"
rc=0
grep -a -n -i -E -e "${patterns[0]}" "$tmp/paths" > "$tmp/matched" || rc=$?
[ "$rc" -le 1 ] || die "grep failed"
cut -d: -f1 "$tmp/matched" >> "$tmp/numbers" || die "cut failed"
sort -u "$tmp/numbers" > "$tmp/where" || die "sort failed"
while read -r line; do
  where=$(place "${tracked[line - 1]}") || die "cannot locate a finding"
  found "$label" "$where"
done < "$tmp/where"
[ "$hit" = 1 ] || echo "PASS $label"

for f in LICENSE NOTICE CONTRIBUTING.md; do
  if [ -f "$f" ]; then echo "PASS present $f"; else echo "FAIL missing $f"; fail=1; fi
done
if grep -q "Apache License" LICENSE && grep -q "Version 2.0, January 2004" LICENSE; then echo "PASS Apache-2.0 LICENSE"; else echo "FAIL LICENSE is not Apache-2.0"; fail=1; fi
if grep -qi "was MI[T]\|previously MI[T]" LICENSE NOTICE; then echo "FAIL licence history note"; fail=1; else echo "PASS no licence history note"; fi
if grep -qi "by invitation" CONTRIBUTING.md 2>/dev/null; then echo "PASS CONTRIBUTING: pull requests by invitation"; else echo "FAIL CONTRIBUTING lacks the invitation rule"; fail=1; fi

hit=0
identities --all
[ "$hit" = 1 ] || echo "PASS commit author and committer use the GitHub noreply address"
exit $fail
