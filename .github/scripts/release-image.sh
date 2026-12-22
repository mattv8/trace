#!/usr/bin/env bash
# Reuse the image that an earlier attempt of this release signed. Leaves IMAGE_DIGEST unset only
# when the tag is absent or unsigned; any other answer stops the release instead of replacing it.
set -euo pipefail

unsigned=10 # cosign's exit code for "no signatures found"
error_file="$(mktemp)"
trap 'rm -f "$error_file"' EXIT

if ! digest="$(docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$IMAGE:$TAG" 2>"$error_file")"; then
  error="$(cat "$error_file")"
  if [[ "$error" == "ERROR: $IMAGE:$TAG: not found" ]]; then
    exit 0
  fi
  printf '%s\n' "$error" >&2
  echo "::error::Could not tell whether $IMAGE:$TAG exists. Rerun when the registry answers." >&2
  exit 1
fi

result=0
cosign verify "$IMAGE@$digest" \
  --certificate-identity "https://github.com/$GITHUB_REPOSITORY/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-github-workflow-sha "$SHA" >/dev/null || result=$?
if [[ "$result" -eq "$unsigned" ]]; then
  echo "::notice::$IMAGE:$TAG was pushed but never signed; building it again."
  exit 0
elif [[ "$result" -ne 0 ]]; then
  echo "::error::Could not verify the signature of $IMAGE:$TAG." >&2
  exit 1
fi

docker pull --quiet "$IMAGE@$digest"
docker tag "$IMAGE@$digest" "$IMAGE:$TAG"
echo "IMAGE_DIGEST=$IMAGE@$digest" >> "$GITHUB_ENV"
