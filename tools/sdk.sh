#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Builds the wheel of the Python SDK at the revision in sdk.rev.
#
#   tools/sdk.sh fetch    clone the SDK next to this repository, and its dependencies
#   tools/sdk.sh build    build/release/*.whl, for tests and users
#   tools/sdk.sh fixture  build/fixture/*.whl, with the synthetic capabilities of
#                         two recovery tests. Never give it to a user.
#
# Needs maturin and a stable Rust. BIGIP_CONTROL_SDK is the SDK folder, if it is
# not ../bigip-control-rs. SDK_ANY_REVISION=1 permits another revision or local
# changes, for SDK work.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
sdk=${BIGIP_CONTROL_SDK:-$here/../bigip-control-rs}
revision=$(<"$here/sdk.rev")

fetch() {
  [[ -e "$sdk" ]] || git clone --quiet --no-checkout https://github.com/bitwisecook/bigip-control-rs.git "$sdk"
  if [[ "$(git -C "$sdk" rev-parse HEAD)" != "$revision" || ! -e "$sdk/Cargo.toml" ]]; then
    if [[ -e "$sdk/Cargo.toml" && -n "$(git -C "$sdk" status --porcelain)" ]]; then
      echo "Keep your changes in $sdk before you change its revision." >&2
      exit 1
    fi
    git -C "$sdk" fetch --quiet origin
    git -C "$sdk" -c advice.detachedHead=false checkout --quiet --detach "$revision"
  fi
  bash "$sdk/tools/sync-bigip-conf-tree-rs.sh"
}

wheel() {
  if [[ -z "${SDK_ANY_REVISION:-}" ]] &&
    [[ "$(git -C "$sdk" rev-parse HEAD)" != "$revision" || -n "$(git -C "$sdk" status --porcelain)" ]]; then
    echo "$sdk is not a clean checkout of $revision." >&2
    exit 1
  fi
  rm -rf "$here/build/$1"
  (cd "$sdk/bindings/python" &&
    CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$here/build/target}" maturin build --release --locked --out "$here/build/$1")
}

case "${1:-}" in
  fetch) fetch ;;
  build) unset BIGIP_PRIVATE_CATALOGUE; wheel release ;;
  fixture) export BIGIP_PRIVATE_CATALOGUE="$here/tests/fixtures/capability"; wheel fixture ;;
  *) sed -n '3,12p' "$0" >&2; exit 2 ;;
esac
