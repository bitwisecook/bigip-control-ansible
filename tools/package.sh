#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Makes the Galaxy archive in dist/ and checks that Ansible reads each module
# from it. It publishes nothing.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$here/dist"
ansible-galaxy collection build --force --output-path "$here/dist" "$here"
version=$(awk '$1 == "version:" {print $2}' "$here/galaxy.yml")
archive="$here/dist/bitwisecook-bigip_control-$version.tar.gz"
if tar -tzf "$archive" | grep -E '(^|/)(build|dist)/|\.(whl|so)$'; then
  echo "The archive has build output." >&2
  exit 1
fi
ansible-galaxy collection install --offline --no-deps -p "$work" "$archive" > /dev/null
export ANSIBLE_COLLECTIONS_PATH="$work"
cd "$work"
modules=()
for file in "$work"/ansible_collections/bitwisecook/bigip_control/plugins/modules/*.py; do
  modules+=("bitwisecook.bigip_control.$(basename "$file" .py)")
done
ansible-doc --json "${modules[@]}" > "$work/docs.json"
python3 - "$work/docs.json" "${#modules[@]}" <<'P'
import json, sys
found = json.load(open(sys.argv[1], encoding="utf-8"))
broken = [name for name, entry in found.items() if not entry.get("doc")]
if broken or len(found) != int(sys.argv[2]):
    sys.exit(f"no documentation: {broken}, {len(found)} of {sys.argv[2]} modules")
print(f"{len(found)} modules have documentation")
P
shasum -a 256 "$archive"
