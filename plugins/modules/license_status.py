#!/usr/bin/python
# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
module: license_status
short_description: Read the running BIG-IP licence status
description:
  - Reads the covered software version, platform, end date and service-check date through the device baseline API.
  - Uses a connection that protects device replies.
version_added: "0.1.0"
author:
  - bigip-control
extends_documentation_fragment:
  - bitwisecook.bigip_control.connection
attributes:
  check_mode:
    support: full
"""

EXAMPLES = r"""
# This task only reads. It changes nothing on the device.
- name: Read the running licence status
  bitwisecook.bigip_control.license_status:
    provider: "{{ bigip }}"
  # Later tasks find the result in this variable.
  register: licence
"""

RETURN = r"""
license:
  description: Selected fields of the running licence report. Unreported fields are null.
  returned: always
  type: dict
  contains:
    licensed_version:
      description: Covered software version.
      type: str
    platform_id:
      description: Platform identifier.
      type: str
    license_end_date:
      description: End date in the device's format.
      type: str
    service_check_date:
      description: Service-check date in the device's format.
      type: str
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
        adaptor, device = open_device(provider, driver)
        with adaptor:
            report = device.license_status(timeout=float(provider.get("timeout") or 60))
    except BigipError as error:
        raise failure(error) from error
    return {
        "changed": False,
        "license": {
            "licensed_version": report.licensed_version,
            "platform_id": report.platform_id,
            "license_end_date": report.license_end_date,
            "service_check_date": report.service_check_date,
        },
    }


def main():
    module = AnsibleModule(argument_spec={"provider": PROVIDER}, supports_check_mode=True)
    if not HAS_LIBRARY:
        module.fail_json(msg="The bigip_control Python package is not installed.")
    try:
        result = read(module.params)
    except Failure as error:
        module.fail_json(**error.result)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
