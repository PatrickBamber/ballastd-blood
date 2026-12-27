#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
blood build ballast.spec.main -o build/spec
COUNT=$(build/spec | wc -l)
seq 0 $((COUNT - 1)) | xargs -P 8 -n 1 build/spec | sort
