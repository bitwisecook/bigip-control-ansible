#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: onboarding
short_description: Plan or apply a BIG-IP device baseline change
description:
  - Changes module provisioning, deploys a Declarative Onboarding declaration, manages an extension package, or replaces an expired management password.
  - Uses the device baseline transaction and its durable journal.
  - Check mode previews the device-wide effects.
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
    description: Selects native provisioning, Declarative Onboarding, extension management, first-contact password replacement, software installation, or management DNS or NTP.
    type: str
    choices: [native, do, extension, first_contact, software, dns, ntp]
    required: true
  module:
    description: Module to provision when O(engine=native).
    type: str
  level:
    description: Provisioning level when O(engine=native).
    type: str
    choices: [none, minimum, nominal, dedicated]
  declaration:
    description:
      - A DO device declaration when O(engine=do).
      - Supply the immutable declaration for O(document_version) with asynchronous submission enabled.
      - B(DO can delete objects and turn off modules that the declaration does not name.) If the declaration names one object of a class, such as one VLAN, DO deletes the others of that class in Common, also those that it recorded at its first deployment. If it has a C(Provision) class, DO turns off each module that the class leaves out, which restarts services.
      - For a class that the declaration does not name, DO puts back its record, so it can delete what another tool added later.
      - Check mode names in RV(irreversible) each VLAN, self IP, route and tunnel that DO would delete, and each module that DO would change. For other classes with named objects, such as trunks, it says that a delete is possible, because nobody has tested them. It also says so if the record of DO or its inspection of the device cannot be read. It gives only the number of SNMP communities, because DO uses the community string as the name. If somebody replaces one community with another after the check, the deployment does not notice.
      - A deployment that DO rolls back also interrupts traffic for some seconds, because DO deletes the VLANs and self IPs before it makes them again.
      - Name in the declaration each object and module that must stay, with its present values, also if check mode does not name it.
    type: dict
  document_version:
    description:
      - Version of the DO document when O(engine=do).
      - Repeating a task with the same version recovers the original run. Give a new version to deploy a new declaration.
    type: str
  package_action:
    description: Extension package operation when O(engine=extension).
    type: str
    choices: [install, upgrade, uninstall]
  package_name:
    description: Exact extension RPM identity without its C(.rpm) suffix.
    type: str
  package_from:
    description: Exact installed RPM identity expected before an upgrade.
    type: str
  package_sha256:
    description: Expected SHA-256 of the staged RPM for install or upgrade.
    type: str
  bootstrap_password:
    description: Expired password of the configured provider user when O(engine=first_contact).
    type: str
  replacement_password:
    description: Replacement password of the configured provider user when O(engine=first_contact).
    type: str
  password_version:
    description: Immutable version of the password pair when O(engine=first_contact). Keep this version when recovering a run.
    type: str
  image:
    description: Name of the ISO already staged on the device when O(engine=software).
    type: str
  image_sha256:
    description: Reviewed SHA-256 of the staged ISO when O(engine=software).
    type: str
  volume:
    description: Inactive boot volume for the installation when O(engine=software).
    type: str
  name_servers:
    description: Ordered management resolver addresses when O(engine=dns). An empty list clears the field.
    type: list
    elements: str
  search:
    description: Ordered management search domains when O(engine=dns). An empty list clears the field.
    type: list
    elements: str
  servers:
    description: Ordered time sources when O(engine=ntp). An empty list clears the field.
    type: list
    elements: str
  accept_irreversible:
    description:
      - Accepts an irreversible device change shown in the preview.
      - With O(engine=do), the task also needs O(accepted_effects).
    type: bool
    default: false
  accepted_effects:
    description:
      - The RV(irreversible_digest) of the effects that you accept when O(engine=do). Check mode gives it, and so does a task that has O(accept_irreversible=true) without it. That task fails and sends nothing.
      - The digest is of the effects, so one value fits each device that has the same ones. If the preview of a device shows another effect, the task fails and names it. The digest covers only the effects that the preview shows.
    type: str
"""

EXAMPLES = r"""
# This task shows what would change. Check mode sends nothing.
- name: Preview provisioning on a device
  bitwisecook.bigip_control.onboarding:
    provider: "{{ bigip }}"
    # This engine sets the modules of the device.
    engine: native
    module: ltm
    level: nominal
  check_mode: true

# This task sends one Declarative Onboarding document.
- name: Apply the approved DO baseline
  bitwisecook.bigip_control.onboarding:
    provider: "{{ bigip }}"
    engine: do
    # The document can have secrets. Thus it comes from Ansible Vault.
    declaration: "{{ vault_bigip_baseline }}"
    # Change this name when you change the document.
    document_version: site-east-v3
    # The library cannot undo each effect of the document. This line accepts that.
    accept_irreversible: true
    # This digest comes from check mode. The task stops if the effects are different now.
    accepted_effects: 3f0c1be27a94d658
"""

RETURN = r"""
preview:
  description: Preview of device-wide effects, including the footprint of the selected engine.
  returned: when a new run is planned
  type: dict
irreversible:
  description: Each effect that the library cannot undo. The task also gives each one as a warning.
  returned: when the preview has such an effect
  type: list
  elements: str
irreversible_digest:
  description: Digest of those effects, for O(accepted_effects).
  returned: when the preview has such an effect
  type: str
run:
  description: Durable ID of the applied change.
  returned: on submission
  type: str
earlier:
  description: Outcome of an earlier run of the task.
  returned: when a run is recovered
  type: dict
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
    password_settings = ("bootstrap_password", "replacement_password", "password_version")
    software_settings = ("image", "image_sha256", "volume")
    network_settings = ("name_servers", "search", "servers")
    if params["engine"] != "software" and any(params.get(option) is not None for option in software_settings):
        raise Failure("Image settings require the software onboarding engine.")
    if params["engine"] not in ("dns", "ntp") and any(params.get(option) is not None for option in network_settings):
        raise Failure("Management lists require the dns or ntp onboarding engine.")
    if params["engine"] == "first_contact" and params.get("accepted_effects") is None:
        return first_contact(params, check, driver)
    if params.get("accepted_effects") is not None and params["engine"] != "do":
        raise Failure("The accepted_effects setting requires the do onboarding engine.")
    if any(params.get(option) is not None for option in password_settings):
        raise Failure("Password settings require the first_contact onboarding engine.")
    if params["engine"] == "extension":
        if any(params.get(option) is not None for option in ("module", "level", "declaration", "document_version")):
            raise Failure("Extension onboarding takes an exact package identity and action.")

        digest = params.get("package_sha256")
        if params["package_action"] == "uninstall" and digest is not None:
            raise Failure("The package_sha256 setting applies to extension installs and upgrades.")

        def draft(device, request_id):
            if params["package_action"] == "upgrade":
                return device.extension_upgrade(params["package_from"], params["package_name"], request_id, sha256=digest)
            return device.extension_package(params["package_action"], params["package_name"], request_id, sha256=digest)

        if params["package_action"] == "upgrade" and not params.get("package_from"):
            raise Failure("An extension upgrade requires the exact installed identity in package_from.")
        if params["package_action"] != "upgrade" and params.get("package_from") is not None:
            raise Failure("The package_from setting applies to extension upgrades.")
        return layer_transaction(params, "extension", draft, check=check, driver=driver)
    if any(params.get(option) is not None for option in ("package_action", "package_name", "package_from", "package_sha256")):
        raise Failure("Package settings require the extension onboarding engine.")
    if params["engine"] in ("dns", "ntp"):
        return networking(params, check, driver)
    if params["engine"] == "software":
        if any(params.get(option) is not None for option in ("module", "level", "declaration", "document_version")):
            raise Failure("Software onboarding takes a staged image, its digest and the target volume.")
        if not all(params.get(option) for option in software_settings):
            raise Failure("Software onboarding requires image, image_sha256 and volume.")
        image, digest, volume = params["image"], params["image_sha256"].lower(), params["volume"]
        return layer_transaction(
            params,
            "software",
            lambda device, request_id: device.software_install(image, digest, volume, request_id),
            check=check,
            driver=driver,
            revision=json.dumps([image, digest, volume]),
            tmsh=True,
        )
    if params["engine"] == "native":
        return layer_transaction(
            params,
            "provisioning",
            lambda device, request_id: device.provisioning(params["module"], params["level"], request_id),
            check=check,
            driver=driver,
            tmsh=True,
        )

    document = json.dumps(params["declaration"], sort_keys=True)
    version = params["document_version"]
    token = SecretToken("ansible-do-document", version=version)

    def resolve(lookup):
        if lookup.location == token.secret and lookup.version == version:
            return document
        return None

    return layer_transaction(
        params,
        "onboarding",
        lambda device, request_id: device.onboarding(document, token, request_id),
        check=check,
        driver=driver,
        resolver=resolve,
        revision=version,
        review_effects=True,
    )


def networking(params, check, driver):
    if any(params.get(option) is not None for option in ("module", "level", "declaration", "document_version")):
        raise Failure("DNS and NTP onboarding take the selected management lists.")
    service = params["engine"]
    fields = {name: params[name] for name in ("name_servers", "search", "servers") if params.get(name) is not None}
    if service == "dns" and (not fields or "servers" in fields):
        raise Failure("DNS onboarding needs name_servers or search.")
    if service == "ntp" and set(fields) != {"servers"}:
        raise Failure("NTP onboarding needs servers.")
    return layer_transaction(
        params,
        service,
        lambda device, request_id: device.network_baseline({"service": service, **fields}, request_id),
        check=check,
        driver=driver,
        tmsh=True,
    )


def first_contact(params, check, driver):
    other_settings = (
        "module", "level", "declaration", "document_version",
        "package_action", "package_name", "package_from", "package_sha256",
    )
    if any(params.get(option) is not None for option in other_settings):
        raise Failure("First-contact onboarding takes versioned passwords.")
    version = params.get("password_version")
    if not version or not params.get("bootstrap_password") or not params.get("replacement_password"):
        raise Failure("First-contact onboarding needs the expired password, its replacement and their version.")
    current = SecretToken("ansible-bootstrap-password", version=version)
    replacement = SecretToken("ansible-replacement-password", version=version)
    values = {current.secret: params["bootstrap_password"], replacement.secret: params["replacement_password"]}

    def resolve(lookup):
        return values.get(lookup.location) if lookup.version == version else None

    return layer_transaction(
        params,
        "first_contact",
        lambda device, request_id: device.first_contact_password(current, replacement, request_id),
        check=check,
        driver=driver,
        resolver=resolve,
        revision=json.dumps([params["provider"]["user"], version]),
        first_contact=True,
    )


def main():
    module = AnsibleModule(
        argument_spec={
            "provider": PROVIDER,
            "engine": {"type": "str", "choices": ["native", "do", "extension", "first_contact", "software", "dns", "ntp"], "required": True},
            "module": {"type": "str"},
            "level": {"type": "str", "choices": ["none", "minimum", "nominal", "dedicated"]},
            "declaration": {"type": "dict", "no_log": True},
            "document_version": {"type": "str"},
            "package_action": {"type": "str", "choices": ["install", "upgrade", "uninstall"]},
            "package_name": {"type": "str"},
            "package_from": {"type": "str"},
            "package_sha256": {"type": "str"},
            "bootstrap_password": {"type": "str", "no_log": True},
            "replacement_password": {"type": "str", "no_log": True},
            "password_version": {"type": "str"},
            "image": {"type": "str"},
            "image_sha256": {"type": "str"},
            "volume": {"type": "str"},
            "name_servers": {"type": "list", "elements": "str"},
            "search": {"type": "list", "elements": "str"},
            "servers": {"type": "list", "elements": "str"},
            "accept_irreversible": {"type": "bool", "default": False},
            "accepted_effects": {"type": "str"},
            **INTERNAL,
        },
        required_if=[
            ("engine", "native", ["module", "level"]),
            ("engine", "do", ["declaration", "document_version"]),
            ("engine", "extension", ["package_action", "package_name"]),
            ("engine", "first_contact", ["bootstrap_password", "replacement_password", "password_version"]),
            ("engine", "software", ["image", "image_sha256", "volume"]),
            ("engine", "ntp", ["servers"]),
            ("package_action", "upgrade", ["package_from"]),
        ],
        mutually_exclusive=[("module", "declaration"), ("module", "document_version"),
                            ("level", "declaration"), ("level", "document_version")],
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
