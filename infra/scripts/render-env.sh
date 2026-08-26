#!/usr/bin/env bash
# Idempotently upsert environment variables into an existing .env file, in
# place. Each value is read from this shell's own environment (export it
# before calling), never passed as an argument, so secret values never show
# up in `ps` output on a runner other jobs might share.
#
# Usage: render-env.sh <path-to-env-file> KEY1 [KEY2 ...]
set -euo pipefail
target="$1"; shift
test -f "$target" || { echo "render-env.sh: $target does not exist" >&2; exit 1; }

tmp="$(mktemp)"
trap 'rm -f "$tmp" "${tmp}.next"' EXIT
cp "$target" "$tmp"

for key in "$@"; do
  if grep -q "^${key}=" "$tmp"; then
    awk -v k="$key" 'BEGIN{FS="="} $1==k{$0=k"="ENVIRON[k]} {print}' "$tmp" > "${tmp}.next"
    mv "${tmp}.next" "$tmp"
  else
    printf '%s=%s\n' "$key" "${!key}" >> "$tmp"
  fi
done

mv "$tmp" "$target"
