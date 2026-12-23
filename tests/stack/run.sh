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
      "${active[@]}" logs --no-color db web worker >&2 || true
      if [[ -f "$work/emulator.log" ]]; then
        cat "$work/emulator.log" >&2 || true
      else
        "${compose[@]}" logs --no-color emulator >&2 || true
      fi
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
cat > "$work/image.yml" <<'YAML'
services:
  web:
    image: ${STACK_IMAGE:?}
  worker:
    image: ${STACK_IMAGE:?}
  emulator:
    image: ${STACK_IMAGE:?}
YAML
compose=(docker compose --env-file "$work/empty.env" --project-name "$project" --project-directory "$root" -f "$root/docker-compose.yml" -f "$work/image.yml")
active=("${compose[@]}")

"${compose[@]}" config --format json |
  jq -e --arg image "$STACK_IMAGE" '[.services.web.image, .services.worker.image, .services.emulator.image] | all(. == $image)' >/dev/null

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

"${compose[@]}" config --format json > "$work/compose.json"
"${compose[@]}" logs --no-color emulator > "$work/emulator.log"
python3 - "$work/compose.json" "$work/old.json" <<'PY'
import json
import sys

with open(sys.argv[1]) as source:
    config = json.load(source)
config["services"].pop("emulator")
config["volumes"].pop("firmware-runs")
worker = config["services"]["worker"]
worker["environment"].pop("TRACE_EMULATOR_DIR")
worker["volumes"] = [volume for volume in worker["volumes"] if volume["source"] != "firmware-runs"]
with open(sys.argv[2], "w") as target:
    json.dump(config, target)
PY
active=(docker compose --env-file "$work/empty.env" --project-name "$project" --project-directory "$root" -f "$work/old.json")
"${active[@]}" up -d --wait --wait-timeout 180 --pull never --remove-orphans
python3 "$root/tests/stack/client.py" "$parts" old
