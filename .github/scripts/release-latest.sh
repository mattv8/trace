#!/usr/bin/env bash
set -euo pipefail

error_file="$(mktemp)"
trap 'rm -f "$error_file"' EXIT
if current="$(docker buildx imagetools inspect --format '{{ index .Image.Config.Labels "org.opencontainers.image.version" }}' "$IMAGE:latest" 2>"$error_file")"; then
  if python3 - "$current" "$TAG" <<'PY'
import re
import sys

pattern = r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
versions = [re.fullmatch(pattern, value) for value in sys.argv[1:]]
if any(version is None for version in versions):
    print("Invalid or missing image version label", file=sys.stderr)
    sys.exit(2)
current, candidate = (tuple(map(int, version.groups())) for version in versions)
sys.exit(0 if candidate >= current else 1)
PY
  then
    :
  else
    result=$?
    if [ "$result" -eq 1 ]; then
      echo "::notice::Keeping newer latest image $current instead of $TAG."
      echo 'latest=false' >> "$GITHUB_OUTPUT"
      exit 0
    fi
    exit 1
  fi
else
  error="$(cat "$error_file")"
  if [[ "$error" != "ERROR: $IMAGE:latest: not found" && "$error" != "ERROR: manifest unknown" ]]; then
    printf '%s\n' "$error" >&2
    exit 1
  fi
fi

docker buildx imagetools create --prefer-index=false --tag "$IMAGE:latest" "$IMAGE_DIGEST"
actual="$(docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$IMAGE:latest")"
if [[ "$actual" != "${IMAGE_DIGEST##*@}" ]]; then
  echo "::error::Latest image digest does not match the signed digest." >&2
  exit 1
fi
echo 'latest=true' >> "$GITHUB_OUTPUT"
