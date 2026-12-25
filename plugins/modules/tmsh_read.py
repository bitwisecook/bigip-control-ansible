#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: tmsh_read
short_description: "Read one tmsh component of a BIG-IP"
description:
  - "Runs one tmsh read, such as C(list ltm pool /Common/web), through the driver of the provider, and gives the text and the objects in it."
  - "The library makes the command from the options, so the module cannot run a command that changes the device."
  - "The result has the text (hidden) in place of the value of a secret field, such as a password or an SNMP community."
  - "The module reads only. No module writes through a driver."
version_added: "0.1.0"
author:
  - "bigip-control"
extends_documentation_fragment:
  - bitwisecook.bigip_control.connection
attributes:
  check_mode:
    support: full
options:
  component:
    description:
      - "The component, such as V(ltm pool), a module such as V(ltm), or V(/) for all modules."
    type: str
    required: true
  name:
    description:
      - "One object, such as V(/Common/web)."
    type: str
  pattern:
    description:
      - "The objects with a name that agrees, such as V(/Common/web*)."
    type: str
  folder:
    description:
      - "The objects in one folder and in the folders below it."
    type: str
  action:
    description:
      - "The read."
    type: str
    choices: [list, show]
    default: list
  arguments:
    description:
      - "More words of the command, such as the names of properties."
    type: list
    elements: str
    default: []
  without_defaults:
    description:
      - "Leave out each setting that has its default value, as a saved configuration does."
    type: bool
    default: false
"""

EXAMPLES = r"""
# This task runs `tmsh list ltm pool /Common/web`. It changes nothing on the device.
- name: List a pool
  bitwisecook.bigip_control.tmsh_read:
    component: ltm pool
    name: /Common/web
    provider: "{{ bigip }}"
"""

RETURN = r"""
text:
  description: The text as tmsh wrote it, without the warnings.
  returned: always
  type: str
tmsh_warnings:
  description: The warnings of tmsh, such as a deprecated component. The task shows them as warnings too.
  returned: always
  type: list
  elements: str
entries:
  description: Each object, with its header, name, body and settings, or null for a table or other text.
  returned: always
  type: list
  elements: dict
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    HIDDEN,
    PROVIDER,
    Failure,
    driver_of,
    failure,
    hide_tmsh_secrets,
    is_secret_field,
)


def read(params, driver=None):
    """One tmsh read."""
    from bigip_control import Connection, TmshDriver
    from bigip_control.driver import tmsh
    from bigip_control.errors import BigipError

    query = tmsh.Query(
        params["component"], params.get("name"), action=params.get("action") or "list",
        pattern=params.get("pattern"), folder=params.get("folder"),
        arguments=tuple(params.get("arguments") or ()),
        without_defaults=bool(params.get("without_defaults")),
    )
    try:
        exchange = driver or driver_of(params["provider"])
        native = TmshDriver(Connection.shell_over_rest(Connection.exchange(exchange)))
        output = tmsh.read(native, query)
    except BigipError as error:
        raise failure(error) from error
    entries = None if output.entries is None else [
        {"header": entry.header, "name": entry.name,
         "body": hide_tmsh_secrets(f"{query.component} {entry.header}", entry.body),
         "settings": [[name, HIDDEN if value not in ("", "none") and is_secret_field(
             f"{query.component} {entry.header}", name) else hide_tmsh_secrets(
                 f"{query.component} {entry.header}", value)] for name, value in entry.settings]}
        for entry in output.entries]
    # Ansible returns warnings of its own under this name, so the module gives them as
    # tmsh_warnings and adds them to the warnings of the task.
    return {"changed": False, "text": hide_tmsh_secrets(query.component, output.text), "tmsh_warnings": list(output.warnings),
            "options": list(output.options), "entries": entries}


def main():
    module = AnsibleModule(
        argument_spec={
            "provider": PROVIDER,
            "component": {"type": "str", "required": True},
            "name": {"type": "str"},
            "pattern": {"type": "str"},
            "folder": {"type": "str"},
            "action": {"type": "str", "choices": ["list", "show"], "default": "list"},
            "arguments": {"type": "list", "elements": "str", "default": []},
            "without_defaults": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        result = read(module.params)
    except Failure as error:
        module.fail_json(**error.result)
    for warning in result["tmsh_warnings"]:
        module.warn(warning)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
