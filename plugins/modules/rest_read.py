#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: rest_read
short_description: "Read one iControl REST route of a BIG-IP"
description:
  - "Sends one GET of a route that the catalogue knows, through the driver of the provider, and gives the answer of the device."
  - "The result has the text (hidden) in place of the value of a secret field, such as a password or an SNMP community."
  - "The library encodes the request target from the route template and its parameters. A route that the catalogue does not know fails before a send."
  - "The module reads only. No module writes through a driver: a write goes through the modules of each kind."
version_added: "0.1.0"
author:
  - "bigip-control"
extends_documentation_fragment:
  - bitwisecook.bigip_control.connection
attributes:
  check_mode:
    support: full
options:
  route:
    description:
      - "The route template, such as V(/mgmt/tm/ltm/pool/{resource-id})."
    type: str
    required: true
  parameters:
    description:
      - "The path parameters, in the order of the template, such as V(~Common~web)."
    type: list
    elements: str
    default: []
  query:
    description:
      - "The query, such as V({expandSubcollections: true})."
    type: dict
    default: {}
  status_code:
    description:
      - "The statuses that are a success."
    type: list
    elements: int
    default: [200]
"""

EXAMPLES = r"""
# This task sends one GET. It changes nothing on the device.
- name: Read a pool with its members
  bitwisecook.bigip_control.rest_read:
    # The route is the path from the REST catalogue, with its parameters in braces.
    route: /mgmt/tm/ltm/pool/{resource-id}
    # A slash in a name is a tilde in a REST path.
    parameters: [~Common~web]
    # With this query, the reply has the members too.
    query: {expandSubcollections: true}
    provider: "{{ bigip }}"
  # Later tasks find the reply in this variable.
  register: pool
"""

RETURN = r"""
status:
  description: The HTTP status.
  returned: always
  type: int
json:
  description: The body, if it is JSON.
  returned: when the body is JSON
  type: raw
content:
  description: The body as text, if it is not JSON.
  returned: when the body is not JSON
  type: str
"""

import json

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    PROVIDER,
    Failure,
    driver_of,
    failure,
    hide_secrets,
)


def read(params, driver=None):
    """One GET of a catalogued route."""
    from bigip_control.driver.rest import request_target
    from bigip_control.errors import BigipError
    from bigip_control.transport import Request

    try:
        target = request_target(params["route"], *params.get("parameters") or [],
                                query=params.get("query") or {})
    except BigipError as error:
        raise failure(error) from error
    driver = driver or driver_of(params["provider"])
    try:
        answer = driver.send(Request("GET", target, (("Accept", "application/json"),), b""))
    except BigipError as error:
        raise Failure(f"The read of {target} failed: {error}", target=target, code=error.code) from error
    except Exception as error:  # noqa: BLE001 - a driver can raise anything; a read reports it
        raise Failure(f"The read of {target} failed: {error}", target=target) from error
    result = {"changed": False, "status": answer.status, "target": target}
    try:
        result["json"] = hide_secrets(target, json.loads(answer.content or b"null"))
    except ValueError:
        result["content"] = answer.content.decode("utf-8", "replace")
    if answer.status not in (params.get("status_code") or [200]):
        raise Failure(f"The device answered {answer.status} to GET {target}.", **result)
    return result


def main():
    module = AnsibleModule(
        argument_spec={
            "provider": PROVIDER,
            "route": {"type": "str", "required": True},
            "parameters": {"type": "list", "elements": "str", "default": []},
            "query": {"type": "dict", "default": {}},
            "status_code": {"type": "list", "elements": "int", "default": [200]},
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
