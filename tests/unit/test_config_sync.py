# SPDX-License-Identifier: MIT

import os
import tempfile
import unittest

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils.host import Failure, open_device
from ansible_collections.bitwisecook.bigip_control.plugins.modules import config_sync

from ansible_collections.bitwisecook.bigip_control.tests.config_sync_fixture import A, B, EXPECTED, GROUP, PREVIOUS, Lab


def task(journal):
    return {
        "group": GROUP, "writer": "a", "journal": journal, "request_id": "trial",
        "expected": EXPECTED, "previous": PREVIOUS, "accept_receiving_save": True,
        "peers": [
            {"authority": "a", "device": A, "server": "fixture-a", "user": "test"},
            {"authority": "b", "device": B, "server": "fixture-b", "user": "test"},
        ],
    }


class ConfigSyncApplyTest(unittest.TestCase):
    def test_device_tasks_can_use_the_group_journal_authority(self):
        with tempfile.TemporaryDirectory() as journal:
            provider = {"journal": journal, "authority": "a"}
            adaptor, device = open_device(provider, Lab().endpoints()["a"])
            with adaptor:
                self.assertEqual(device.authority, "a")

    def test_check_mode_blocks_a_peer_revision_and_apply_requires_qualification(self):
        with tempfile.TemporaryDirectory() as journal:
            lab = Lab(peer_revision={**PREVIOUS, "originator": B})
            blocked = config_sync.run(task(journal), True, lab.endpoints())
            self.assertFalse(blocked["changed"])
            self.assertEqual(blocked["preview"]["blocked"], {"a": "revision", "b": "revision"})
            lab.peer_revision = PREVIOUS
            preview = config_sync.run(task(journal), True, lab.endpoints())
            self.assertTrue(preview["changed"])
            self.assertTrue(preview["preview"]["receiving_peers_can_save"])
            with self.assertRaises(Failure) as denied:
                config_sync.run(task(journal), False, lab.endpoints())
            self.assertEqual(denied.exception.result["code"], "bigip.qualify.capability")
            self.assertEqual(lab.sends, 0)

    def test_matches_satisfied_history_without_a_push(self):
        with tempfile.TemporaryDirectory() as journal:
            lab = Lab(peer_revision=EXPECTED)
            initial = config_sync.run(task(journal), False, lab.endpoints())
            repeated = config_sync.run(task(journal), False, lab.endpoints())
            self.assertEqual(initial, repeated)
            self.assertFalse(initial["changed"])
            self.assertEqual(initial["sync"]["state"], "satisfied")
            self.assertEqual(lab.sends, 0)

    @unittest.skipUnless(os.getenv("BIGIP_FIXTURE_CAPABILITY"), "requires private fixture capability")
    def test_a_push_with_a_lost_reply_is_a_change(self):
        with tempfile.TemporaryDirectory() as journal:
            lab = Lab(build="21.1.0.4")
            lab.blocks_reads = False
            pushed = config_sync.run(task(journal), False, lab.endpoints())
            self.assertTrue(pushed["changed"])
            self.assertFalse(pushed["sync"]["acknowledged"])
            self.assertFalse(config_sync.run(task(journal), False, lab.endpoints())["changed"])
            self.assertEqual(lab.sends, 1)

    @unittest.skipUnless(os.getenv("BIGIP_FIXTURE_CAPABILITY"), "requires private fixture capability")
    def test_recovers_a_lost_reply_without_a_second_push(self):
        with tempfile.TemporaryDirectory() as journal:
            lab = Lab(build="21.1.0.4")
            with self.assertRaises(Failure) as lost:
                config_sync.run(task(journal), False, lab.endpoints())
            self.assertEqual(lost.exception.result["request_id"], "trial")
            run = lost.exception.result["run"]
            self.assertEqual(lab.sends, 1)
            lab.reads_blocked = False
            recovered = config_sync.run(task(journal), False, lab.endpoints())
            self.assertFalse(recovered["changed"])
            self.assertEqual(recovered["sync"]["id"], run)
            self.assertEqual(recovered["sync"]["state"], "satisfied")
            self.assertFalse(recovered["sync"]["acknowledged"])
            self.assertEqual(lab.sends, 1)
