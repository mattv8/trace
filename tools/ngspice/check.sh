#!/bin/sh
set -eu

default_lock="/opt/ngspice-licenses/digests.lock"
if [ ! -f "$default_lock" ]; then
  default_lock="$(dirname "$0")/digests.lock"
fi
lock_path="${1:-$default_lock}"
kind="${2:-installed}"
root="${NGSPICE_ROOT:-/opt/ngspice}"
while [ "$root" != "/" ] && [ "${root%/}" != "$root" ]; do
  root="${root%/}"
done

case "$kind" in
  installed|official) ;;
  *)
    echo "Unknown solver digest kind: $kind" >&2
    exit 1
    ;;
esac

if [ ! -f "$lock_path" ]; then
  echo "Missing ngspice digests lock: $lock_path" >&2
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

if [ ! -d "$root" ] || [ -L "$root" ]; then
  echo "$root must be a regular directory" >&2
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
  "$root/lib/ngspice/xtraevt.cm" \
  "$root/lib/ngspice/ivlng.so" \
  "$root/lib/ngspice/ivlng.vpi"
do
  if [ ! -f "$required" ] || [ -L "$required" ]; then
    echo "Missing required solver file: $required" >&2
    exit 1
  fi
done

expected_version="$(
  python3 - "$root" "$lock_path" "$kind" "$arch" <<'PY'
import hashlib
import json
import os
import pathlib
import stat
import sys

root_str, lock_path, kind, arch = sys.argv[1:]
root = pathlib.Path(root_str)
binary = root / "bin" / "ngspice"
with binary.open("rb") as handle:
    if handle.read(4) != b"\x7fELF":
        raise SystemExit(f"{binary} is not an ELF executable")


def walk_error(err: OSError) -> None:
    raise err


files: list[tuple[str, pathlib.Path]] = []
for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=walk_error, followlinks=False):
    current = pathlib.Path(dirpath)
    for name in dirnames:
        sub = current / name
        if sub.is_symlink():
            raise SystemExit(f"Unexpected non-regular entry under {root}: {sub}")
    for name in filenames:
        entry = current / name
        mode = entry.lstat().st_mode
        if not stat.S_ISREG(mode):
            raise SystemExit(f"Unexpected non-regular entry under {root}: {entry}")
        rel = "./" + entry.relative_to(root).as_posix()
        files.append((rel, entry))

files.sort(key=lambda item: item[0].encode("utf-8"))
manifest = hashlib.sha256()
digests_by_rel: dict[str, str] = {}
for rel, entry in files:
    file_sha = hashlib.sha256(entry.read_bytes()).hexdigest()
    digests_by_rel[rel] = file_sha
    manifest.update(f"{file_sha}  {rel}\n".encode("utf-8"))

actuals = {
    "ngspice_sha256": digests_by_rel["./bin/ngspice"],
    "libm_sha256": digests_by_rel["./lib/libm.so.6"],
    "spinit_sha256": digests_by_rel["./share/ngspice/scripts/spinit"],
    "tree_sha256": manifest.hexdigest(),
}

spec = json.loads(pathlib.Path(lock_path).read_text(encoding="utf-8"))["ngspice"]
pinned = spec[kind][arch]
mismatches = [
    f"{kind}.{arch}.{field} mismatch: expected {pinned[field]}, got {actual}"
    for field, actual in actuals.items()
    if actual != pinned[field]
]
if mismatches:
    raise SystemExit("\n".join(mismatches))
print(spec["version"])
PY
)"

if [ "$root" = "/opt/ngspice" ]; then
  for elf in "$expected_bin" "$root"/lib/ngspice/*.cm "$root/lib/ngspice/ivlng.so" "$root/lib/ngspice/ivlng.vpi"; do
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
