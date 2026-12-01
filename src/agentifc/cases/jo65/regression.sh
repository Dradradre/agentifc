# A file assigned to a dotted path shares the parent with a scalar sibling.
set -eu
fixture=$(mktemp "${TMPDIR:-/tmp}/jo-case65.XXXXXX")
trap 'rm -f "$fixture"' EXIT
printf '%s\n' '{"qty":4}' > "$fixture"
observed=$("${JO:-./jo}" -d . cart.id=2 "cart.line:=$fixture")
test "$observed" = '{"cart":{"id":2,"line":{"qty":4}}}'
