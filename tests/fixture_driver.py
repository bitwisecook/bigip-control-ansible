# SPDX-License-Identifier: MIT
"""A device for tests that answers each GET from the replies of the five kinds, and refuses
every write. ``provider.driver`` can name it, so it runs in the process of a module too."""

from __future__ import annotations

import json
import os
from typing import Any

from bigip_control.transport import Exchange, Request, Response

FIXTURE = os.path.join(os.path.dirname(__file__), "unit", "fixtures", "five-kinds.json")

#: The folder of the partition. An account that reads it sees which objects are absent.
FOLDER = "/mgmt/tm/sys/folder/~P"


class Replay(Exchange):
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
        if request.method == "GET" and path == FOLDER:
            return Response(200, (("Content-Type", "application/json"),), b'{"fullPath":"/P"}')
        if request.method == "GET" and path in self.replies:
            body = json.dumps(self.replies[path]).encode()
            return Response(200, (("Content-Type", "application/json"),), body)
        body = json.dumps({"code": 404, "message": "not found"}).encode()
        return Response(404, (("Content-Type", "application/json"),), body)


DO = "/mgmt/shared/declarative-onboarding"


class BaselineExchange(Exchange):
    verifies_tls = True

    def __init__(self, **_: object) -> None:
        self.writes = []
        self.reads = []

    def send(self, request: Request) -> Response:
        if request.method == "POST" and request.target == "/mgmt/tm/util/bash":
            arguments = json.loads(request.content)["utilCmdArgs"]
            if "list sys provision ltm all-properties" in arguments:
                output = "sys provision ltm {\n level minimum\n}\n"
            elif "show /sys mcp-state" in arguments:
                output = "Sys::mcpd State:\nRunning Phase    running\n"
            elif "show /sys ready field-fmt" in arguments:
                output = "sys bigip-ready {\n provision-ready yes\n}\n"
            elif "show sys version" in arguments:
                output = "Sys::Version\nMain Package\n  Version  21.1.0.4\n  Build    0.0.3\n"
            else:
                self.writes.append(request.target)
                self.fail("unexpected shell command", request)
            self.reads.append("provisioning")
            return self.reply({"kind": "tm:util:bash:runstate", "commandResult": output + "\n__bigip_shell_status=0\n"})
        if request.method != "GET":
            self.writes.append(request.target)
            self.fail("unexpected write", request)
        self.reads.append(request.target)
        if request.target == "/mgmt/tm/cm/device":
            return self.reply({"items": [{"selfDevice": True, "machineId": "fixture"}]})
        if request.target == DO + "/info":
            return self.reply([{"version": "1.49.0", "schemaMinimum": "1.0.0", "schemaCurrent": "1.49.0"}])
        if request.target == DO + "?statusCodes=experimental" or request.target == DO + "/task":
            return self.reply([])
        if request.target == DO + "/inspect":
            return self.reply([{"result": {"status": "OK", "code": 200}, "declaration": {
                "class": "DO", "declaration": {"class": "Device", "schemaVersion": "1.9.0", "Common": {
                    "class": "Tenant", "fixture, community": {"class": "SnmpCommunity", "name": "fixture, community"}}}
            }}])
        # Another tool made the VLAN "later" after DO recorded the device.
        if request.target == DO + "/config":
            return self.reply([{"Common": {"VLAN": {"first": {"name": "first"}}, "Provision": {"ltm": "minimum", "gtm": "nominal"}}}])
        if request.target == "/mgmt/tm/net/vlan":
            return self.reply({"items": [{"name": name, "partition": "Common"} for name in ("first", "later")]})
        if request.target in ("/mgmt/tm/net/self", "/mgmt/tm/net/route", "/mgmt/tm/net/tunnels/tunnel"):
            return self.reply({"items": []})
        if request.target == "/mgmt/tm/sys/provision":
            return self.reply({"items": [{"name": "ltm", "level": "minimum"}, {"name": "gtm", "level": "nominal"}]})
        if request.target == "/mgmt/tm/sys/license":
            entries = {
                "licensedVersion": {"description": "21.1.0"},
                "platformId": {"description": "Z100k"},
                "registrationKey": {"description": "fixture-registration"},
            }
            return self.reply({"entries": {
                "https://localhost/mgmt/tm/sys/license/0": {"nestedStats": {"entries": entries}},
            }})
        if request.target == "/mgmt/tm/sys/version":
            return self.reply({"entries": {"version": {"nestedStats": {"entries": {
                "Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.3"},
            }}}}})
        if request.target == FOLDER:
            return self.reply({"fullPath": "/P"})
        self.fail("unexpected read", request)

    @staticmethod
    def reply(body):
        return Response(200, (), json.dumps(body).encode())

    @staticmethod
    def fail(message, request):
        raise AssertionError(f"{message}: {request.method} {request.target}")


class ClassicIAppExchange(BaselineExchange):
    """A present or absent classic iApp service, with no allowed mutations."""

    def __init__(self, exists=True, **kwargs):
        super().__init__(**kwargs)
        self.exists = exists

    def send(self, request):
        if (request.method, request.target) == ("GET", "/mgmt/tm/sys/application/service/~P~shop.app~shop"):
            if not self.exists:
                return Response(404, (), b'{"code":404}')
            return self.reply({
                "fullPath": "/P/shop.app/shop", "generation": 7, "template": "/P/web",
                "strictUpdates": "enabled", "variables": [{"value": "private-iapp-fixture"}],
            })
        return super().send(request)


EXTENSION_PACKAGE = "example-worker-1.2.0-0001.noarch"
EXTENSION_PREDECESSOR = "example-worker-1.1.0-0001.noarch"


class ExtensionExchange(BaselineExchange):
    """An extension inventory that refuses mutating tasks."""

    tasks = "/mgmt/shared/iapp/package-management-tasks"
    query = "96167cfe-de71-4ef8-93e5-5171510a4d31"

    def __init__(self, installed=False, predecessor=False, **kwargs):
        super().__init__(**kwargs)
        self.installed = installed
        self.predecessor = predecessor
        self.blocks = []

    def send(self, request):
        endpoint = (request.method, request.target)
        if endpoint == ("POST", self.tasks):
            if json.loads(request.content) != {"operation": "QUERY"}:
                self.writes.append(request.target)
                self.fail("unexpected package mutation", request)
            return self.reply({"operation": "QUERY", "id": self.query, "status": "CREATED"})
        if endpoint == ("GET", self.tasks + "/" + self.query):
            entries = [{
                "name": "example-worker", "version": "1.2.0", "release": "0001",
                "arch": "noarch", "packageName": EXTENSION_PACKAGE,
            }] if self.installed else []
            if self.predecessor:
                entries.append({
                    "name": "example-worker", "version": "1.1.0", "release": "0001",
                    "arch": "noarch", "packageName": EXTENSION_PREDECESSOR,
                })
            return self.reply({"operation": "QUERY", "id": self.query, "status": "FINISHED", "queryResponse": entries})
        if endpoint == ("GET", "/mgmt/shared/iapp/blocks"):
            return self.reply({"items": self.blocks})
        return super().send(request)


class ExtensionUpgradeExchange(ExtensionExchange):
    """An installed predecessor for a check-mode upgrade play."""

    def __init__(self, **kwargs):
        super().__init__(predecessor=True, **kwargs)


class StageExchange(Exchange):
    """Native fixture for a management endpoint in an estate stage."""

    verifies_tls = True

    def __init__(self, **_: object) -> None:
        from bigip_control.transport.fixture import FixtureDevice

        self.device = FixtureDevice.with_pool("/P/shared", [])
        self.device.add_user("admin", "bash", "all-partitions", "admin")

    def send(self, request: Request) -> Response:
        return self.device.send(request)
