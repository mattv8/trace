#!/usr/bin/env bash
# Job-started hook for the deployment runner: refuse every job except a tagged release of this repository.
# The repository is public, so without this a pull request could name the runner's labels and run code on the host.
set -euo pipefail

workflow='^mattv8/trace/\.github/workflows/release\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$'
if [[ ${GITHUB_REPOSITORY:-} != mattv8/trace || ${GITHUB_EVENT_NAME:-} != push || ! ${GITHUB_WORKFLOW_REF:-} =~ $workflow ]]; then
  echo "This runner only accepts tagged releases of mattv8/trace, not ${GITHUB_EVENT_NAME:-unknown} ${GITHUB_WORKFLOW_REF:-unknown}." >&2
  exit 1
fi
