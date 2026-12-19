# SPDX-License-Identifier: MIT
"""A driver for the lab test: the HTTPS client of the collection, which logs each request and
drops the reply of the first commit of a REST transaction after the device received it."""

from __future__ import annotations

import os

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import HttpsDriver
from bigip_control.driver.rest import Response
from bigip_control.transport import Request


class DropCommitOnce(HttpsDriver):
    """Drops the reply of one commit. ``BIGIP_DROP_MARKER`` is a file: the driver drops a reply
    only while the file is not there, and makes it when it drops one. ``BIGIP_DRIVER_LOG``
    gets the method and the path of each request."""

    def send(self, request: Request) -> Response:
        log = os.environ.get("BIGIP_DRIVER_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as file:
                file.write(f"{request.method} {request.target.split('?', 1)[0]}\n")
        answer = super().send(request)
        marker = os.environ.get("BIGIP_DROP_MARKER")
        commit = request.method == "PATCH" and request.target.startswith("/mgmt/tm/transaction/")
        if commit and marker and not os.path.exists(marker):
            with open(marker, "w", encoding="utf-8") as file:
                file.write(f"{answer.status}\n")
            raise ConnectionResetError("the test dropped the reply of the commit")
        return answer
