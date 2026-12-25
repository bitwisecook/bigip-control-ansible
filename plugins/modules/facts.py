#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: facts
short_description: "Read objects of a BIG-IP"
description:
  - "Loads the objects of one kind, or one object, through the library, and gives their fields as facts."
  - "The fields have the names of the catalogue. A field that the device did not give is V(null); a field that the read could not get is a dict with its state."
version_added: "0.1.0"
author:
  - "bigip-control"
extends_documentation_fragment:
  - bitwisecook.bigip_control.connection
attributes:
  check_mode:
    support: full
options:
  kind:
    description:
      - "The kind, such as V(ltm/pool)."
    type: str
    required: true
  name:
    description:
      - "The path of one object, such as V(/Common/web). Without it, the module reads every object of the kind."
    type: str
"""

EXAMPLES = r"""
# This task only reads. Without a name, it gives each pool that the account can see.
- name: Read the pools
  bitwisecook.bigip_control.facts:
    # The kind is the tmsh name with slashes.
    kind: ltm/pool
    provider: "{{ bigip }}"
"""

RETURN = r"""
ansible_facts:
  description: The objects, in C(bigip_control.objects). An object that an owner claims has its claim in C(claim).
  returned: always
  type: dict
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    PROVIDER,
    Failure,
    claim_of,
    failure,
    fields_of,
    needs_shell,
    open_device,
)


def read(params, driver=None):
    """The objects of the kind, or the one object."""
    from bigip_control.errors import BigipError

    provider = params["provider"]
    try:
        _, device = open_device(provider, driver, tmsh=needs_shell(params["kind"]))
        view = device.load(
            params["kind"], params.get("name"), timeout=float(provider.get("timeout") or 60)
        )
        keys = [key for key in view.keys() if key.parent is None and view.observation(key) is not None]
        claims = device.claims(keys)
    except BigipError as error:
        raise failure(error) from error
    objects = []
    for key, claim in zip(keys, claims):
        observation = view.observation(key)
        entry = {"kind": key.kind, "name": key.name, "presence": observation.presence}
        if observation.presence == "present":
            entry["fields"] = fields_of(observation)
        if claim is not None:
            entry["claim"] = claim_of(claim)
        objects.append(entry)
    return {"changed": False, "ansible_facts": {"bigip_control": {"objects": objects}}}


def main():
    module = AnsibleModule(
        argument_spec={
            "provider": PROVIDER,
            "kind": {"type": "str", "required": True},
            "name": {"type": "str"},
        },
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        module.exit_json(**read(module.params))
    except Failure as error:
        module.fail_json(**error.result)


if __name__ == "__main__":
    main()
