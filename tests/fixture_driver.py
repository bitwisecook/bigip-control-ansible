# SPDX-License-Identifier: MIT
"""A device for tests that answers each GET from the replies of the five kinds, and refuses
every write. ``provider.driver`` can name it, so it runs in the process of a module too."""

from __future__ import annotations

import json
import os
from typing import Any

from bigip_control.driver.rest import Response
from bigip_control.transport import Request, RestDriver

FIXTURE = os.path.join(os.path.dirname(__file__), "unit", "fixtures", "five-kinds.json")


class Replay(RestDriver):
    """The replies of the five kinds."""

    def __init__(self, replies: dict[str, Any] | None = None, **_: object) -> None:
        if replies is None:
            with open(FIXTURE, encoding="utf-8") as file:
                replies = json.load(file)["replies"]
        self.replies = replies
        self.log: list[tuple[str, str]] = []

    def send(self, request: Request) -> Response:
        self.log.append((request.method, request.target))
        path = request.target.split("?", 1)[0]
        if request.method == "GET" and path in self.replies:
            body = json.dumps(self.replies[path]).encode()
            return Response(200, (("Content-Type", "application/json"),), body)
        body = json.dumps({"code": 404, "message": "not found"}).encode()
        return Response(404, (("Content-Type", "application/json"),), body)
