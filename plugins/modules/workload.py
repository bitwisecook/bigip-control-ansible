#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: workload
short_description: Deploy a BIG-IP workload document
description:
  - Compiles a native workload, deploys a Declarative API application creates a classic iApp, or changes the lifecycle of an iApps LX block.
  - Uses the document's owner, checks borrowed resources and previews the managed changes in dependency order.
version_added: "0.1.0"
author:
  - bigip-control
extends_documentation_fragment:
  - bitwisecook.bigip_control.connection
attributes:
  check_mode:
    support: full
  diff_mode:
    support: full
options:
  engine:
    description: Selects the workload engine.
    type: str
    choices: [native, declared, iapp, iapps_lx]
    default: native
  owner:
    description: Owner of a Declarative API, classic iApp or iApps LX workload. A native document supplies its own owner.
    type: str
  document:
    description: Native workload YAML or JSON, or Declarative API JSON.
    type: str
  retire_application:
    description:
      - Fully qualified Declarative API application path, such as C(/P/shop).
      - Use with C(engine=declared) and the existing owner, in place of C(document).
    type: str
  iapp:
    description: Lifecycle of a classic iApp service.
    type: dict
    suboptions:
      action:
        description: Create, reconfigure or retire the named service.
        type: str
        choices: [create, reconfigure, retire]
        default: create
      name:
        description: Application name as C(/partition/name).
        type: str
        required: true
      template:
        description: Installed template path.
        type: str
      generation:
        description: Reviewed template generation.
        type: int
      parameters:
        description:
          - Protected template parameters supplied from an approved source such as Ansible Vault.
          - The keys are C(variables), C(tables) and C(lists), as in iControl REST. Each one is a list of entries with a C(name), for example C({"variables":[{"name":"net__port","value":"443"}]}).
        type: dict
      parameters_version:
        description: Immutable version of the parameter document.
        type: str
  iapps_lx:
    description: Creation or lifecycle transition of an iApps LX workload block.
    type: dict
    suboptions:
      block_id:
        description: UUID of the workload instance for input updates, activation, deactivation or deletion.
        type: str
      action:
        description: Lifecycle operation.
        type: str
        choices: [create, update_inputs, activate, deactivate, delete]
        required: true
      creation:
        description: Reviewed template and protected inputs for creation.
        type: dict
        suboptions:
          name:
            description: Name of the new instance.
            type: str
            required: true
          template_id:
            description: UUID of the installed template.
            type: str
            required: true
          generation:
            description: Reviewed generation of the template.
            type: int
            required: true
          inputs:
            description: Mapping of the template input IDs to protected values.
            type: dict
            required: true
          inputs_version:
            description: Immutable version of the input mapping.
            type: str
            required: true
      input_update:
        description: Versioned replacement for the inputs of an existing block.
        type: dict
        suboptions:
          inputs:
            description: Complete mapping of block input IDs to protected values.
            type: dict
            required: true
          inputs_version:
            description: Immutable version of the replacement mapping.
            type: str
            required: true
  placement:
    description:
      - Maps each role that the document names to the C(authority) of the provider, which is V(device) by default.
      - Each managed component of a native document needs a role, and that role needs a placement.
    type: dict
    default: {}
  accept_irreversible:
    description: Accepts an irreversible step shown in the preview.
    type: bool
    default: false
"""

EXAMPLES = r"""
# This task makes the objects of one document and records their owner.
- name: Deploy a pool owned by the checkout workload
  bitwisecook.bigip_control.workload:
    provider: "{{ bigip }}"
    document: |
      # This is the version of the document format.
      version: 1
      application: checkout
      # Only a workload with the same owner can change these objects later.
      owner: payments
      components:
        backend:
          kind: ltm/pool
          # The placement below gives this role a device.
          role: primary
          name: /Common/checkout-backend
          # These are the settings of the pool.
          spec:
            load-balancing-mode: ratio-member
    # This play has one device, and its name here is `device`.
    placement:
      primary: device
"""

RETURN = r"""
preview:
  description: Preview of the workload, including its planned write footprint.
  returned: always
  type: dict
run:
  description: Durable ID of the applied change.
  returned: on submission
  type: str
"""

import json

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import (
    HAS_LIBRARY,
    INTERNAL,
    PROVIDER,
    Failure,
    layer_transaction,
    warn,
)


if HAS_LIBRARY:
    from bigip_control.secret import SecretToken


def run(params, check, driver=None):
    engine = params.get("engine", "native")
    spec = params.get("iapp")
    lx = params.get("iapps_lx")
    retirement = params.get("retire_application")
    if retirement is not None and engine != "declared":
        raise Failure("The retire_application setting requires the declared workload engine.")
    if lx is not None and engine != "iapps_lx":
        raise Failure("The iapps_lx settings require the iapps_lx workload engine.")
    if engine == "iapps_lx":
        if not lx or spec is not None or not params.get("owner") or params.get("document") or params.get("placement"):
            raise Failure("An iApps LX operation requires iapps_lx settings and owner and has no document or placement roles.")
        if lx["action"] == "create":
            if not lx.get("creation") or lx.get("block_id") or lx.get("input_update"):
                raise Failure("iApps LX creation requires creation settings and receives its block ID from the device.")
            return create_lx(params, lx["creation"], check, driver)
        if not lx.get("block_id") or lx.get("creation"):
            raise Failure("An iApps LX lifecycle transition requires an existing block ID.")
        if lx["action"] == "update_inputs":
            if not lx.get("input_update") or not lx["input_update"].get("inputs_version"):
                raise Failure("An iApps LX input update requires a versioned input mapping.")
            return update_lx_inputs(params, lx, check, driver)
        if lx.get("input_update") is not None:
            raise Failure("The input_update settings require the update_inputs action.")
        return layer_transaction(
            params,
            "workload",
            lambda device, request_id: device.iapps_lx_lifecycle(
                lx["block_id"], action=lx["action"], owner=params["owner"], request_id=request_id,
            ),
            check=check,
            driver=driver,
        )
    if engine == "iapp":
        if not spec or not params.get("owner") or params.get("document") or params.get("placement"):
            raise Failure("A classic iApp requires iapp settings and owner and has no document or placement roles.")
        action = spec.get("action", "create")
        creation_fields = ("template", "generation", "parameters", "parameters_version")
        if not spec.get("name"):
            raise Failure("A classic iApp requires the service name.")
        if action == "retire":
            if any(spec.get(field) is not None for field in creation_fields):
                raise Failure("Classic iApp retirement takes a service name and owner.")
            return layer_transaction(
                params,
                "workload",
                lambda device, request_id: device.iapp_retirement(
                    spec["name"], owner=params["owner"], request_id=request_id,
                ),
                check=check,
                driver=driver,
            )
        if action not in ("create", "reconfigure") or any(spec.get(field) is None for field in creation_fields):
            raise Failure("Classic iApp deployment requires a reviewed template and versioned parameters.")
        return deploy_iapp(params, spec, action, check, driver)
    if spec is not None:
        raise Failure("The iapp settings require the iapp workload engine.")
    if engine == "declared" and (not params.get("owner") or params.get("placement")):
        raise Failure("A Declarative API workload requires owner and has no placement roles.")
    if retirement is not None:
        if not retirement or params.get("document") is not None:
            raise Failure("Declarative API retirement needs an application path in place of document.")
        return layer_transaction(
            params,
            "workload",
            lambda device, request_id: device.declared_retirement(
                retirement, owner=params["owner"], request_id=request_id,
            ),
            check=check,
            driver=driver,
        )
    if not params.get("document"):
        raise Failure("A native or Declarative API workload requires a document.")
    if engine != "declared" and params.get("owner"):
        raise Failure("A native workload supplies its owner in the document.")

    def draft(device, request_id):
        if engine == "declared":
            return device.declared_workload(
                params["document"], owner=params["owner"], request_id=request_id,
            )
        return device.workload(
            params["document"], placement=params.get("placement"), request_id=request_id,
        )

    return layer_transaction(params, "workload", draft, check=check, driver=driver)


def update_lx_inputs(params, lx, check, driver):
    block, owner = lx["block_id"], params["owner"]
    update = lx["input_update"]
    version = update["inputs_version"]
    token = SecretToken("ansible-iapps-lx-inputs", version=version)

    def resolve(lookup):
        if lookup.location == token.secret and lookup.version == version:
            return json.dumps(update["inputs"], sort_keys=True)
        return None

    return layer_transaction(
        params,
        "workload",
        lambda device, request_id: device.iapps_lx_input_update(
            block, inputs=token, owner=owner, request_id=request_id,
        ),
        check=check,
        driver=driver,
        resolver=resolve,
        revision=json.dumps(["iapps_lx_update_inputs", block.lower(), owner, version]),
    )


def create_lx(params, spec, check, driver):
    name, template, generation = spec["name"], spec["template_id"], spec["generation"]
    owner, version = params["owner"], spec["inputs_version"]
    if not 0 <= generation < 2**64 or not version:
        raise Failure("iApps LX creation requires a 64-bit unsigned template generation and an input version.")
    token = SecretToken("ansible-iapps-lx-inputs", version=version)

    def resolve(lookup):
        if lookup.location == token.secret and lookup.version == version:
            return json.dumps(spec["inputs"], sort_keys=True)
        return None

    return layer_transaction(
        params,
        "workload",
        lambda device, request_id: device.iapps_lx_creation(
            name, template=(template, generation), inputs=token, owner=owner, request_id=request_id,
        ),
        check=check,
        driver=driver,
        resolver=resolve,
        revision=json.dumps(["iapps_lx_create", name, template, generation, owner, version]),
    )


def deploy_iapp(params, spec, action, check, driver):
    name, template, generation = spec["name"], spec["template"], spec["generation"]
    version, owner = spec["parameters_version"], params["owner"]
    if not 0 <= generation < 2**64 or not version:
        raise Failure("A classic iApp requires a 64-bit unsigned generation and a parameter version.")
    if not set(spec["parameters"]) <= {"variables", "tables", "lists"}:
        raise Failure("The parameters of a classic iApp have only the keys variables, tables and lists.")
    token = SecretToken("ansible-iapp-parameters", version=version)

    def resolve(lookup):
        if lookup.location == token.secret and lookup.version == version:
            return json.dumps(spec["parameters"], sort_keys=True)
        return None

    def draft(device, request_id):
        deploy = device.iapp_reconfiguration if action == "reconfigure" else device.iapp_creation
        return deploy(
            name, template=(template, generation), parameters=token, owner=owner, request_id=request_id,
        )

    return layer_transaction(
        params,
        "workload",
        draft,
        check=check,
        driver=driver,
        resolver=resolve,
        revision=json.dumps(["iapp-reconfigure" if action == "reconfigure" else "iapp",
                             name, template, generation, owner, version]),
    )



def main():
    module = AnsibleModule(
        argument_spec={
            "provider": PROVIDER,
            "engine": {"type": "str", "choices": ["native", "declared", "iapp", "iapps_lx"], "default": "native"},
            "owner": {"type": "str"},
            "document": {"type": "str", "no_log": True},
            "retire_application": {"type": "str"},
            "iapp": {"type": "dict", "options": {
                "action": {"type": "str", "choices": ["create", "reconfigure", "retire"], "default": "create"},
                "name": {"type": "str", "required": True},
                "template": {"type": "str"},
                "generation": {"type": "int"},
                "parameters": {"type": "dict", "no_log": True},
                "parameters_version": {"type": "str"},
            }},
            "iapps_lx": {"type": "dict", "options": {
                "block_id": {"type": "str"},
                "action": {
                    "type": "str", "choices": ["create", "update_inputs", "activate", "deactivate", "delete"],
                    "required": True,
                },
                "input_update": {"type": "dict", "options": {
                    "inputs": {"type": "dict", "required": True, "no_log": True},
                    "inputs_version": {"type": "str", "required": True},
                }},
                "creation": {"type": "dict", "options": {
                    "name": {"type": "str", "required": True},
                    "template_id": {"type": "str", "required": True},
                    "generation": {"type": "int", "required": True},
                    "inputs": {"type": "dict", "required": True, "no_log": True},
                    "inputs_version": {"type": "str", "required": True},
                }},
            }},
            "placement": {"type": "dict", "default": {}},
            "accept_irreversible": {"type": "bool", "default": False},
            **INTERNAL,
        },
        supports_check_mode=True,
    )
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        result = run(module.params, module.check_mode)
    except Failure as error:
        module.fail_json(**warn(module, error.result))
    if not module._diff:
        result.pop("diff", None)
    module.exit_json(**warn(module, result))


if __name__ == "__main__":
    main()
