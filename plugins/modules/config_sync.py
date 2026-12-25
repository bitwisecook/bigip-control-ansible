#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: config_sync
short_description: Apply a reviewed BIG-IP device-group ConfigSync push
description:
  - Checks the exact prior revision, writer revision and membership from every management endpoint.
  - Records a possible push before submission. Running the same request again recovers by peer readback.
  - Keep the same durable journal and management authority names for every participating task.
version_added: "0.1.0"
author:
  - bigip-control
options:
  group:
    description: Full path of the device group.
    type: str
    required: true
  writer:
    description: Authority of the management endpoint that holds the expected revision.
    type: str
    required: true
  request_id:
    description: Stable idempotency key for this reviewed push.
    type: str
    required: true
  previous:
    description: Exact revision that the receiving devices held before the writer changed configuration.
    type: dict
    required: true
  expected:
    description: Exact desired revision observed on the writer. Both revisions use C(originator), C(id), C(device_data_id) and C(timestamp) as returned by M(bitwisecook.bigip_control.config_sync_group).
    type: dict
    required: true
  peers:
    description: One management endpoint per member of the reviewed group.
    type: list
    elements: dict
    required: true
    suboptions:
      authority:
        description: Stable name also used by other tasks sharing the journal.
        type: str
        required: true
      device:
        description: Full BIG-IP device path expected at the endpoint.
        type: str
        required: true
      server:
        description: Management hostname or address.
        type: str
        required: true
      server_port:
        description: Management HTTPS port.
        type: int
        default: 443
      user:
        description: Management account.
        type: str
        required: true
      password:
        description: Password of the management account.
        type: str
        required: true
      ca_file:
        description: PEM file of the certificate authorities to trust in place of those of the system.
        type: path
      driver:
        description: Optional import path of a verified custom exchange.
        type: str
  journal:
    description: Shared durable journal directory on the controller.
    type: path
    required: true
  timeout:
    description: Deadline in seconds for the preview or apply.
    type: int
    default: 60
  accept_receiving_save:
    description: Accept that the receiving peers can save their configuration.
    type: bool
    default: false
attributes:
  check_mode:
    support: full
requirements:
  - bigip_control
"""

EXAMPLES = r"""
# This task pushes the configuration of one device to the others in its group.
- name: Push the reviewed edge group revision
  bitwisecook.bigip_control.config_sync:
    group: /Common/edge
    # The configuration of this device goes to the other devices.
    writer: edge_a
    # The same request ID always means the same push. A new release needs a new ID.
    request_id: "edge-release-{{ release }}"
    # The push stops if one of these two revisions is not on the device.
    previous: "{{ prior_revision }}"
    expected: "{{ writer_revision }}"
    # Give the management address of each device in the group.
    peers: "{{ edge_management_endpoints }}"
    journal: "{{ bigip_journal }}"
    # A device that receives the push can also save it. This line accepts that.
    accept_receiving_save: true
"""

RETURN = r"""
preview:
  description: Reviewed peer preconditions and receiving save effect.
  returned: check mode for a new request
  type: dict
sync:
  description: Durable record of the journalled request.
  returned: when the journal has recorded this request
  type: dict
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    Failure,
    driver_of,
    failure,
    management_authority,
)


def run(params, check, exchanges=None):
    from bigip_control import Adaptor, Connection, Estate, Providers, TmshDriver
    from bigip_control.errors import BigipError

    peers = {}
    endpoints = set()
    drivers = {}
    timeout = float(params.get("timeout") or 60)
    if timeout <= 0 or not params["request_id"]:
        raise Failure("Use a positive timeout and nonempty ConfigSync request ID.")
    try:
        for peer in params["peers"]:
            authority = peer["authority"]
            endpoint = management_authority(peer["server"], peer.get("server_port", 443))
            if not authority or authority in peers or endpoint in endpoints:
                raise Failure("Each ConfigSync peer needs a distinct authority and management endpoint.")
            endpoints.add(endpoint)
            peers[authority] = peer["device"]
            exchange = exchanges[authority] if exchanges is not None else driver_of({
                **peer, "timeout": timeout, "validate_certs": True,
            })
            connection = Connection.exchange(exchange).with_account(peer["user"]).with_authority(endpoint)
            drivers[authority] = TmshDriver(Connection.shell_over_rest(connection))

        intent = {
            "writer": params["writer"], "previous": params["previous"],
            "target": {"group": params["group"], "peers": peers, "expected": params["expected"]},
        }
        request = params["request_id"]
        with Adaptor.open(drivers, providers=Providers.journal(params["journal"])) as adaptor:
            estate = Estate(adaptor)
            earlier = estate.config_sync_status(request)
            if earlier is not None and earlier["intent"] != intent:
                raise Failure("The ConfigSync request ID is bound to another reviewed intent.",
                              code="bigip.request.reused", run=earlier["id"])
            if check:
                if earlier is not None:
                    return {"changed": earlier["state"] in ("attempted", "acknowledged"), "sync": earlier}
                preview = estate.preview_config_sync(intent, timeout=timeout)
                return {"changed": preview["ready"], "preview": preview}
            # The record does not say who made the peers equal, so a run whose reply was lost needs the state before it.
            differed = (earlier is None or earlier["state"] == "not-sent") and not (
                estate.preview_config_sync(intent, timeout=timeout)["evidence"]["converged"])
            record = estate.apply_config_sync(
                request, intent, accept_receiving_save=bool(params.get("accept_receiving_save")), timeout=timeout,
            )
    except BigipError as error:
        raise failure(error, request_id=params["request_id"]) from error
    except ValueError as error:
        raise Failure("The reviewed ConfigSync intent has an invalid revision or field.",
                      code="bigip.key.invalid") from error
    return {"changed": differed and record["state"] == "satisfied", "sync": record}


def main():
    module = AnsibleModule(
        argument_spec={
            "group": {"type": "str", "required": True},
            "writer": {"type": "str", "required": True},
            "request_id": {"type": "str", "required": True},
            "previous": {"type": "dict", "required": True},
            "expected": {"type": "dict", "required": True},
            "peers": {"type": "list", "elements": "dict", "required": True, "options": {
                "authority": {"type": "str", "required": True},
                "device": {"type": "str", "required": True},
                "server": {"type": "str", "required": True},
                "server_port": {"type": "int", "default": 443},
                "user": {"type": "str", "required": True},
                "password": {"type": "str", "required": True, "no_log": True},
                "ca_file": {"type": "path"},
                "driver": {"type": "str"},
            }},
            "journal": {"type": "path", "required": True},
            "timeout": {"type": "int", "default": 60},
            "accept_receiving_save": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        result = run(module.params, module.check_mode)
    except Failure as err:
        module.fail_json(**err.result)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
