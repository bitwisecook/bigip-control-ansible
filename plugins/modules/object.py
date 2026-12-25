#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: object
short_description: "Manage one BIG-IP object of any kind"
description:
  - "Makes one object of any kind that the library manages have the fields that the task gives, or deletes it."
  - "The fields have the names of the catalogue, such as V(load-balancing-mode). The module of each kind, such as M(bitwisecook.bigip_control.ltm_pool), has typed options for the same fields."
  - "The module manages only the fields that the task gives. A field that the task does not give keeps its value on the device."
  - "In check mode, the module gives the preview of the change and sends nothing."
version_added: "0.1.0"
author:
  - "bigip-control"
extends_documentation_fragment:
  - bitwisecook.bigip_control.connection
attributes:
  check_mode:
    support: full
  diff_mode:
    support: full
options:
  kind:
    description:
      - "The kind, such as V(ltm/pool)."
    type: str
    required: true
  name:
    description:
      - "The path of the object, such as V(/Common/web)."
    type: str
    required: true
  state:
    description:
      - "V(present) makes the object have the fields that the task gives. V(absent) deletes it."
    type: str
    choices: [present, absent]
    default: present
  accept_irreversible:
    description:
      - "Accept a change that the library cannot undo, such as the delete of a pool with members. Without it, the library refuses that change."
    type: bool
    default: false
  fields:
    description:
      - "The value of each field, by its catalogue name. V(null) sets the field to none."
    type: dict
    default: {}
  parts:
    description:
      - "The parts, by their kind, such as V(ltm/pool/members): a list of dicts with C(name) and the value of each field."
    type: dict
    default: {}
  absent_parts:
    description:
      - "The parts to delete, by their kind, such as V(ltm/pool/members): a list of names."
      - A part that neither O(parts) nor this option names does not change.
    type: dict
    default: {}
"""

EXAMPLES = r"""
# This task can change an object of each kind that the library knows.
- name: Set the ratio of a pool member
  bitwisecook.bigip_control.object:
    # The kind is the tmsh name with slashes.
    kind: ltm/pool
    name: /Common/web
    # The members are parts of the pool. Only the members in this list change.
    parts:
      ltm/pool/members:
        - name: /Common/web1:80
          # The member gets this ratio. A second run finds the value and changes nothing.
          ratio: 5
    provider: "{{ bigip }}"
"""

RETURN = r"""
run:
  description: The ID of the run of the change.
  returned: when the module sends a change
  type: str
preview:
  description: The preview of the change, with the redacted value of each field.
  returned: always
  type: dict
audit:
  description: The audit of the change, with the value before, the planned value and the value now of each field.
  returned: when the provider sets audit to always, or after a recovery
  type: dict
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    INTERNAL,
    PROVIDER,
    Failure,
    converge,
    warn,
)


def main():
    module = AnsibleModule(
        argument_spec={
            "provider": PROVIDER,
            "kind": {"type": "str", "required": True},
            "name": {"type": "str", "required": True},
            "state": {"type": "str", "choices": ["present", "absent"], "default": "present"},
            "accept_irreversible": {"type": "bool", "default": False},
            "fields": {"type": "dict", "default": {}},
            "parts": {"type": "dict", "default": {}},
            "absent_parts": {"type": "dict", "default": {}},
            **INTERNAL,
        },
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    params = module.params
    try:
        result = converge(
            params, params["kind"], dict(params["fields"]), dict(params["parts"]),
            absent=dict(params["absent_parts"]), check=module.check_mode,
        )
    except Failure as error:
        module.fail_json(**warn(module, error.result))
    if not module._diff:
        result.pop("diff", None)
    module.exit_json(**warn(module, result))


if __name__ == "__main__":
    main()
