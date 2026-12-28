#!/usr/bin/env bash
set -Eeuo pipefail
umask 022

root=${GUIDES_ROOT:-/opt/trace-guides}
local_url=${GUIDES_LOCAL_URL:-http://127.0.0.1:18302/docs/revision.txt}
public_url=${GUIDES_PUBLIC_URL:-}
repo=mattv8/trace
mkdir -p "$root/releases"
exec 9>"$root/update.lock"
flock -n 9 || { echo "Guide update already running" >&2; exit 1; }

switch_to() {
  local target=$1
  if [[ $target == none ]]; then
    rm -f "$root/current"
  else
    ln -s "$target" "$root/.current-new"
    mv -Tf "$root/.current-new" "$root/current"
  fi
}

recover() {
  if [[ -f $root/pending ]]; then
    local previous
    previous=$(cat "$root/pending")
    [[ $previous == none || $previous =~ ^releases/v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || {
      echo "Invalid pending state; manual recovery required" >&2; exit 1;
    }
    [[ $previous == none || -d $root/$previous ]] || {
      echo "Previous release missing; manual recovery required" >&2; exit 1;
    }
    rm -f "$root/.current-new"
    switch_to "$previous"
    rm -f "$root/pending"
    echo "Recovered interrupted guide update" >&2
  fi
}
recover
stage=
cleanup() {
  local status=$?
  trap - EXIT
  if (( status != 0 )); then recover; fi
  [[ -z $stage ]] || rm -rf "$stage"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

tag=$(gh api "repos/$repo/releases/latest" --jq '.tag_name')
[[ $tag =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || { echo "Invalid stable release tag" >&2; exit 1; }
previous=none
if [[ -L $root/current ]]; then
  previous=$(readlink "$root/current")
  [[ $previous =~ ^releases/v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ && -d $root/$previous ]] || { echo "Invalid current release" >&2; exit 1; }
  # sort -V handles arbitrary-length numeric components without shell integer overflow.
  [[ $tag != "${previous#releases/}" && $(printf '%s\n%s\n' "${previous#releases/}" "$tag" | sort -V | tail -n 1) == "$tag" ]] || exit 0
elif [[ -e $root/current ]]; then
  echo "Current is not a symlink" >&2; exit 1
fi

object=$(gh api "repos/$repo/git/ref/tags/$tag" --jq '.object | [.type, .sha] | join(" ")')
for _ in 1 2 3 4 5; do
  read -r type sha <<< "$object"
  [[ $sha =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid tag object SHA" >&2; exit 1; }
  [[ $type != commit ]] || break
  [[ $type == tag ]] || { echo "Invalid tag object type" >&2; exit 1; }
  object=$(gh api "repos/$repo/git/tags/$sha" --jq '.object | [.type, .sha] | join(" ")')
done
[[ $type == commit ]] || { echo "Tag nesting too deep" >&2; exit 1; }

stage=$(mktemp -d "$root/.stage.XXXXXXXX")
gh release download "$tag" --repo "$repo" --dir "$stage" --pattern guides.tar.gz --pattern guides.sigstore.json
cosign verify-blob "$stage/guides.tar.gz" --bundle "$stage/guides.sigstore.json" \
  --certificate-identity "https://github.com/$repo/.github/workflows/release.yml@refs/tags/$tag" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-github-workflow-sha "$sha"

# Reject links, special files, duplicates and paths outside docs before extraction.
python3 - "$stage/guides.tar.gz" "$stage" <<'PY'
import pathlib
import sys
import tarfile

with tarfile.open(sys.argv[1], "r:gz") as archive:
    seen = set()
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if (path.is_absolute() or not path.parts or path.parts[0] != "docs"
                or ".." in path.parts or member.name in seen
                or not (member.isfile() or member.isdir())):
            raise SystemExit(f"Unsafe archive member: {member.name}")
        seen.add(member.name)
    archive.extractall(sys.argv[2])
PY
[[ -f $stage/docs/index.html && -f $stage/docs/revision.txt ]] || { echo "Incomplete guides archive" >&2; exit 1; }
[[ $(cat "$stage/docs/revision.txt") == "$sha" ]] || { echo "Guide revision does not match tag" >&2; exit 1; }
destination="$root/releases/$tag"
# A failed or interrupted attempt can leave an inactive directory for this tag.
rm -rf "$destination"
mkdir "$stage/site"
mv "$stage/docs" "$stage/site/docs"
mv "$stage/site" "$destination"
printf '%s\n' "$previous" > "$root/.pending-new"
mv -Tf "$root/.pending-new" "$root/pending"
switch_to "releases/$tag"
[[ $(curl --fail --silent --show-error --max-time 15 "$local_url") == "$sha" ]] || { echo "Local revision health check failed" >&2; exit 1; }
if [[ -n $public_url ]]; then
  [[ $(curl --fail --silent --show-error --max-time 15 "$public_url") == "$sha" ]] || { echo "Public revision health check failed" >&2; exit 1; }
fi
rm -f "$root/pending"
echo "Activated $tag ($sha)"
