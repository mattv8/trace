#!/usr/bin/env bash
# Update the production stack to a signed release. Install root-owned as /usr/local/sbin/trace-update.
# Release job logs are public, so command output goes to the host log and only status lines are printed.
set -euo pipefail
umask 077
trap '' INT TERM HUP

stack=${TRACE_STACK:-/opt/stacks/trace-production}
log=${TRACE_UPDATE_LOG:-/var/log/trace-update.log}
tag=${1:-}
sha=${2:-}

if [[ $# -ne 2 || ! $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ || ! $sha =~ ^[0-9a-f]{40}$ ]]; then
  echo "usage: trace-update vX.Y.Z FULL_COMMIT_SHA" >&2
  exit 2
fi

exec 3>&1 >>"$log" 2>&1 </dev/null
say() { printf '%s\n' "$*" | tee /dev/fd/3; }
fail() { say "Update failed: $*"; exit 1; }

cd "$stack"
exec 9>.update.lock
flock -n 9 || fail "another update is running"
printf '=== %s %s\n' "$(date -Is)" "$tag"
# Left behind when an update stopped after it began to change the database; an operator removes it after recovery.
[[ ! -e .update-pending ]] || fail "an earlier update did not finish; recover from $(cat .update-pending) and remove .update-pending"

phase=checking
work=$(mktemp -d)
backup=
finish() {
  status=$?
  trap - EXIT
  rm -rf "$work" || true
  if [[ $status -ne 0 ]]; then
    case $phase in
      stopped)
        rm -f .update-pending || true
        if docker compose up -d --no-build --wait --wait-timeout 180; then
          say "Update failed before the migration. The previous release is running again."
        else
          say "Update failed before the migration, and the previous release did not start. See the host log."
        fi ;;
      migrating)
        say "Update failed during or after the migration. Restore the backup from before the update; see the host log." ;;
      *) say "Nothing was changed." ;;
    esac
  fi
  exit "$status"
}
trap finish EXIT

setting() { sed -n "s/^$1=//p" .env; }
ready() {
  curl -fsS --max-time 5 -H "Host: $(setting TRACE_HOST)" "http://127.0.0.1:$(setting TRACE_PORT)/api/health/ready" \
    | jq -e --arg sha "$sha" '.status == "ready" and .release == $sha'
}

for file in release.json release.sigstore.json; do
  curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 --max-time 60 --max-filesize 1048576 \
    -o "$work/$file" "https://github.com/mattv8/trace/releases/download/$tag/$file" || fail "could not download $file"
done
image=$(python3 verify.py "$work/release.json" "$work/release.sigstore.json" "$sha") || fail "signature check"
jq -e --arg tag "$tag" '.tag == $tag' "$work/release.json" || fail "the manifest is for another tag"

current=$(jq -r .tag release.json)
[[ $(printf '%s\n' "$current" "$tag" | sort -V | tail -n 1) == "$tag" ]] || fail "$tag is older than $current"
if [[ $(setting TRACE_IMAGE) == "$image" ]] && ready; then
  say "$tag is already running."
  exit 0
fi

[[ -n $(setting TRACE_HOST) && -n $(setting TRACE_PORT) ]] || fail ".env needs TRACE_HOST and TRACE_PORT"
sed -e "s|^TRACE_IMAGE=.*|TRACE_IMAGE=$image|" -e "s|^TRACE_RELEASE=.*|TRACE_RELEASE=$sha|" .env > "$work/env"
grep -qx "TRACE_IMAGE=$image" "$work/env" || fail ".env has no TRACE_IMAGE"
grep -qx "TRACE_RELEASE=$sha" "$work/env" || fail ".env has no TRACE_RELEASE"
docker pull "$image" || fail "could not pull the image"

mkdir -p backups
backup=$(mktemp -d "backups/$current-$(date +%Y%m%dT%H%M%S)-XXXXXX")
cp -p .env "$backup/env"
cp -p release.json release.sigstore.json "$backup/"

phase=stopped
docker compose stop web worker
docker compose exec -T identity-db pg_dump -U trace -Fc trace > "$backup/identity.dump"
docker compose run --rm -T --no-deps web tar -C /data -cf - . > "$backup/projects.tar"

echo "$backup" > .update-pending
cp "$work/env" .env.new
phase=migrating
mv .env.new .env
docker compose run --rm -T web tracecad accounts migrate
docker compose up -d --no-build --wait --wait-timeout 180
ready
cp "$work/release.json" "$work/release.sigstore.json" .
rm .update-pending
phase=complete
say "Updated $current to $tag."
