#!/usr/bin/env bash
# Run the tests that need KiCad in a locally built release image. None of them may be skipped.
set -euo pipefail

image=${1:?Usage: tests/stack/kicad.sh IMAGE [pytest arguments]}
shift
docker image inspect "$image" >/dev/null
root=$(cd "$(dirname "$0")/../.." && pwd)

# The options after "$@" win over the same options among the arguments.
# shellcheck disable=SC2016  # The container's shell expands these.
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$root:/work" -w /work \
  -e HOME=/tmp -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_CACHE_DIR=/tmp/uv-cache \
  -e UV_LINK_MODE=copy -e PYTHONDONTWRITEBYTECODE=1 -e KICAD_CLI=/usr/bin/kicad-cli \
  --entrypoint sh "$image" -c '
    set -eu
    uv run --frozen pytest -q -p no:cacheprovider "$@" -m kicad -rs --junitxml=/tmp/kicad.xml
    test -s /tmp/kicad.xml
    python3 -c "import sys, xml.etree.ElementTree as ET; suites = ET.parse(sys.argv[1]).getroot().iter(\"testsuite\"); sys.exit(not any(int(s.get(\"tests\", 0)) >= 1 for s in suites))" /tmp/kicad.xml
    if grep -q "<skipped" /tmp/kicad.xml; then
      echo "A KiCad test was skipped." >&2
      exit 1
    fi
  ' sh "$@"
