#!/bin/sh
set -eu
patches=$1
export LC_ALL=C
while IFS= read -r patch || [ -n "$patch" ]; do
    case "$patch" in *[[:space:]]) echo "Trailing whitespace: $patch" >&2; exit 1 ;; esac
    case "$patch" in ''|\#*) continue ;; esac
    case "$patch" in *[!a-zA-Z0-9._+-]*|[!a-zA-Z0-9]*) echo "Invalid patch name: $patch" >&2; exit 1 ;; esac
    case "$patch" in *.patch) ;; *) echo "Invalid patch name: $patch" >&2; exit 1 ;; esac
    output=$(patch --dry-run --forward --batch --fuzz=0 -p1 < "$patches/$patch" 2>&1) || {
        printf '%s\n' "$output" >&2
        exit 1
    }
    case "$output" in *offset*|*fuzz*|*FAILED*) printf '%s\n' "$output" >&2; exit 1 ;; esac
    patch --forward --batch --fuzz=0 -p1 < "$patches/$patch"
done < "$patches/series"
