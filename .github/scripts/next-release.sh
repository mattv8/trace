#!/usr/bin/env bash
# Print the release tag for commit SHA: the newest version with its minor number raised.
# Prints nothing when that commit is already covered by a release.
set -euo pipefail

tags="$(git tag --list 'v*' --sort=-v:refname)"
latest="$(grep -Ex -m1 'v(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}' <<< "$tags")"
if git merge-base --is-ancestor "$SHA" "$latest"; then
  echo "::notice::$SHA is already part of $latest." >&2
  exit 0
fi
IFS=. read -r major minor _ <<< "${latest#v}"
echo "v$major.$((minor + 1)).0"
