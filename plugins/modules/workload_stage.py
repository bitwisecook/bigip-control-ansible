#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: workload_stage
short_description: Apply a native BIG-IP workload across an ordered estate stage
description:
  - Compiles a native workload into per-authority plans and runs the selected participants through the durable estate coordinator.
  - Reuse the release, stage and journal to recover an interrupted apply. A changed intent or management scope requires a new release or stage.
  - Check mode previews a new stage or reads its recorded status.
version_added: "0.1.0"
author:
  - bigip-control
options:
  release:
    description: Stable name of the release.
    type: str
    required: true
  stage:
    description: Stable name of the stage within the release.
    type: str
    required: true
  document:
    description: Native workload YAML or JSON.
    type: str
    required: true
  placement:
    description: Mapping of document roles to authority names.
    type: dict
    required: true
  peers:
    description: Management endpoints in switch order. Include all ConfigSync peers. Receiving peers do not switch independently.
    type: list
    elements: dict
    required: true
    suboptions:
      authority:
        description: Stable authority name also used by other tasks sharing the journal.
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
  config_sync:
    description: Reviewed manual ConfigSync groups under the hold policy.
    type: list
    elements: dict
    suboptions:
      writer:
        description: Stage authority whose workload switch is pushed to the group.
        type: str
        required: true
      group:
        description: Full ConfigSync group name.
        type: str
        required: true
      peers:
        description: Complete mapping from authorities to full CM device names.
        type: dict
        required: true
      expected:
        description: Prior revision shared by the group, as returned by the config_sync_group module.
        type: dict
        required: true
      traffic_group:
        description: Full traffic group name for a sync-failover group.
        type: str
      accept_receiving_save:
        description: Accept that receiving devices can save their configuration.
        type: bool
        default: false
  journal:
    description: Durable journal directory shared by tasks that manage the same authorities.
    type: path
    required: true
  timeout:
    description: Deadline in seconds for preview, apply or recovery.
    type: int
    default: 60
  policy:
    description: How the coordinator responds to a participant refusal after the decision. Retry drafts are available to the live coordinator.
    type: str
    choices: [revert, hold, retry]
    default: revert
  accept_irreversible:
    description: Accepts irreversible steps shown in the stage preview.
    type: bool
    default: false
attributes:
  check_mode:
    support: full
requirements:
  - bigip_control
"""

EXAMPLES = r"""
# This task applies one workload to two devices, as one stage.
- name: Switch the checkout workload in reviewed authority order
  bitwisecook.bigip_control.workload_stage:
    # The release and the stage name this change. Use a new name for a new change.
    release: "{{ checkout_release }}"
    stage: edge
    document: "{{ checkout_workload }}"
    # The document names two roles. This line gives each role a device.
    placement: {primary: east-a, secondary: west-a}
    # Give the management address and the account of each device.
    peers: "{{ checkout_management_endpoints }}"
    # If the run stops, the same task continues from this journal.
    journal: "{{ bigip_journal }}"
"""

RETURN = r"""
stage_id:
  description: Durable identifier of the estate stage.
  returned: always
  type: str
estate:
  description: Journal state and status of each participant.
  returned: when the stage has a journal record
  type: dict
preview:
  description: Checked plans indexed by authority.
  returned: during the first preview
  type: dict
config_sync:
  description: Reviewed prior group revision and peer readback indexed by writer.
  returned: during the first preview of a stage with ConfigSync groups
  type: dict
guarantee:
  description: Traffic guarantee of this stage.
  returned: always
  type: str
"""

import json

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    Failure,
    driver_of,
    failure,
    management_authority,
    hide_communities,
    show_preview,
    warn,
)


def estate_result(status):
    result = {
        "state": status.state,
        "decided": status.decided,
        "epoch": status.epoch,
        "participants": status.participants,
        "first_failure": status.first_failure,
    }
    if status.config_sync:
        result["config_sync"] = status.config_sync
    return result


def finish(result, status, check):
    if status is None:
        raise Failure("The workload stage is missing from its journal.",
                      code="bigip.estate.not-found", **result)
    result["estate"] = estate_result(status)
    if status.state == "committed":
        return result
    if status.state in ("aborted", "partial"):
        fallback = "bigip.estate.partial" if status.state == "partial" else "bigip.estate.not-switched"
        code = status.first_failure[1] if status.first_failure else fallback
        raise Failure(f"The workload stage ended in state {status.state}.", code=code, **result)
    if check:
        return {**result, "changed": True}
    raise Failure("The workload stage is still unresolved. Repeat the same stage to recover it.",
                  code="bigip.run.in-doubt", **result)


def run(params, check, exchanges=None):
    from bigip_control import Adaptor, Connection, Estate, Providers, RestDriver, Stage, TmshDriver
    from bigip_control.errors import BigipError

    release, stage_name = params["release"], params["stage"]
    timeout = float(params.get("timeout", 60))
    if not release.strip() or not stage_name.strip() or timeout <= 0 or not params["peers"]:
        raise Failure("A workload stage needs a release, stage, positive timeout and one or more endpoints.")

    groups = params.get("config_sync") or []
    group_peers = {authority for group in groups for authority in group["peers"]}
    receivers = {authority for group in groups for authority in group["peers"] if authority != group["writer"]}
    if not group_peers.issubset(peer["authority"] for peer in params["peers"]):
        raise Failure("Every ConfigSync authority needs a management endpoint in peers.")
    drivers, scope, endpoints = {}, {}, set()
    stage_id = None
    try:
        for peer in params["peers"]:
            authority = peer["authority"]
            endpoint = management_authority(peer["server"], peer.get("server_port", 443))
            origin = endpoint.lower()
            if not authority.strip() or authority in drivers or origin in endpoints:
                raise Failure("Each workload participant needs a distinct authority and management endpoint.")
            endpoints.add(origin)
            exchange = exchanges[authority] if exchanges is not None else driver_of({
                **peer, "timeout": timeout, "validate_certs": True,
            })
            if not getattr(exchange, "verifies_tls", False):
                raise Failure("A workload stage requires a verified management exchange.")
            connection = Connection.exchange(exchange).with_account(peer["user"]).with_authority(endpoint)
            drivers[authority] = [RestDriver(connection)]
            if authority in group_peers:
                drivers[authority].append(TmshDriver(Connection.shell_over_rest(connection)))
            scope[authority] = [endpoint, peer["user"], peer.get("driver")]

        with Adaptor.open(drivers, providers=Providers.journal(params["journal"])) as adaptor:
            estate = Estate(adaptor)
            tx = estate.transaction(release, Stage(stage_name, [authority for authority in drivers if authority not in receivers]))
            stage_id = tx.id
            tx.policy = params.get("policy", "revert")
            tx.use_workload(
                params["document"], placement=params["placement"],
                request_scope=json.dumps(scope, sort_keys=True),
                accept_irreversible=bool(params.get("accept_irreversible")),
            )
            for group in groups:
                before = {key: group[key] for key in ("group", "peers", "expected")}
                tx.sync_group(group["writer"], before, traffic_group=group.get("traffic_group"),
                              accept_receiving_save=bool(group.get("accept_receiving_save")))
            result = {"changed": False, "stage_id": stage_id, "guarantee": tx.guarantee}
            earlier = tx.workload_status()
            if earlier is not None:
                status = earlier
                if not check and earlier.state in ("preparing", "prepared", "decided"):
                    status = tx.recover_workload(timeout=timeout)
                    result["changed"] = status is not None and status.state == "committed"
                return finish(result, status, check)

            if groups:
                previews, result["config_sync"] = tx.preview_with_sync(timeout=timeout)
            else:
                previews = tx.preview(timeout=timeout)
            result["preview"] = {name: hide_communities(preview.as_dict()) for name, preview in previews.items()}
            for authority, preview in previews.items():
                shown = {}
                show_preview(preview, shown)
                result.setdefault("warnings", []).extend(f"{authority}: {text}" for text in shown.get("warnings", []))
                if preview.blockers:
                    raise failure(preview.blockers[0], authority=authority, **result)
            result["changed"] = any(preview.units for preview in previews.values())
            if check or not result["changed"]:
                return result
            tx.commit(timeout=timeout)
            return finish(result, tx.workload_status(), check)
    except BigipError as error:
        raise failure(error, stage_id=stage_id) from error
    except ValueError as error:
        raise Failure("The workload stage contains an invalid input.", code="bigip.key.invalid",
                      stage_id=stage_id) from error


def main():
    module = AnsibleModule(
        argument_spec={
            "release": {"type": "str", "required": True},
            "stage": {"type": "str", "required": True},
            "document": {"type": "str", "required": True, "no_log": True},
            "placement": {"type": "dict", "required": True},
            "peers": {"type": "list", "elements": "dict", "required": True, "options": {
                "authority": {"type": "str", "required": True},
                "server": {"type": "str", "required": True},
                "server_port": {"type": "int", "default": 443},
                "user": {"type": "str", "required": True},
                "password": {"type": "str", "required": True, "no_log": True},
                "ca_file": {"type": "path"},
                "driver": {"type": "str"},
            }},
            "config_sync": {"type": "list", "elements": "dict", "options": {
                "writer": {"type": "str", "required": True},
                "group": {"type": "str", "required": True},
                "peers": {"type": "dict", "required": True},
                "expected": {"type": "dict", "required": True},
                "traffic_group": {"type": "str"},
                "accept_receiving_save": {"type": "bool", "default": False},
            }},
            "journal": {"type": "path", "required": True},
            "timeout": {"type": "int", "default": 60},
            "policy": {"type": "str", "choices": ["revert", "hold", "retry"], "default": "revert"},
            "accept_irreversible": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        result = run(module.params, module.check_mode)
    except Failure as err:
        module.fail_json(**warn(module, err.result))
    module.exit_json(**warn(module, result))


if __name__ == "__main__":
    main()
