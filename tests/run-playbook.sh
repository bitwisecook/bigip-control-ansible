#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Runs the playbook tests. BIGIP_CONTROL_PYTHON is the folder of the bigip_control package
# when it is not installed, such as bigip-control-rs/bindings/python/python.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/ansible_collections/bitwisecook"
ln -s "$here" "$work/ansible_collections/bitwisecook/bigip_control"
export ANSIBLE_COLLECTIONS_PATH="$work"
export PYTHONPATH="$work:$here/tests${BIGIP_CONTROL_PYTHON:+:$BIGIP_CONTROL_PYTHON}${PYTHONPATH:+:$PYTHONPATH}"
python="${ANSIBLE_PYTHON:-$(command -v python3)}"
cd "$work"
"$python" -m unittest ansible_collections.bitwisecook.bigip_control.tests.unit.test_host \
    ansible_collections.bitwisecook.bigip_control.tests.unit.test_certificate \
    ansible_collections.bitwisecook.bigip_control.tests.unit.test_layers \
    ansible_collections.bitwisecook.bigip_control.tests.unit.test_config_sync \
    ansible_collections.bitwisecook.bigip_control.tests.unit.test_config_sync_group \
    ansible_collections.bitwisecook.bigip_control.tests.unit.test_workload_stage \
    ansible_collections.bitwisecook.bigip_control.tests.unit.test_copy
for playbook in "$here"/tests/playbook/*.yml; do
  ansible-playbook -i localhost, -c local -e "ansible_python_interpreter=$python" \
    -e "journal=$work/journal" "$playbook"
done
