#!/bin/sh
set -eu

default_lock="/opt/ngspice-licenses/source.lock"
if [ ! -f "$default_lock" ]; then
  default_lock="$(dirname "$0")/source.lock"
fi
lock_path="${1:-$default_lock}"
kind="${2:-installed}"
root="${NGSPICE_ROOT:-/opt/ngspice}"

case "$kind" in
  installed|official) ;;
  *)
    echo "Unknown solver digest kind: $kind" >&2
    exit 1
    ;;
esac

if [ ! -f "$lock_path" ]; then
  echo "Missing ngspice source lock: $lock_path" >&2
  exit 1
fi

case "$(uname -m)" in
  x86_64)
    arch="amd64"
    interp="ld-linux-x86-64.so.2"
    ;;
  aarch64|arm64)
    arch="arm64"
    interp="ld-linux-aarch64.so.1"
    ;;
  *)
    echo "Unsupported architecture: $(uname -m)" >&2
    exit 1
    ;;
esac

expected_bin="$root/bin/ngspice"
resolved="$(command -v ngspice || true)"
if [ "$resolved" != "$expected_bin" ]; then
  echo "Expected ngspice on PATH at $expected_bin, found: ${resolved:-none}" >&2
  exit 1
fi

if [ ! -f "$expected_bin" ] || [ -L "$expected_bin" ]; then
  echo "$expected_bin must be a regular file, not a symlink" >&2
  exit 1
fi

python3 - "$expected_bin" <<'PY'
import pathlib
import sys

binary = pathlib.Path(sys.argv[1])
if binary.open("rb").read(4) != b"\x7fELF":
    raise SystemExit(f"{binary} is not an ELF executable")
PY

if find "$root" ! -type f ! -type d | grep -q .; then
  echo "Unexpected non-regular files under $root:" >&2
  find "$root" ! -type f ! -type d >&2
  exit 1
fi

for required in \
  "$root/lib/$interp" \
  "$root/lib/libm.so.6" \
  "$root/share/ngspice/scripts/spinit" \
  "$root/lib/ngspice/analog.cm" \
  "$root/lib/ngspice/digital.cm" \
  "$root/lib/ngspice/spice2poly.cm" \
  "$root/lib/ngspice/table.cm" \
  "$root/lib/ngspice/tlines.cm" \
  "$root/lib/ngspice/xtradev.cm" \
  "$root/lib/ngspice/xtraevt.cm"
do
  if [ ! -f "$required" ]; then
    echo "Missing required solver file: $required" >&2
    exit 1
  fi
done

if [ "$root" = "/opt/ngspice" ]; then
  for elf in "$expected_bin" "$root"/lib/ngspice/*.cm; do
    listing="$("$root/lib/$interp" --list "$elf")"
    if printf '%s\n' "$listing" | grep -q "not found"; then
      echo "Missing shared library dependency for $elf:" >&2
      printf '%s\n' "$listing" >&2
      exit 1
    fi
    if printf '%s\n' "$listing" | grep "=>" | grep -vq "=> /opt/ngspice/lib/"; then
      echo "Host shared library leaked into $elf:" >&2
      printf '%s\n' "$listing" >&2
      exit 1
    fi
  done
fi

tree_sha="$(
  cd "$root" &&
  LC_ALL=C find . -type f | LC_ALL=C sort | while IFS= read -r rel; do
    sha256sum "$rel"
  done | sha256sum | cut -d' ' -f1
)"
ngspice_sha="$(sha256sum "$expected_bin" | cut -d' ' -f1)"
libm_sha="$(sha256sum "$root/lib/libm.so.6" | cut -d' ' -f1)"
spinit_sha="$(sha256sum "$root/share/ngspice/scripts/spinit" | cut -d' ' -f1)"

expected_version="$(
  python3 - "$lock_path" "$kind" "$arch" "$ngspice_sha" "$libm_sha" "$spinit_sha" "$tree_sha" <<'PY'
import json
import sys

lock_path, kind, arch, ngspice_sha, libm_sha, spinit_sha, tree_sha = sys.argv[1:]
spec = json.loads(open(lock_path, encoding="utf-8").read())["ngspice"]
pinned = spec[kind][arch]
checks = (
    ("ngspice_sha256", ngspice_sha),
    ("libm_sha256", libm_sha),
    ("spinit_sha256", spinit_sha),
    ("tree_sha256", tree_sha),
)
mismatches = []
for field, actual in checks:
    expected = pinned[field]
    if actual != expected:
        mismatches.append(f"{kind}.{arch}.{field} mismatch: expected {expected}, got {actual}")
if mismatches:
    raise SystemExit("\n".join(mismatches))
print(spec["version"])
PY
)"

if [ "$root" = "/opt/ngspice" ]; then
  banner="$(env -i HOME=/tmp LC_ALL=C "$expected_bin" -n --version)"
  if ! printf '%s\n' "$banner" | grep -Fq "** ngspice-$expected_version :"; then
    echo "Unexpected ngspice version banner:" >&2
    printf '%s\n' "$banner" >&2
    exit 1
  fi
  if ! printf '%s\n' "$banner" | grep -Fq "** Compiled with KLU Direct Linear Solver"; then
    echo "ngspice is missing KLU Direct Linear Solver:" >&2
    printf '%s\n' "$banner" >&2
    exit 1
  fi
fi
