#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Checks that the generated modules are the modules of the catalogue. BIGIP_CONTROL_GENERATE
# is the generator of bigip-control-rs (target/debug/bigip-control-generate).
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
"${BIGIP_CONTROL_GENERATE:-bigip-control-generate}" ansible "$here" --check
