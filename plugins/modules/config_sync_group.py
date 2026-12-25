#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: config_sync_group
short_description: Read one BIG-IP device's ConfigSync group revisions
description:
  - Reads the local device identity and exact revisions for a named ConfigSync group.
  - Requires verified device replies and an account permitted to run the ConfigSync diagnostic.
  - Read each peer independently to collect evidence of group convergence.
version_added: "0.1.0"
author:
  - bigip-control
extends_documentation_fragment:
  - bitwisecook.bigip_control.connection
options:
  group:
    description: Full path of the ConfigSync group.
    type: str
    required: true
attributes:
  check_mode:
    support: full
"""

EXAMPLES = r"""
# This task only reads the state of one device group.
- name: Read the device's view of the edge ConfigSync group
  bitwisecook.bigip_control.config_sync_group:
    provider: "{{ bigip }}"
    group: /Common/edge
  # Later tasks find the revisions in this variable.
  register: edge_config_sync
"""

RETURN = r"""
group_status:
  description: The group path, local device path and a member-to-revision mapping.
  returned: success
  type: dict
  contains:
    group:
      description: Full group path.
      type: str
    local:
      description: Full device path of the management endpoint.
      type: str
    auto_sync:
      description: Whether automatic synchronisation is enabled. Null if unreported.
      type: bool
    full_load_on_sync:
      description: Whether the group requests a full load for every sync. Null if unreported.
      type: bool
    kind:
      description: Configured device-group kind. Null if unreported.
      type: str
    members:
      description: Each full device path maps to its originator, ID, device data ID and native timestamp, or null when uninitialised.
      type: dict
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    PROVIDER,
    Failure,
    failure,
    open_device,
)


def read(params, driver=None):
    from bigip_control.errors import BigipError

    provider = params["provider"]
    try:
        adaptor, device = open_device(provider, driver, tmsh=True)
        with adaptor:
            report = device.config_sync_group(params["group"], timeout=float(provider.get("timeout") or 60))
    except BigipError as error:
        raise failure(error) from error
    return {"changed": False, "group_status": report}


def main():
    module = AnsibleModule(
        argument_spec={"provider": PROVIDER, "group": {"type": "str", "required": True}},
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        result = read(module.params)
    except Failure as error:
        module.fail_json(**error.result)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
