#!/usr/bin/env bash
set -uo pipefail

[ "$#" -eq 0 ] || { echo "usage: bash scripts/docs-check.sh" >&2; exit 2; }

cannot() {
  echo "cannot run: $1" >&2
  exit 2
}

root=$(git rev-parse --show-toplevel 2>/dev/null) || cannot "not inside a git repository"
cd "$root" || cannot "cannot enter the repository root"

for f in README.md CONTRIBUTING.md REPORT.md package.blood src/daemon/views.blood; do
  [ -r "$f" ] || cannot "missing $f"
done

if command -v sha256sum >/dev/null 2>&1; then
  digest() { sha256sum; }
elif command -v shasum >/dev/null 2>&1; then
  digest() { shasum -a 256; }
else
  cannot "neither sha256sum nor shasum is available"
fi

fail=0
pass() { echo "PASS $1"; }
bad() {
  echo "FAIL $1"
  [ -z "${2:-}" ] || printf '%s\n' "$2"
  fail=1
}

tracked() {
  local f
  for f in "$@"; do
    git ls-files --error-unmatch -- "$f" >/dev/null 2>&1 && return 0
  done
  return 1
}

units() {
  awk '
    function flush() { if (unit != "") print unit; unit = "" }
    { sub(/\r$/, "") }
    /^[ \t]*```/ { flush(); code = !code; next }
    code { next }
    /^[ \t]*$/ { flush(); next }
    /^#/ { flush(); print; next }
    /^[ \t]*\|/ { flush(); print; next }
    /^[ \t]*([-*+]|[0-9]+\.)[ \t]/ { flush() }
    { line = $0; sub(/^[ \t]+/, "", line); unit = (unit == "" ? line : unit " " line) }
    END { flush() }
  ' "$1"
}

claims() {
  units "$1" | awk -v name="$2" -v file="$1" '
    BEGIN {
      end = "($|[.,;:!?)|])"
      status = "(not (yet )?(supported|available|working)|unsupported|not yet" end "|not yet there|planned|next" end "|coming soon|unavailable" end "|next (up|in line|release|platform)|(coming )?in development|(does|do) not (yet )?work|(doesn.t) (yet )?work)"
      link = "( support| port| version)?( (with|on) apple silicon)?( (is|are|remains|stays))?( (still|currently|only))?:? "
      about = name link status
      before = "(planned|next|coming soon|in development):? (is |comes )?" name
      lacks = "(does not|do not|doesn.t) (yet )?(support|run on|work on) " name
    }
    {
      text = tolower($0)
      gsub(/[`*_]/, "", text)
      gsub(/[ \t]+/, " ", text)
      if (text ~ /^ ?\|/) {
        n = split(text, cell, "|")
        named = 0
        said = 0
        for (i = 1; i <= n; i++) {
          c = cell[i]
          sub(/^ /, "", c)
          sub(/ $/, "", c)
          if (c ~ ("^" name "( (with|on) apple silicon)?$")) named = 1
          if (c ~ ("^" status)) said = 1
          if (c ~ about) said = 2
        }
        if ((named && said) || said == 2) print file ": " $0
        next
      }
      n = split(text, part, /[.!?;] /)
      for (i = 1; i <= n; i++)
        if (part[i] ~ about || part[i] ~ before || part[i] ~ lacks) print file ": " part[i]
    }
  '
}

drift() {
  local label="$1" name="$2" found
  found=$(claims README.md "$name" && claims CONTRIBUTING.md "$name") || cannot "awk failed"
  if [ -n "$found" ]; then
    bad "$label is described as unsupported or unfinished" "$found"
  else
    pass "no stale $label claim in README.md and CONTRIBUTING.md"
  fi
}

if tracked src/host/windows.blood docs/windows.md .github/workflows/windows.yml; then
  drift "Windows" "windows"
  if units README.md | grep -q -i -E '^## +build and check on windows'; then
    pass "README has the Windows build section"
  else
    bad "README lacks the section 'Build and check on Windows'"
  fi
  if awk '/^## / { exit } { print }' README.md | grep -q -i 'windows'; then
    pass "README intro mentions Windows"
  else
    bad "README intro does not mention Windows"
  fi
fi
if tracked src/host/macos.blood; then
  drift "macOS" "macos"
fi

package=$(tr -d '\r' < package.blood | sed -n 's/^[[:space:]]*version:[[:space:]]*"\([^"]*\)".*/\1/p')
daemon=$(tr -d '\r' < src/daemon/views.blood | sed -n 's/^pub const VERSION: str = "\([^"]*\)".*/\1/p')
readme=$(units README.md | tr -d '`*' | grep -o -i -E 'binary( built from main)? reports (version )?v?[0-9]+\.[0-9]+\.[0-9]+' | grep -o -E '[0-9]+\.[0-9]+\.[0-9]+' | sort -u)
if [ -n "$package" ] && [ "$package" = "$daemon" ] && [ "$package" = "$readme" ]; then
  pass "version $package in package.blood, views.blood and README"
else
  bad "versions differ: package.blood '$package', views.blood '$daemon', README '$(printf '%s' "$readme" | tr '\n' ' ')'"
fi

section() {
  awk -v title="$2" '
    { sub(/\r$/, "") }
    /^## / { inside = ($0 == title) }
    inside { print }
  ' "$1"
}

recorded='3b338b565e8997965b3b0110336024a44367aa10d318f07e6302a71198bf6791'
figures=$( { section REPORT.md "## Benchmark"; section README.md "## Benchmarks"; } | grep '^|' | digest) || cannot "cannot hash the benchmark figures"
figures=${figures%% *}

total=$(tr -d '\r' < REPORT.md | grep -c 'Benchmark commit:')
stamp=$(section REPORT.md "## Benchmark" | grep 'Benchmark commit:')
sha_form='^Benchmark commit: `([0-9a-f]{40})`$'
gap_form='^Benchmark commit: not recorded[.:,;] +[A-Za-z].{10,}$'

if [ "$total" -ne 1 ] || [ -z "$stamp" ]; then
  bad "REPORT.md needs exactly one 'Benchmark commit:' line, in '## Benchmark' (found $total in the file)"
elif [[ $stamp =~ $sha_form ]]; then
  sha=${BASH_REMATCH[1]}
  shallow=$(git rev-parse --is-shallow-repository)
  if git cat-file -e "$sha^{commit}" 2>/dev/null && git merge-base --is-ancestor "$sha" HEAD 2>/dev/null; then
    pass "benchmark commit $sha is in the history of HEAD"
  elif [ "$shallow" = "true" ]; then
    cannot "shallow repository, cannot check benchmark commit $sha; check out with fetch-depth: 0"
  else
    bad "benchmark commit $sha is not a commit in the history of HEAD"
  fi
elif [[ $stamp =~ $gap_form ]]; then
  if [ "$figures" = "$recorded" ]; then
    echo "GAP benchmark commit not recorded for the present figures"
    if [ -n "${GITHUB_ACTIONS:-}" ]; then
      echo "::warning file=REPORT.md::Benchmark commit not recorded for the present figures"
    fi
  else
    bad "the benchmark figures changed (SHA-256 $figures); new figures need a commit SHA: Benchmark commit: \`<40 hex>\`"
  fi
else
  bad "malformed benchmark stamp: $stamp"
fi

exit "$fail"
