#!/usr/bin/env bash
# Self-check for render-env.sh: upsert of an existing key, append of a
# missing one, and every untouched line preserved unchanged.
set -euo pipefail
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT

cat > "$tmp" <<'EOF'
GITHUB_ORG=WinfoSolutions
WEBHOOK_SECRET=replace-with-long-random-value
OTHER_KEY=untouched-value
EOF

export WEBHOOK_SECRET='s3cret=with=equals'
export GITHUB_APP_ID='999'
"$dir/render-env.sh" "$tmp" WEBHOOK_SECRET GITHUB_APP_ID

grep -qx 'GITHUB_ORG=WinfoSolutions' "$tmp" || { echo "FAIL: untouched line was not preserved"; exit 1; }
grep -qx 'OTHER_KEY=untouched-value' "$tmp" || { echo "FAIL: untouched line was not preserved"; exit 1; }
grep -qx 'WEBHOOK_SECRET=s3cret=with=equals' "$tmp" || { echo "FAIL: existing key was not upserted correctly"; exit 1; }
grep -qx 'GITHUB_APP_ID=999' "$tmp" || { echo "FAIL: missing key was not appended"; exit 1; }
[ "$(grep -c '^WEBHOOK_SECRET=' "$tmp")" -eq 1 ] || { echo "FAIL: key duplicated instead of replaced"; exit 1; }

echo "render-env.sh: OK"
