#!/usr/bin/env bash
set -euo pipefail

readonly INDENT="   "
readonly ENV_MARKER="   <summary>Click to expand .env template</summary>"
readonly COMPOSE_MARKER="   <summary>Click to expand docker-compose.yml</summary>"
readonly OPEN_FENCE_RE='^[[:space:]]*```'
readonly CLOSE_FENCE_RE='^[[:space:]]*```[[:space:]]*$'

usage() {
  cat <<'EOF'
Usage: tests/check_readme_sync.sh [--check|--write]

Checks or updates the README.md collapsible snippets generated from
.env.example and docker-compose.yml.
EOF
}

fail() {
  echo "$@" >&2
  exit 1
}

emit_line() {
  printf '%s' "$1"
  if [[ $2 -eq 1 ]]; then
    printf '\n'
  fi
}

emit_source() {
  local source_file="$1"
  local src_line

  while IFS= read -r src_line || [[ -n $src_line ]]; do
    if [[ -n $src_line ]]; then
      printf '%s%s\n' "$INDENT" "$src_line"
    else
      printf '\n'
    fi
  done < "$source_file"
}

# render_section INPUT MARKER SOURCE
# Writes INPUT to stdout with the code fence after MARKER replaced by SOURCE.
render_section() {
  local input_file="$1"
  local marker="$2"
  local source_file="$3"
  local state="outside"
  local found=0
  local line
  local newline

  while true; do
    if IFS= read -r line; then
      newline=1
    elif [[ -n $line ]]; then
      newline=0
    else
      break
    fi

    case "$state" in
      outside)
        emit_line "$line" "$newline"
        if [[ $line == *"$marker"* ]]; then
          found=1
          state="awaiting"
        fi
        ;;
      awaiting)
        if [[ $line =~ $OPEN_FENCE_RE ]]; then
          emit_line "$line" 1
          emit_source "$source_file"
          state="block"
        elif [[ $line == *"<summary>"* || $line == *"</details>"* ]]; then
          fail "README.md: no code fence follows marker: $marker"
        else
          emit_line "$line" "$newline"
        fi
        ;;
      block)
        if [[ $line == *"<summary>"* ]]; then
          fail "README.md: code fence after marker is not closed: $marker"
        elif [[ $line =~ $CLOSE_FENCE_RE ]]; then
          emit_line "$line" "$newline"
          state="outside"
        fi
        ;;
    esac
  done < "$input_file"

  if [[ $state == "awaiting" ]]; then
    fail "README.md: no code fence follows marker: $marker"
  fi
  if [[ $state == "block" ]]; then
    fail "README.md: code fence after marker is not closed: $marker"
  fi
  if [[ $found -eq 0 ]]; then
    fail "Failed to find README section with marker: $marker"
  fi
}

mode="check"

if [[ $# -gt 1 ]]; then
  usage >&2
  exit 2
fi

case "${1:---check}" in
  --check)
    mode="check"
    ;;
  --write)
    mode="write"
    ;;
  -h|--help)
    usage
    exit 0
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac

cd "$(dirname "$0")/.."

readme_file="README.md"
env_source=".env.example"
compose_source="docker-compose.yml"

if [[ ! -f "$readme_file" ]]; then
  fail "README.md not found"
fi

for source_file in "$env_source" "$compose_source"; do
  if [[ ! -f "$source_file" ]]; then
    fail "Source file not found: $source_file"
  fi
done

work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"' EXIT

first_pass="$work_dir/first-pass.md"
expected_readme="$work_dir/expected-readme.md"

render_section "$readme_file" "$ENV_MARKER" "$env_source" > "$first_pass"
render_section "$first_pass" "$COMPOSE_MARKER" "$compose_source" > "$expected_readme"

if cmp -s "$readme_file" "$expected_readme"; then
  echo "README.md snippets match .env.example and docker-compose.yml."
  exit 0
fi

if [[ $mode == "write" ]]; then
  cp "$expected_readme" "$readme_file"
  echo "README.md snippets updated from .env.example and docker-compose.yml."
  exit 0
fi

echo "README.md snippets are out of sync with .env.example or docker-compose.yml." >&2
echo "Run: bash tests/check_readme_sync.sh --write" >&2
diff -u --label "README.md (current)" --label "README.md (expected)" "$readme_file" "$expected_readme" >&2 || true
exit 1
