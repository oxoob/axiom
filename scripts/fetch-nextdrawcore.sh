#!/usr/bin/env bash
# Put nextdrawcore's wheel in vendor/, where pyproject.toml expects it.
#
# nextdraw-api (Bantam Tools' zip) requires nextdrawcore from a wheel inside its own
# unpacked archive, by absolute path, so a lockfile made on one machine names a folder in
# that machine's uv cache. pyproject.toml overrides that with vendor/<wheel>; this script
# extracts the wheel from the same zip. The wheel is not committed (its license is not
# stated), so every machine runs this before `uv sync` (make install, make deploy).
#
# Both hashes come from uv.lock: the zip's is checked here, the wheel's by uv when it installs.
# Runs with macOS's bash 3.2; needs curl, unzip and shasum.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="$ROOT/uv.lock"

# The [[package]] block of one package in uv.lock.
package_block() {
  awk -v name="$1" '
    /^\[\[package\]\]/ { inside = 0 }
    $0 == "name = \"" name "\"" { inside = 1 }
    inside' "$LOCK"
}

api="$(package_block nextdraw-api)"
core="$(package_block nextdrawcore)"
zip_url="$(sed -n 's/^source = { url = "\(.*\)" }$/\1/p' <<<"$api")"
zip_hash="$(sed -n 's/^sdist = { hash = "sha256:\([0-9a-f]*\)".*/\1/p' <<<"$api")"
wheel_path="$(sed -n 's/^source = { path = "\(.*\)" }$/\1/p' <<<"$core")"
wheel_hash="$(sed -n 's/.*filename = ".*", hash = "sha256:\([0-9a-f]*\)".*/\1/p' <<<"$core")"
if [[ -z "$zip_url" || -z "$zip_hash" || "$wheel_path" != vendor/*.whl || -z "$wheel_hash" ]]; then
  echo "error: can't find nextdraw-api's zip or nextdrawcore's vendor wheel in $LOCK" >&2
  exit 1
fi
wheel="$ROOT/$wheel_path"

sha256() { shasum -a 256 "$1" | awk '{print $1}'; }

if [[ -f "$wheel" && "$(sha256 "$wheel")" == "$wheel_hash" ]]; then
  exit 0  # already there
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
echo "==> Fetching $(basename "$wheel") from $zip_url"
curl -fsSL --max-time 300 -o "$tmp/nextdraw_api.zip" "$zip_url"
actual="$(sha256 "$tmp/nextdraw_api.zip")"
if [[ "$actual" != "$zip_hash" ]]; then
  echo "error: $zip_url has sha256 $actual, uv.lock expects $zip_hash" >&2
  echo "(Bantam Tools may have published a new version: update it on the dev machine with uv lock.)" >&2
  exit 1
fi
unzip -q -j -o "$tmp/nextdraw_api.zip" "*prebuilt_dependencies/$(basename "$wheel")" -d "$tmp/out"
if [[ "$(sha256 "$tmp/out/$(basename "$wheel")")" != "$wheel_hash" ]]; then
  echo "error: the wheel in the zip doesn't match uv.lock" >&2
  exit 1
fi
mkdir -p "$(dirname "$wheel")"
mv "$tmp/out/$(basename "$wheel")" "$wheel"
echo "==> $wheel_path ready"
