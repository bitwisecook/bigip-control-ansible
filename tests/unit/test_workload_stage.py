# SPDX-License-Identifier: MIT

import tempfile
import unittest

from bigip_control import Adaptor, Connection, Estate, Providers, RestDriver, Stage
from bigip_control.transport import Response

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import Failure
from ansible_collections.bitwisecook.bigip_control.plugins.modules import workload_stage

from ansible_collections.bitwisecook.bigip_control.tests.fixture_driver import StageExchange
from ansible_collections.bitwisecook.bigip_control.tests.config_sync_fixture import A, B, EXPECTED, GROUP, Lab, Peer


DOCUMENT = """
version: 1
application: checkout
owner: payments
components:
  primary: {kind: ltm/pool, role: primary, name: /P/east-pool, spec: {load-balancing-mode: ratio-member}}
  secondary: {kind: ltm/pool, role: secondary, name: /P/west-pool, spec: {load-balancing-mode: ratio-member}}
"""


def with_members(*members):
    """The document with the members, by number, in both pools."""
    entries = ", ".join(f"/P/web{number}:80: {{address: 192.0.2.{number}}}" for number in members)
    return DOCUMENT.replace("ratio-member}", f"ratio-member, members: {{{entries}}}}}")


def params(journal):
    return {
        "release": "checkout-r1", "stage": "edge", "journal": journal, "document": DOCUMENT,
        "placement": {"primary": "east-a", "secondary": "west-a"},
        "peers": [
            {"authority": "east-a", "server": "fixture-east", "user": "admin", "password": "dummy"},
            {"authority": "west-a", "server": "fixture-west", "user": "admin", "password": "dummy"},
        ],
    }


class WorkloadStageTest(unittest.TestCase):
    def test_group_check_mode_reads_both_peers_and_previews_only_the_writer(self):
        class SyncOnlyPeer(Peer):
            def send(self, request):
                reply = super().send(request)
                return Response(reply.status, reply.headers, reply.content.replace(b"sync-failover", b"sync-only"))

        with tempfile.TemporaryDirectory() as journal:
            options = params(journal)
            options.update(policy="hold", config_sync=[{
                "writer": "east-a", "group": GROUP, "peers": {"east-a": A, "west-a": B},
                "expected": EXPECTED, "accept_receiving_save": True,
            }])
            options["document"] = DOCUMENT.split("  secondary:", 1)[0]
            options["placement"] = {"primary": "east-a"}
            writer = StageExchange()
            send_rest = writer.send
            lab = Lab(peer_revision=EXPECTED)
            writer_shell = SyncOnlyPeer(lab, A)
            writer.send = lambda request: (writer_shell.send(request) if request.target == "/mgmt/tm/util/bash"
                                           else send_rest(request))
            exchanges = {"east-a": writer, "west-a": SyncOnlyPeer(lab, B)}

            review = workload_stage.run(options, True, exchanges)
            self.assertEqual(list(review["preview"]), ["east-a"])
            self.assertEqual(review["guarantee"], "mixed-versions")
            evidence = review["config_sync"]["east-a"]
            self.assertTrue(evidence["converged"])
            self.assertEqual(evidence["expected"], EXPECTED)
            self.assertEqual(set(evidence["peers"]), {"east-a", "west-a"})

            group = options["config_sync"][0]
            group["accept_receiving_save"] = False
            with self.assertRaises(Failure) as denied:
                workload_stage.run(options, False, exchanges)
            self.assertEqual(denied.exception.result["code"], "bigip.preview.irreversible")
            group["accept_receiving_save"] = True
            group["expected"] = {**EXPECTED, "id": EXPECTED["id"] + 1}
            with self.assertRaises(Failure) as stale:
                workload_stage.run(options, False, exchanges)
            self.assertEqual(stale.exception.result["code"], "bigip.preview.changed")
            self.assertEqual((writer.device.commits, lab.sends), (0, 0))

    def test_scoped_recovery_finishes_the_stage_and_leaves_an_unrelated_stage_pending(self):
        east, west, other = StageExchange(), StageExchange(), StageExchange()
        exchanges = {"east-a": east, "west-a": west}
        with tempfile.TemporaryDirectory() as journal:
            options = params(journal)
            with Adaptor.open({"other-a": RestDriver(Connection.exchange(other))},
                              providers=Providers.journal(journal)) as adaptor:
                estate = Estate(adaptor)
                stage = estate.transaction("another-release", Stage("edge", ["other-a"]))
                stage.use_workload(DOCUMENT, placement={"primary": "other-a", "secondary": "west-a"})
                unrelated = stage.prepare()

                review = workload_stage.run(options, True, exchanges)
                self.assertTrue(review["changed"])
                self.assertEqual(list(review["preview"]), ["east-a", "west-a"])
                self.assertEqual(east.device.commits, 0)
                self.assertEqual(west.device.commits, 0)

                # Ignore the lock transaction. Drop the reply only once the workload pool is present.
                send = east.send

                def drop_switch(request):
                    answer = send(request)
                    if request.method == "PATCH" and "/mgmt/tm/transaction/" in request.target:
                        found = send(type(request)(method="GET", target="/mgmt/tm/ltm/pool/~P~east-pool", headers=(), content=b""))
                        if found.status == 200:
                            east.send = send
                            raise ConnectionError("deliberately lost the first switch reply")
                    return answer

                east.send = drop_switch
                with self.assertRaises(Failure) as doubt:
                    workload_stage.run(options, False, exchanges)
                self.assertEqual(doubt.exception.result["stage_id"], review["stage_id"])
                self.assertEqual(doubt.exception.result["code"], "bigip.driver.raised", doubt.exception.result)
                self.assertTrue(doubt.exception.result["run"].startswith("run-"))
                east_count, west_count = east.device.commits, west.device.commits

                checked = workload_stage.run(options, True, exchanges)
                self.assertEqual(checked["estate"]["state"], "decided")
                self.assertEqual((east.device.commits, west.device.commits), (east_count, west_count))

                changed = dict(options, document=DOCUMENT.replace("/P/west-pool", "/P/another-pool"))
                with self.assertRaises(Failure) as mismatch:
                    workload_stage.run(changed, False, exchanges)
                self.assertEqual(mismatch.exception.result["code"], "bigip.request.reused")
                rebound = dict(options, peers=[{**options["peers"][0], "server": "another-east"}, options["peers"][1]])
                with self.assertRaises(Failure) as mismatch:
                    workload_stage.run(rebound, False, exchanges)
                self.assertEqual(mismatch.exception.result["code"], "bigip.request.reused")
                self.assertEqual((east.device.commits, west.device.commits), (east_count, west_count))

                recovered = workload_stage.run(options, False, exchanges)
                self.assertTrue(recovered["changed"])
                self.assertEqual(recovered["estate"]["state"], "committed")
                self.assertEqual(recovered["estate"]["participants"], [("east-a", "switched"), ("west-a", "switched")])
                self.assertEqual((east.device.commits, west.device.commits), (east_count, west_count + 1))
                self.assertEqual(estate.status(unrelated.id).state, "prepared")
                self.assertEqual(estate.status(unrelated.id).epoch, 1)
                self.assertEqual(workload_stage.run(options, False, exchanges), {**recovered, "changed": False})
                unrelated.stop()

    def test_a_member_that_the_document_leaves_out_stays(self):
        exchanges = {"east-a": StageExchange(), "west-a": StageExchange()}
        with tempfile.TemporaryDirectory() as journal:
            options = {**params(journal), "document": with_members(1, 2)}
            self.assertTrue(workload_stage.run(options, False, exchanges)["changed"])
            options.update(release="checkout-r2", document=with_members(1))
            self.assertFalse(workload_stage.run(options, False, exchanges)["changed"])
        names = [member[0] for member in exchanges["east-a"].device.members("/P/east-pool")]
        self.assertEqual(names, ["/P/web1:80", "/P/web2:80"])

    def test_a_refusal_of_the_second_peer_takes_the_new_member_from_the_first(self):
        east, west = StageExchange(), StageExchange()
        exchanges = {"east-a": east, "west-a": west}
        seen = []

        def members(peer, pool):
            return [member[0] for member in peer.device.members(pool)]

        with tempfile.TemporaryDirectory() as journal:
            options = {**params(journal), "document": with_members(1)}
            self.assertTrue(workload_stage.run(options, False, exchanges)["changed"])

            send = west.send

            def refuse(request):
                now = members(east, "/P/east-pool")
                if request.method == "PATCH" and "/mgmt/tm/transaction/" in request.target and "/P/web2:80" in now:
                    seen.append(now)
                    west.send = send
                    return Response(400, (("Content-Type", "application/json"),),
                                    b'{"code":400,"message":"01070734:3: Configuration error: refused by the test"}')
                return send(request)

            west.send = refuse
            options.update(release="checkout-r2", document=with_members(1, 2), policy="revert")
            with self.assertRaises(Failure) as refused:
                workload_stage.run(options, False, exchanges)
        self.assertEqual(seen, [["/P/web1:80", "/P/web2:80"]])
        self.assertEqual(refused.exception.result["code"], "bigip.estate.partial")
        self.assertIn("no device keeps the change", str(refused.exception))
        self.assertEqual(members(east, "/P/east-pool"), ["/P/web1:80"])
        self.assertEqual(members(west, "/P/west-pool"), ["/P/web1:80"])
