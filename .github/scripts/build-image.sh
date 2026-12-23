#!/usr/bin/env bash
# Build the release image and print its digest. Pass --load to test it on this machine, then --push
# to publish the same cached build.
#
# BuildKit does the upload rather than "docker push": Harbor's proxy allows BuildKit's many lookups
# for layers that do not exist yet, but bans other clients for them.
set -euo pipefail

docker buildx inspect release >/dev/null 2>&1 ||
  docker buildx create --name release --driver docker-container \
    --driver-opt image=moby/buildkit@sha256:28a898719c18a33f4e8000685287fa36fd0dd9560c6440227d3a732d79bb41d8 >&2

metadata="$(mktemp)"
trap 'rm -f "$metadata"' EXIT
docker buildx build "$1" --builder release --platform linux/amd64 --provenance=false -f docker/Dockerfile \
  --build-arg TRACE_RELEASE="$SHA" \
  --label "org.opencontainers.image.source=https://github.com/mattv8/trace" \
  --label "org.opencontainers.image.revision=$SHA" \
  --label "org.opencontainers.image.version=$TAG" \
  --metadata-file "$metadata" -t "$IMAGE:$TAG" . >&2
jq -er '."containerimage.digest" | select(test("^sha256:[0-9a-f]{64}$"))' "$metadata"
