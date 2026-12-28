#!/bin/bash
# Repository hygiene for CI and for the pre-publish audit.
# Scans every tracked file, binary files included, and checks licence, notices and commit identity.
# GitHub commits a merge made on its site as noreply@github.com. That address may commit, but not be an author.
# Each pattern uses a bracket expression so that this script does not match itself.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || exit 2
fail=0
chk() {
  local label="$1" pattern="$2" out
  out=$( { git grep -I -n -i -E "$pattern" -- . ; git grep -a -l -i -E "$pattern" -- . | while read -r f; do
           git grep -I -q -e "" -- "$f" 2>/dev/null || echo "binary file: $f"; done; } )
  if [ -n "$out" ]; then echo "FAIL $label"; echo "$out"; fail=1; else echo "PASS $label"; fi
}
chk "no personal email addresses" '@gmai[l]\.com'
chk "no personal paths" '/User[s]/[A-Za-z]|/hom[e]/[a-z]|[A-Za-z]:\\User[s]|[A-Za-z]:\\wor[k]'
chk "no LAN or tailnet addresses" '(^|[^0-9.])(100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+|192\.16[8]\.[0-9]+\.[0-9]+|10\.[0-9]+\.[0-9]+\.[0-9]+)'
chk "no confidential organisation names" '***REMOVED***|***REMOVED***|***REMOVED***'
chk "no machine names" '***REMOVED***|***REMOVED***|***REMOVED***|***REMOVED***'
chk "no keys or tokens" 'gh[p]_[A-Za-z0-9]{20,}|github_pa[t]_[A-Za-z0-9_]{20,}|s[k]-[A-Za-z0-9]{20,}|AKI[A][0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KE[Y]'

raw=$(git ls-files | grep -i -E '\.(csv|tsv|jsonl|ndjson|parquet)$' || true)
if [ -n "$raw" ]; then echo "FAIL raw benchmark data tracked"; echo "$raw"; fail=1; else echo "PASS no raw benchmark data"; fi

for f in LICENSE NOTICE CONTRIBUTING.md; do
  if [ -f "$f" ]; then echo "PASS present $f"; else echo "FAIL missing $f"; fail=1; fi
done
if grep -q "Apache License" LICENSE && grep -q "Version 2.0, January 2004" LICENSE; then echo "PASS Apache-2.0 LICENSE"; else echo "FAIL LICENSE is not Apache-2.0"; fail=1; fi
if grep -qi "was MI[T]\|previously MI[T]" LICENSE NOTICE; then echo "FAIL licence history note"; fail=1; else echo "PASS no licence history note"; fi
if grep -qi "by invitation" CONTRIBUTING.md 2>/dev/null; then echo "PASS CONTRIBUTING: pull requests by invitation"; else echo "FAIL CONTRIBUTING lacks the invitation rule"; fail=1; fi

noreply='22056888+PatrickBamber@users.noreply.github.com'
merger='noreply@github.com'
bad=$( { git log --all --format='%ae' | grep -v -x -F "$noreply"; git log --all --format='%ce' | grep -v -x -F -e "$noreply" -e "$merger"; } | sort -u)
if [ -n "$bad" ]; then echo "FAIL commit identity"; echo "$bad"; fail=1; else echo "PASS commit author and committer use the GitHub noreply address"; fi
exit $fail
