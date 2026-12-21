# SPDX-License-Identifier: MIT

import json
import tempfile
import unittest

from bigip_control.transport import Exchange, Response

from ansible_collections.bitwisecook.bigip_control.plugins.modules import config_sync_group
from ansible_collections.bitwisecook.bigip_control.tests.unit.test_host import params


class ConfigSyncTest(unittest.TestCase):
    def test_reads_exact_member_revisions_and_preserves_unknowns(self):
        revision = {"originator": "/Common/one", "id": 9, "device_data_id": 7,
                    "timestamp": 7721504115610505324}

        class ConfigSyncExchange(Exchange):
            verifies_tls = True

            def send(self, request):
                if (request.method, request.target) != ("POST", "/mgmt/tm/util/bash"):
                    raise AssertionError(f"Unexpected request {request.method} {request.target}")
                assert "run util bash" in json.loads(request.content)["utilCmdArgs"]
                output = json.dumps({
                    "groups": "cm device-group Common/pair {\n auto-sync disabled\n full-load-on-sync false\n type sync-failover\n devices {\n Common/one { }\n Common/two { }\n }\n}",
                    "devices": "cm device Common/one {\n self-device true\n}\n",
                    "rows": [
                        {"group": "/Common/pair", "device": "/Common/one", "revision": revision},
                        {"group": "/Common/pair", "device": "/Common/two", "revision": None},
                    ],
                })
                return Response(200, (), json.dumps({
                    "kind": "tm:util:bash:runstate",
                    "commandResult": output + "\n\n__bigip_shell_status=0\n\n__bigip_shell_status=0\n",
                }).encode())

        with tempfile.TemporaryDirectory() as journal:
            result = config_sync_group.read(params(journal, group="/Common/pair"), ConfigSyncExchange())
        self.assertEqual(result, {"changed": False, "group_status": {
            "group": "/Common/pair", "local": "/Common/one",
            "auto_sync": False, "full_load_on_sync": False, "kind": "sync-failover",
            "members": {"/Common/one": revision, "/Common/two": None},
        }})
