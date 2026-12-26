#!/bin/sh
set -eu

archive="${1:?Usage: install-ci.sh ARCHIVE_TAR [installed|official]}"
kind="${2:-installed}"
repo_root="$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)"

sudo rm -rf /opt/ngspice /opt/ngspice-licenses
sudo tar -C / --no-same-owner --no-overwrite-dir -xf "$archive" opt/ngspice opt/ngspice-licenses
if [ -n "${GITHUB_PATH:-}" ]; then
  printf '%s\n' "/opt/ngspice/bin" >> "$GITHUB_PATH"
fi
PATH="/opt/ngspice/bin:$PATH" sh "$repo_root/tools/ngspice/check.sh" "$repo_root/tools/ngspice/digests.lock" "$kind"
