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
fixtures=$(jq -er '[.[] | .firmware_dir // "lab-diagnostic"] | unique[]' "$root/tests/stack/scenarios.json")
while IFS= read -r fixture; do
  files=(bootloader.bin partitions.bin firmware.bin)
  if jq -e --arg fixture "$fixture" 'any(.[]; (.firmware_dir // "lab-diagnostic") == $fixture and has("image_file"))' \
      "$root/tests/stack/scenarios.json" >/dev/null; then
    files=(firmware.elf firmware.bin)
  fi
  for file in "${files[@]}"; do
    test -s "$parts/$fixture/$file" || { echo "Missing $parts/$fixture/$file" >&2; exit 1; }
  done
done <<< "$fixtures"

work=$(mktemp -d "${HOME}/.trace-stack.XXXXXXXX")
project=

cleanup() {
  status=$?
  trap - EXIT INT TERM HUP
  if (( status != 0 )) && [[ -f "$work/bootstrap.log" ]]; then
    cat "$work/bootstrap.log" >&2 || true
  fi
  if [[ -n "$project" ]]; then
    # Compose reads this file for every command, also with a number that it refuses.
    : > "$work/stack.env"
    if (( status != 0 )); then
      # The logs of installations that a later step has replaced, then those of the present one with all its emulators.
      cat "$work"/replaced-*.log >&2 2>/dev/null || true
      "${active[@]}" logs --no-color >&2 || true
    fi
    "${active[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
    "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
    # Those of the other Compose files.
    docker volume ls -q --filter "label=com.docker.compose.project=$project" | xargs docker volume rm >/dev/null 2>&1 || true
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

touch "$work/stack.env"
unset TRACE_EMULATORS PORT LOG_LEVEL TRACE_PUBLIC_URL TRACE_BIND_IP
unset TRACE_SMTP_HOST TRACE_SMTP_PORT TRACE_SMTP_SECURITY TRACE_SMTP_FROM TRACE_SMTP_DOMAIN
unset TRACE_SMTP_AUTHENTICATION TRACE_SMTP_USERNAME TRACE_SMTP_PASSWORD_FILE
unset TRACE_DIGIKEY_CLIENT_ID TRACE_DIGIKEY_CLIENT_SECRET TRACE_DIGIKEY_ACCOUNT_ID TRACE_MOUSER_API_KEY
unset TRACE_GITHUB_CLIENT_ID TRACE_GITHUB_CLIENT_SECRET_FILE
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
base=(docker compose --env-file "$work/stack.env" --project-name "$project" --project-directory "$root")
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

# Replacing the worker and the emulators removes their logs too.
keep_logs() { "${active[@]}" logs --no-color > "$work/replaced-$1.log" 2>&1; }

# Go on with another installation over the same data.
replace_with() {
  keep_logs "$1"
  shift
  active=("$@")
  "${active[@]}" up -d --wait --wait-timeout 180 --pull never --remove-orphans
}

set_emulators() {
  keep_logs "before-$1"
  echo "TRACE_EMULATORS=$1" > "$work/stack.env"
  "${active[@]}" up -d --pull never
}

client() { python3 "$root/tests/stack/client.py" "$parts" "$@"; }

containers() { docker ps -aq --no-trunc --filter "label=com.docker.compose.project=$project" "$@" | sort; }

emulators() { containers --filter label=com.docker.compose.service=emulator "$@"; }

# Docker keeps saying "healthy" for a while when an emulator has lost its seat, so ask each one now.
expect_emulators_answer() {
  local emulator attempt listed
  listed=$(emulators)
  if [[ $(grep -c . <<< "$listed") != 2 ]]; then
    echo "Expected exactly two emulator containers" >&2
    return 1
  fi
  for emulator in $listed; do
    for ((attempt = 0; attempt < 60; attempt++)); do
      if docker exec "$emulator" closed-python -I -S /app/tracecad/firmware/emulator_health.py 2>/dev/null; then continue 2; fi
      sleep 1
    done
    echo "Emulator $emulator has no seat" >&2
    return 1
  done
}

# How many emulators are healthy, how many said that they wait, and how often the worker said that there are too many.
state_of_eighteen() {
  "${active[@]}" logs --no-color firmware-worker emulator > "$work/eighteen.log"
  echo "$(emulators --filter health=healthy | grep -c .)" \
    "$(grep 'All 16 places are taken' "$work/eighteen.log" | cut -d '|' -f 1 | sort -u | grep -c .)" \
    "$(grep -c 'TRACE_EMULATORS in .env is 18' "$work/eighteen.log")"
}

use_tested_image "$root/docker-compose.yml" "$work/image.json"
use_tested_image "$root/tests/stack/docker-compose.7205a48.yml" "$work/seven-image.json"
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
client run
client simulation
"${active[@]}" stop sim-worker
client simulation-offline
"${active[@]}" start sim-worker
client cad-restart "${active[@]}" restart worker

# The number of emulators comes from .env alone. A run that waits stays while there are none.
client wait "$work/runs.json"
set_emulators 0
client off "$work/runs.json" "${active[@]}" exec -T firmware-worker python -u -
set_emulators 3
client go-on "$work/runs.json"
client works 3

before=$(containers --filter label=com.docker.compose.service=firmware-worker)
echo "TRACE_EMULATORS=abc" > "$work/stack.env"
if "${active[@]}" up -d --pull never; then
  echo "Docker Compose accepted TRACE_EMULATORS=abc" >&2
  exit 1
fi
echo "TRACE_EMULATORS=3" > "$work/stack.env"
test "$before" = "$(containers --filter label=com.docker.compose.service=firmware-worker)"
client works 3

# Trace uses 16 at most. The other two wait for a place.
set_emulators 18
for ((attempt = 0; attempt < 90; attempt++)); do
  read -r healthy waiting warnings <<< "$(state_of_eighteen)"
  if (( healthy == 16 && waiting >= 2 )); then break; fi
  sleep 2
done
if (( healthy != 16 || waiting < 2 || warnings != 1 )); then
  echo "18 emulators: $healthy healthy instead of 16, $waiting said that they wait, $warnings warnings of the worker" >&2
  "${active[@]}" ps >&2
  exit 1
fi
client works 16

# From more to fewer, Compose keeps the emulators that stay. They have to take a seat from the new worker.
before=$(emulators)
set_emulators 2
after=$(emulators)
if [[ $(grep -c . <<< "$after") != 2 || $(grep -cFxf <(echo "$before") <<< "$after") != 2 ]]; then
  echo "18 to 2 emulators: expected two of the former ones" >&2
  exit 1
fi
expect_emulators_answer
client works 2
client qualify
expect_emulators_answer

# Who updates the image alone keeps the Compose file with seven blocks, or the one with a single emulator for everything.
replace_with new "${base[@]}" -f "$root/tests/stack/docker-compose.7205a48.yml" -f "$work/seven-image.json"
client works 7
replace_with seven "${base[@]}" -f "$root/tests/stack/docker-compose.7dd3f5a.yml" -f "$work/one-image.json"
client one "${active[@]}" exec -T worker python -u -

# A Compose file from before the emulator had a service of its own.
"${compose[@]}" config --format json | jq '
  .services |= with_entries(select(.key | startswith("emulator") | not))
  | del(.volumes.emulators, .services["firmware-worker"], .services["sim-worker"])
  | .services.worker.command = ["tracecad", "worker"]
  | .services.web.command = ["sh", "-c", "tracecad accounts migrate && exec tracecad serve --host 0.0.0.0 --port 8300"]
' > "$work/old.json"
replace_with one "${base[@]}" -f "$work/old.json"
client old
