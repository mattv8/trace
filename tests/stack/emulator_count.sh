#!/usr/bin/env bash
# What TRACE_EMULATORS in .env does to a running installation. The containers have the settings of docker-compose.yml,
# but a stand-in as their program, so this takes seconds. Each argument is a Docker Compose program to try.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
readonly STAND_IN=busybox:1.37
unset TRACE_EMULATORS POSTGRES_PASSWORD PORT
unset "${!COMPOSE_@}"

work=$(mktemp -d "${HOME}/.trace-count.XXXXXXXX")
project="trace-count-$(basename "$work" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
compose=(docker compose)

cleanup() {
  status=$?
  trap - EXIT
  # A number that Compose refuses can stop `down` as well.
  write_env
  run_compose down --volumes --remove-orphans --timeout 1 >/dev/null 2>&1 || true
  docker volume ls -q --filter "label=com.docker.compose.project=$project" | xargs docker volume rm >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$status"
}

run_compose() { "${compose[@]}" --project-name "$project" --project-directory "$work" "$@"; }

containers() { docker ps -aq --no-trunc --filter "label=com.docker.compose.project=$project" "$@" | sort; }

of_service() { containers --filter "label=com.docker.compose.service=$1"; }

fail() {
  tail -5 "$work/up.log" >&2 || true
  echo "$1" >&2
  exit 1
}

expect() {
  if [[ "$2" != "$3" ]]; then fail "$1: expected '$3', got '$2'"; fi
}

# The way of a person: the file and .env in one folder. An empty argument is an empty value, none leaves the line out.
write_env() {
  printf 'POSTGRES_PASSWORD=stand-in\nPORT=0\nTRACE_BIND_IP=127.0.0.1\n' > "$work/.env"
  if (( $# > 0 )); then printf 'TRACE_EMULATORS=%s\n' "$1" >> "$work/.env"; fi
}

install_file() {
  cp "$1" "$work/docker-compose.yml"
  rm -f "$work/compose.override.yml"
  run_compose config --format json | jq --arg image "$STAND_IN" '{services: (.services | map_values({
    image: $image, entrypoint: ["tail"], command: ["-f", "/dev/null"], init: true,
    healthcheck: {test: ["CMD", "true"], interval: "1s"}}))}
    | .services[] += {user: "10001:10001"}' > "$work/override.json"
  mv "$work/override.json" "$work/compose.override.yml"
}

# limits CONTAINER: what the container may use and do.
limits() {
  docker inspect "$1" | jq -S '.[0] | {User: .Config.User, StopTimeout: .Config.StopTimeout} + (.HostConfig | {
    CapAdd, CapDrop, Devices, IpcMode, Memory, MemorySwap, NanoCpus, NetworkMode, OomScoreAdj, PidMode, PidsLimit,
    Privileged, ReadonlyRootfs, RestartPolicy, SecurityOpt, Ulimits})'
}

# expect_emulators WHAT COUNT VALUE: so many run, the firmware worker knows the value, and nothing else was touched.
expect_emulators() {
  expect "$1: emulators" "$(containers --filter status=running --filter label=com.docker.compose.service=emulator | grep -c .)" "$2"
  expect "$1: containers" "$(containers | grep -c .)" $(($2 + 5))
  expect "$1: TRACE_EMULATORS in firmware-worker" \
    "$(docker inspect "$(of_service firmware-worker)" | jq -r '.[0].Config.Env[] | select(startswith("TRACE_EMULATORS="))')" "TRACE_EMULATORS=$3"
  expect "$1: web, db, CAD and simulation workers" \
    "$(of_service web) $(of_service db) $(of_service worker) $(of_service sim-worker)" "$others"
  echo "  $1: $2 emulators"
}

apply() { run_compose up -d "$@" > "$work/up.log" 2>&1; }

# set_number VALUE COUNT: Compose reads the value as a number, and firmware-worker gets it as written.
set_number() {
  write_env "$1"
  apply || fail "TRACE_EMULATORS=$1: up failed"
  expect_emulators "TRACE_EMULATORS=$1" "$2" "$1"
}

refuse_number() {
  local before
  before=$(containers)
  write_env "$1"
  if apply; then fail "TRACE_EMULATORS=$1 was accepted"; fi
  expect "TRACE_EMULATORS=$1: containers" "$(containers)" "$before"
  echo "  TRACE_EMULATORS=$1: refused, nothing changed"
}

# render_number VALUE COUNT: how many containers Compose would start. Nothing is started.
render_number() {
  write_env "$1"
  expect "TRACE_EMULATORS=$1: rendered" "$(run_compose config --format json |
    jq -r '"\(.services.emulator.deploy.replicas) \(.services["firmware-worker"].environment.TRACE_EMULATORS)"')" "$2 $1"
  echo "  TRACE_EMULATORS=$1: $2 emulators by config"
}

expect_separate_files() {
  local first second worker
  first=$(of_service emulator | sed -n 1p)
  second=$(of_service emulator | sed -n 2p)
  worker=$(of_service firmware-worker)
  docker exec "$worker" touch /run/trace-emulator/of-worker
  docker exec "$first" test -e /run/trace-emulator/of-worker
  for change in "touch /run/trace-emulator/new" "rm /run/trace-emulator/of-worker" "mv /run/trace-emulator/of-worker /run/trace-emulator/new"; do
    # shellcheck disable=SC2086
    if docker exec "$first" $change 2>/dev/null; then fail "An emulator can change the shared folder: $change"; fi
  done
  docker exec "$first" touch /run/trace-run/of-first
  if docker exec "$second" test -e /run/trace-run/of-first; then fail "An emulator sees the files of another one"; fi
  expect "Size of /run/trace-run in KiB" "$(docker exec "$first" df -k /run/trace-run | awk 'END { print $2 }')" 65536
  echo "  An emulator reads the shared folder and has its files for itself"
}

try_version() {
  local old_limits others
  echo "Docker Compose $(run_compose version --short)"

  write_env
  install_file "$root/tests/stack/docker-compose.7205a48.yml"
  apply || fail "The file with seven blocks does not start"
  expect "Seven blocks: containers" "$(containers | grep -c .)" 10
  old_limits=$(limits "$(of_service emulator-7)")
  install_file "$root/docker-compose.yml"
  apply --remove-orphans || fail "The new file does not start over the one with seven blocks"
  others="$(of_service web) $(of_service db) $(of_service worker) $(of_service sim-worker)"
  expect_emulators "No TRACE_EMULATORS" 7 7
  while read -r emulator; do
    expect "Limits of an emulator" "$(limits "$emulator")" "$old_limits"
  done < <(of_service emulator)
  expect_separate_files

  set_number 3 3
  write_env ""
  apply || fail "An empty TRACE_EMULATORS: up failed"
  expect_emulators "An empty TRACE_EMULATORS" 7 7
  for number in 1 16 18 0 2; do set_number "$number" "$number"; done
  set_number 0000000001 1
  for wrong in abc 2.5; do refuse_number "$wrong"; done
  for many in 17 500 1000000000; do render_number "$many" "$many"; done
  render_number -0 0
  # Versions differ in how they fail here. All that counts is that the next number works again.
  write_env -1
  if apply; then echo "  TRACE_EMULATORS=-1: accepted"; else echo "  TRACE_EMULATORS=-1: failed"; fi
  set_number 4 4

  write_env
  install_file "$root/tests/stack/docker-compose.7205a48.yml"
  apply --remove-orphans || fail "The file with seven blocks does not start over the new one"
  expect "Back to seven blocks: containers" "$(containers | grep -c .)" 10
  run_compose down --volumes --remove-orphans --timeout 1 > "$work/up.log" 2>&1
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
docker image inspect "$STAND_IN" >/dev/null 2>&1 || docker pull --quiet "$STAND_IN"
if (( $# == 0 )); then
  try_version
else
  for program in "$@"; do
    compose=("$program")
    try_version
  done
fi
