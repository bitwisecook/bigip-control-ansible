# SPDX-License-Identifier: MIT
"""The connection options of every module of the collection."""

from __future__ import annotations


class ModuleDocFragment:
    DOCUMENTATION = r"""
options:
  provider:
    description:
      - "The device and the journal."
    type: dict
    required: true
    suboptions:
      server:
        description:
          - "The host name or the address of the device."
        type: str
        required: true
      server_port:
        description:
          - "The HTTPS port of iControl REST."
        type: int
        default: 443
      user:
        description:
          - "The account."
        type: str
        required: true
      password:
        description:
          - "The password of the account."
        type: str
        required: true
      validate_certs:
        description:
          - "Verify the certificate of the device. The library sends a secret only through a connection that does."
        type: bool
        default: true
      ca_file:
        description:
          - "The PEM file of the certificate authorities to trust, such as that of your company. Without it, the module trusts the authorities of the system."
          - "The certificate of the device must have the name or the address of O(provider.server) in its subject alternative name."
        type: path
      timeout:
        description:
          - "The limit of one request, and of the read of the device before a plan, in seconds."
        type: int
        default: 60
      change_timeout:
        description:
          - "The limit of a whole change, from its start to its outcome, in seconds. A change of a module, an extension package or the software can take many minutes."
          - "If the change takes longer, the task fails and does not send it again. The next run of the task gets its outcome first."
        type: int
        default: 1800
      journal:
        description:
          - "The folder of the journal, on the host that runs the module."
          - "A later task finds a run that was in doubt through this folder. Keep it, and give every task the same folder."
        type: path
        required: true
      authority:
        description:
          - "The stable journal authority of this device."
          - "When this device also participates in ConfigSync, use the same authority as in the ConfigSync inventory."
        type: str
        default: device
      owner:
        description:
          - "The owner that the tasks change objects for, such as the name of an application. A change to an object that another owner claims fails, and so does a change by a task without an owner to an object with a claim."
          - "M(bitwisecook.bigip_control.adopt) records the claims."
        type: str
      audit:
        description:
          - "When a change gets an audit: a read of the object after the commit that compares the value before, the planned value and the value now, for each field."
          - "V(on-recovery) audits a change only after a recovery, such as a lost reply. V(always) also audits a change with no failure, and the task returns the audit."
        type: str
        choices: [on-recovery, always]
        default: on-recovery
      driver:
        description:
          - "The import path of a C(bigip_control.transport.Exchange) class, such as V(mypackage.drivers.Session), to use instead of the HTTPS client of the collection."
          - "The class takes the provider as its keyword arguments."
        type: str
notes:
  - "The module sends a change only through the one write path of the library: it reads, previews, qualifies and commits in one run."
  - "If the result of a change is not known, the task fails with the ID of the run, and it never sends the change again. The next task with the same play, host and name gets the outcome of that run first."
  - "The module runs on the host that runs it, usually C(localhost), with the C(bigip_control) Python package."
requirements:
  - "bigip_control"
"""
