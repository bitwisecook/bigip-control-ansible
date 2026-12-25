# SPDX-License-Identifier: MIT
"""The runtime of the modules on fixtures: reads of the five kinds, a preview that is the
preview of the library, a change, and a change whose reply is lost."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils import host
from ansible_collections.bitwisecook.bigip_control.plugins.modules import (
    adopt,
    facts,
    rest_read,
    tmsh_read,
)
from ansible_collections.bitwisecook.bigip_control.tests.fixture_driver import Replay
from bigip_control import Adaptor, Connection, Providers, RestDriver
from bigip_control.transport import Exchange, Request, Response
from bigip_control.transport.fixture import FixtureDevice

POOL = "/P/checkout"
WEB1 = "/P/web1:8443"
WEB2 = "/P/web2:8443"


def replay() -> Replay:
    return Replay()


def params(journal: str, **extra: Any) -> dict[str, Any]:
    provider = {"server": "fixture", "user": "admin", "password": "dummy", "journal": journal,
                "timeout": 30}
    return {"provider": provider, **extra}


class Shell(Exchange):
    """A device that answers each tmsh command over iControl REST with one text."""

    verifies_tls = True

    def __init__(self, text: str, status: int = 0) -> None:
        self.text = text
        self.status = status
        self.commands: list[str] = []

    def send(self, request: Request) -> Response:
        headers = (("Content-Type", "application/json"),)
        if request.target == "/mgmt/tm/sys/version":
            body: Any = {"entries": {"local": {"nestedStats": {"entries": {
                "Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.3"}}}}}}
        elif request.target.startswith("/mgmt/tm/cm/device"):
            body = {"items": [{"selfDevice": True, "machineId": "fixture"}]}
        else:
            self.commands.append(request.content.decode())
            body = {"kind": "tm:util:bash:runstate",
                    "commandResult": f"{self.text}\n__bigip_shell_status={self.status}\n"}
        return Response(200, headers, json.dumps(body).encode())


SYNTHETIC = bool(os.getenv("BIGIP_FIXTURE_CAPABILITY"))
SECRET = "canary-passphrase"
ENTRIES = "ltm/profile/client-ssl/cert-key-chain"


class SslDevice(Exchange):
    """A device with one client SSL profile. It applies the writes at the commit of the
    transaction, and shows a passphrase only in its encrypted form."""

    verifies_tls = True

    def __init__(self) -> None:
        self.profile: dict[str, Any] | None = None
        self.staged: dict[str, Any] = {}
        self.sent: list[str] = []
        self.writes = 0

    def send(self, request: Request) -> Response:
        self.writes += request.method != "GET"
        path = request.target.split("?", 1)[0]
        body = json.loads(request.content or b"{}")
        if path == "/mgmt/tm/sys/version":
            entries = {"Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.3"}}
            return self.reply({"entries": {"version": {"nestedStats": {"entries": entries}}}})
        if path == "/mgmt/tm/sys/folder/~P":
            return self.reply({"fullPath": "/P"})
        if path.startswith("/mgmt/tm/transaction"):
            if request.method == "PATCH":
                self.profile = {**(self.profile or {}), **self.staged, "fullPath": "/P/web"}
            return self.reply({"transId": 1, "state": "COMPLETED" if request.method == "PATCH" else "STARTED"})
        if path.startswith("/mgmt/tm/ltm/profile/client-ssl"):
            if request.method != "GET":
                self.sent += [entry["passphrase"] for entry in body.get("certKeyChain", []) if "passphrase" in entry]
                for entry in body.get("certKeyChain", []):
                    entry["passphrase"] = "$M$" + str(len(self.sent))
                self.staged = body
                return self.reply(body)
            if self.profile:
                return self.reply(self.profile)
        elif request.method != "GET":
            return self.reply(body)
        return self.reply({"code": 404, "message": "not found"}, 404)

    @staticmethod
    def reply(body: dict[str, Any], status: int = 200) -> Response:
        return Response(status, (("Content-Type", "application/json"),), json.dumps(body).encode())


def pool_fixture() -> FixtureDevice:
    return FixtureDevice.with_pool(POOL, [(WEB1, 2), (WEB2, 1)])


class ReadTest(unittest.TestCase):
    def test_the_five_kinds_read_as_facts(self) -> None:
        driver = replay()
        with tempfile.TemporaryDirectory() as journal:
            got = {}
            for kind, name in [
                ("ltm/virtual", "/P/vs"),
                ("ltm/pool", "/P/web"),
                ("ltm/node", "/P/web1"),
                ("ltm/node", "/P/web2"),
                ("ltm/rule", "/P/r"),
            ]:
                result = facts.read(params(journal, kind=kind, name=name), driver)
                [entry] = result["ansible_facts"]["bigip_control"]["objects"]
                self.assertEqual((entry["kind"], entry["name"], entry["presence"]),
                                 (kind, name, "present"))
                got[name] = entry["fields"]
        self.assertEqual(got["/P/vs"]["description"], "the shop")
        self.assertEqual(got["/P/vs"]["default-pool"], "/P/web")
        self.assertEqual(got["/P/web"]["load-balancing-mode"], "least-connections-member")
        members = {m["name"]: m for m in got["/P/web"]["parts"]["ltm/pool/members"]}
        self.assertEqual(members["/P/web2:8443"]["ratio"], 3)
        self.assertEqual(got["/P/web2"]["description"], "second node")
        self.assertIn("pool /P/web", got["/P/r"]["code"])

    def test_the_default_pool_changes_with_and_without_an_earlier_one(self) -> None:
        # The catalogue calls the field `default-pool`; `pool` is its name on the device.
        for earlier in ("/P/web", None):
            driver = replay()
            virtual = driver.replies["/mgmt/tm/ltm/virtual/~P~vs"]
            virtual.pop("pool")
            if earlier:
                virtual["pool"] = earlier
            with self.subTest(earlier=earlier), tempfile.TemporaryDirectory() as journal:
                for wanted, changed in (("/P/other", True), (earlier, False)):
                    if wanted is None:
                        continue
                    result = host.converge(params(journal, name="/P/vs"), "ltm/virtual",
                                           {"default-pool": wanted}, {}, check=True, driver=driver)
                    self.assertEqual(result["changed"], changed)
                    self.assertEqual(result["preview"]["blockers"], [])

    def test_an_object_that_is_not_there_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as journal:
            result = facts.read(params(journal, kind="ltm/pool", name="/P/gone"), replay())
        [entry] = result["ansible_facts"]["bigip_control"]["objects"]
        self.assertEqual(entry["presence"], "absent")


def binding_preview(device: FixtureDevice, ratio: int) -> dict[str, Any]:
    """The preview of the same change, made with the binding."""
    adaptor = Adaptor.open({host.AUTHORITY: RestDriver(Connection.fixture(device))}, providers=Providers.in_memory())
    east = adaptor.device(host.AUTHORITY)
    key = east.key("ltm/pool", POOL)
    tx = east.transaction()
    tx.converge(key, {}, managed=[])
    tx.set(key, ["members", WEB1, "ratio"], ratio)
    tx.load()
    return tx.preview().as_dict()


def member_ratio(ratio: int) -> dict[str, list[dict[str, Any]]]:
    return {"ltm/pool/members": [{"name": WEB1, "ratio": ratio}]}


class Hidden(Replay):
    """A device whose account does not see the partition, so each read says "not found"."""

    def send(self, request: Request) -> Response:
        self.log.append((request.method, request.target))
        return Response(404, (("Content-Type", "application/json"),), b'{"code":404}')


class WriteTest(unittest.TestCase):
    def test_check_mode_gives_the_preview_of_the_binding_and_sends_nothing(self) -> None:
        device = pool_fixture()
        expected = binding_preview(device, 5)
        with tempfile.TemporaryDirectory() as journal:
            result = host.converge(params(journal, name=POOL, state="present"), "ltm/pool", {},
                                   member_ratio(5), check=True, driver=device)
        self.assertTrue(result["changed"])
        self.assertEqual(result["preview"], expected)
        self.assertEqual(device.commits, 0)
        self.assertEqual(device.ratio(POOL, WEB1), 2)
        self.assertIn('"ratio": 5', result["diff"]["after"])
        self.assertNotEqual(result["diff"]["after"], result["diff"]["before"])

    def test_a_member_that_is_not_there_is_added(self) -> None:
        device = pool_fixture()
        member = {"ltm/pool/members": [{"name": "/P/web3:80", "ratio": 2}]}
        with tempfile.TemporaryDirectory() as journal:
            result = host.converge(params(journal, name=POOL), "ltm/pool", {}, member,
                                   check=True, driver=device)
            self.assertTrue(result["changed"])
            self.assertIn("/P/web3:80", result["diff"]["after"])
            self.assertNotIn("/P/web1:8443", result["diff"]["after"])
            self.assertEqual(device.commits, 0)
            for changed in (True, False):
                done = host.converge(params(journal, name=POOL), "ltm/pool", {}, member,
                                     check=False, driver=device)
                self.assertEqual(done["changed"], changed)
        self.assertEqual(device.commits, 1)
        self.assertEqual(device.ratio(POOL, "/P/web3:80"), 2)
        self.assertEqual(device.ratio(POOL, WEB1), 2)

    def test_a_member_is_deleted_only_when_the_task_says_absent(self) -> None:
        device = pool_fixture()
        gone = {"ltm/pool/members": [WEB2]}
        with tempfile.TemporaryDirectory() as journal:
            result = host.converge(params(journal, name=POOL), "ltm/pool", {}, member_ratio(2),
                                   absent=gone, check=True, driver=device)
            self.assertTrue(result["changed"])
            self.assertIn(WEB2, result["diff"]["after"])
            self.assertIn("deleted", result["diff"]["after"])
            self.assertNotIn(WEB1, result["diff"]["after"])
            listed = host.converge(params(journal, name=POOL), "ltm/pool", {}, member_ratio(2),
                                   check=True, driver=device)
            self.assertFalse(listed["changed"])
            missing = host.converge(params(journal, name=POOL), "ltm/pool", {}, {},
                                    absent={"ltm/pool/members": ["/P/web9:80"]}, check=False,
                                    driver=device)
            self.assertFalse(missing["changed"])
            with self.assertRaises(host.Failure) as both:
                host.converge(params(journal, name=POOL), "ltm/pool", {}, member_ratio(2),
                              absent={"ltm/pool/members": [WEB1]}, check=True, driver=device)
            self.assertEqual(device.commits, 0)
            for changed in (True, False):
                done = host.converge(params(journal, name=POOL), "ltm/pool", {}, {}, absent=gone,
                                     check=False, driver=device)
                self.assertEqual(done["changed"], changed)
        self.assertIn("both adds and deletes", str(both.exception))
        self.assertEqual(device.commits, 1)
        self.assertIsNone(device.ratio(POOL, WEB2))
        self.assertEqual(device.ratio(POOL, WEB1), 2)

    @unittest.skipUnless(os.getenv("BIGIP_FIXTURE_CAPABILITY"), "the wheel of a release refuses this preview")
    def test_the_pools_of_a_wide_ip_are_parts_of_the_object_module(self) -> None:
        with tempfile.TemporaryDirectory() as journal:
            result = host.converge(params(journal, name="/P/www.example.com"), "gtm/wideip/a", {},
                                   {"gtm/wideip/a/pools": [{"name": "/P/answers"}]}, check=True,
                                   driver=replay())
        after = json.loads(result["diff"]["after"])
        self.assertEqual(after["gtm/wideip/a/pools"], {"/P/answers": "added"})

    def test_a_pool_with_members_is_deleted_without_an_acceptance(self) -> None:
        # The library can create the pool again with its members.
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            done = host.converge(params(journal, name=POOL, state="absent"), "ltm/pool", {}, {},
                                 check=False, driver=device)
        self.assertTrue(done["changed"])
        self.assertEqual(done["preview"]["irreversible"], [])
        self.assertEqual(device.commits, 1)

    def test_a_profile_with_a_certificate_is_deleted_only_with_the_acceptance(self) -> None:
        device = SslDevice()
        device.profile = {"fullPath": "/P/web", "certKeyChain": [
            {"name": "rsa", "cert": "/Common/default.crt", "key": "/Common/default.key", "passphrase": "$M$1"}]}
        with tempfile.TemporaryDirectory() as journal, self.assertRaises(host.Failure) as refused:
            host.converge(params(journal, name="/P/web", state="absent"), "ltm/profile/client-ssl", {}, {},
                          check=False, driver=device)
        self.assertEqual(refused.exception.result["code"], "bigip.qualify.irreversible")
        self.assertEqual(device.writes, 0)

    def test_the_zone_kinds_go_through_the_shell(self) -> None:
        device = Shell("")
        with tempfile.TemporaryDirectory() as journal:
            try:
                host.converge(params(journal, name="/Common/external"), "zonerunner/view", {}, {},
                              check=True, driver=device)
            except host.Failure as refused:
                self.assertNotEqual(refused.result.get("code"), "bigip.zonerunner.driver")
        self.assertTrue(device.commands)

    def test_an_object_that_the_account_does_not_see_is_not_absent(self) -> None:
        for state in ("absent", "present"):
            with tempfile.TemporaryDirectory() as journal, self.assertRaises(host.Failure) as refused:
                host.converge(params(journal, name=POOL, state=state), "ltm/pool", {}, {},
                              check=False, driver=Hidden())
            self.assertEqual(refused.exception.result["code"], "bigip.presence.unknown")

    def test_a_change_commits_once_and_a_second_run_changes_nothing(self) -> None:
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            first = host.converge(params(journal, name=POOL, _bigip_task="p\nh\nt"), "ltm/pool",
                                  {}, member_ratio(5), check=False, driver=device)
            self.assertTrue(first["changed"])
            self.assertTrue(first["run"])
            self.assertEqual(device.ratio(POOL, WEB1), 5)
            second = host.converge(params(journal, name=POOL, _bigip_task="p\nh\nt"), "ltm/pool",
                                   {}, member_ratio(5), check=False, driver=device)
        self.assertFalse(second["changed"])
        self.assertEqual(device.commits, 1)

    def test_audit_always_gives_the_audit_of_a_change_with_no_failure(self) -> None:
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            plain = host.converge(params(journal, name=POOL, _bigip_task="p\nh\ta"), "ltm/pool",
                                  {}, member_ratio(5), check=False, driver=device)
            self.assertNotIn("audit", plain)
            audited = params(journal, name=POOL, _bigip_task="p\nh\tb")
            audited["provider"]["audit"] = "always"
            result = host.converge(audited, "ltm/pool", {}, member_ratio(6), check=False,
                                   driver=device)
        self.assertEqual(result["audit"]["verdict"], "committed")
        [ratio] = [f for f in result["audit"]["fields"] if f["path"].endswith("ratio")]
        self.assertEqual(ratio["standing"], "after")

    def test_a_lost_reply_fails_with_the_run_and_the_next_task_sends_nothing_again(self) -> None:
        device = pool_fixture()
        task = "play\nlocalhost\nset the ratio"
        with tempfile.TemporaryDirectory() as journal:
            device.fault("PATCH", "/mgmt/tm/transaction/", True)
            with self.assertRaises(host.Failure) as doubt:
                host.converge(params(journal, name=POOL, _bigip_task=task), "ltm/pool", {},
                              member_ratio(5), check=False, driver=device)
            run = doubt.exception.result["run"]
            self.assertIn(run, doubt.exception.result["msg"])
            self.assertEqual(device.commits, 1)
            self.assertEqual(host.Tasks(journal).get(task), run)
            # The next run of the same task, in a new adaptor.
            again = host.converge(params(journal, name=POOL, _bigip_task=task), "ltm/pool", {},
                                  member_ratio(5), check=False, driver=device)
            earlier = again["earlier"]
            self.assertEqual((earlier["run"], earlier["committed"]), (run, True))
            # A recovery always gives an audit.
            self.assertEqual(earlier["audit"]["verdict"], "committed")
            self.assertFalse(again["changed"])
            self.assertIsNone(host.Tasks(journal).get(task))
        self.assertEqual(device.commits, 1)
        self.assertEqual(device.ratio(POOL, WEB1), 5)

    def test_the_same_plan_runs_again_after_its_run_ended(self) -> None:
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            def run(state: str) -> dict[str, Any]:
                return host.converge(
                    params(journal, name="/P/again", state=state, accept_irreversible=True,
                           _bigip_task="t"),
                    "ltm/pool", {"load-balancing-mode": "ratio-member"} if state == "present" else {},
                    {}, check=False, driver=device)
            runs = [run(state) for state in ("present", "absent", "present", "absent", "present")]
        self.assertEqual([one["changed"] for one in runs], [True] * 5)
        self.assertEqual(len({one["run"] for one in runs}), 5)
        self.assertEqual(device.commits, 5)

    def test_a_change_that_was_not_sent_is_tried_again(self) -> None:
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            def run() -> dict[str, Any]:
                return host.converge(params(journal, name=POOL, _bigip_task="t"), "ltm/pool", {},
                                     member_ratio(5), check=False, driver=device)
            device.fault("PATCH", "/mgmt/tm/transaction/", False)
            with self.assertRaises(host.Failure):
                run()
            self.assertEqual(device.commits, 0)
            self.assertTrue(run()["changed"])
        self.assertEqual((device.commits, device.ratio(POOL, WEB1)), (1, 5))

    def test_a_task_that_stopped_before_it_noted_its_run_finds_the_run(self) -> None:
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            def run() -> dict[str, Any]:
                return host.converge(params(journal, name=POOL, _bigip_task="t"), "ltm/pool", {},
                                     member_ratio(5), check=False, driver=device)
            device.fault("PATCH", "/mgmt/tm/transaction/", True)
            with self.assertRaises(host.Failure):
                run()
            host.Tasks(journal).put("t", None)
            self.assertFalse(run()["changed"])
        self.assertEqual(device.commits, 1)

    def test_the_request_id_is_the_task_and_the_plan(self) -> None:
        self.assertNotEqual(host.request_id("t", "d"), host.request_id("t", "d", 1))
        self.assertEqual(host.request_id("t", "d"), host.request_id("t", "d"))
        self.assertNotEqual(host.request_id("t", "d"), host.request_id("t", "e"))
        self.assertNotEqual(host.request_id("t", "d"), host.request_id("u", "d"))


FIVE = [("ltm/virtual", ["/P/vs"]), ("ltm/pool", ["/P/web"]), ("ltm/node", ["/P/web1", "/P/web2"]),
        ("ltm/rule", ["/P/r"])]


def owned(journal: str, owner: str | None, **extra: Any) -> dict[str, Any]:
    out = params(journal, **extra)
    out["provider"]["owner"] = owner
    return out


class AdoptTest(unittest.TestCase):
    def test_the_five_kinds_are_imported_without_a_write(self) -> None:
        driver = replay()
        with tempfile.TemporaryDirectory() as journal:
            for kind, names in FIVE:
                checked = adopt.run(owned(journal, "shop", kind=kind, names=names,
                                          approval="CHG-1", managed=[]), True, driver)
                self.assertTrue(checked["changed"])
                self.assertTrue(all(c["claim"] is None for c in checked["claims"]))
                result = adopt.run(owned(journal, "shop", kind=kind, names=names,
                                         approval="CHG-1", managed=[]), False, driver)
                self.assertTrue(result["changed"])
                self.assertEqual([c["claim"]["owner"] for c in result["claims"]],
                                 ["shop"] * len(names))
                again = adopt.run(owned(journal, "shop", kind=kind, names=names,
                                        approval="CHG-1", managed=[]), False, driver)
                self.assertFalse(again["changed"])
            read = facts.read(owned(journal, None, kind="ltm/pool", name="/P/web"), driver)
            [entry] = read["ansible_facts"]["bigip_control"]["objects"]
            self.assertEqual(entry["claim"]["owner"], "shop")
        self.assertEqual([m for m, _ in driver.log if m != "GET"], [])

    def test_a_task_of_another_owner_cannot_change_an_imported_object(self) -> None:
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            adopt.run(owned(journal, "shop", kind="ltm/pool", names=[POOL], approval="CHG-1",
                            managed=["members"]), False, device)
            for owner in (None, "billing"):
                with self.assertRaises(host.Failure) as blocked:
                    host.converge(owned(journal, owner, name=POOL), "ltm/pool", {},
                                  member_ratio(5), check=True, driver=device)
                self.assertEqual(blocked.exception.result["code"], "bigip.ownership.other")
            with self.assertRaises(host.Failure):
                adopt.run(owned(journal, "billing", kind="ltm/pool", names=[POOL],
                                approval="CHG-2", managed=[]), False, device)
            done = host.converge(owned(journal, "shop", name=POOL, _bigip_task="p\nh\nt"),
                                 "ltm/pool", {}, member_ratio(5), check=False, driver=device)
            self.assertTrue(done["changed"])
            gone = adopt.run(owned(journal, "shop", kind="ltm/pool", names=[POOL],
                                   approval="CHG-3", state="absent"), False, device)
            self.assertTrue(gone["changed"])
            self.assertIsNone(gone["claims"][0]["claim"])
        self.assertEqual(device.commits, 1)
        self.assertEqual(device.ratio(POOL, WEB1), 5)


    def test_the_managed_fields_of_an_adoption_are_a_limit(self) -> None:
        device = pool_fixture()
        mode = {"load-balancing-mode": "ratio-member"}
        with tempfile.TemporaryDirectory() as journal:
            def take(managed: list[str]) -> dict[str, Any]:
                return adopt.run(owned(journal, "shop", kind="ltm/pool", names=[POOL], approval="CHG-1",
                                       managed=managed), False, device)

            def change(fields: dict[str, Any], **extra: Any) -> dict[str, Any]:
                return host.converge(owned(journal, "shop", name=POOL, _bigip_task="p\nh\nt", **extra),
                                     "ltm/pool", fields, {}, check=False, driver=device)

            take(["members"])
            for fields, extra in ((mode, {}), ({}, {"state": "absent", "accept_irreversible": True})):
                with self.assertRaises(host.Failure) as blocked:
                    change(fields, **extra)
                self.assertEqual(blocked.exception.result["code"], "bigip.ownership.unmanaged")
            self.assertEqual(device.commits, 0)
            self.assertTrue(take(["load-balancing-mode", "members"])["changed"])
            self.assertTrue(change(mode)["changed"])
            # The full object, with no limit.
            self.assertTrue(take([])["changed"])
            self.assertTrue(change({}, state="absent", accept_irreversible=True)["changed"])
        self.assertEqual(device.commits, 2)


class DriverReadTest(unittest.TestCase):
    def test_a_rest_read_sends_one_get_of_a_catalogued_route(self) -> None:
        driver = replay()
        result = rest_read.read({"provider": {}, "route": "/mgmt/tm/ltm/pool/{resource-id}",
                                 "parameters": ["~P~web"], "query": {}}, driver)
        self.assertEqual((result["status"], result["json"]["name"]), (200, "web"))
        self.assertEqual(driver.log, [("GET", "/mgmt/tm/ltm/pool/~P~web")])
        with self.assertRaises(host.Failure):
            rest_read.read({"provider": {}, "route": "/mgmt/tm/ltm/pool/{nothing}",
                            "parameters": ["x"], "query": {}}, driver)
        with self.assertRaises(host.Failure) as missing:
            rest_read.read({"provider": {}, "route": "/mgmt/tm/ltm/pool/{resource-id}",
                            "parameters": ["~P~gone"], "query": {}}, driver)
        self.assertEqual(missing.exception.result["status"], 404)
        self.assertEqual(len(driver.log), 2)

    def test_a_tmsh_read_gives_the_text_and_the_objects(self) -> None:
        shell = Shell("ltm pool /P/web {\n    load-balancing-mode round-robin\n}\n")
        result = tmsh_read.read({"provider": {}, "component": "ltm pool", "name": "/P/web",
                                 "action": "list"}, shell)
        self.assertTrue(any("list ltm pool /P/web" in command for command in shell.commands),
                        shell.commands)
        [entry] = result["entries"]
        self.assertEqual((entry["header"], entry["name"]), ("ltm pool /P/web", "/P/web"))
        self.assertEqual(entry["settings"], [["load-balancing-mode", "round-robin"]])
        self.assertFalse(result["changed"])

    def test_a_tmsh_read_that_the_device_refuses_fails_the_task(self) -> None:
        shell = Shell("01020036:3: The requested Pool (/P/gone) was not found.\n", status=1)
        with self.assertRaises(host.Failure) as refused:
            tmsh_read.read({"provider": {}, "component": "ltm pool", "name": "/P/gone",
                            "action": "list"}, shell)
        self.assertIn("code", refused.exception.result)


class KindModuleTest(unittest.TestCase):
    def test_the_options_of_a_task_become_catalogue_fields_and_parts(self) -> None:
        from ansible_collections.bitwisecook.bigip_control.plugins.modules import ltm_pool

        module = host.KindModule(ltm_pool.KIND, ltm_pool.VERSION, ltm_pool.OPTIONS)
        desired, parts, absent, secrets = module.desired({
            "load_balancing_mode": "round-robin",
            "description": None,
            "members": [{"name": WEB1, "ratio": 4, "priority_group": None, "state": "present",
                         "session": "user-disabled"},
                        {"name": WEB2, "state": "absent"}],
        })
        self.assertEqual(desired, {"load-balancing-mode": "round-robin"})
        self.assertEqual(parts, {"ltm/pool/members": [{"name": WEB1, "ratio": 4, "session": "user-disabled"}]})
        self.assertEqual(absent, {"ltm/pool/members": [WEB2]})
        self.assertEqual(secrets, {})
        self.assertNotIn("secret_version", module.argument_spec())
        spec = module.argument_spec()
        self.assertTrue(spec["provider"]["options"]["password"]["no_log"])
        self.assertEqual(spec["members"]["elements"], "dict")
        self.assertEqual(spec["members"]["options"]["state"]["choices"], ["present", "absent"])

    def test_a_secret_is_hidden_and_apart_from_the_fields(self) -> None:
        from ansible_collections.bitwisecook.bigip_control.plugins.modules import ltm_profile_client_ssl as ssl

        module = host.KindModule(ssl.KIND, ssl.VERSION, ssl.OPTIONS)
        desired, parts, _, secrets = module.desired({
            "ciphers": "DEFAULT",
            "passphrase": SECRET,
            "cert_key_chain": [{"name": "rsa", "cert": "/P/web.crt", "passphrase": SECRET, "state": "present"}],
        })
        self.assertEqual(desired, {"ciphers": "DEFAULT"})
        self.assertEqual(parts, {ENTRIES: [{"name": "rsa", "cert": "/P/web.crt"}]})
        self.assertEqual(secrets, {("passphrase",): SECRET, (ENTRIES, "rsa", "passphrase"): SECRET})
        spec = module.argument_spec()
        self.assertTrue(spec["passphrase"]["no_log"])
        self.assertTrue(spec["cert_key_chain"]["options"]["passphrase"]["no_log"])
        self.assertFalse(spec["secret_version"]["no_log"])


class SecretTest(unittest.TestCase):
    def converge(self, journal: str, device: SslDevice, version: str | None, check: bool = False) -> dict[str, Any]:
        entry = {"name": "rsa", "cert": "/Common/default.crt", "key": "/Common/default.key"}
        task = params(journal, name="/P/web", secret_version=version, accept_irreversible=True)
        result = host.converge(task, "ltm/profile/client-ssl", {}, {ENTRIES: [entry]}, driver=device,
                               secrets={(ENTRIES, "rsa", "passphrase"): SECRET}, check=check)
        self.assertNotIn(SECRET, json.dumps(result))
        return result

    def test_a_secret_needs_its_version(self) -> None:
        with tempfile.TemporaryDirectory() as journal, self.assertRaises(host.Failure) as raised:
            self.converge(journal, SslDevice(), None)
        self.assertIn("secret_version", raised.exception.result["msg"])

    @unittest.skipUnless(SYNTHETIC, "the wheel of a release refuses a new certificate entry")
    def test_a_secret_goes_once_for_each_version_and_stays_out_of_the_journal(self) -> None:
        device = SslDevice()
        with tempfile.TemporaryDirectory() as journal:
            preview = self.converge(journal, device, "1", check=True)
            self.assertTrue(preview["changed"])
            self.assertIn("secret, version 1", preview["diff"]["after"])
            self.assertEqual(device.sent, [])
            for version, changed, sent in (("1", True, 1), ("1", False, 1), ("2", True, 2)):
                with self.subTest(version=version, changed=changed):
                    self.assertEqual(self.converge(journal, device, version)["changed"], changed)
                    self.assertEqual(device.sent, [SECRET] * sent)
            for path in Path(journal).rglob("*"):
                if path.is_file():
                    self.assertNotIn(SECRET.encode(), path.read_bytes())



class SecretReadTest(unittest.TestCase):
    """No read shows a secret of the device. The raw reads have the fields that the library
    does not decode, so they hide each secret field by its name."""

    VALUE = "FIXTURE-SECRET"
    LDAP = ("/mgmt/tm/auth/ldap/{resource-id}", "auth/ldap", "/Common/system-auth",
            {"name": "system-auth", "fullPath": "/Common/system-auth", "bindPw": VALUE, "bindDn": "cn=reader"})
    CLOUD = ("/mgmt/tm/sys/global-settings", "sys/global-settings", None,
             {"kind": "tm:sys:global-settings:global-settingsstate", "awsSecretKey": VALUE, "hostname": "a.example"})
    SNMP = ("/mgmt/tm/sys/snmp", "sys/snmp", None,
            {"kind": "tm:sys:snmp:snmpstate", "sysContact": "ops", "communitiesReference": {
                "isSubcollection": True, "items": [{"name": "c1", "fullPath": "c1", "communityName": VALUE}]}})

    def test_no_read_shows_a_secret(self) -> None:
        for route, kind, name, body in (self.LDAP, self.CLOUD, self.SNMP):
            driver = replay()
            target = route.replace("{resource-id}", "~Common~system-auth")
            driver.replies[target] = body
            parameters = ["~Common~system-auth"] if name else []
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as journal:
                for result in (facts.read(params(journal, kind=kind, name=name), driver),
                               rest_read.read(params(journal, route=route, parameters=parameters), driver)):
                    self.assertNotIn(self.VALUE, json.dumps(result, default=str))
            self.assertIn(host.HIDDEN, json.dumps(result))

    def test_the_text_of_tmsh_hides_a_secret_and_keeps_the_rest(self) -> None:
        text = ("auth ldap system-auth {\n    bind-dn cn=reader\n    bind-pw \"FIXTURE-SECRET 1\"\n}\n"
                "sys snmp {\n    communities {\n        c1 { community FIXTURE-SECRET }\n    }\n}\n"
                "net routing bgp x {\n    community 65000:1\n    auth-key none\n}\n")
        with tempfile.TemporaryDirectory() as journal:
            result = tmsh_read.read(params(journal, component="/"), Shell(text))
        self.assertNotIn(self.VALUE, json.dumps(result))
        for kept in ("bind-dn cn=reader", "community 65000:1", "auth-key none"):
            self.assertIn(kept, result["text"])


if __name__ == "__main__":
    unittest.main()
