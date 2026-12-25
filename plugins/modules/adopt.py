#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: adopt
short_description: "Import existing BIG-IP objects"
description:
  - "Records an ownership claim of existing objects for the owner of the provider: the live revision, the managed fields, the actor and the approval. It changes no field of an object, and it writes nothing to the device."
  - "After the claim, only tasks with the same owner change the objects. V(state=absent) ends the management and leaves the objects in place."
  - "The claims are in the journal of the provider. Keep the folder."
  - "In check mode, the module reads the objects and the claims, and records nothing."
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
  names:
    description:
      - "The path of each object, such as V(/Common/web). The module claims all of them, or none."
    type: list
    elements: str
    required: true
  managed:
    description:
      - "The fields that the owner manages, by their catalogue names. Empty for the full object."
      - "The list is a limit. A later task of the same owner that changes another field fails with C(bigip.ownership.unmanaged), and nothing is sent. The list also blocks a delete of the object, which needs the full object."
      - "A change of an entry is a change of the field that has it, so V(members) covers each member of a pool."
      - "To add fields, run this module again with the longer list."
    type: list
    elements: str
    default: []
  actor:
    description:
      - "Who adopts. The default is the user that runs the module."
    type: str
  approval:
    description:
      - "The approval of the adoption, such as a change ticket."
    type: str
    required: true
  state:
    description:
      - "V(present) claims the objects. V(absent) ends the claims of the owner."
    type: str
    choices: [present, absent]
    default: present
notes:
  - "The provider needs C(owner)."
"""

EXAMPLES = r"""
# This task claims a pool that is already on the device. It changes no field of the pool.
- name: Import the shop pool
  bitwisecook.bigip_control.adopt:
    kind: ltm/pool
    names: [/Common/shop]
    # Later tasks of this owner can change only these fields.
    managed: [members, load-balancing-mode]
    # The journal keeps this reference with the claim.
    approval: CHG-1042
    # The claim is for this owner.
    provider: "{{ bigip | combine({'owner': 'shop'}) }}"
"""

RETURN = r"""
claims:
  description: The claim of each object, after the task.
  returned: always
  type: list
  elements: dict
"""

import getpass

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    PROVIDER,
    Failure,
    claim_of,
    failure,
    needs_shell,
    open_device,
)


def run(params, check, driver=None):
    """Claims the objects for the owner, or ends the claims."""
    from bigip_control.errors import BigipError

    provider = params["provider"]
    owner = provider.get("owner")
    if not owner:
        raise Failure("The provider needs an owner to adopt objects.")
    actor = params.get("actor") or getpass.getuser()
    try:
        _, device = open_device(provider, driver, tmsh=needs_shell(params["kind"]))
        keys = [device.key(params["kind"], name) for name in params["names"]]
        before = device.claims(keys)
        result = {"changed": False}
        if params.get("state", "present") == "absent":
            mine = [key for key, claim in zip(keys, before) if claim is not None and claim.owner == owner]
            others = [(key, claim) for key, claim in zip(keys, before)
                      if claim is not None and claim.owner != owner]
            if others:
                key, claim = others[0]
                raise Failure(f"{key.kind} {key.name} is owned by {claim.owner}, not {owner}.",
                              code="bigip.ownership.other")
            if mine and not check:
                device.relinquish(mine, owner=owner, actor=actor, approval=params["approval"])
            result["changed"] = bool(mine)
            result["claims"] = [
                {"kind": key.kind, "name": key.name, "claim": None if key in mine or claim is None
                 else claim_of(claim)} for key, claim in zip(keys, before)]
            return result
        managed = sorted(params.get("managed") or [])
        timeout = float(provider.get("timeout") or 60)
        view = device.load(keys=keys, timeout=timeout)
        wanted = []
        for key, claim in zip(keys, before):
            if claim is not None and claim.owner != owner:
                raise Failure(f"{key.kind} {key.name} is owned by {claim.owner}, not {owner}.",
                              code="bigip.ownership.other")
            observation = view.observation(key)
            if observation is None or observation.presence != "present":
                raise Failure(f"{key.kind} {key.name} is not present, so it cannot be adopted.",
                              code="bigip.adopt.absent")
            if claim is None or sorted(claim.managed) != managed:
                wanted.append(key)
        claims = dict(zip(keys, before))
        if wanted and not check:
            for claim in device.adopt(wanted, owner=owner, managed=managed, actor=actor,
                                      approval=params["approval"], expected=view,
                                      timeout=timeout):
                claims[claim.key] = claim
        result["changed"] = bool(wanted)
        result["claims"] = [
            {"kind": key.kind, "name": key.name,
             "claim": claim_of(claims[key]) if claims[key] is not None else None}
            for key in keys]
        return result
    except BigipError as error:
        raise failure(error) from error


def main():
    module = AnsibleModule(
        argument_spec={
            "provider": PROVIDER,
            "kind": {"type": "str", "required": True},
            "names": {"type": "list", "elements": "str", "required": True},
            "managed": {"type": "list", "elements": "str", "default": []},
            "actor": {"type": "str"},
            "approval": {"type": "str", "required": True},
            "state": {"type": "str", "choices": ["present", "absent"], "default": "present"},
        },
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        module.exit_json(**run(module.params, module.check_mode))
    except Failure as error:
        module.fail_json(**error.result)


if __name__ == "__main__":
    main()
