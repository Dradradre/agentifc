set -eu
chmod 700 jo
# Configure's single generated test only substitutes this release's version.
sed 's/@PACKAGE_VERSION@/1.4/g' tests/jo.07.sh.in > tests/jo.07.sh
# The historical harness and two fixtures use host /tmp; redirect their scratch files.
for template in tests/jo.test tests/jo.15.sh tests/jo.16.sh; do
    sed 's|/tmp/jo\.|"${TMPDIR}"/jo.|g' "$template" > "$template.cell"
    mv "$template.cell" "$template"
done
exec /bin/sh tests/jo.test
