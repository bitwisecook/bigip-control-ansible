# SPDX-License-Identifier: MIT

import json

from bigip_control.transport import Exchange, Response

GROUP = "/Common/pair"
A = "/Common/one"
B = "/Common/two"
EXPECTED = {"originator": A, "id": 9, "device_data_id": 7, "timestamp": 7721504115610505324}
PREVIOUS = {**EXPECTED, "id": 8, "timestamp": 7721504115610505323}


class Lab:
    sends = 0
    reads_blocked = False

    def __init__(self, *, build="99.1.0", peer_revision=PREVIOUS):
        self.build = build
        self.peer_revision = peer_revision
        self.blocks_reads = True  # after a push

    def endpoints(self):
        return {"a": Peer(self, A), "b": Peer(self, B)}


class Peer(Exchange):
    verifies_tls = True

    def __init__(self, lab, name):
        self.lab = lab
        self.name = name

    def send(self, request):
        assert (request.method, request.target) == ("POST", "/mgmt/tm/util/bash")
        command = json.loads(request.content)["utilCmdArgs"]
        if "run /cm config-sync to-group " in command:
            assert self.name == A
            self.lab.sends += 1
            self.lab.peer_revision = EXPECTED
            self.lab.reads_blocked = self.lab.blocks_reads
            raise OSError("fixture dropped the reply after sending")
        if self.lab.reads_blocked and self.name == A:
            raise OSError("fixture writer is temporarily unreachable")
        if "show sys version" in command:
            output = f"Sys::Version\nMain Package\n  Version  {self.lab.build}\n  Build    0.0.3\n"
        else:
            assert "run util bash" in command
            output = json.dumps({
                "groups": f"cm device-group {GROUP} {{\n auto-sync disabled\n full-load-on-sync false\n type sync-failover\n devices {{\n {A} {{ }}\n {B} {{ }}\n }}\n}}",
                "devices": f"cm device {self.name} {{\n self-device true\n}}\n",
                "rows": [
                    {"group": GROUP, "device": A, "revision": EXPECTED},
                    {"group": GROUP, "device": B, "revision": self.lab.peer_revision},
                ],
            }) + "\n\n__bigip_shell_status=0\n"
        return Response(200, (), json.dumps({
            "kind": "tm:util:bash:runstate",
            "commandResult": output + "\n__bigip_shell_status=0\n",
        }).encode())


class CheckPeer(Peer):
    """The read-only playbook fixture's independently configured endpoint."""

    def __init__(self, *, server, **_):
        super().__init__(Lab(), {"fixture-a": A, "fixture-b": B}[server])
