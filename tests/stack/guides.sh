#!/usr/bin/env bash
# Offline regression coverage for the signed guides updater; run on Linux.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"
export GUIDES_ROOT="$tmp/root" GUIDES_PUBLIC_URL=https://guides.invalid/docs/revision.txt
export GUIDES_LOCAL_URL=http://guides.invalid/docs/revision.txt PATH="$tmp/bin:$PATH"
export TEST_TMP="$tmp"

cat > "$tmp/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [[ $1 == api && $2 == repos/mattv8/trace/releases/latest ]]; then
  echo "$TAG"
elif [[ $1 == api && $2 == "repos/mattv8/trace/git/ref/tags/$TAG" ]]; then
  echo "commit $SHA"
elif [[ $1 == release && $2 == download && $3 == "$TAG" && $4 == --repo && $5 == mattv8/trace && $6 == --dir && $8 == --pattern && $9 == guides.tar.gz && ${10} == --pattern && ${11} == guides.sigstore.json ]]; then
  mkdir -p "$TEST_TMP/archive/docs"
  printf 'guide\n' > "$TEST_TMP/archive/docs/index.html"
  printf '%s\n' "$SHA" > "$TEST_TMP/archive/docs/revision.txt"
  tar -C "$TEST_TMP/archive" -czf "$7/guides.tar.gz" docs
  touch "$7/guides.sigstore.json"
else
  echo "Unexpected gh invocation: $*" >&2
  exit 1
fi
EOF
cat > "$tmp/bin/cosign" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
# The SHA flag and value must both be present.
[[ $# == 10 && $1 == verify-blob && $2 == "$GUIDES_ROOT"/.stage.*/guides.tar.gz &&
   $3 == --bundle && $4 == "${2%guides.tar.gz}guides.sigstore.json" &&
   $5 == --certificate-identity && $6 == "https://github.com/mattv8/trace/.github/workflows/release.yml@refs/tags/$TAG" &&
   $7 == --certificate-oidc-issuer && $8 == https://token.actions.githubusercontent.com &&
   $9 == --certificate-github-workflow-sha && ${10} == "$SHA" ]]
printf 'verified\n' >> "$TEST_TMP/verify-calls"
[[ ${FAIL_VERIFY:-0} == 0 ]]
EOF
cat > "$tmp/bin/curl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
[[ $# == 6 && $1 == --fail && $2 == --silent && $3 == --show-error && $4 == --max-time && $5 == 15 ]]
[[ $6 == "$GUIDES_LOCAL_URL" || $6 == "$GUIDES_PUBLIC_URL" ]]
if [[ ${INTERRUPT:-0} == 1 ]]; then
  kill -KILL "$PPID"
  exit 1
fi
[[ ${FAIL_PUBLIC:-0} == 0 || $6 != "$GUIDES_PUBLIC_URL" ]]
cat "$GUIDES_ROOT/current/docs/revision.txt"
EOF
chmod +x "$tmp/bin/"*

run_update() { bash "$repo/docker/docs/update.sh"; }
assert_current() { [[ $(readlink "$GUIDES_ROOT/current") == "releases/$1" ]]; }
expect_failure() {
  if run_update; then echo "Expected update failure" >&2; exit 1; fi
}

export TAG=v1.0.0 SHA=1111111111111111111111111111111111111111
run_update
assert_current v1.0.0
[[ $(cat "$GUIDES_ROOT/current/docs/revision.txt") == "$SHA" ]]
[[ $(wc -l < "$TEST_TMP/verify-calls") == 1 ]]

export TAG=v1.0.1 SHA=2222222222222222222222222222222222222222 FAIL_VERIFY=1
expect_failure
assert_current v1.0.0
[[ ! -e $GUIDES_ROOT/releases/v1.0.1 && ! -e $GUIDES_ROOT/pending ]]
unset FAIL_VERIFY

export FAIL_PUBLIC=1
expect_failure
assert_current v1.0.0
[[ ! -e $GUIDES_ROOT/pending ]]
unset FAIL_PUBLIC

# Kill the updater after its pointer swap, leaving its recovery record on disk.
export INTERRUPT=1
expect_failure
assert_current v1.0.1
[[ $(cat "$GUIDES_ROOT/pending") == releases/v1.0.0 ]]
unset INTERRUPT
export TAG=v1.0.0 SHA=1111111111111111111111111111111111111111
run_update
assert_current v1.0.0
[[ ! -e $GUIDES_ROOT/pending ]]

export TAG=v1.0.1 SHA=2222222222222222222222222222222222222222
run_update
assert_current v1.0.1
calls=$(wc -l < "$TEST_TMP/verify-calls")
export TAG=v1.0.0 SHA=1111111111111111111111111111111111111111
run_update
assert_current v1.0.1
[[ $(wc -l < "$TEST_TMP/verify-calls") == "$calls" ]]
echo "Guides updater offline checks passed"
