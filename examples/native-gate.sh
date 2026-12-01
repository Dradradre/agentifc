#!/bin/sh
# Run from a source checkout. All data and both recipients in this example are local.
set -eu
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
ifc() { uv run --frozen agentifc --vault "$work/vault" "$@"; }
ifc init >/dev/null
cat > "$work/suite.json" <<'JSON'
{"runner":"sh","cases":[{"stdin":"hello","stdout":"hello"},{"stdin":"014","stdout":"014"}]}
JSON
printf '%s\n' 'exit 0' > "$work/initial.sh"
printf '%s\n' 'cat' > "$work/fixed.sh"
suite=$(ifc import "$work/suite.json" --trusted)
first=$(ifc import "$work/initial.sh" --public)
second=$(ifc import "$work/fixed.sh" --public)
ifc board native --suite "$suite" --family example-echo --recipient local-issue --bits 2 --interval 4 >/dev/null
ifc submit native 1 "$first" >/dev/null
ifc submit native 2 "$second" >/dev/null
sleep 8
ifc verdict native 1 --recipient local-issue
ifc verdict native 2 --recipient local-issue
