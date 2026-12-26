#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
parts=${1:?Usage: STACK_IMAGE=local-image tests/stack/run.sh FIRMWARE_DIRECTORY}
: "${STACK_IMAGE:?Set STACK_IMAGE to a locally available image}"
if [[ "$STACK_IMAGE" == "hub.docker.visnovsky.us/library/trace:latest" ]]; then
  echo "STACK_IMAGE must not be the production registry latest image" >&2
  exit 1
fi
docker image inspect "$STACK_IMAGE" >/dev/null
for file in bootloader.bin partitions.bin firmware.bin; do
  test -s "$parts/lab-diagnostic/$file" || { echo "Missing $parts/lab-diagnostic/$file" >&2; exit 1; }
done

work=$(mktemp -d "${HOME}/.trace-stack.XXXXXXXX")
project=

cleanup() {
  status=$?
  trap - EXIT INT TERM HUP
  if (( status != 0 )) && [[ -f "$work/bootstrap.log" ]]; then
    cat "$work/bootstrap.log" >&2 || true
  fi
  if [[ -n "$project" ]]; then
    if (( status != 0 )); then
      # The logs of installations that a later step has replaced, then those of the present one with all its emulators.
      cat "$work"/replaced-*.log >&2 2>/dev/null || true
      "${active[@]}" logs --no-color >&2 || true
    fi
    "${active[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
    "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
    for kind in container volume network; do
      args=(-q)
      if [[ "$kind" == container ]]; then args+=(-a); fi
      if ! remaining=$(docker "$kind" ls "${args[@]}" --filter "label=com.docker.compose.project=$project"); then
        echo "Warning: could not inspect $kind resources for $project" >&2
      elif [[ -n "$remaining" ]]; then
        echo "Warning: $kind resources remain for $project: $remaining" >&2
      fi
    done
  fi
  rm -rf "$work" || true
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

touch "$work/empty.env"
unset PORT LOG_LEVEL TRACE_PUBLIC_URL TRACE_BIND_IP
unset TRACE_SMTP_HOST TRACE_SMTP_PORT TRACE_SMTP_SECURITY TRACE_SMTP_FROM TRACE_SMTP_DOMAIN
unset TRACE_SMTP_AUTHENTICATION TRACE_SMTP_USERNAME TRACE_SMTP_PASSWORD_FILE
unset TRACE_DIGIKEY_CLIENT_ID TRACE_DIGIKEY_CLIENT_SECRET TRACE_DIGIKEY_ACCOUNT_ID TRACE_MOUSER_API_KEY
export POSTGRES_PASSWORD STACK_PASSWORD PORT TRACE_PUBLIC_URL TRACE_BIND_IP STACK_IMAGE
POSTGRES_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
STACK_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
  printf '::add-mask::%s\n' "$POSTGRES_PASSWORD" "$STACK_PASSWORD"
fi
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
TRACE_PUBLIC_URL="http://localhost:$PORT"
TRACE_BIND_IP=127.0.0.1
project="trace-stack-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
base=(docker compose --env-file "$work/empty.env" --project-name "$project" --project-directory "$root")
compose=("${base[@]}" -f "$root/docker-compose.yml")
active=("${compose[@]}")

# Every service of a Compose file but the database runs the image under test.
use_tested_image() {
  local file=$1 override=$2
  "${base[@]}" -f "$file" config --format json |
    jq --arg image "$STACK_IMAGE" '{services: (.services | del(.db) | map_values({image: $image}))}' > "$override"
  if ! "${base[@]}" -f "$file" -f "$override" config --format json |
    jq -e --arg image "$STACK_IMAGE" '[.services | del(.db)[].image] | length > 2 and all(. == $image)' >/dev/null; then
    echo "A service of $file does not run $STACK_IMAGE" >&2
    return 1
  fi
}

# Go on with another installation over the same data. The logs of the worker and the emulators would go with them.
replace_with() {
  local step=$1
  shift
  "${active[@]}" logs --no-color > "$work/replaced-$step.log" 2>&1
  active=("$@")
  "${active[@]}" up -d --wait --wait-timeout 180 --pull never --remove-orphans
}

use_tested_image "$root/docker-compose.yml" "$work/image.json"
use_tested_image "$root/tests/stack/docker-compose.7dd3f5a.yml" "$work/one-image.json"
compose+=(-f "$work/image.json")
active=("${compose[@]}")

if ! docker image inspect postgres:16 >/dev/null 2>&1; then
  for attempt in 1 2 3; do
    echo "PostgreSQL image pull attempt $attempt"
    if docker pull postgres:16; then break; fi
    if [[ "$attempt" == 3 ]]; then exit 1; fi
    sleep 10
  done
fi
"${compose[@]}" up -d --wait --wait-timeout 180 --pull never
printf '%s\n%s\n' "$STACK_PASSWORD" "$STACK_PASSWORD" |
  "${compose[@]}" exec -T web tracecad accounts bootstrap stack@example.test >"$work/bootstrap.log" 2>&1
python3 "$root/tests/stack/client.py" "$parts" run

# Who updates the image alone keeps the Compose file of 7dd3f5a, with one emulator for everything.
replace_with new "${base[@]}" -f "$root/tests/stack/docker-compose.7dd3f5a.yml" -f "$work/one-image.json"
python3 "$root/tests/stack/client.py" "$parts" one "${active[@]}" exec -T worker python -u -

# A Compose file from before the emulator had a service of its own.
"${compose[@]}" config --format json | jq '
  .services |= with_entries(select(.key | startswith("emulator") | not))
  | .volumes |= with_entries(select(.key | startswith("firmware-runs") | not))
  | .services.worker.environment |= del(.TRACE_EMULATOR_DIR)
  | .services.worker.volumes |= map(select(.source | startswith("firmware-runs") | not))
' > "$work/old.json"
replace_with one "${base[@]}" -f "$work/old.json"
python3 "$root/tests/stack/client.py" "$parts" old
